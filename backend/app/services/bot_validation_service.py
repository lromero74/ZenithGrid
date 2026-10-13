"""
Bot Validation Service

Validates quote currency consistency, auto-corrects AI bot market focus,
and validates bidirectional budget configuration. Extracted from
bot_crud_router create_bot() and update_bot() to deduplicate logic.
"""

import logging
import math
from typing import List, Optional, Tuple

from app.exceptions import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)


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
    if "streaming_enabled" in config and not isinstance(config["streaming_enabled"], bool):
        raise ValidationError("streaming_enabled: expected a boolean")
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
