"""
Report AI Service

Generates AI-powered summaries for performance reports using
the user's own AI provider credentials.

Returns two tiers (simple, detailed) in a single AI call.
"""

import asyncio
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.ai_model_ids import REPORT_MODEL_IDS  # noqa: F401 -- re-exported canonical IDs
from app.services.ai_drift_monitor import classify_ai_error
from app.services.reports.report_figure_validation import (
    build_facts_block,
    build_token_figures_block,
    build_verbatim_figures_block,
    substitute_token_figures,
    validate_figures_echo,
    validate_or_repair_summary_figures,
)

logger = logging.getLogger(__name__)

REPORT_AI_PROVIDER_OPTIONS = [
    {"value": "claude", "label": "Claude (Anthropic)", "credential_provider": "claude"},
    {"value": "openai", "label": "OpenAI (GPT)", "credential_provider": "openai"},
    {"value": "gemini", "label": "Google Gemini", "credential_provider": "gemini"},
    {"value": "grok", "label": "xAI (Grok)", "credential_provider": "grok"},
    {"value": "groq", "label": "Groq (gpt-oss 120B)", "credential_provider": "groq"},
]

REPORT_AI_PROVIDER_VALUES = tuple(option["value"] for option in REPORT_AI_PROVIDER_OPTIONS)


def get_report_ai_provider_options() -> List[Dict[str, str]]:
    """Return report-summary provider options in preferred fallback order."""
    return [dict(option) for option in REPORT_AI_PROVIDER_OPTIONS]


def _client_provider_name(provider: str) -> str:
    """Map report provider ids to the shared AI client provider ids."""
    return "anthropic" if provider == "claude" else provider


_AI_TRANSFER_LABELS = {
    "cardspend": "Card Spend",
    "fiat_deposit": "Bank Deposit",
    "fiat_withdrawal": "Bank Withdrawal",
    "send": "Crypto Transfer",
    "exchange_deposit": "Exchange Transfer",
    "exchange_withdrawal": "Exchange Transfer",
}


def _ai_transfer_label(rec: dict) -> str:
    """Map original_type to a descriptive label for AI prompts."""
    ot = rec.get("original_type")
    if ot and ot in _AI_TRANSFER_LABELS:
        label = _AI_TRANSFER_LABELS[ot]
        if ot == "cardspend":
            label += f" ({rec.get('currency', 'USD')})"
        return label
    return rec.get("type", "").capitalize()


def _summarize_conditions(conditions_obj: Optional[dict]) -> str:
    """Summarize indicator conditions into a concise human-readable string."""
    if not conditions_obj or not isinstance(conditions_obj, dict):
        return ""
    groups = conditions_obj.get("groups", [])
    if not groups:
        return ""
    group_strs = []
    for grp in groups:
        conds = grp.get("conditions", [])
        parts = []
        for c in conds:
            ind = c.get("type", c.get("indicator", "?"))
            op = c.get("operator", "")
            val = c.get("value", "")
            tf = c.get("timeframe", "")
            parts.append(f"{ind} {op} {val} ({tf})")
        if parts:
            logic = grp.get("logic", "and").upper()
            group_strs.append(f" {logic} ".join(parts))
    if not group_strs:
        return ""
    group_logic = conditions_obj.get("groupLogic", "and").upper()
    return f" {group_logic} ".join(f"({g})" if len(group_strs) > 1 else g for g in group_strs)


def _fmt_ai_coverage_pct(pct: float) -> str:
    """Format coverage percentage with adaptive precision for AI prompts."""
    if pct < 1:
        return f"{pct:.2f}%"
    elif pct < 10:
        return f"{pct:.1f}%"
    else:
        return f"{pct:.0f}%"


# Max tokens for summary generation (2 tiers with structured markdown sections)
MAX_SUMMARY_TOKENS = 4096
# Groq's free tier caps *requested* output tokens per minute (qwen model:
# 1000 OTPM) and rejects the call outright when max_tokens exceeds it --
# our summaries fit in ~600, so ask small and stay under the ceiling.
GROQ_MAX_OUTPUT_TOKENS = 900

# System message for all AI providers — sets the role and output format
_SYSTEM_MESSAGE = (
    "You are a trading performance analyst writing structured report summaries. "
    "Format your output using markdown: ### for section headers, **bold** for key "
    "figures, - for bullet lists. Be factual — never invent data not provided."
)

# Delimiters used to split the AI response into tiers
_DELIM_SIMPLE = "---SUMMARY---"
_DELIM_DETAILED = "---DETAILED---"
# Regex to strip stray delimiter-like artifacts the AI sometimes adds
_STRAY_DELIM_RE = re.compile(r'---[A-Z_]+---')


# Per-provider attempt cap: first try + up to 2 same-provider retries.
MAX_SUMMARY_ATTEMPTS = 3

# classify_ai_error() classes that must never be retried — the next attempt
# would fail identically (dead key, retired model, rate limit, no credits).
_NO_RETRY_ERROR_CLASSES = frozenset({
    "credit_exhausted", "unauthorized", "forbidden", "not_found",
    "bad_request", "rate_limited",
})


def _is_hard_provider_error(exc: BaseException) -> bool:
    """True when retrying this provider error is pointless."""
    return classify_ai_error(exc) in _NO_RETRY_ERROR_CLASSES


def _truncate_detail(text: str, limit: int = 300) -> str:
    """Cap stored error detail (never key material — just exception text)."""
    text = str(text)
    return text if len(text) <= limit else text[:limit] + "…"


async def _run_provider_attempts(
    client: Any,
    prov: str,
    base_prompt: str,
    report_data: Dict[str, Any],
) -> Tuple[
    Optional[dict], Optional[Tuple[str, str]], bool, Optional[str]
]:
    """Run one provider's attempts: corrective retry, one bucket wait, repair.

    Returns (tiered, failure, saw_error, validation_reason): tiered is set
    on success (exact figures substituted, never [TOKEN] placeholders);
    otherwise failure is the latest (kind, info) with kind "validation" or
    "provider", saw_error notes a provider-side error, and
    validation_reason carries the last cross-check failure for the
    corrective-retry prompt and the run summary.
    """
    rate_limit_waited = False
    last_validation_reason: Optional[str] = None
    for attempt in range(1, MAX_SUMMARY_ATTEMPTS + 1):
        # Corrective retry: a previous validation failure in this run
        # tells the model exactly what to fix, instead of blindly
        # resending the same prompt and hoping for a different roll.
        if attempt > 1 and last_validation_reason:
            prompt = (
                base_prompt
                + "\n\nCORRECTION — your previous attempt failed validation: "
                + last_validation_reason
                + " Rewrite the summary using ONLY [TOKEN] placeholders "
                "for every figure; never write a raw $ amount, % figure, "
                "or W/L count in prose."
            )
        else:
            prompt = base_prompt
        try:
            raw_text = await _call_ai(client, prov, prompt)
        except Exception as e:  # noqa: BLE001 — provider SDK errors are data
            failure = ("provider", _truncate_detail(e))
            if _is_hard_provider_error(e):
                if (
                    classify_ai_error(e) == "rate_limited"
                    and not rate_limit_waited
                    and attempt < MAX_SUMMARY_ATTEMPTS
                ):
                    # Rate limits (unlike dead keys/credits) are transient:
                    # free-tier per-minute buckets refill. Wait out one
                    # bucket and spend a single extra attempt rather than
                    # failing a whole scheduled run on a busy minute. Never
                    # wait on the last attempt -- no attempts remain, so the
                    # sleep is pure delay before an identical outcome.
                    rate_limit_waited = True
                    logger.warning(
                        "AI summary from %s hit a rate limit; waiting 65s "
                        "for the bucket to refill before one last attempt",
                        prov,
                    )
                    await asyncio.sleep(65)
                    continue
                # 401/403/402/404/credit error (or an already-waited rate
                # limit): retrying is pointless.
                logger.warning(
                    "AI summary generation failed with %s (not retrying: %s)",
                    prov, classify_ai_error(e),
                )
                await _record_report_ai_failure(prov, e)
                return None, failure, True, last_validation_reason
            if attempt < MAX_SUMMARY_ATTEMPTS:
                logger.debug(
                    "AI summary attempt %d/%d with %s errored (%s); retrying",
                    attempt, MAX_SUMMARY_ATTEMPTS, prov, e,
                )
                continue
            logger.warning(
                "AI summary from %s errored after %d attempts: %s",
                prov, MAX_SUMMARY_ATTEMPTS, e,
            )
            await _record_report_ai_failure(prov, e)
            return None, failure, True, last_validation_reason
        if not raw_text:
            failure = ("provider", "empty response")
            if attempt < MAX_SUMMARY_ATTEMPTS:
                logger.debug(
                    "AI summary attempt %d/%d with %s returned empty; retrying",
                    attempt, MAX_SUMMARY_ATTEMPTS, prov,
                )
                continue
            logger.warning(
                "AI summary from %s returned empty after %d attempts",
                prov, MAX_SUMMARY_ATTEMPTS,
            )
            return None, failure, True, last_validation_reason
        # Tiers are parsed from the model's raw text: the validator
        # substitutes [TOKEN]s itself and checks prose with placeholders
        # masked, so correctly cited figures pass. Pre-substituting the
        # tiers (as before) made the validator flag the server's own
        # exact figures, and no figure-containing summary could pass.
        # The ECHO block check still runs on substituted text -- tokens
        # are allowed in the echo as well as prose, and the check
        # verifies the rendered figures.
        crosscheck_failure = validate_figures_echo(
            substitute_token_figures(raw_text, report_data), report_data
        )
        tiered = _parse_tiered_summary(raw_text)
        if crosscheck_failure is None:
            # Repair rewrites raw figures that provably equal a defined
            # metric as the [TOKEN] the model should have cited (noted,
            # never silent); invented figures, unknown tokens and echo
            # mismatches still fail closed.
            crosscheck_failure, tiered, repair_notes = (
                validate_or_repair_summary_figures(tiered, report_data)
            )
            for note in repair_notes:
                logger.warning(
                    "AI summary from %s auto-repaired prose figure: %s",
                    prov, note,
                )
        if crosscheck_failure is None:
            # Substitute AFTER validation: the stored tiers keep exact
            # figures and never leak [TOKEN] placeholders to readers.
            return (
                {
                    key: (
                        substitute_token_figures(value, report_data)
                        if isinstance(value, str)
                        else value
                    )
                    for key, value in tiered.items()
                },
                None, False, last_validation_reason,
            )
        # Hallucinated figures: retry the SAME provider (a bad roll, not a
        # dead key). Deliberately NOT recorded via _record_report_ai_failure
        # -- a wrong number must not pollute the drift-monitor signal.
        # The failed text is logged at WARNING in full (the root INFO level
        # suppresses debug, which left production failures invisible, and
        # the old 2000-char truncation hid the evidence) so the next
        # production failure is diagnosable without reproducing it: it is
        # our own report data echoed back, never key material. These
        # responses are rare and small.
        logger.warning(
            "AI summary from %s failed text (attempt %d): %s",
            prov, attempt, raw_text,
        )
        last_validation_reason = crosscheck_failure
        if attempt < MAX_SUMMARY_ATTEMPTS:
            logger.debug(
                "AI summary from %s failed numeric cross-check "
                "(attempt %d/%d): %s; retrying",
                prov, attempt, MAX_SUMMARY_ATTEMPTS, crosscheck_failure,
            )
            continue
        logger.warning(
            "AI summary from %s failed numeric cross-check after %d attempts: %s",
            prov, MAX_SUMMARY_ATTEMPTS, crosscheck_failure,
        )
    return None, ("validation", last_validation_reason or ""), False, (
        last_validation_reason
    )


async def generate_report_summary(
    db: AsyncSession,
    user_id: int,
    report_data: Dict[str, Any],
    period_label: str,
    provider: Optional[str] = None,
    allow_fallback: bool = False,
) -> Tuple[Optional[dict], Optional[str]]:
    """
    Generate an AI summary of the report data.

    Args:
        db: Database session
        user_id: User ID for credential lookup
        report_data: The report metrics dict
        period_label: Human-readable period (e.g. "Jan 1 - Jan 7, 2026")
        provider: Preferred AI provider, or None for first available.
            An explicitly selected provider stays PINNED: no other
            provider's client is ever touched unless allow_fallback is set.
        allow_fallback: Opt-in — after the selected provider exhausts its
            attempts, try the remaining providers in the existing order.

    Returns:
        Tuple of (tiered_summary_dict, provider_used) or (None, None) if no AI available.
        tiered_summary_dict has keys: simple, detailed. Terminal failures are
        dicts with an "_error" key: "validation_failed" (the model failed its
        own numeric cross-check), "provider_failed" (pinned provider errored),
        or "all_providers_failed" (auto/fallback chain exhausted).
    """
    all_providers = list(REPORT_AI_PROVIDER_VALUES)
    if provider:
        provider = provider.lower()
        if provider not in REPORT_AI_PROVIDER_VALUES:
            logger.warning("Unsupported report AI provider requested: %s", provider)
            provider = None

    pinned = provider is not None and not allow_fallback
    if provider:
        # Pinned: stay on the selected provider. Opt-in fallback: selected
        # first (with retries), then the rest in the existing order.
        providers_to_try = (
            [provider]
            if pinned
            else [provider] + [p for p in all_providers if p != provider]
        )
    else:
        providers_to_try = all_providers

    any_client_obtained = False
    saw_provider_error = False
    last_validation_reason: Optional[str] = None
    # (kind, info) of the most recent failure: kind is "validation" or "provider".
    last_failure: Optional[Tuple[str, str]] = None
    for prov in providers_to_try:
        try:
            from app.services.ai_service import get_ai_client
            client = await get_ai_client(
                provider=_client_provider_name(prov),
                user_id=user_id,
                db=db,
            )
        except (ValueError, Exception) as e:  # noqa: BLE001 — any client failure pins/falls through
            logger.warning(f"AI provider {prov} not available: {e}")
            if "No API key" not in str(e):
                # A missing key is "unconfigured", not a failure -- don't record it.
                await _record_report_ai_failure(prov, e)
                last_failure = ("provider", _truncate_detail(e))
                saw_provider_error = True
            continue

        any_client_obtained = True
        base_prompt = _build_summary_prompt(report_data, period_label)
        # Never leak one provider's failure into another's retry: the
        # helper starts each provider with a clean validation slate.
        tiered, failure, saw_error, last_validation_reason = (
            await _run_provider_attempts(client, prov, base_prompt, report_data)
        )
        if tiered is not None:
            return tiered, prov
        if failure is not None:
            last_failure = failure
        saw_provider_error = saw_provider_error or saw_error

    if pinned:
        if not any_client_obtained and last_failure is None:
            logger.info(
                f"No AI provider available for user {user_id}, skipping summary"
            )
            return None, None
        kind, info = last_failure or ("provider", "unknown failure")
        if kind == "validation":
            return (
                {"_error": "validation_failed", "provider": provider, "detail": info},
                None,
            )
        return (
            {"_error": "provider_failed", "provider": provider, "detail": info},
            None,
        )

    if any_client_obtained:
        if not saw_provider_error and last_validation_reason is not None:
            logger.warning(
                f"All AI providers failed numeric cross-check for user {user_id} "
                f"(last: {last_validation_reason})"
            )
            return (
                {"_error": "validation_failed", "detail": last_validation_reason},
                None,
            )
        logger.warning(
            f"All AI providers failed for user {user_id} "
            "(credentials found but calls errored)"
        )
        return {"_error": "all_providers_failed"}, None
    logger.info(f"No AI provider available for user {user_id}, skipping summary")
    return None, None


def _parse_tiered_summary(text: str) -> dict:
    """
    Parse a delimited AI response into two tiers.

    Expected format:
        ---SUMMARY---
        ... simple text ...
        ---DETAILED---
        ... detailed text ...

    Fallback: if delimiters are not found, the entire response is
    assigned to the 'simple' tier.
    """
    has_delimiters = (
        _DELIM_SIMPLE in text
        and _DELIM_DETAILED in text
    )

    if not has_delimiters:
        return {
            "simple": text.strip(),
            "detailed": None,
        }

    after_simple = text.split(_DELIM_SIMPLE, 1)[1]
    simple_text, detailed_text = after_simple.split(_DELIM_DETAILED, 1)

    # Strip stray delimiter artifacts the AI may include (e.g. "---DELIMITER---")
    simple_clean = _STRAY_DELIM_RE.sub('', simple_text).strip() or None
    detailed_clean = _STRAY_DELIM_RE.sub('', detailed_text).strip() or None

    return {
        "simple": simple_clean,
        "detailed": detailed_clean,
    }


def _build_goals_prompt_section(data: Dict[str, Any]) -> str:
    """Build the goals progress section of the AI summary prompt."""
    if not data.get("goals"):
        return ""

    goals_lines = []
    for g in data["goals"]:
        status = "on track" if g.get("on_track") else "behind target"
        if g.get("target_type") == "income":
            period = g.get("income_period", "monthly")
            goals_lines.append(
                f"  - {g['name']} (Income Goal): "
                f"Target {g['target_value']} {g['target_currency']}/{period}, "
                f"Linear projection: {g.get('projected_income_linear', 0)}, "
                f"Compound projection: {g.get('projected_income_compound', 0)}, "
                f"Daily avg income: {g.get('current_daily_income', 0)}, "
                f"Based on {g.get('sample_trades', 0)} trades over "
                f"{g.get('lookback_days_used', 0)} days, "
                f"{status}"
            )
            dep_lin = g.get("deposit_needed_linear")
            dep_cmp = g.get("deposit_needed_compound")
            if dep_lin is not None or dep_cmp is not None:
                goals_lines.append(
                    f"    Deposit needed: "
                    f"~{dep_lin} (linear) / ~{dep_cmp} (compound) "
                    f"{g['target_currency']} to reach target"
                )
        elif g.get("target_type") == "expenses":
            coverage = g.get("expense_coverage", {})
            exp_period = g.get("expense_period", "monthly")
            cov_pct = coverage.get("coverage_pct", 0)
            total_exp = coverage.get("total_expenses", 0)
            income_at = coverage.get("income_after_tax", 0)
            covered_n = coverage.get("covered_count", 0)
            total_n = coverage.get("total_count", 0)
            goals_lines.append(
                f"  - {g['name']} (Expenses Goal): "
                f"Total expenses: {total_exp} {g['target_currency']}/{exp_period}, "
                f"Income after tax: {income_at}, "
                f"Coverage: {_fmt_ai_coverage_pct(cov_pct)} ({covered_n}/{total_n} items covered), "
                f"Based on {g.get('sample_trades', 0)} trades over "
                f"{g.get('lookback_days_used', 0)} days"
            )
            # Authoritative pace = TRAJECTORY to the deadline, not a naive linear
            # extrapolation of one week's profit. Feed the projection so the model's
            # narrative matches the on-track badge instead of inventing a
            # "decades to 100%" figure.
            proj = g.get("projected_coverage_pct")
            pace = "ON TRACK" if g.get("on_track") else "BEHIND"
            if proj is not None:
                goals_lines.append(
                    f"    Trajectory ({pace}): at the recent coverage run-rate, projected "
                    f"to reach ~{_fmt_ai_coverage_pct(proj)} coverage by the target date. "
                    f"Judge pace by THIS trajectory toward the deadline. Do NOT compute "
                    f"or state a naive 'X years to 100% at this week's profit' figure, and "
                    f"do NOT call the goal hopeless — it is long-horizon and income is "
                    f"expected to grow; report whether the trajectory reaches the target."
                )
            else:
                goals_lines.append(
                    f"    Status: {pace} (coverage {_fmt_ai_coverage_pct(cov_pct)} vs "
                    f"{g.get('time_elapsed_pct', 0)}% of the timeline elapsed)."
                )
            partial_name = coverage.get("partial_item_name")
            partial_short = coverage.get("partial_item_shortfall")
            next_name = coverage.get("next_uncovered_name")
            next_amt = coverage.get("next_uncovered_amount")
            if partial_name and partial_short:
                goals_lines.append(
                    f"    Partially covered: {partial_name} "
                    f"(needs ~{partial_short} more {g['target_currency']})"
                )
            if next_name and next_amt:
                goals_lines.append(
                    f"    Next uncovered: {next_name} "
                    f"(~{next_amt} {g['target_currency']})"
                )
            dep = g.get("deposit_needed")
            if dep is not None:
                goals_lines.append(
                    f"    Total deposit needed: "
                    f"~{dep} {g['target_currency']}"
                )
        else:
            goals_lines.append(
                f"  - {g['name']}: {g['progress_pct']}% complete "
                f"({g['current_value']} / {g['target_value']} "
                f"{g['target_currency']}), "
                f"{status}, time elapsed: {g['time_elapsed_pct']}%"
            )
    return "\nGoal Progress:\n" + "\n".join(goals_lines)


def _build_capital_prompt_section(data: Dict[str, Any]) -> str:
    """Build the capital movements / account reconciliation section of the AI summary prompt."""
    # Always compute the account value change vs profit discrepancy
    start_val = data.get("period_start_value_usd", 0)
    end_val = data.get("account_value_usd", 0)
    account_change = round(end_val - start_val, 2)
    period_profit = data.get("period_profit_usd", 0)
    net_deposits = data.get("net_deposits_usd", 0)
    total_dep = data.get("total_deposits_usd", 0)
    total_wth = data.get("total_withdrawals_usd", 0)
    adj_growth = data.get("adjusted_account_growth_usd", 0)

    deposits_source = data.get("deposits_source", "transfers")

    # Trading summary line
    trade_summary = data.get("trade_summary")
    trade_line = ""
    if trade_summary and trade_summary.get("total_trades", 0) > 0:
        ts = trade_summary
        ts_sign = "+" if ts["net_profit_usd"] >= 0 else ""
        trade_line = (
            f"\n  - Trading activity: {ts['total_trades']} trades "
            f"({ts['winning_trades']}W/{ts['losing_trades']}L), "
            f"net P&L: {ts_sign}${abs(ts['net_profit_usd']):,.2f}"
        )

    mve = data.get("market_value_effect_usd")
    mve_line = ""
    if mve is not None:
        # Signed value — negatives MUST keep their minus sign (a prior bug used ""
        # for negatives + abs(), rendering a loss as a positive number).
        mve_sign = "+" if mve >= 0 else "-"
        start_bp = data.get("start_btc_usd_price")
        end_bp = data.get("end_btc_usd_price")
        btc_price_detail = ""
        if start_bp and end_bp:
            bp_dir = "rose" if end_bp >= start_bp else "fell"
            btc_price_detail = (
                f"\n    BTC price {bp_dir} from ${start_bp:,.2f} to "
                f"${end_bp:,.2f} during the period"
            )
        mve_line = (
            f"\n  - Market value effect (BTC price movement): "
            f"{mve_sign}${abs(mve):,.2f}"
            f"{btc_price_detail}"
        )

    upnl_line = ""
    upnl_change = data.get("unrealized_pnl_change_usd")
    if upnl_change is not None and abs(upnl_change) >= 0.01:
        # State the DIRECTION in words, not just a sign — the model previously read
        # a negative change (with a dropped minus) as a favorable gain.
        if upnl_change >= 0:
            upnl_desc = (
                f"+${upnl_change:,.2f} (unrealized GAIN — open positions are worth "
                f"more than their cost; prices moved in your favor)"
            )
        else:
            upnl_desc = (
                f"-${abs(upnl_change):,.2f} (unrealized LOSS — open positions are "
                f"worth LESS than their cost; prices moved AGAINST these holdings. "
                f"This is a DECREASE in value, not a gain.)"
            )
        upnl_line = (
            f"\n  - Open position value CHANGE this period (unrealized): {upnl_desc}"
        )

    # Absolute current unrealized P&L (the total the live UI shows) — distinct from
    # the period change above. Report both so the two never get conflated.
    upnl_abs = data.get("unrealized_pnl_usd")
    upnl_abs_line = ""
    if upnl_abs is not None and abs(upnl_abs) >= 0.01:
        abs_sign = "+" if upnl_abs >= 0 else "-"
        upnl_abs_line = (
            f"\n  - Total unrealized P&L on open positions right now: "
            f"{abs_sign}${abs(upnl_abs):,.2f} (the CURRENT total amount open positions "
            f"are up/down — matches the live 'uPnL (active)' figure; NOT the same as "
            f"the period change above)"
        )

    if deposits_source == "implied":
        # No actual transfer records — present a reconciliation breakdown
        # so the AI doesn't misinterpret the residual as real withdrawals
        residual = net_deposits
        residual_sign = "+" if residual >= 0 else ""
        capital_section = (
            f"\nAccount Value Reconciliation:"
            f"{trade_line}"
            f"\n  - Account value change in period: ${account_change:,.2f}"
            f"\n    (from ${start_val:,.2f} to ${end_val:,.2f})"
            f"\n  - Trading profit in period (realized): ${period_profit:,.2f}"
            f"{upnl_line}"
            f"{upnl_abs_line}"
            f"{mve_line}"
            f"\n  - Accounting residual: {residual_sign}${abs(residual):,.2f}"
            f"\n    (This is a BALANCING FIGURE from native-currency accounting, "
            f"NOT confirmed deposits or withdrawals. It includes valuation "
            f"rounding, altcoin price changes not captured above, and any "
            f"unrecorded transfers. Do NOT present this as 'deposits' or "
            f"'withdrawals' — describe it as 'other valuation changes' or "
            f"omit it if small relative to market value effect.)"
            f"\n  IMPORTANT: No deposit or withdrawal records exist for this "
            f"period. Do NOT say money was deposited or withdrawn unless "
            f"you have explicit transfer records. The account value change "
            f"is explained by: trading profit + market value effect + "
            f"unrealized PnL changes + valuation adjustments."
        )
    else:
        # Real transfer records available — show actual deposits/withdrawals.
        # Compute the residual the components DON'T explain, and present it
        # explicitly so the model doesn't run (and mis-sign) its own reconciliation.
        residual = round(
            account_change - net_deposits - period_profit
            - (upnl_change or 0.0) - (mve or 0.0),
            2,
        )
        residual_line = ""
        if abs(residual) >= 0.50:
            res_sign = "+" if residual >= 0 else "-"
            # If a deposit was recorded just past the period boundary and roughly
            # matches a positive residual, attribute it DEFINITIVELY — its value is
            # already in the ending balance; only its timestamp fell after the cutoff.
            post_deposits = data.get("post_window_deposits") or []
            post_total = round(sum(d.get("amount_usd", 0) for d in post_deposits), 2)
            matched = (
                residual > 0 and post_deposits
                and abs(post_total - residual) <= max(5.0, 0.25 * residual)
            )
            if matched:
                dep_desc = "; ".join(
                    f"${d['amount_usd']:,.2f} on {d['date']}" for d in post_deposits
                )
                residual_line = (
                    f"\n  - UNRECONCILED RESIDUAL: {res_sign}${abs(residual):,.2f}"
                    f"\n    (This is a CONFIRMED DEPOSIT that straddled the period "
                    f"boundary: {dep_desc} — recorded just after this period's cutoff. "
                    f"Its value is already in the ending balance, but its transfer "
                    f"timestamp fell just past the period end, so it isn't in this "
                    f"period's net deposits. State plainly that the residual is this "
                    f"deposit (money the user added), NOT trading profit or a "
                    f"mystery — it will be counted in the next period.)"
                )
            else:
                residual_line = (
                    f"\n  - UNRECONCILED RESIDUAL: {res_sign}${abs(residual):,.2f}"
                    f"\n    (Account change minus recorded deposits, realized profit, "
                    f"unrealized change and market effect does NOT fully reconcile. "
                    f"This residual is most likely an inflow/outflow the transfer sync "
                    f"has not captured — a reward, interest credit, or a not-yet-synced "
                    f"deposit — or valuation rounding. Do NOT invent deposits or "
                    f"withdrawals to explain it, and do NOT present your own "
                    f"reconciliation math; report it as 'unreconciled (possible "
                    f"unsynced transfer)'.)"
                )
        capital_section = (
            f"\nCapital Movements & Account Reconciliation:"
            f"{trade_line}"
            f"\n  - Account value change in period: ${account_change:,.2f}"
            f"\n    (from ${start_val:,.2f} to ${end_val:,.2f})"
            f"\n  - Trading profit in period (realized): ${period_profit:,.2f}"
            f"{upnl_line}"
            f"{upnl_abs_line}"
            f"\n  - Net deposits/withdrawals: ${net_deposits:,.2f}"
            f"\n    (Deposits: ${total_dep:,.2f} / Withdrawals: ${total_wth:,.2f})"
            f"\n  - Adjusted growth (excluding deposits): ${adj_growth:,.2f}"
            f"{mve_line}"
            f"{residual_line}"
        )

    # Append transfer records — aggregate staking rewards, list others individually
    transfer_records = data.get("transfer_records", [])
    if transfer_records:
        staking = []
        other = []
        for tr in transfer_records:
            if tr.get("original_type") == "send" and tr.get("type") == "deposit":
                staking.append(tr)
            else:
                other.append(tr)
        lines = []
        if staking:
            stk_total = sum(abs(tr.get("amount_usd", 0)) for tr in staking)
            lines.append(
                f"\n  - Staking rewards: {len(staking)} deposits, "
                f"total +${stk_total:,.2f}"
            )
        if other:
            lines.append("\n  Individual transfers (most recent first):")
            for tr in other:
                tr_type = _ai_transfer_label(tr)
                tr_amt = abs(tr.get("amount_usd", 0))
                tr_sign = "+" if tr.get("type") == "deposit" else "-"
                lines.append(
                    f"  - {tr.get('date', '')}: {tr_type} {tr_sign}${tr_amt:,.2f}"
                )
        capital_section += "\n".join(lines)

    return capital_section


def _build_strategy_prompt_section(data: Dict[str, Any]) -> str:
    """Build the bot strategy context section of the AI summary prompt."""
    bot_strategies = data.get("bot_strategies", [])
    if not bot_strategies:
        return ""

    strat_lines = ["\nTrading Strategy Context:"]
    for bs in bot_strategies:
        cfg = bs.get("config", {})
        st = bs.get("strategy_type", "unknown")
        # Trim the watchlist: a bot may scan hundreds of pairs — listing them all
        # is noise that buries the signal. Show the count + a small sample.
        pair_list = bs.get("pairs", [])
        if len(pair_list) > 6:
            pairs = f"{len(pair_list)} pairs (e.g. {', '.join(pair_list[:6])}, …)"
        else:
            pairs = ", ".join(pair_list)
        trades = bs.get("trades_in_period", 0)
        wins = bs.get("wins_in_period", 0)
        profit = bs.get("profit_usd_in_period")
        profit_str = ""
        if profit is not None:
            avg = (profit / trades) if trades else 0.0
            profit_str = f", realized P&L ${profit:,.2f} (avg ${avg:,.2f}/trade)"
        strat_lines.append(
            f"  Bot: {bs['name']} ({st}, {pairs}) — "
            f"{trades} trades ({wins}W/{trades - wins}L){profit_str}"
        )
        # Core DCA parameters
        params = []
        # Actual per-deal sizing & capital ceiling (so risk isn't estimated blind).
        bos = cfg.get("base_order_size")
        if bos is not None:
            params.append(f"base_order_size=${bos:,.2f}")
        budget_pct = cfg.get("long_budget_percentage", cfg.get("budget_percentage"))
        if budget_pct is not None:
            params.append(f"budget={budget_pct}% of portfolio")
        if cfg.get("enable_soft_ceiling"):
            params.append("soft_ceiling=enabled")
        grace = cfg.get("grace_safety_orders")
        if grace:
            params.append(f"grace_safety_orders={grace}")
        tp = cfg.get("take_profit_percentage")
        if tp is not None:
            params.append(f"take_profit={tp}%")
        mso = cfg.get("max_safety_orders")
        if mso is not None:
            params.append(f"max_safety_orders={mso}")
        so_pct = cfg.get("safety_order_percentage")
        if so_pct is not None:
            params.append(f"safety_order_size={so_pct}%")
        pd = cfg.get("price_deviation")
        if pd is not None:
            params.append(f"price_deviation={pd}%")
        mcd = cfg.get("max_concurrent_deals")
        if mcd is not None:
            params.append(f"max_concurrent_deals={mcd}")
        soss = cfg.get("safety_order_step_scale")
        if soss is not None:
            params.append(f"safety_order_step_scale={soss}")
        sovs = cfg.get("safety_order_volume_scale")
        if sovs is not None:
            params.append(f"safety_order_volume_scale={sovs}")
        if cfg.get("trailing_take_profit"):
            params.append(f"trailing_tp={cfg.get('trailing_deviation', 0)}%")
        if cfg.get("stop_loss_enabled"):
            params.append("stop_loss=enabled")
        if params:
            strat_lines.append(f"    Config: {', '.join(params)}")
        # Summarize indicator conditions
        for phase, label in [
            ("base_order_conditions", "Entry signals"),
            ("take_profit_conditions", "Take profit signals"),
            ("safety_order_conditions", "Safety order signals"),
        ]:
            conds = _summarize_conditions(cfg.get(phase))
            if conds:
                strat_lines.append(f"    {label}: {conds}")
    strat_lines.append(
        "  STRATEGY NOTES (use these to inform your analysis):"
    )
    strat_lines.append(
        "  - Config values below (price_deviation, take_profit, base_order_size, "
        "budget, safety-order scales) are SETTINGS, not results — never cite "
        "them as performance figures. A price_deviation threshold is NOT a win "
        "rate, and a budget percentage is NOT a return."
    )
    strat_lines.append(
        "  - DCA Mechanics: These bots enter on momentum/indicator signals "
        "and take small profits. Safety orders require BOTH a minimum price "
        "drop from entry (price_deviation, multiplied by "
        "safety_order_step_scale for each subsequent order — e.g. 2% for "
        "SO1, 4% for SO2, 8% for SO3) AND the momentum indicator "
        "conditions to be met. This prevents premature averaging down. "
        "High win rates are expected — positions close only when profitable."
    )
    strat_lines.append(
        "  - Capital is budget-gated: each bot deploys at most its budget "
        "(budget% of portfolio value), and with soft_ceiling enabled the engine "
        "caps committed capital well below max_concurrent_deals × base_order. Do "
        "NOT estimate risk as max_concurrent_deals × the full safety-order ladder "
        "— actual capital at risk is bounded by the per-bot budget and soft "
        "ceiling, not the nominal deal count."
    )
    # Detect a deliberate golden-ratio ladder-in: a small base order with safety
    # orders volume/step-scaled by ~φ (1.618). The model otherwise reads the small
    # base as under-sizing and the safety ladder as over-exposure.

    def _is_golden(v):
        return v is not None and 1.5 <= v <= 1.75

    ladders_golden = any(
        _is_golden(bs.get("config", {}).get("safety_order_volume_scale"))
        or _is_golden(bs.get("config", {}).get("safety_order_step_scale"))
        for bs in bot_strategies
    )
    if ladders_golden:
        strat_lines.append(
            "  - Intentional golden-ratio ladder-in: the small base order is "
            "BY DESIGN. The user starts small and scales into safety orders by ~1.618 "
            "(the golden ratio) in both price step and size on each dip — averaging "
            "down deeper and larger only as a position falls further. Do NOT frame "
            "the small base order as 'under-sizing', 'tight scalping', or weak "
            "conviction, and do NOT frame the scaling safety-order ladder as "
            "over-exposure or a risk to flag — it is the deliberate entry strategy. "
            "Evaluate sizing in the context of this ladder, not the base order alone. "
            "Do NOT recommend increasing the base order size to 'boost profit' — that "
            "breaks the ladder design. If you suggest growing absolute profit, do it "
            "WITHIN this structure (e.g. more capital/budget %, more concurrent deals, "
            "or compounding) — never by enlarging the base order."
        )

    # Detect BTC-pair bots and add crypto-maximalist context
    has_btc_pairs = any(
        any(p.endswith("-BTC") for p in bs.get("pairs", []))
        for bs in bot_strategies
    )
    if has_btc_pairs:
        strat_lines.append(
            "  - BTC Accumulation Strategy: Bots trading alt/BTC pairs "
            "are denominated in BTC — profits and losses are in BTC, not "
            "USD. The goal is to accumulate more BTC by trading more "
            "volatile altcoins against it. Since crypto assets tend to "
            "move together as a risk class, alt volatility relative to "
            "BTC creates opportunities to 'mine' BTC through trading. "
            "Open positions holding top-tier altcoins are not considered "
            "dead capital — the user is a crypto maximalist who accepts "
            "alt exposure, knowing that quality crypto assets tend to "
            "appreciate against fiat long-term even if BTC outpaces them. "
            "Do NOT frame BTC-pair positions as 'capital lockup' or "
            "'opportunity cost' — the user is intentionally holding crypto."
        )
    return "\n".join(strat_lines)


def _build_summary_prompt(data: Dict[str, Any], period_label: str) -> str:
    """Build the prompt for the AI summary."""
    goals_section = _build_goals_prompt_section(data)
    capital_section = _build_capital_prompt_section(data)
    strategy_section = _build_strategy_prompt_section(data)

    prior_section = ""
    prior = data.get("prior_period")
    if prior:
        prior_profit = prior.get("period_profit_usd", 0)
        current_profit = data.get("period_profit_usd", 0)
        change = current_profit - prior_profit
        direction = "up" if change >= 0 else "down"
        prior_section = (
            f"\nPrior Period Comparison:"
            f"\n  - Prior period profit: ${prior_profit:,.2f}"
            f"\n  - Current period profit: ${current_profit:,.2f}"
            f"\n  - Change: ${abs(change):,.2f} ({direction})"
            f"\n  - Prior account value: ${prior.get('account_value_usd', 0):,.2f}"
        )

    total_trades = data.get('total_trades', 0)
    if total_trades > 0:
        trade_stats = (
            f"- Total Trades: {total_trades}\n"
            f"- Win/Loss: {data.get('winning_trades', 0)}W / {data.get('losing_trades', 0)}L\n"
            f"- Win Rate: {data.get('win_rate', 0):.1f}%"
        )
    else:
        trade_stats = "- Total Trades: 0 (no trades closed in this period)"

    verbatim_block = build_verbatim_figures_block(data)
    facts_block = build_facts_block(data)
    token_block = build_token_figures_block(data)

    return f"""Analyze this trading report for the period: {period_label}.

Report Data:
- Account Value: ${data.get('account_value_usd', 0):,.2f} ({data.get('account_value_btc', 0):.6f} BTC)
- Period Start Value: ${data.get('period_start_value_usd', 0):,.2f}
- Period Profit: ${data.get('period_profit_usd', 0):,.2f} ({data.get('period_profit_btc', 0):.8f} BTC)
{trade_stats}
{verbatim_block}
{facts_block}
{token_block}
{goals_section}{capital_section}{prior_section}{strategy_section}

IMPORTANT: If there were zero trades in the period, do NOT mention win rate, \
win/loss ratios, or imply poor performance. Simply note that no trades closed \
during this period. Focus on account value changes, capital movements, and goals instead.

Write TWO versions separated by the exact delimiters below.

{_DELIM_SIMPLE}
(Summary version: write like a smart friend explaining it over coffee, not a bank \
statement. Plain words, zero jargon (explain any term you must use), warm and \
direct. LEAD WITH THE VERDICT — the reader's real questions are "am I doing well?" \
and, when a goal exists, "can I retire or take that vacation soon?" — answer those \
first, then the why. Be concrete and a little punchy; vivid verbs beat abstract \
nouns. To cite any figure, emit ONLY its [TOKEN] from the list above — never write \
a raw $ amount, % figure or W/L count. Use a few approachable symbols at section \
headers for warmth — not childish or overloaded, just welcoming.)

Required sections in order:
### Performance Overview, ### Goal Progress (if goal data present), \
### Capital Movements, ### Outlook & Action Items.
Keep each section concise: 2-4 sentences or a short bullet list.

Formatting: ### for headers, **bold** for key terms and [TOKEN] figures, - for bullet lists.

{_DELIM_DETAILED}
(Detailed version: same human voice, deeper cut. Expert-level depth with opinions \
— name what's working, what's fragile, and the one or two moves that matter most \
next. Analyze alpha, risk metrics, win-rate trends, period-over-period delta, but \
in sentences a smart non-specialist enjoys reading. To cite any figure, emit ONLY \
its [TOKEN] from the list above — never a raw $ amount, % figure or W/L count. \
Minimal decorative symbols. You MAY add extra sections beyond the required ones \
if the data warrants it — e.g. ### Risk Assessment, ### Strategy Notes, \
### Optimization Ideas.)

Required sections in order:
### Performance Overview, ### Goal Progress (if goal data present), \
### Capital Movements, ### Outlook & Action Items.
Additional sections are encouraged after the required ones.

Formatting: ### for headers, **bold** for key terms and [TOKEN] figures, - for bullet lists.

Guidelines for BOTH versions:
- FIGURES ONLY AS [TOKEN] PLACEHOLDERS (hard rule): to cite any figure in the \
SIMPLE or DETAILED tiers, emit ONLY its [TOKEN] from the list above — never write a \
raw $ amount, % figure or W/L count in prose, not even a correct one; any raw figure \
rejects the whole summary. The server replaces each token with the exact value \
before checking, so a token can never be misattributed. You may still refer to \
figures qualitatively ("the win rate above", "total open loss").
- Be factual — do not hallucinate data not provided above
- CRITICAL: NEVER imply that account value change equals trading profit. The \
account value change includes trading profit, BTC price movement, unrealized \
PnL changes, and possibly deposits/withdrawals. \
Always break down the account value change into its components. \
If a "Market value effect" figure is provided, it shows how much of the USD value \
change is purely from BTC price changing — NOT from trading or deposits. \
If an "Open position value change" figure is provided, it shows how much value \
changed in currently-open trades due to asset price movement (e.g. ETH dropping). \
Explain these clearly to the reader. For example: "BTC fell from $86k to $67k, \
which accounts for -$45,000 of the value decrease — your trading performance was \
actually positive." Do NOT lump market value effect or unrealized position changes \
into "capital movements" — they are separate concepts (market conditions, not \
user actions).
- CRITICAL: If the data section is labeled "Account Value Reconciliation" (not \
"Capital Movements"), there are NO confirmed deposit/withdrawal records. Do NOT \
use the words "deposit", "withdrawal", "net withdrawal", or "net deposit" ANYWHERE \
in your response. The account value change is explained ENTIRELY by: market \
conditions (BTC price movement), trading profit/loss, and unrealized PnL changes. \
Any "Accounting residual" figure is a rounding/valuation artifact — mention it \
only if large, and describe it as "other valuation changes", never as transfers.
- When actual transfer records ARE provided (labeled "Capital Movements"), mention \
both deposits AND withdrawals if both occurred. The math must add up: \
account_change = trading_profit + deposits - withdrawals + market_value_effect. \
Never cite only deposits and omit withdrawals (or vice versa).
- If income projections or forward-looking estimates are present, include a brief \
disclaimer: past performance does not guarantee future results, projections are \
estimates based on historical data, and actual results may vary
- If there's prior period data, compare and note changes
- Note goal progress and whether the user is on track"""


async def _record_report_ai_failure(provider: str, exc: Exception) -> None:
    """Log one provider failure for the daily AI drift monitor.

    Fire-and-forget alongside the warning line below: never raises, never
    touches the caller's session, never logs key material.
    """
    try:
        from app.services.ai_drift_monitor import record_ai_failure
        await record_ai_failure(provider, exc)
    except Exception:
        logger.debug("Drift failure record skipped for %s", provider, exc_info=True)


async def _call_ai(client, provider: str, prompt: str) -> Optional[str]:
    """Call the appropriate AI provider and return the response text."""
    if provider in ("claude", "anthropic"):
        response = await client.messages.create(
            model=REPORT_MODEL_IDS["claude"],
            max_tokens=MAX_SUMMARY_TOKENS,
            system=_SYSTEM_MESSAGE,
            messages=[{"role": "user", "content": prompt}],
        )
        return response.content[0].text if response.content else None

    elif provider == "openai":
        response = await client.chat.completions.create(
            model=REPORT_MODEL_IDS["openai"],
            max_tokens=MAX_SUMMARY_TOKENS,
            messages=[
                {"role": "system", "content": _SYSTEM_MESSAGE},
                {"role": "user", "content": prompt},
            ],
        )
        return response.choices[0].message.content if response.choices else None

    elif provider == "gemini":
        model_instance = client.GenerativeModel(
            REPORT_MODEL_IDS["gemini"],
            system_instruction=_SYSTEM_MESSAGE,
        )
        response = await model_instance.generate_content_async(prompt)
        return response.text if response else None

    elif provider == "grok":
        response = await client.chat.completions.create(
            model=REPORT_MODEL_IDS["grok"],
            max_tokens=MAX_SUMMARY_TOKENS,
            messages=[
                {"role": "system", "content": _SYSTEM_MESSAGE},
                {"role": "user", "content": prompt},
            ],
        )
        return response.choices[0].message.content if response.choices else None

    elif provider == "groq":
        response = await client.chat.completions.create(
            model=REPORT_MODEL_IDS["groq"],
            max_tokens=GROQ_MAX_OUTPUT_TOKENS,
            messages=[
                {"role": "system", "content": _SYSTEM_MESSAGE},
                {"role": "user", "content": prompt},
            ],
        )
        return response.choices[0].message.content if response.choices else None

    return None
