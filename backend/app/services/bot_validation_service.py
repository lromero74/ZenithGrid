"""
Bot Validation Service

Validates quote currency consistency, auto-corrects AI bot market focus,
and validates bidirectional budget configuration. Extracted from
bot_crud_router create_bot() and update_bot() to deduplicate logic.
"""

import logging
import math
from typing import Any, Dict, List, Optional, Tuple

from app.exceptions import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)


# ── Per-safety-order overrides + grace-budget cap (T-so-per-order-backend) ──
# Wire contract owned by the frontend lane
# (DCABudgetConfigForm.helpers.ts "Wire contract" header — read it first):
#   safety_order_overrides: [{order_number, mode: 'escalate'|'custom',
#                             conditions}] (customized orders only)
#   grace_budget_pct: number | null (null = unbounded = today)
#   grace_budget_pct_by_market: Record<string, number | null>
# grace_budget_pct_by_pair was dropped (no wire key, no UI; precedence is
# market > bot only) — any presence is rejected fail-closed below.
# Every rejection below carries its named [CODE] in the ValidationError
# message; SoServerWarning = {code, order_number?, message} lets the UI map
# each warning onto its per-order row. The preview builder shapes the exact
# POST /bots/so-condition-preview response so the router is a one-liner.

SO_OVERRIDE_ORDER_INVALID = "SO_OVERRIDE_ORDER_INVALID"
SO_OVERRIDE_DUPLICATE_ORDER = "SO_OVERRIDE_DUPLICATE_ORDER"
SO_OVERRIDE_MODE_INVALID = "SO_OVERRIDE_MODE_INVALID"
SO_OVERRIDE_BAD_EXPRESSION = "SO_OVERRIDE_BAD_EXPRESSION"
SO_OVERRIDE_FIELD_REJECTED = "SO_OVERRIDE_FIELD_REJECTED"
SO_UI_STATE_REFUSED = "SO_UI_STATE_REFUSED"
GRACE_BUDGET_INVALID = "GRACE_BUDGET_INVALID"
SO_PREVIEW_INVALID_CONFIG = "SO_PREVIEW_INVALID_CONFIG"

# Generation guard for the SO preview: each count is capped at its declared
# strategy maximum (indicator_params.py declares max_value 100 for both
# max_safety_orders and grace_safety_orders). The preview is
# strategy-agnostic, so the shared declared max bounds every row the loop in
# build_so_condition_preview can generate.
SO_PREVIEW_MAX_COUNT = 100

SO_ERROR_CODES = (
    SO_OVERRIDE_ORDER_INVALID,
    SO_OVERRIDE_DUPLICATE_ORDER,
    SO_OVERRIDE_MODE_INVALID,
    SO_OVERRIDE_BAD_EXPRESSION,
    SO_OVERRIDE_FIELD_REJECTED,
    SO_UI_STATE_REFUSED,
    GRACE_BUDGET_INVALID,
    SO_PREVIEW_INVALID_CONFIG,
)

#: Fields allowed inside one safety_order_overrides entry. Per-order
#: sizing/spacing/deviation keys are NOT part of the contract and are rejected.
SO_OVERRIDE_ALLOWED_FIELDS = frozenset({"order_number", "mode", "conditions"})
SO_OVERRIDE_MODES = ("escalate", "custom")

#: UI-state keys are never valid on the wire (the OFF transition strips them;
#: the UI renders backend state). Exact editor keys plus the so_custom_ prefix.
SO_UI_STATE_KEYS = frozenset({"so_custom_enabled", "so_mode", "so_draft"})
SO_UI_STATE_PREFIX = "so_custom_"


def _so_error(code: str, message: str, order_number: Any = None) -> Dict[str, Any]:
    error: Dict[str, Any] = {"code": code, "message": message}
    if isinstance(order_number, int) and not isinstance(order_number, bool):
        error["order_number"] = order_number
    return error


def _is_valid_expression(expression: Any) -> bool:
    """Shape check for a safety conditions expression (flat list or groups)."""
    if isinstance(expression, list):
        return all(isinstance(cond, dict) for cond in expression)
    if isinstance(expression, dict):
        groups = expression.get("groups")
        return (
            isinstance(groups, list)
            and all(
                isinstance(group, dict)
                and isinstance(group.get("conditions", []), list)
                for group in groups
            )
        )
    return False


def _is_valid_pct(value: Any) -> bool:
    """A grace-budget percent: a finite number > 0 (bool rejected; null
    handled by the caller as unbounded, never passed here)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(value) and value > 0


def collect_safety_order_config_errors(config: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Every per-order/grace save rejection as SoServerWarnings.

    Pure (no DB). order_number is set whenever the offending entry carried a
    usable one, so validate-config warnings map onto per-order rows.
    """
    errors: List[Dict[str, Any]] = []
    if not config:
        return errors

    for key in config:
        if key in SO_UI_STATE_KEYS or key.startswith(SO_UI_STATE_PREFIX):
            errors.append(_so_error(
                SO_UI_STATE_REFUSED,
                f"[{SO_UI_STATE_REFUSED}] '{key}' is UI state and is refused "
                f"on the wire; send safety_order_overrides instead."))

    overrides = config.get("safety_order_overrides")
    if overrides is not None:
        from app.strategies.safety_order_calculator import effective_max_safety_orders
        if not isinstance(overrides, list):
            errors.append(_so_error(
                SO_OVERRIDE_BAD_EXPRESSION,
                f"[{SO_OVERRIDE_BAD_EXPRESSION}] safety_order_overrides must be "
                f"a list of {{order_number, mode, conditions}} records."))
        else:
            ceiling = effective_max_safety_orders({
                "max_safety_orders": config.get("max_safety_orders", 5),
                "grace_safety_orders": config.get("grace_safety_orders", 0),
            })
            seen = set()
            for entry in overrides:
                if not isinstance(entry, dict):
                    errors.append(_so_error(
                        SO_OVERRIDE_BAD_EXPRESSION,
                        f"[{SO_OVERRIDE_BAD_EXPRESSION}] every safety_order_overrides "
                        f"item must be an {{order_number, mode, conditions}} record."))
                    continue
                raw_number = entry.get("order_number")
                number = (raw_number if isinstance(raw_number, int)
                          and not isinstance(raw_number, bool) else None)
                if number is None or number <= 0 or number > ceiling:
                    errors.append(_so_error(
                        SO_OVERRIDE_ORDER_INVALID,
                        f"[{SO_OVERRIDE_ORDER_INVALID}] order_number must be an "
                        f"integer 1..{ceiling} (max + grace safety orders), "
                        f"got {raw_number!r}.", number))
                    continue
                if number in seen:
                    errors.append(_so_error(
                        SO_OVERRIDE_DUPLICATE_ORDER,
                        f"[{SO_OVERRIDE_DUPLICATE_ORDER}] order_number {number} "
                        f"appears more than once; each customized order gets one entry.",
                        number))
                    continue
                seen.add(number)
                unknown = sorted(set(entry) - SO_OVERRIDE_ALLOWED_FIELDS)
                if unknown:
                    errors.append(_so_error(
                        SO_OVERRIDE_FIELD_REJECTED,
                        f"[{SO_OVERRIDE_FIELD_REJECTED}] SO#{number} rejects "
                        f"per-order keys {unknown}; only "
                        f"{sorted(SO_OVERRIDE_ALLOWED_FIELDS)} are allowed "
                        f"(no per-order sizing/spacing/deviation).", number))
                    continue
                mode = entry.get("mode")
                if mode not in SO_OVERRIDE_MODES:
                    errors.append(_so_error(
                        SO_OVERRIDE_MODE_INVALID,
                        f"[{SO_OVERRIDE_MODE_INVALID}] SO#{number} mode must be "
                        f"one of {list(SO_OVERRIDE_MODES)} (got {mode!r}).", number))
                    continue
                conditions = entry.get("conditions")
                if not _is_valid_expression(conditions):
                    errors.append(_so_error(
                        SO_OVERRIDE_BAD_EXPRESSION,
                        f"[{SO_OVERRIDE_BAD_EXPRESSION}] SO#{number} conditions "
                        f"must be a condition list or {{groups: [...]}} expression.",
                        number))
                    continue
                from app.strategies.safety_order_calculator import (
                    count_expression_conditions,
                )
                if count_expression_conditions(conditions) == 0:
                    errors.append(_so_error(
                        SO_OVERRIDE_BAD_EXPRESSION,
                        f"[{SO_OVERRIDE_BAD_EXPRESSION}] SO#{number} {mode} entry "
                        f"has no conditions and would never fill; remove it or "
                        f"add conditions.", number))

    if config.get("grace_budget_pct") is not None:
        if not _is_valid_pct(config["grace_budget_pct"]):
            errors.append(_so_error(
                GRACE_BUDGET_INVALID,
                f"[{GRACE_BUDGET_INVALID}] grace_budget_pct must be a number > 0 "
                f"(got {config['grace_budget_pct']!r}); null/omitted means unbounded grace."))
    if "grace_budget_pct_by_pair" in config:
        errors.append(_so_error(
            GRACE_BUDGET_INVALID,
            f"[{GRACE_BUDGET_INVALID}] grace_budget_pct_by_pair was removed "
            f"(no wire key, no UI; precedence is market > bot only) — "
            f"remove it from strategy_config."))
    for map_key in ("grace_budget_pct_by_market",):
        mapping = config.get(map_key)
        if mapping is None:
            continue
        if not isinstance(mapping, dict):
            errors.append(_so_error(
                GRACE_BUDGET_INVALID,
                f"[{GRACE_BUDGET_INVALID}] {map_key} must be a "
                f"{{market: percent|null}} record (got {mapping!r})."))
            continue
        for market, pct in mapping.items():
            if pct is None:
                continue  # per-market null = unbounded for that market
            if not isinstance(market, str) or not market or not _is_valid_pct(pct):
                errors.append(_so_error(
                    GRACE_BUDGET_INVALID,
                    f"[{GRACE_BUDGET_INVALID}] {map_key}['{market}'] must be a "
                    f"number > 0 or null (got {pct!r})."))
    return errors


def validate_safety_order_config(config: Optional[Dict[str, Any]]) -> None:
    """Reject invalid per-order/grace config at save time (→ HTTP 400).

    Raises ValidationError joining every named-code rejection. No-op when none
    of the additive keys are present, so old bots load unchanged.
    """
    errors = collect_safety_order_config_errors(config)
    if errors:
        raise ValidationError("Invalid safety-order configuration: "
                              + "; ".join(e["message"] for e in errors))


def build_so_condition_preview(config: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Backend-resolved per-order preview (SoConditionPreviewResponse shape).

    Inheritance is resolved here so the UI only renders: every order
    1..ceiling gets {order_number, source, summary, inherited, fills}.
    Grace-range orders without their own entry report source 'grace'.
    Pure (no DB) — the POST /bots/so-condition-preview router returns this
    verbatim, and validate-config embeds it as its preview block.
    """
    from app.strategies.safety_order_calculator import (
        SO_SOURCE_GRACE,
        flatten_so_conditions,
        index_override_entries,
        resolve_safety_order_sets,
        timeframes_of_expression,
    )
    config = config or {}
    try:
        configured = int(config.get("max_safety_orders", 5) or 0)
        grace = int(config.get("grace_safety_orders", 0) or 0)
    except (TypeError, ValueError):
        raise ValidationError(
            f"[{SO_PREVIEW_INVALID_CONFIG}] max_safety_orders and "
            f"grace_safety_orders must be integers"
        )
    if configured < 0 or grace < 0:
        raise ValidationError(
            f"[{SO_PREVIEW_INVALID_CONFIG}] max_safety_orders and "
            f"grace_safety_orders must be >= 0"
        )
    configured = min(configured, SO_PREVIEW_MAX_COUNT)
    grace = min(grace, SO_PREVIEW_MAX_COUNT)
    ceiling = configured + max(0, grace)
    global_conditions = config.get("safety_order_conditions", [])
    entries = index_override_entries(
        config.get("safety_order_overrides"), ceiling)
    # The resolver derives its own ceiling from the config it is given:
    # hand it the capped counts (a copy — the caller's config is untouched)
    # so its per-order loop stays bounded whenever overrides exist.
    capped = dict(config)
    capped["max_safety_orders"] = configured
    capped["grace_safety_orders"] = grace
    resolved = resolve_safety_order_sets(capped)
    orders = []
    last_explicit: Optional[int] = None
    for order in range(1, ceiling + 1):
        explicit = order in entries
        entry = resolved.get(order)
        conditions = entry["conditions"] if entry is not None else global_conditions
        set_source = entry["source"] if entry is not None else "global"
        if explicit:
            source, inherited = set_source, False
            last_explicit = order
        elif order > configured:
            source, inherited = SO_SOURCE_GRACE, True
        else:
            source, inherited = set_source, last_explicit is not None
        flat = flatten_so_conditions(conditions)
        timeframes = timeframes_of_expression(conditions)
        fills = []
        for index, cond in enumerate(flat):
            timeframe = cond.get("timeframe", "FIVE_MINUTE")
            fills.append({
                "label": f"{cond.get('type', '?')} {cond.get('operator', '?')} "
                         f"{cond.get('value', '?')} @ {timeframe}",
                "index": index,
                "id": cond.get("id"),
                "type": cond.get("type"),
                "operator": cond.get("operator"),
                "value": cond.get("value"),
                "timeframe": timeframe,
            })
        summary = (f"SO{order} - {source} - {len(flat)} condition(s)"
                   + (f" [{', '.join(timeframes)}]" if timeframes else ""))
        if inherited and last_explicit is not None:
            summary += f" - inherits SO{last_explicit}"
        orders.append({"order_number": order, "source": source,
                       "summary": summary, "inherited": inherited,
                       "fills": fills})
    return {"orders": orders}


THIN_BOOK_EXIT_MODES = ("market_chunks", "limit_ladder")


def validate_thin_book_exit_config(config: Optional[Dict[str, Any]]) -> None:
    """Reject bad thin-book exit keys (opt-in limit ladder). Absent keys are fine (defaults).

    thin_book_exit_mode: market_chunks | limit_ladder; thin_book_ladder_steps: integer 2-5;
    thin_book_ladder_step_pct: finite number in [0.05, 5]. Raises ValidationError (-> HTTP 400).
    """
    if not config:
        return
    errors: List[str] = []
    mode = config.get("thin_book_exit_mode")
    if mode is not None and mode not in THIN_BOOK_EXIT_MODES:
        errors.append(f"Thin-Book Exit: must be one of {list(THIN_BOOK_EXIT_MODES)}")
    steps = config.get("thin_book_ladder_steps")
    if steps is not None and (
        isinstance(steps, bool) or not isinstance(steps, int) or not 2 <= steps <= 5
    ):
        errors.append("Ladder Steps: must be a whole number from 2 to 5")
    pct = config.get("thin_book_ladder_step_pct")
    if pct is not None and (
        isinstance(pct, bool) or not isinstance(pct, (int, float))
        or not math.isfinite(pct) or not 0.05 <= pct <= 5.0
    ):
        errors.append("Ladder Step %: must be a number from 0.05 to 5")
    if errors:
        raise ValidationError("Invalid strategy configuration: " + "; ".join(errors))


def validate_strategy_config_bounds(strategy_type: str, config: Optional[dict]) -> None:
    """Reject strategy_config values that fall outside the strategy's *own declared*
    parameter bounds (min_value/max_value/options) or are the wrong type / non-finite.

    Only keys that correspond to a declared StrategyParameter are checked; everything
    else in the config (budget %, soft-ceiling, grace, condition lists, …) is left
    untouched. The declared bounds are the same ones the UI renders as input min/max,
    so well-formed bots are unaffected — this closes the API-direct / JSON-import hole
    where a value like ``safety_order_volume_scale: 1e10`` or ``max_safety_orders: -1``
    would otherwise reach the trading engine verbatim.

    Raises ValidationError (→ HTTP 400) listing every problem found.
    """
    if not config:
        return
    allowed_categories = config.get("allowed_categories") or []
    if any(str(c).upper() == "BLACKLISTED" for c in allowed_categories):
        raise ValidationError(
            "allowed_categories: BLACKLISTED coins cannot be traded by a bot. "
            "Approve the coin on the Blacklist page instead if you want to trade it."
        )
    if "streaming_enabled" in config and not isinstance(config["streaming_enabled"], bool):
        raise ValidationError("streaming_enabled: expected a boolean")
    validate_thin_book_exit_config(config)
    # Lazy import to avoid any import-cycle at module load.
    from app.strategies import StrategyRegistry
    try:
        definition = StrategyRegistry.get_definition(strategy_type)
    except Exception:
        # Unknown strategy is reported separately by the caller; don't mask it here.
        return

    errors: List[str] = []
    for param in definition.parameters:
        if param.name not in config:
            continue
        value = config[param.name]
        if value is None:
            continue
        label = param.display_name or param.name
        if param.type in ("float", "int"):
            # bool is an int subclass — reject it for numeric params explicitly.
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                errors.append(f"{label}: expected a number")
                continue
            if not math.isfinite(value):
                errors.append(f"{label}: must be a finite number")
                continue
            if param.min_value is not None and value < param.min_value:
                errors.append(f"{label}: must be ≥ {param.min_value} (got {value})")
            if param.max_value is not None and value > param.max_value:
                errors.append(f"{label}: must be ≤ {param.max_value} (got {value})")
        elif param.type == "string" and param.options:
            if value not in param.options:
                errors.append(f"{label}: must be one of {param.options}")

    # ── Fixed-amount sizing keys with no declared StrategyParameter ──────────
    # base_order_btc / safety_order_btc are legacy JSON keys that the sizing math
    # (safety_order_calculator) reads verbatim — a non-numeric value (null,
    # "10", true) otherwise flows into arithmetic/ordering mid-deal and raises
    # in the trading loop. Rust rejects it immediately; reject it at save time.
    # (base_order_fixed / safety_order_fixed DO have declarations with bounds, so
    # the loop above already covers the fixed_usd / quote-based variants.)
    from app.strategies.safety_order_calculator import numeric_config_value
    auto_calc = bool(config.get("auto_calculate_order_sizes", False))
    for order_type_key, value_key, label in (
        ("base_order_type", "base_order_btc", "Base Order (BTC)"),
        ("safety_order_type", "safety_order_btc", "Safety Order (BTC)"),
    ):
        try:
            amount = numeric_config_value(config, value_key, None)
        except ValueError as exc:
            errors.append(f"{label}: {exc}")
            continue
        # Selected when the matching order type is fixed_btc; auto-calc safety
        # orders size off the base order, so safety_order_btc is unused then.
        selected = config.get(order_type_key) == "fixed_btc"
        if value_key == "safety_order_btc" and auto_calc:
            selected = False
        if selected and (not isinstance(amount, (int, float)) or amount <= 0):
            errors.append(
                f"{label}: a positive number is required when "
                f"{order_type_key} is fixed_btc"
            )

    if errors:
        raise ValidationError("Invalid strategy configuration: " + "; ".join(errors))

    # Short/bidirectional exits cannot use limit/post-only yet (buy_executor
    # short-close always markets). Reject configs that would silently fall back.
    if config:
        enable_bi = bool(config.get("enable_bidirectional", False))
        direction = (config.get("direction") or config.get("trade_direction") or "").lower()
        is_shortish = enable_bi or direction in ("short", "sell")
        tp_type = (config.get("take_profit_order_type") or "").lower()
        if is_shortish and tp_type in ("limit", "post_only_limit"):
            raise ValidationError(
                "Short/bidirectional bots do not support limit or post-only "
                "take-profit closes yet; use market take_profit_order_type "
                "or disable bidirectional/short mode."
            )
        if config.get("enable_dynamic_allocation"):
            raise ValidationError(
                "enable_dynamic_allocation is not implemented yet; "
                "remove it from strategy_config or set it to false."
            )

    # Per-safety-order overrides + grace-budget cap: every rejection carries a
    # named error code shared with the UI (no-op when the additive keys are
    # absent, so old bots load unchanged).
    validate_safety_order_config(config)


def validate_quote_currency(pairs: List[str]) -> Optional[str]:
    """
    Validate all trading pairs use the same quote currency.

    Returns the quote currency string, or None if no pairs.
    Raises ValidationError if mixed quote currencies found.
    """
    if not pairs:
        return None

    quote_currencies = set()
    for pair in pairs:
        if "-" in pair:
            quote = pair.split("-")[1].upper()
            quote_currencies.add(quote)

    if len(quote_currencies) > 1:
        raise ValidationError(
            f"All trading pairs must use the same quote currency."
            f" Found: {', '.join(sorted(quote_currencies))}."
            f" Please use only BTC-based pairs OR only"
            f" USD-based pairs, not a mix."
        )

    return quote_currencies.pop() if quote_currencies else None


def apply_quote_currency_to_strategy_config(
    strategy_config: Optional[dict],
    quote_currency: Optional[str],
) -> dict:
    """
    Return a copy of strategy_config whose quote_currency matches configured pairs.

    Bot quote currency is derived from product IDs (e.g. USD-ALL expands to
    *-USD products). The persisted strategy config should follow that derived
    value instead of accepting stale client-side values like USDC.
    """
    config = dict(strategy_config or {})
    if quote_currency:
        config["quote_currency"] = quote_currency
    return config


def auto_correct_market_focus(
    strategy_type: str,
    strategy_config: dict,
    quote_currency: Optional[str],
    entity_name: str = "",
) -> None:
    """
    Auto-correct market_focus for AI autonomous bots to match quote currency.

    Modifies strategy_config in-place if correction is needed.
    """
    if strategy_type != "ai_autonomous" or not quote_currency:
        return

    if "market_focus" not in strategy_config:
        return

    if strategy_config["market_focus"] != quote_currency:
        logger.warning(
            f"Auto-correcting market_focus from "
            f"'{strategy_config['market_focus']}'"
            f" to '{quote_currency}' to match "
            f"{quote_currency}-based trading pairs"
            f"{f' for bot {entity_name!r}' if entity_name else ''}"
        )
        strategy_config["market_focus"] = quote_currency


async def validate_bidirectional_budget_config(
    db: AsyncSession,
    bot,
    quote_currency: Optional[str],
    is_update: bool = False,
) -> Tuple[float, float]:
    """
    Validate bidirectional budget config and calculate required reservations.

    Returns (required_usd, required_btc) for reservation.
    Raises ValidationError on validation failure.
    """
    long_pct = bot.strategy_config.get("long_budget_percentage", 50.0)
    short_pct = bot.strategy_config.get("short_budget_percentage", 50.0)

    if abs((long_pct + short_pct) - 100.0) > 0.01:
        raise ValidationError(
            f"Long and short budget percentages must sum"
            f" to 100% (got {long_pct}% + {short_pct}%"
            f" = {long_pct + short_pct}%)"
        )

    # Get exchange client
    try:
        from app.services.exchange_service import get_exchange_client_for_account
        exchange = await get_exchange_client_for_account(db, bot.account_id)
        if not exchange:
            raise ValidationError("No exchange client for account")
    except ValidationError:
        raise
    except Exception:
        raise ValidationError("Failed to connect to exchange")

    # Get balances and aggregate values per quote currency
    try:
        # Use per-market aggregate for budget (not total portfolio)
        aggregate_usd_value = await exchange.calculate_market_budget(
            "USD", bypass_cache=True
        )
        aggregate_btc_value = await exchange.calculate_market_budget(
            "BTC", bypass_cache=True
        )
        current_btc_price = await exchange.get_btc_usd_price()
    except ValidationError:
        raise
    except Exception:
        raise ValidationError("Failed to calculate aggregate values")

    # Calculate required reservations
    budget_pct = bot.budget_percentage or 0.0
    if budget_pct <= 0:
        raise ValidationError("Budget percentage must be > 0 for bidirectional bots")

    bot_budget_usd = aggregate_usd_value * (budget_pct / 100.0)
    bot_budget_btc = aggregate_btc_value * (budget_pct / 100.0)

    required_usd = bot_budget_usd * (long_pct / 100.0)
    required_btc = bot_budget_btc * (short_pct / 100.0)

    # Validate availability
    from app.services.budget_calculator import validate_bidirectional_budget

    is_valid, error_msg = await validate_bidirectional_budget(
        db, bot, required_usd, required_btc, current_btc_price
    )

    if not is_valid:
        raise ValidationError(error_msg)

    return required_usd, required_btc
