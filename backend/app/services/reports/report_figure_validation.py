"""Post-generation numeric cross-check for AI report summaries.

Fail closed, never invent corrections. Extracted from report_ai_service so
the validator lives in one focused module; report_ai_service imports the
shared numeric helpers back (one direction, no cycle).
"""

import logging
import re
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Post-generation numeric cross-check (fail closed, never invent corrections)
# ---------------------------------------------------------------------------
# Production incident: a summary cited the period uPnL change (-$4.09) as the
# total open loss (actual -$83.2), sign-flipped a -$1.85 residual to +$1.85,
# and blessed 1% coverage as ON TRACK -- while the prompt held the correct
# figures. So after _call_ai produces the tiered dict and BEFORE it is stored,
# every cited figure is checked against the same report_data that built the
# prompt. On failure the summary is discarded like a provider failure (log
# which figure failed with expected vs cited, try the next provider); passing
# summaries are returned byte-identical to today.

# Cents-only tolerance: a cited 2dp figure must match a known metric to the
# cent (sub-cent stored values, e.g. -83.199 cited as -$83.20, still pass).
_MONEY_TOLERANCE = 0.015
# Prompt percentages print at 0-2dp, so allow a point of rounding slack.
_PCT_TOLERANCE = 0.6
_WIN_RATE_TOLERANCE = 0.15

_MONEY_PAT = (
    r"(?P<lparen>\()? *(?P<sign1>[+-]?)\$ *(?P<sign2>[+-]?)"
    # Trailing guard rejects only true continuations of the number (a third
    # decimal, more digits, or an SI suffix like $86k) -- never ordinary
    # punctuation such as the comma in "-$4.09, and ...".
    r"(?P<num>\d[\d,]*(?:\.\d{1,2})?)(?!\d|\.\d|[kKmMbB])(?(lparen)\))"
)
_MONEY_RE = re.compile(_MONEY_PAT)
# The money figure a residual/unreconciled cue directly introduces (no other
# $ figure may sit between the cue and its figure).
_RESIDUAL_INTRO_RE = re.compile(
    r"(?:residual|unreconcil)[^$\n]{0,60}?" + _MONEY_PAT, re.IGNORECASE
)
_PCT_RE = re.compile(r"(?P<num>\d+(?:\.\d+)?)\s*%")
_WL_RE = re.compile(r"(?P<w>\d+)\s*W\s*/\s*(?P<l>\d+)\s*L")
_TOTAL_TRADES_RE = re.compile(
    r"total[^\n$]{0,40}?(?P<n1>\d+)\s+trades"
    r"|(?P<n2>\d+)\s+trades\s+(?:closed|in the period|total)"
    r"|(?P<n3>\d+)\s+total\s+trades"
    r"|total\s+trades[:\s]+(?P<n4>\d+)",
    re.IGNORECASE,
)
_TOTAL_CUE_RE = re.compile(
    r"total|right now|currently|\bactive\b|altogether|open loss|open positions (?:are|right)",
    re.IGNORECASE,
)
_CHANGE_CUE_RE = re.compile(r"change|movement|this period|shift", re.IGNORECASE)
_ON_TRACK_RE = re.compile(r"(?<!not )\bon[\s-]*track\b", re.IGNORECASE)
_OFF_TRACK_RE = re.compile(r"\bbehind\b|\boff[\s-]*track\b|not on[\s-]*track\b", re.IGNORECASE)


def _is_num(value: Any) -> bool:
    """True for real numbers (bools excluded)."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _fmt_money(value: float) -> str:
    """Format a signed value the way summaries cite it (-$83.20)."""
    return ("-" if value < 0 else "") + f"${abs(value):,.2f}"


def _fmt_signed_money(value: float) -> str:
    """Format a value with an explicit sign (+$7.02 / -$1.85)."""
    return ("+" if value >= 0 else "-") + f"${abs(value):,.2f}"


def build_facts_block(data: Dict[str, Any]) -> str:
    """Ready-made factual sentences with exact figures for the AI prompt.

    Production evidence: retrying a prompt that asks the model to SELECT
    numbers fails systematically (gpt-oss-120b cited the period change
    -$4.09 as the total, lifted win rate "1.62%" from the unrelated
    price_deviation config, invented "$0.99"). So instead of asking the
    model to pick numbers, hand it sentences to COPY word-for-word. Every
    sentence cites only figures the numeric cross-check knows (same
    formatting the validator parses), so a summary that copies them passes.
    Skips metrics whose inputs are missing.
    """
    facts: List[str] = []
    start, end = data.get("period_start_value_usd"), data.get("account_value_usd")
    if _is_num(start) and _is_num(end):
        change = round(float(end) - float(start), 2)
        facts.append(
            f"Account value went from {_fmt_money(float(start))} to {_fmt_money(float(end))} "
            f"(change {_fmt_money(change)})."
        )
    profit = data.get("period_profit_usd")
    if _is_num(profit):
        facts.append(f"Realized trading profit was {_fmt_signed_money(float(profit))}.")
    upnl_abs = data.get("unrealized_pnl_usd")
    upnl_chg = data.get("unrealized_pnl_change_usd")
    if _is_num(upnl_abs) and _is_num(upnl_chg):
        # Signed change figure: a bare "$4.09" would read as +4.09 and fail
        # the backstop (the known metric is -4.09).
        facts.append(
            f"Open positions changed {_fmt_money(float(upnl_chg))} in value this period; "
            f"total open-position loss stands at {_fmt_money(float(upnl_abs))}."
        )
    mve = data.get("market_value_effect_usd")
    if _is_num(mve):
        facts.append(f"Market value effect (BTC price movement) was {_fmt_money(float(mve))}.")
    total = data.get("total_trades")
    wins, losses = data.get("winning_trades"), data.get("losing_trades")
    win_rate = data.get("win_rate")
    if _is_num(total) and int(total) > 0 and _is_num(wins) and _is_num(losses) and _is_num(win_rate):
        facts.append(
            f"Win rate was {float(win_rate):.1f}% ({int(wins)}W/{int(losses)}L, "
            f"{int(total)} total trades)."
        )
    net = data.get("net_deposits_usd")
    if _is_num(net):
        if data.get("deposits_source") == "implied":
            facts.append(
                f"Net deposits were {_fmt_money(float(net))} "
                "(unexplained residual, no transfer records)."
            )
        else:
            facts.append(f"Net deposits were {_fmt_money(float(net))}.")
    change = (
        round(float(end) - float(start), 2)
        if _is_num(start) and _is_num(end) else None
    )
    residual = _compute_reconciliation_residual(data, change)
    if residual is not None and abs(residual) >= 0.005 and data.get("deposits_source") != "implied":
        facts.append(
            f"Unreconciled residual was {_fmt_money(residual)} (possible unsynced transfer)."
        )
    prior = data.get("prior_period")
    if isinstance(prior, dict) and _is_num(prior.get("period_profit_usd")):
        facts.append(f"Prior period profit was {_fmt_money(float(prior['period_profit_usd']))}.")
    for goal in data.get("goals") or []:
        if not isinstance(goal, dict) or not goal.get("name"):
            continue
        status = "on track" if goal.get("on_track") is True else "behind target"
        coverage = goal.get("expense_coverage")
        cov = coverage.get("coverage_pct") if isinstance(coverage, dict) else goal.get("coverage_pct")
        if _is_num(cov):
            facts.append(f"Goal '{goal['name']}' coverage is {float(cov):g}% ({status}).")
            continue
        prog = goal.get("progress_pct")
        if _is_num(prog):
            facts.append(f"Goal '{goal['name']}' progress is {float(prog):g}% ({status}).")
    lines = [
        "FACTS — ready-made sentences with exact figures. When stating any of these facts, "
        "COPY the sentence exactly as written; never restate the numbers in your own words.",
    ]
    lines.extend(facts)
    return "\n".join(lines)


def _parse_money_match(m: "re.Match") -> Tuple[Optional[float], str]:
    """Parse a _MONEY_RE match into (signed value, raw cited text)."""
    try:
        value = float(m.group("num").replace(",", ""))
    except ValueError:
        return None, m.group(0).strip()
    sign = m.group("sign1") or m.group("sign2")
    if sign == "-":
        value = -value
    elif m.group("lparen") and not sign:
        value = -abs(value)
    return value, m.group(0).strip()


def _compute_reconciliation_residual(
    data: Dict[str, Any], account_change: Optional[float],
) -> Optional[float]:
    """Residual the capital prompt section shows (single source of truth).

    Mirrors the two _build_capital_prompt_section branches: with no transfer
    records ("implied") the residual is net deposits; otherwise it is the
    five-part reconciliation the prompt prints for the model.
    """
    if data.get("deposits_source") == "implied":
        net = data.get("net_deposits_usd")
        return round(float(net), 2) if _is_num(net) else None
    if not _is_num(account_change):
        return None

    def _f(value: Any) -> float:
        return float(value) if _is_num(value) else 0.0

    return round(
        float(account_change)
        - _f(data.get("net_deposits_usd"))
        - _f(data.get("period_profit_usd"))
        - _f(data.get("unrealized_pnl_change_usd"))
        - _f(data.get("market_value_effect_usd")),
        2,
    )


def _expected_money_figures(data: Dict[str, Any]) -> List[Tuple[str, float]]:
    """Every money figure the prompt feeds the model, as (label, value)."""
    figs: List[Tuple[str, float]] = []

    def add(label: str, value: Any) -> None:
        if _is_num(value):
            figs.append((label, float(value)))

    add("account value", data.get("account_value_usd"))
    add("period start value", data.get("period_start_value_usd"))
    add("period profit", data.get("period_profit_usd"))
    start, end = data.get("period_start_value_usd"), data.get("account_value_usd")
    account_change: Optional[float] = None
    if _is_num(start) and _is_num(end):
        account_change = round(float(end) - float(start), 2)
        figs.append(("account value change", account_change))
    add("net deposits", data.get("net_deposits_usd"))
    add("total deposits", data.get("total_deposits_usd"))
    add("total withdrawals", data.get("total_withdrawals_usd"))
    add("adjusted growth", data.get("adjusted_account_growth_usd"))
    add("total unrealized P&L", data.get("unrealized_pnl_usd"))
    add("unrealized P&L change", data.get("unrealized_pnl_change_usd"))
    add("market value effect", data.get("market_value_effect_usd"))
    residual = _compute_reconciliation_residual(data, account_change)
    if residual is not None and abs(residual) >= 0.005:
        figs.append(("accounting residual", residual))
    prior = data.get("prior_period")
    if isinstance(prior, dict) and prior:
        add("prior period profit", prior.get("period_profit_usd"))
        add("prior account value", prior.get("account_value_usd"))
        if _is_num(data.get("period_profit_usd")) and _is_num(prior.get("period_profit_usd")):
            figs.append((
                "prior-to-current profit change",
                round(float(data["period_profit_usd"]) - float(prior["period_profit_usd"]), 2),
            ))
    trade_summary = data.get("trade_summary")
    if isinstance(trade_summary, dict) and trade_summary.get("total_trades"):
        add("trading P&L", trade_summary.get("net_profit_usd"))
        if _is_num(trade_summary.get("net_profit_usd")):
            figs.append((
                "avg P&L per trade",
                round(float(trade_summary["net_profit_usd"]) / trade_summary["total_trades"], 2),
            ))
    for bot in data.get("bot_strategies") or []:
        if isinstance(bot, dict):
            add(f"bot {bot.get('name', '?')} P&L", bot.get("profit_usd_in_period"))
    for tr in data.get("transfer_records") or []:
        if isinstance(tr, dict) and _is_num(tr.get("amount_usd")):
            signed = abs(float(tr["amount_usd"])) if tr.get("type") == "deposit" else -abs(float(tr["amount_usd"]))
            figs.append((f"transfer {tr.get('date', '')}", signed))
    for dep in data.get("post_window_deposits") or []:
        if isinstance(dep, dict):
            add("post-window deposit", dep.get("amount_usd"))
    add("BTC start price", data.get("start_btc_usd_price"))
    add("BTC end price", data.get("end_btc_usd_price"))
    for goal in data.get("goals") or []:
        if not isinstance(goal, dict):
            continue
        label = goal.get("name", "goal")
        add(f"{label} target", goal.get("target_value"))
        add(f"{label} current value", goal.get("current_value"))
        add(f"{label} projected income (linear)", goal.get("projected_income_linear"))
        add(f"{label} projected income (compound)", goal.get("projected_income_compound"))
        add(f"{label} daily income", goal.get("current_daily_income"))
        add(f"{label} deposit needed (linear)", goal.get("deposit_needed_linear"))
        add(f"{label} deposit needed (compound)", goal.get("deposit_needed_compound"))
        add(f"{label} deposit needed", goal.get("deposit_needed"))
        coverage = goal.get("expense_coverage")
        if isinstance(coverage, dict):
            add(f"{label} total expenses", coverage.get("total_expenses"))
            add(f"{label} income after tax", coverage.get("income_after_tax"))
            add(f"{label} partial shortfall", coverage.get("partial_item_shortfall"))
            add(f"{label} next uncovered amount", coverage.get("next_uncovered_amount"))
    return figs


def _goal_percentages(data: Dict[str, Any], *keys: str) -> List[float]:
    """Collect goal percentage metrics (coverage, projections, progress...)."""
    out: List[float] = []
    for goal in data.get("goals") or []:
        if not isinstance(goal, dict):
            continue
        for key in keys:
            value = goal.get(key)
            if _is_num(value):
                out.append(float(value))
        coverage = goal.get("expense_coverage")
        if isinstance(coverage, dict):
            for key in keys:
                value = coverage.get(key)
                if _is_num(value):
                    out.append(float(value))
    return out


# ---------------------------------------------------------------------------
# Token-substituted figures (copy-safe placeholders)
# ---------------------------------------------------------------------------
# Production evidence: gpt-oss-120b failed numeric validation 9/9 rolls,
# each time citing a figure lifted from an unrelated prompt section as the
# metric (period-change as total, price_deviation 1.62 as win rate,
# goal-trend 0.19 as win rate 0.2%). Retries, verbatim blocks, and FACTS
# sentences do not fix systematic misattribution -- the model must be
# structurally prevented from emitting raw numbers. So the prompt hands the
# model «TOKEN» placeholders for every covered fact; the server substitutes
# the exact formatted value BEFORE validation, and any raw $/% figure that
# is not a substituted token value fails as an unknown figure.
_TOKEN_RE = re.compile(r"«([A-Z][A-Z0-9_]+)»")

# Canonical token order for the prompt block (fixed vocabulary).
_TOKEN_ORDER = (
    "ACCT_START",
    "ACCT_END",
    "ACCT_CHANGE",
    "PERIOD_PROFIT",
    "PRIOR_PROFIT",
    "WIN_RATE",
    "WINS",
    "LOSSES",
    "TOTAL_TRADES",
    "UPNL_ABS",
    "UPNL_CHG",
    "MKT_EFFECT",
    "NET_DEPOSITS",
    "RESIDUAL",
    "GOAL_COV_PCT",
    "GOAL_PROJ_PCT",
    "GOAL_PROG_PCT",
    "ELAPSED_PCT",
)

_TOKEN_DESCRIPTIONS = {
    "ACCT_START": "account value at period start",
    "ACCT_END": "account value at period end",
    "ACCT_CHANGE": "account value change over the period",
    "PERIOD_PROFIT": "realized trading profit for the period",
    "PRIOR_PROFIT": "realized trading profit for the prior period",
    "WIN_RATE": "win rate",
    "WINS": "winning trade count",
    "LOSSES": "losing trade count",
    "TOTAL_TRADES": "total closed trade count",
    "UPNL_ABS": "total unrealized P&L on open positions right now",
    "UPNL_CHG": "open-position value change this period",
    "MKT_EFFECT": "market value effect (BTC price movement)",
    "NET_DEPOSITS": "net deposits (unexplained residual when no records)",
    "RESIDUAL": "unreconciled accounting residual",
    "GOAL_COV_PCT": "goal expense coverage",
    "GOAL_PROJ_PCT": "goal projected coverage at the target date",
    "GOAL_PROG_PCT": "goal progress",
    "ELAPSED_PCT": "goal timeline elapsed",
}


def _goal_token_source(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Goals usable for token mapping (dicts with a name)."""
    return [
        goal for goal in data.get("goals") or []
        if isinstance(goal, dict) and goal.get("name")
    ]


def _goal_pct_value(goal: Dict[str, Any], *keys: str) -> Optional[float]:
    """First numeric goal percentage under any of ``keys`` (goal or coverage dict)."""
    for key in keys:
        value = goal.get(key)
        if _is_num(value):
            return float(value)
    coverage = goal.get("expense_coverage")
    if isinstance(coverage, dict):
        for key in keys:
            value = coverage.get(key)
            if _is_num(value):
                return float(value)
    return None


def build_token_values(data: Dict[str, Any]) -> Dict[str, Tuple[str, float, str]]:
    """Copy-safe token vocabulary for this report: token -> (text, number, kind).

    Kind is "money" (cent tolerance), "pct" (point tolerance) or "int"
    (exact). Only metrics whose inputs are present get a token; the prompt
    block and the substitution both derive from this single mapping so they
    cannot drift apart.
    """
    values: Dict[str, Tuple[str, float, str]] = {}

    def money(token: str, value: Any, signed: bool = False) -> None:
        if _is_num(value):
            amount = round(float(value), 2)
            text = _fmt_signed_money(amount) if signed else _fmt_money(amount)
            values[token] = (text, amount, "money")

    start, end = data.get("period_start_value_usd"), data.get("account_value_usd")
    money("ACCT_START", start)
    money("ACCT_END", end)
    if _is_num(start) and _is_num(end):
        money("ACCT_CHANGE", round(float(end) - float(start), 2))
    money("PERIOD_PROFIT", data.get("period_profit_usd"), signed=True)
    prior = data.get("prior_period")
    if isinstance(prior, dict):
        money("PRIOR_PROFIT", prior.get("period_profit_usd"))
    total = data.get("total_trades")
    wins, losses = data.get("winning_trades"), data.get("losing_trades")
    if _is_num(total) and int(total) > 0 and _is_num(wins) and _is_num(losses):
        values["WINS"] = (str(int(wins)), float(int(wins)), "int")
        values["LOSSES"] = (str(int(losses)), float(int(losses)), "int")
        values["TOTAL_TRADES"] = (str(int(total)), float(int(total)), "int")
        win_rate = data.get("win_rate")
        if _is_num(win_rate):
            wr = round(float(win_rate), 1)
            values["WIN_RATE"] = (f"{wr:.1f}%", wr, "pct")
    money("UPNL_ABS", data.get("unrealized_pnl_usd"))
    money("UPNL_CHG", data.get("unrealized_pnl_change_usd"))
    money("MKT_EFFECT", data.get("market_value_effect_usd"))
    money("NET_DEPOSITS", data.get("net_deposits_usd"))
    change = (
        round(float(end) - float(start), 2)
        if _is_num(start) and _is_num(end) else None
    )
    residual = _compute_reconciliation_residual(data, change)
    if residual is not None and abs(residual) >= 0.005:
        money("RESIDUAL", round(residual, 2))

    goals = _goal_token_source(data)

    def pct(token: str, value: Optional[float]) -> None:
        if value is not None:
            values[token] = (f"{value:g}%", float(value), "pct")

    if len(goals) == 1:
        goal = goals[0]
        pct("GOAL_COV_PCT", _goal_pct_value(goal, "coverage_pct"))
        pct("GOAL_PROJ_PCT", _goal_pct_value(goal, "projected_coverage_pct"))
        pct("GOAL_PROG_PCT", _goal_pct_value(goal, "progress_pct"))
        pct("ELAPSED_PCT", _goal_pct_value(goal, "time_elapsed_pct"))
    else:
        for idx, goal in enumerate(goals, start=1):
            cov = _goal_pct_value(goal, "coverage_pct")
            if cov is not None:
                values[f"GOAL{idx}_COV_PCT"] = (f"{cov:g}%", cov, "pct")
            proj = _goal_pct_value(goal, "projected_coverage_pct")
            if proj is not None:
                values[f"GOAL{idx}_PROJ_PCT"] = (f"{proj:g}%", proj, "pct")
            prog = _goal_pct_value(goal, "progress_pct")
            if prog is not None:
                values[f"GOAL{idx}_PROG_PCT"] = (f"{prog:g}%", prog, "pct")
            elapsed = _goal_pct_value(goal, "time_elapsed_pct")
            if elapsed is not None:
                values[f"GOAL{idx}_ELAPSED_PCT"] = (f"{elapsed:g}%", elapsed, "pct")
    return values


def build_token_figures_block(data: Dict[str, Any]) -> str:
    """Copy-safe TOKEN FIGURES block for the AI summary prompt.

    Lists each available «TOKEN» with what it means (never the raw number --
    the server fills the exact figure in). The model must emit ONLY the
    token for a covered fact and never write its own $ or % figure for one.
    Skips metrics whose inputs are missing.
    """
    values = build_token_values(data)
    lines = [
        "TOKEN FIGURES — copy-safe placeholders. When stating one of these facts, "
        "emit ONLY the token (e.g. «WIN_RATE»); never write your own $ or % figure "
        "for a covered fact. The server replaces each token with the exact figure "
        "before checking, so a token can never be mistyped or misattributed. "
        "Any $ or % figure you write yourself must exactly equal one of these "
        "values or the summary is rejected.",
    ]
    for token in _TOKEN_ORDER:
        if token in values:
            lines.append(f"«{token}» = {_TOKEN_DESCRIPTIONS[token]}")
    goals = _goal_token_source(data)
    if len(goals) > 1:
        for idx, goal in enumerate(goals, start=1):
            for suffix, desc in (
                ("COV_PCT", "expense coverage"),
                ("PROJ_PCT", "projected coverage at the target date"),
                ("PROG_PCT", "progress"),
                ("ELAPSED_PCT", "timeline elapsed"),
            ):
                token = f"GOAL{idx}_{suffix}"
                if token in values:
                    lines.append(f"«{token}» = {desc} for goal '{goal['name']}'")
    return "\n".join(lines)


def substitute_token_figures(text: str, report_data: Dict[str, Any]) -> str:
    """Replace every known «TOKEN» with its exact formatted value.

    Unknown tokens are left intact so the validator can reject them by name.
    Idempotent: substituted text contains no known tokens.
    """
    values = build_token_values(report_data)
    for token, (formatted, _number, _kind) in values.items():
        text = text.replace(f"«{token}»", formatted)
    return text


# Markers bounding the model's verbatim ECHO reproduction in its response.
_ECHO_BEGIN = "ECHO-BEGIN"
_ECHO_END = "ECHO-END"
_ECHO_BLOCK_RE = re.compile(
    r"ECHO-BEGIN(.*?)ECHO-END", re.DOTALL | re.IGNORECASE
)
_ECHO_LINE_RE = re.compile(
    r"^\s*([a-z_]+)\s*=\s*\$?\s*(-?[\d,]+(?:\.\d+)?)\s*%?\s*$"
)


def _expected_echo_figures(data: Dict[str, Any]) -> Dict[str, Tuple[float, str]]:
    """Single source of truth for the ECHO block: key -> (value, kind).

    Kind is "money" (cent tolerance), "pct" (win-rate tolerance) or "int"
    (exact). build_verbatim_figures_block() renders this mapping and
    validate_figures_echo() checks the model's reproduction against it, so
    the prompt and the validator cannot drift apart.
    """
    out: Dict[str, Tuple[float, str]] = {}
    start, end = data.get("period_start_value_usd"), data.get("account_value_usd")
    if _is_num(start) and _is_num(end):
        out["account_start"] = (round(float(start), 2), "money")
        out["account_end"] = (round(float(end), 2), "money")
        out["account_change"] = (round(float(end) - float(start), 2), "money")
    profit = data.get("period_profit_usd")
    if _is_num(profit):
        out["period_profit"] = (round(float(profit), 2), "money")
    total = data.get("total_trades", 0)
    if _is_num(total) and int(total) > 0:
        out["total_trades"] = (float(int(total)), "int")
        wr = data.get("win_rate")
        if _is_num(wr):
            out["win_rate"] = (round(float(wr), 1), "pct")
    upnl_abs = data.get("unrealized_pnl_usd")
    if _is_num(upnl_abs):
        out["unrealized_total"] = (round(float(upnl_abs), 2), "money")
    upnl_chg = data.get("unrealized_pnl_change_usd")
    if _is_num(upnl_chg):
        out["unrealized_change"] = (round(float(upnl_chg), 2), "money")
    mve = data.get("market_value_effect_usd")
    if _is_num(mve):
        out["market_effect"] = (round(float(mve), 2), "money")
    net_dep = data.get("net_deposits_usd")
    if _is_num(net_dep):
        out["net_deposits"] = (round(float(net_dep), 2), "money")
    change = (
        round(float(end) - float(start), 2)
        if _is_num(start) and _is_num(end) else None
    )
    residual = _compute_reconciliation_residual(data, change)
    if residual is not None and abs(residual) >= 0.005:
        out["residual"] = (round(residual, 2), "money")
    return out


def _fmt_echo_value(value: float, kind: str) -> str:
    """Render an echo value the way the model must reproduce it."""
    if kind == "int":
        return str(int(value))
    if kind == "pct":
        return f"{value:.1f}%"
    return _fmt_money(value)


def build_verbatim_figures_block(data: Dict[str, Any]) -> str:
    """Compact VERBATIM FIGURES block for the AI summary prompt.

    Lists the exact numbers the model must quote unchanged (same sign,
    same decimals, to the cent) as key=value lines, and requires the model
    to reproduce the ECHO block verbatim at the top of its response — a
    copying task with an unambiguous validation target. Skips metrics whose
    inputs are missing; the numeric cross-check remains the enforcer.
    """
    figs = _expected_echo_figures(data)
    lines = [
        "VERBATIM FIGURES — quote these numbers EXACTLY as written "
        "(same sign, same decimals, to the cent). Never recompute, round, "
        "or re-derive them. Reproduce the ECHO block below verbatim as the "
        "first lines of your response, then write the two versions:",
        _ECHO_BEGIN,
    ]
    lines.extend(f"{key}={_fmt_echo_value(value, kind)}" for key, (value, kind) in figs.items())
    lines.append(_ECHO_END)
    return "\n".join(lines)


def validate_figures_echo(text: str, report_data: Dict[str, Any]) -> Optional[str]:
    """Check the model's verbatim ECHO reproduction against the report data.

    Returns None when the echo block is absent (the prose cross-checks still
    apply) or when every reproduced figure reconciles; otherwise a reason
    naming the mismatched key. Only keys the model actually echoed are
    checked — a dropped line is not a failure, a changed number is.
    """
    match = _ECHO_BLOCK_RE.search(text)
    if match is None:
        return None
    expected = _expected_echo_figures(report_data)
    if not expected:
        return None
    tolerances = {"money": _MONEY_TOLERANCE, "pct": _WIN_RATE_TOLERANCE, "int": 0.0}
    checked = 0
    for line in match.group(1).strip().splitlines():
        parsed = _ECHO_LINE_RE.match(line.strip())
        if parsed is None:
            continue
        key, raw = parsed.group(1), parsed.group(2).replace(",", "")
        if key not in expected:
            continue
        try:
            cited = float(raw)
        except ValueError:
            continue
        want, kind = expected[key]
        checked += 1
        if abs(cited - want) > tolerances[kind]:
            return (
                f"echo mismatch: {key}={line.strip()} but the report has "
                f"{key}={_fmt_echo_value(want, kind)}"
            )
    if checked == 0:
        return "echo block present but has no parseable figures"
    return None


def _substituted_tiered_text(
    tiered: dict, report_data: Dict[str, Any],
) -> Tuple[str, Dict[str, Tuple[str, float, str]], Optional[str]]:
    """Join tiers and substitute «TOKEN» placeholders.

    Returns (text, token_values, failure): failure names a leftover token
    the report has no value for; empty text yields ("", {}, None) and the
    caller keeps the legacy empty-means-valid early return.
    """
    text = "\n".join(
        t for t in (tiered.get("simple"), tiered.get("detailed"))
        if isinstance(t, str) and t
    )
    if not text.strip():
        return "", {}, None
    # Every known «TOKEN» becomes the exact formatted value BEFORE any
    # check, so the cue-based checks see the figures the reader will see.
    # A leftover token names a placeholder the report has no value for --
    # the model must not invent figures via tokens.
    text = substitute_token_figures(text, report_data)
    leftover = _TOKEN_RE.search(text)
    if leftover is not None:
        return "", {}, (
            f"unknown token: cited «{leftover.group(1)}» matches no defined "
            f"figure token for this report"
        )
    return text, build_token_values(report_data), None


def validate_summary_figures(
    tiered: Optional[dict], report_data: Dict[str, Any],
) -> Optional[str]:
    """Cross-check a generated summary against the report data that built it.

    Returns None when every cited figure reconciles, else a human-readable
    failure reason naming the cited figure and the expected value. Pure:
    never mutates ``tiered`` and never invents corrections -- the caller
    discards the summary and fails closed like a provider failure.
    """
    if not isinstance(tiered, dict):
        return None
    text, token_values, failure = _substituted_tiered_text(tiered, report_data)
    if failure is not None:
        return failure
    if not text.strip():
        return None
    token_money = [number for (_text, number, kind) in token_values.values() if kind == "money"]
    token_pcts = [number for (_text, number, kind) in token_values.values() if kind == "pct"]

    # 0. ECHO block: the verbatim reproduction has an unambiguous target, so
    # it is checked before the cue-based prose checks below.
    echo_failure = validate_figures_echo(text, report_data)
    if echo_failure is not None:
        return echo_failure

    upnl_abs = report_data.get("unrealized_pnl_usd")
    upnl_chg = report_data.get("unrealized_pnl_change_usd")

    # 1. uPnL conflation: the change value dressed in totality language (or
    # vice versa) fails even though the bare figure exists in report data.
    if (
        _is_num(upnl_abs) and _is_num(upnl_chg)
        and abs(float(upnl_abs) - float(upnl_chg)) > 0.02
    ):
        for m in _MONEY_RE.finditer(text):
            cited, raw = _parse_money_match(m)
            if cited is None:
                continue
            window = text[max(0, m.start() - 120):m.end() + 120]
            has_total = bool(_TOTAL_CUE_RE.search(window))
            has_change = bool(_CHANGE_CUE_RE.search(window))
            if abs(cited - float(upnl_chg)) <= _MONEY_TOLERANCE < abs(cited - float(upnl_abs)):
                if has_total and not has_change:
                    return (
                        f"uPnL conflation: cited {raw} as the total open figure "
                        f"but it is the period change "
                        f"(change {_fmt_money(float(upnl_chg))} vs "
                        f"total {_fmt_money(float(upnl_abs))})"
                    )
            if abs(cited - float(upnl_abs)) <= _MONEY_TOLERANCE < abs(cited - float(upnl_chg)):
                if has_change and not has_total:
                    return (
                        f"uPnL conflation: cited {raw} as the period change "
                        f"but it is the total open figure "
                        f"(total {_fmt_money(float(upnl_abs))} vs "
                        f"change {_fmt_money(float(upnl_chg))})"
                    )

    # 2. Residual: the figure a residual/unreconciled cue introduces must equal
    # the signed computed residual (catches sign flips).
    start = report_data.get("period_start_value_usd")
    end = report_data.get("account_value_usd")
    account_change = round(float(end) - float(start), 2) if _is_num(start) and _is_num(end) else None
    residual = _compute_reconciliation_residual(report_data, account_change)
    if residual is not None and abs(residual) >= 0.005:
        for m in _RESIDUAL_INTRO_RE.finditer(text):
            cited, raw = _parse_money_match(m)
            if cited is None:
                continue
            if abs(cited - residual) > _MONEY_TOLERANCE:
                return (
                    f"residual mismatch: cited {raw} but the report residual is "
                    f"{_fmt_money(residual)} (account change minus recorded "
                    f"deposits, realized profit, unrealized change and market effect)"
                )

    # 3. Trade counts and win rate.
    wins, losses = report_data.get("winning_trades"), report_data.get("losing_trades")
    if _is_num(wins) and _is_num(losses):
        for m in _WL_RE.finditer(text):
            if (int(m.group("w")), int(m.group("l"))) != (int(wins), int(losses)):
                return (
                    f"trade count mismatch: cited {m.group('w')}W/{m.group('l')}L "
                    f"but the report has {int(wins)}W/{int(losses)}L"
                )
    total_trades = report_data.get("total_trades")
    if _is_num(total_trades):
        for m in _TOTAL_TRADES_RE.finditer(text):
            cited_n = next(int(g) for g in m.groups() if g is not None)
            if cited_n != int(total_trades):
                return (
                    f"total-trades mismatch: cited {cited_n} trades "
                    f"but the report has {int(total_trades)}"
                )

    # 4. Percentages tied to known metrics (win rate, coverage, progress,
    # elapsed). Bare derived percentages with no metric cue are allowed.
    win_rate = report_data.get("win_rate")
    coverages = _goal_percentages(report_data, "coverage_pct", "projected_coverage_pct")
    progresses = _goal_percentages(report_data, "progress_pct")
    elapseds = _goal_percentages(report_data, "time_elapsed_pct")
    for m in _PCT_RE.finditer(text):
        cited_pct = float(m.group("num"))
        near = (text[max(0, m.start() - 30):m.start()] + text[m.end():m.end() + 30]).lower()
        # Every metric cue present in the window is a candidate reading: a
        # coverage figure in a sentence that also mentions "win rate" belongs
        # to coverage, not to the win rate (the old win-takes-precedence rule
        # misattributed exactly such sentences as win-rate hallucinations).
        # The figure passes when it matches ANY cued metric.
        cued = []
        if "win" in near and _is_num(win_rate):
            cued.append((
                "win",
                [float(win_rate)],
                _WIN_RATE_TOLERANCE,
                f"win-rate mismatch: cited {m.group('num')}% "
                f"but the report win rate is {float(win_rate):.1f}%",
            ))
        if "cover" in near and coverages:
            cued.append((
                "cover",
                list(coverages),
                _PCT_TOLERANCE,
                f"coverage mismatch: cited {m.group('num')}% "
                f"but the report coverage is "
                f"{', '.join(f'{c:g}%' for c in coverages)}",
            ))
        if ("progress" in near or "complete" in near) and progresses:
            cued.append((
                "progress",
                list(progresses),
                _PCT_TOLERANCE,
                f"progress mismatch: cited {m.group('num')}% "
                f"but the report progress is "
                f"{', '.join(f'{c:g}%' for c in progresses)}",
            ))
        if "elapsed" in near and elapseds:
            cued.append((
                "elapsed",
                list(elapseds),
                _PCT_TOLERANCE,
                f"timeline mismatch: cited {m.group('num')}% elapsed "
                f"but the report has {', '.join(f'{c:g}%' for c in elapseds)} elapsed",
            ))
        if not cued:
            # No metric cue nearby: the figure must still be a real report
            # percentage (a substituted token value). A bare derived figure
            # with no cue is exactly how goal-trend 0.19 slipped through as
            # an unattributed number -- fail closed instead of waving it by.
            if not any(
                abs(cited_pct - value) <= _PCT_TOLERANCE for value in token_pcts
            ):
                return (
                    f"unknown figure: cited {m.group('num')}% matches no "
                    f"report metric"
                )
            continue
        if any(
            abs(cited_pct - value) <= tol
            for _, values, tol, _ in cued
            for value in values
        ):
            continue
        return cued[0][3]

    # 5. Goal verdicts: an on-track claim next to a behind-target goal (or
    # vice versa) fails even when the cited percentage itself is right.
    lowered = text.lower()
    for goal in report_data.get("goals") or []:
        if not isinstance(goal, dict) or not goal.get("name"):
            continue
        name = str(goal["name"])
        idx = lowered.find(name.lower())
        if idx < 0:
            continue
        window = text[max(0, idx - 300):idx + len(name) + 300]
        claims_on = bool(_ON_TRACK_RE.search(window))
        claims_off = bool(_OFF_TRACK_RE.search(window))
        if goal.get("on_track") is False and claims_on and not claims_off:
            return (
                f"goal verdict mismatch: '{name}' described as on track "
                f"but the report has it behind target"
            )
        if goal.get("on_track") is True and claims_off and not claims_on:
            return (
                f"goal verdict mismatch: '{name}' described as behind target "
                f"but the report has it on track"
            )

    # 6. Backstop: every cited money figure must be one of the substituted
    # token values to the cent (absolute and change values are distinct
    # tokens, so sign and conflation errors without cue words fail here).
    # The model must emit «TOKEN» placeholders for covered facts instead of
    # its own $ figures; anything else is an unknown figure.
    for m in _MONEY_RE.finditer(text):
        cited, raw = _parse_money_match(m)
        if cited is None:
            continue
        if not any(abs(cited - value) <= _MONEY_TOLERANCE for value in token_money):
            closest = min(
                token_values.values(),
                key=lambda tv: abs(tv[1] - cited),
                default=None,
            )
            hint = (
                f" (closest token value: {closest[0]})"
                if closest is not None else ""
            )
            return f"unknown figure: cited {raw} matches no report metric{hint}"
    return None
