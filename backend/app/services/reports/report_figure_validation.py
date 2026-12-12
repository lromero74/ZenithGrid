"""Post-generation numeric cross-check for AI report summaries.

Fail closed, never invent corrections. Extracted from report_ai_service so
the validator lives in one focused module; report_ai_service imports the
shared numeric helpers back (one direction, no cycle).
"""

import difflib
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
# figures. The model copies the structured ECHO block correctly every time
# and then freelances different numbers in the prose tiers, so prose may
# cite figures ONLY as [TOKEN] placeholders (exact by construction after
# server-side substitution); any raw $-amount, % figure or W/L count in
# prose fails. After _call_ai produces the tiered dict and BEFORE it is
# stored, (a) the ECHO block is checked exactly as before and (b) prose is
# checked with token spans masked. On failure the summary is discarded like
# a provider failure (log which figure failed, try the next provider);
# passing summaries are returned byte-identical to today.

# Cents-only tolerance: a cited 2dp figure must match a known metric to the
# cent (sub-cent stored values, e.g. -83.199 cited as -$83.20, still pass).
_MONEY_TOLERANCE = 0.015
# Win-rate tolerance for the ECHO block (prompt prints it at 0-1dp).
_WIN_RATE_TOLERANCE = 0.15

_MONEY_PAT = (
    r"(?P<lparen>\()? *(?P<sign1>[+-]?)\$ *(?P<sign2>[+-]?)"
    # Trailing guard rejects only true continuations of the number (a third
    # decimal, more digits, or an SI suffix like $86k) -- never ordinary
    # punctuation such as the comma in "-$4.09, and ...".
    r"(?P<num>\d[\d,]*(?:\.\d{1,2})?)(?!\d|\.\d|[kKmMbB])(?(lparen)\))"
)
_MONEY_RE = re.compile(_MONEY_PAT)
# SI-suffixed money ("$4k", "$2.5M"): the trailing guard on _MONEY_PAT
# deliberately rejects these (matching "4" of "$4k" would misread the
# magnitude), so they need their own check -- a suffixed figure is still
# a raw figure and prose may not carry one.
_MONEY_SI_RE = re.compile(r"\(?\s*[+-]?\s*\$\s*[+-]?\s*\d[\d,]*(?:\.\d+)?\s*[kKmMbB]\b")
_PCT_RE = re.compile(r"(?P<num>\d+(?:\.\d+)?)\s*%")
_WL_RE = re.compile(r"(?P<w>\d+)\s*W\s*/\s*(?P<l>\d+)\s*L")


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
    """Ready-made factual sentences built ONLY from [TOKEN] placeholders.

    Production evidence: retrying a prompt that asks the model to SELECT
    numbers fails systematically (gpt-oss-120b cited the period change
    -$4.09 as the total, lifted win rate "1.62%" from the unrelated
    price_deviation config, invented "$0.99"). Handing it sentences with
    RAW figures taught it to freelance raw figures into prose -- the exact
    failure mode. So FACTS sentences cite figures ONLY as [TOKEN]s, gated
    on the same single token mapping the validator and substitution use
    (``build_token_values``); a tokenized sentence copied into prose
    substitutes to exact values and passes. The model gets copy-ready
    examples of correct token use and no raw figure to lift.
    Skips metrics whose token is absent.
    """
    values = build_token_values(data)
    facts: List[str] = []
    has = values.__contains__

    def emit(condition: bool, sentence: str) -> None:
        if condition:
            facts.append(sentence)

    emit(
        has("ACCT_START") and has("ACCT_END") and has("ACCT_CHANGE"),
        "Account value went from [ACCT_START] to [ACCT_END] (change [ACCT_CHANGE]).",
    )
    emit(
        has("PERIOD_PROFIT"),
        "Realized trading profit was [PERIOD_PROFIT].",
    )
    emit(
        has("UPNL_CHG") and has("UPNL_ABS"),
        "Open positions changed [UPNL_CHG] in value this period; "
        "total open-position loss stands at [UPNL_ABS].",
    )
    emit(
        has("MKT_EFFECT"),
        "Market value effect (BTC price movement) was [MKT_EFFECT].",
    )
    emit(
        has("WIN_RATE") and has("WINS") and has("LOSSES") and has("TOTAL_TRADES"),
        "Win rate was [WIN_RATE] ([WINS]W/[LOSSES]L, [TOTAL_TRADES] total trades).",
    )
    if has("NET_DEPOSITS"):
        if data.get("deposits_source") == "implied":
            facts.append(
                "Net deposits were [NET_DEPOSITS] "
                "(unexplained residual, no transfer records)."
            )
        else:
            facts.append("Net deposits were [NET_DEPOSITS].")
    # Mirror the validator's residual backstop: only non-implied residuals.
    emit(
        has("RESIDUAL") and data.get("deposits_source") != "implied",
        "Unreconciled residual was [RESIDUAL] (possible unsynced transfer).",
    )
    emit(
        has("PRIOR_PROFIT"),
        "Prior period profit was [PRIOR_PROFIT].",
    )
    goals = _goal_token_source(data)
    if len(goals) == 1:
        name = goals[0].get("name")
        status = "on track" if goals[0].get("on_track") is True else "behind target"
        if has("GOAL_COV_PCT"):
            facts.append(f"Goal '{name}' coverage is [GOAL_COV_PCT] ({status}).")
        elif has("GOAL_PROG_PCT"):
            facts.append(f"Goal '{name}' progress is [GOAL_PROG_PCT] ({status}).")
    else:
        for idx, goal in enumerate(goals, start=1):
            name = goal.get("name")
            status = "on track" if goal.get("on_track") is True else "behind target"
            if f"GOAL{idx}_COV_PCT" in values:
                facts.append(f"Goal '{name}' coverage is [GOAL{idx}_COV_PCT] ({status}).")
            elif f"GOAL{idx}_PROG_PCT" in values:
                facts.append(f"Goal '{name}' progress is [GOAL{idx}_PROG_PCT] ({status}).")
    lines = [
        "FACTS — copy-ready sentences built ONLY from [TOKEN] placeholders. "
        "When stating one of these facts, COPY the sentence exactly as written, "
        "tokens included; the server fills each token with the exact figure. "
        "Never write a raw figure of your own.",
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


def _strip_echo_and_figures_blocks(text: str) -> str:
    """Prose tiers: everything outside the ECHO block and FIGURES lines.

    Removes the verbatim ECHO block spans (validated separately by
    validate_figures_echo) and any stray key=value FIGURE lines, so the
    no-figures rule below judges only the model's own prose.
    """
    without_echo = _ECHO_BLOCK_RE.sub(" ", text)
    return "\n".join(
        line for line in without_echo.splitlines() if _ECHO_LINE_RE.match(line.strip()) is None
    )


def _prose_figure_failure(prose: str) -> Optional[str]:
    """Fail when prose cites a RAW figure; [TOKEN] placeholders are allowed.

    Production evidence: the model copies the structured ECHO block
    correctly every time and then freelances different numbers in the prose
    tiers (a lifted 1.62% win rate, an unattributed $0.99, a ($5.13) paren
    read as negative, the period change cited as the total). Tokens are
    exact by construction (the server substitutes them before checking),
    so prose may cite figures ONLY as [TOKEN] placeholders -- any raw
    $-amount, % figure or W/L count still fails naming the snippet.
    """
    prose = _TOKEN_RE.sub(" ", prose)
    candidates: List[Tuple[int, int, str]] = []
    for match in _MONEY_RE.finditer(prose):
        cited, raw = _parse_money_match(match)
        if cited is not None:
            candidates.append((match.start(), match.end(), f"cited {raw}"))
    for match in _PCT_RE.finditer(prose):
        candidates.append((match.start(), match.end(), f"cited {match.group('num')}%"))
    for match in _MONEY_SI_RE.finditer(prose):
        candidates.append((match.start(), match.end(), f"cited {match.group(0).strip()}"))
    for match in _WL_RE.finditer(prose):
        w_l = f"{match.group('w')}W/{match.group('l')}L"
        candidates.append((match.start(), match.end(), f"cited {w_l}"))
    if not candidates:
        return None
    candidates.sort()
    start, end, cited = candidates[0]
    window = prose[max(0, start - 20):end + 20]
    return (
        f'prose carries a figure: {cited} near "...{window}..." but prose tiers must contain '
        'no $ amounts, % figures or W/L counts -- refer to the ECHO block instead '
        '("the win rate above", "total open loss")'
    )


# ---------------------------------------------------------------------------
# Token-substituted figures (copy-safe placeholders)
# ---------------------------------------------------------------------------
# Production evidence: gpt-oss-120b failed numeric validation 9/9 rolls,
# each time citing a figure lifted from an unrelated prompt section as the
# metric (period-change as total, price_deviation 1.62 as win rate,
# goal-trend 0.19 as win rate 0.2%). Retries, verbatim blocks, and FACTS
# sentences do not fix systematic misattribution -- the model must be
# structurally prevented from emitting raw numbers. So the prompt hands the
# model [TOKEN] placeholders; the server substitutes the exact formatted
# value BEFORE validation, and any raw $/% figure or W/L count in the prose
# tiers fails -- tokens are the only way to cite a figure in prose.
_TOKEN_RE = re.compile(r"\[([A-Z][A-Z0-9_]+)\]")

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

    Lists each available [TOKEN] with what it means (never the raw number --
    the server fills the exact figure in). The model must emit ONLY the
    token for a covered fact and never write its own $ or % figure for one.
    Skips metrics whose inputs are missing.
    """
    values = build_token_values(data)
    lines = [
        "TOKEN FIGURES — copy-safe placeholders. When stating one of these facts, "
        "emit ONLY the token (e.g. [WIN_RATE]); never write your own $ or % figure "
        "for a covered fact. The server replaces each token with the exact figure "
        "before checking, so a token can never be mistyped or misattributed. "
        "Do NOT write raw $ or % figures yourself even when you know the "
        "value -- raw figures are always rejected; only [TOKEN]s pass.",
    ]
    for token in _TOKEN_ORDER:
        if token in values:
            lines.append(f"[{token}] = {_TOKEN_DESCRIPTIONS[token]}")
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
                    lines.append(f"[{token}] = {desc} for goal '{goal['name']}'")
    return "\n".join(lines)


def substitute_token_figures(text: str, report_data: Dict[str, Any]) -> str:
    """Replace every known [TOKEN] with its exact formatted value.

    Unknown tokens are left intact so the validator can reject them by name.
    Idempotent: substituted text contains no known tokens.
    """
    values = build_token_values(report_data)
    for token, (formatted, _number, _kind) in values.items():
        text = text.replace(f"[{token}]", formatted)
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


_PROSE_FIGURE_PREFIX = "prose carries a figure:"

_TOLERANCES = {"money": _MONEY_TOLERANCE, "pct": _WIN_RATE_TOLERANCE}

# Words that carry no metric signal when mapping a sentence to a token.
_CUE_STOPWORDS = frozenset(
    "a an the and or with by from at on in of to for above below all week "
    "held this that was were is are it its as so no not just".split()
)


def _stem_cue_word(word: str) -> str:
    """Crude stemmer so 'ended'/'end' and 'positions'/'position' match.

    Applied identically to sentence and cue words, so over-stemming can
    only blur distinctions (handled by requiring a unique best score),
    never invent a match one side does not share.
    """
    if len(word) > 5 and word.endswith("ing"):
        return word[:-3]
    if len(word) > 4 and word.endswith("ed") and not word.endswith("eed"):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us")):
        return word[:-1]
    return word


def _content_words(text: str) -> List[str]:
    """Lowercased stemmed content words: digits and stopwords dropped."""
    return [
        _stem_cue_word(w)
        for w in re.findall(r"[a-z0-9]+", text.lower())
        if not w.isdigit() and w not in _CUE_STOPWORDS
    ]


def _token_cue_texts(report_data: Dict[str, Any]) -> Dict[str, str]:
    """Cue text per defined token: its description plus the goal name."""
    values = build_token_values(report_data)
    goals = _goal_token_source(report_data)
    cues: Dict[str, str] = {}
    for token in values:
        if token.startswith("GOAL"):
            idx_str, _, suffix = token[4:].partition("_")
            try:
                idx = int(idx_str) - 1
                goal = goals[idx] if 0 <= idx < len(goals) else {}
                name = goal.get("name", "") if isinstance(goal, dict) else ""
            except ValueError:
                name = ""
            base = _TOKEN_DESCRIPTIONS.get(f"GOAL_{suffix}", "goal figure")
            cues[token] = f"{base} {name}"
        else:
            cues[token] = _TOKEN_DESCRIPTIONS.get(token, "")
    return cues


def _cued_token(
    sentence: str, kind: str, report_data: Dict[str, Any]
) -> Optional[str]:
    """The uniquely cued same-kind token for a sentence, if any.

    Scores defined tokens by shared content words with the sentence;
    returns the token only on a strict unique maximum of at least one
    shared word. Ties and cue-less sentences fail closed (None).
    """
    words = set(_content_words(sentence))
    if not words:
        return None
    values = build_token_values(report_data)
    cues = _token_cue_texts(report_data)
    scored = [
        (len(words & set(_content_words(cues[token]))), token)
        for token, (_, _, tkind) in values.items()
        if tkind == kind and cues.get(token)
    ]
    if not scored:
        return None
    scored.sort(reverse=True)
    if scored[0][0] == 0:
        return None
    if len(scored) > 1 and scored[1][0] == scored[0][0]:
        return None
    return scored[0][1]


def repair_matching_raw_figures(
    tiered: dict, report_data: Dict[str, Any]
) -> Tuple[dict, List[str]]:
    """Rewrite raw figures as the [TOKEN] the sentence is about.

    Production: the model writes figures raw instead of as [TOKEN]s --
    sometimes the TRUE figure ("win rate 100.0%"), sometimes a figure
    that belongs to another metric ("total open loss stands at -$4.09"
    when the total is -$83.20). The sentence uniquely cues one defined
    metric, so the server rewrites the span as that token; the normal
    substitute-then-validate pipeline then renders the metric's exact
    value, turning a wrong number into the accurate one. Sentences with
    no unique cue, invented figures under a unique cue that still fail
    re-validation, unknown tokens, echo mismatches and W/L counts fail
    closed as before. Never mutates the input tiers.
    """
    token_values = build_token_values(report_data)
    if not token_values or not isinstance(tiered, dict):
        return tiered, []
    repaired = dict(tiered)
    notes: List[str] = []
    for key in ("simple", "detailed"):
        text = repaired.get(key)
        if not isinstance(text, str) or not text.strip():
            continue
        # Mask [TOKEN] spans with equal-length blanks so offsets into the
        # original hold while placeholders can never match as figures.
        masked = _TOKEN_RE.sub(lambda m: " " * len(m.group(0)), text)
        spans: List[Tuple[int, int, float, str]] = []
        for match in _MONEY_RE.finditer(masked):
            cited, _ = _parse_money_match(match)
            if cited is None:
                continue
            # The pattern admits leading blanks; the splice must keep
            # them (the note shows the figure without the padding).
            lead = len(match.group(0)) - len(match.group(0).lstrip(" "))
            spans.append((match.start() + lead, match.end(), cited, "money"))
        for match in _PCT_RE.finditer(masked):
            try:
                cited = float(match.group("num"))
            except ValueError:
                continue
            # A minus immediately left (modulo blanks) belongs to the
            # figure: "-75%" cites -75, and the repair span must consume
            # the minus. Without this, repair rewrote only "75%" leaving
            # "-[TOKEN]", which renders a false negative ("-100.0%")
            # while validation stays green.
            start = match.start()
            j = start - 1
            while j >= 0 and masked[j] == " ":
                j -= 1
            if j >= 0 and masked[j] == "-":
                cited = -cited
                start = j
            spans.append((start, match.end(), cited, "pct"))
        # Sentence spans with true offsets (split would lose them and
        # str.find mislocates duplicate sentences).
        sentences = [
            (m.start(), m.end(), m.group(0))
            for m in re.finditer(r"[^.!?\n]+", masked)
        ]
        # Reverse offset order; skip spans overlapping an earlier repair so
        # one region is never rewritten twice.
        claimed: List[Tuple[int, int]] = []
        for start, end, cited, kind in sorted(spans, reverse=True):
            if any(start < cend and cstart < end for cstart, cend in claimed):
                continue
            sentence = next(
                (s for sstart, send, s in sentences if sstart <= start < send),
                "",
            )
            token = _cued_token(sentence, kind, report_data) if sentence else None
            if token is None:
                continue
            number = token_values[token][1]
            raw_cited = text[start:end]
            replacement = f"[{token}]"
            text = text[:start] + replacement + text[end:]
            # Original coordinates: reverse order means earlier spans are
            # unaffected by this splice.
            claimed.append((start, end))
            if abs(cited - number) <= _TOLERANCES[kind]:
                notes.append(f"repaired raw {raw_cited} as [{token}]")
            else:
                notes.append(
                    f"corrected {raw_cited} to [{token}] "
                    f"(={token_values[token][0]})"
                )
        repaired[key] = text
    return repaired, notes


def validate_or_repair_summary_figures(
    tiered: Optional[dict], report_data: Dict[str, Any]
) -> Tuple[Optional[str], dict, List[str]]:
    """Validate tiers, repairing exact-match raw figures when possible.

    Returns (failure, tiers_to_keep, repair_notes): failure None means the
    tiers are valid -- possibly after repair, in which case notes name
    every substitution. Only the fail-soft prose-figure class is
    repairable; unknown tokens, echo mismatches and invented figures keep
    their original failure with no notes. Pure: inputs never mutated.
    """
    failure = validate_summary_figures(tiered, report_data)
    if (
        failure is None
        or not failure.startswith(_PROSE_FIGURE_PREFIX)
        or not isinstance(tiered, dict)
    ):
        return failure, tiered if isinstance(tiered, dict) else {}, []
    repaired, notes = repair_matching_raw_figures(tiered, report_data)
    if not notes:
        return failure, tiered, []
    second = validate_summary_figures(repaired, report_data)
    if second is not None:
        return second, tiered, []
    return None, repaired, notes


def _unknown_token_hint(bad: str, report_data: Dict[str, Any]) -> str:
    """Did-you-mean hint for a cited token the report does not define.

    Production: the model cited [UPNL_TOTAL] (undefined) for the open-loss
    figure and failed 3/3 corrective rolls on the bare "matches no defined
    token" reason -- it could not map to [UPNL_ABS] unaided. So name the
    closest defined tokens (same head segment first, then difflib) with
    their meanings; the retry block carries this to the model verbatim.
    Returns "" when nothing is close (a wild invention gets no steer).
    """
    defined = list(build_token_values(report_data))
    if not defined:
        return ""
    head = bad.split("_", 1)[0]
    same_head = [t for t in defined if t != bad and t.split("_", 1)[0] == head]
    close = same_head + [
        t for t in difflib.get_close_matches(bad, defined, n=2, cutoff=0.6)
        if t not in same_head
    ]
    suggestions = close[:2]
    if not suggestions:
        return ""
    named = "; ".join(
        f"[{t}] ({_TOKEN_DESCRIPTIONS.get(t, 'defined figure token')})"
        for t in suggestions
    )
    return f" -- did you mean {named}?"


def _substituted_tiered_text(
    tiered: dict, report_data: Dict[str, Any],
) -> Tuple[str, str, Dict[str, Tuple[str, float, str]], Optional[str]]:
    """Join tiers and substitute [TOKEN] placeholders.

    Returns (text, raw, token_values, failure): failure names a leftover
    token the report has no value for; empty text yields ("", "", {}, None)
    and the caller keeps the legacy empty-means-valid early return. ``raw``
    is the joined tiers BEFORE substitution, so the prose check can tell a
    [TOKEN] placeholder (allowed) from a freelanced raw figure (banned).
    """
    raw = "\n".join(
        t for t in (tiered.get("simple"), tiered.get("detailed"))
        if isinstance(t, str) and t
    )
    if not raw.strip():
        return "", "", {}, None
    # Every known [TOKEN] becomes the exact formatted value BEFORE any
    # check, so the cue-based checks see the figures the reader will see.
    # A leftover token names a placeholder the report has no value for --
    # the model must not invent figures via tokens.
    text = substitute_token_figures(raw, report_data)
    leftover = _TOKEN_RE.search(text)
    if leftover is not None:
        bad = leftover.group(1)
        return "", "", {}, (
            f"unknown token: cited [{bad}] matches no defined "
            f"figure token for this report"
            f"{_unknown_token_hint(bad, report_data)}"
        )
    return text, raw, build_token_values(report_data), None


def validate_summary_figures(
    tiered: Optional[dict], report_data: Dict[str, Any],
) -> Optional[str]:
    """Cross-check a generated summary against the report data that built it.

    Two checks, both fail closed: (a) the ECHO/FIGURES block must reproduce
    the report figures exactly (unchanged logic -- the model copies the
    block correctly); (b) the prose tiers may cite figures ONLY as
    [TOKEN] placeholders (exact by construction); any raw $-amount, %
    figure or W/L count fails naming the snippet. Returns None when both
    hold, else a human-readable failure reason. Pure: never mutates
    ``tiered`` and never invents corrections -- the caller discards the
    summary and fails closed like a provider failure.
    """
    if not isinstance(tiered, dict):
        return None
    text, raw, token_values, failure = _substituted_tiered_text(tiered, report_data)
    if failure is not None:
        return failure
    if not text.strip():
        return None
    # (a) ECHO block: the verbatim reproduction has an unambiguous target, so
    # it is checked exactly as before (the model copies the block correctly).
    echo_failure = validate_figures_echo(text, report_data)
    if echo_failure is not None:
        return echo_failure

    # (b) TOKEN-ONLY PROSE: check the pre-substitution tiers with [TOKEN]
    # spans masked, so placeholders pass and only freelanced raw figures
    # fail. Checking substituted text would false-positive on every token
    # the model used correctly.
    return _prose_figure_failure(_strip_echo_and_figures_blocks(raw))
