"""Authoritative per-bot evaluation ownership for REST and stream engines."""

from enum import Enum

from app.market_stream.config import StreamMarketDataConfig
from app.strategies.indicator_based_helpers import flatten_conditions, needs_aggregate_indicators


SUPPORTED_STREAM_ENTRY_STRATEGIES = frozenset({"conditional_dca", "indicator_based"})


class EvaluationEngine(str, Enum):
    REST = "rest"
    STREAM_SHADOW = "stream_shadow"
    STREAM = "stream"


def stream_new_entry_unsupported_reason(strategy_type: str, strategy_config: dict | None) -> str | None:
    """Return why a strategy cannot safely transfer new-entry ownership to the stream evaluator."""
    if strategy_type not in SUPPORTED_STREAM_ENTRY_STRATEGIES:
        return "strategy is not supported by stream evaluation"
    config = strategy_config or {}
    base_conditions = flatten_conditions(config.get("base_order_conditions", []))
    tp_conditions = flatten_conditions(config.get("take_profit_conditions", []))
    if config.get("enable_bidirectional") and not config.get("auto_mirror_conditions", True):
        base_conditions += flatten_conditions(config.get("short_base_order_conditions", []))
        tp_conditions += flatten_conditions(config.get("short_take_profit_conditions", []))
    needs = needs_aggregate_indicators(
        base_conditions,
        config.get("safety_order_conditions", []),
        tp_conditions,
    )
    if needs["ai_buy"] or needs["ai_sell"] or needs["fear_greed"]:
        return "external indicators are not stream-safe"
    return None


def stream_supports_new_entries(strategy_type: str, strategy_config: dict | None) -> bool:
    """Return whether stream evaluation can own new entries for this strategy configuration."""
    return stream_new_entry_unsupported_reason(strategy_type, strategy_config) is None


def get_bot_evaluation_engine(
    account_id: int,
    bot_id: int,
    category_user_id: int,
    config: StreamMarketDataConfig,
    *,
    strategy_type: str | None = None,
    strategy_config: dict | None = None,
    account_eligible: bool | None = None,
    bot_market_type: str | None = "spot",
    bot_exchange_type: str = "cex",
) -> EvaluationEngine:
    """Resolve one bot's engine from validated operator-controlled configuration."""
    scope_ids = (account_id, bot_id, category_user_id)
    if any(not isinstance(value, int) or isinstance(value, bool) or value <= 0 for value in scope_ids):
        raise ValueError("evaluation engine scope ids must be positive integers")
    if not isinstance(config, StreamMarketDataConfig):
        raise ValueError("evaluation engine config is invalid")
    if account_eligible is False or bot_market_type not in (None, "spot") or bot_exchange_type != "cex":
        return EvaluationEngine.REST
    preference = (strategy_config or {}).get("streaming_enabled")
    enrolled = (preference is True and account_eligible is True) or (
        preference is None and scope_ids in config.canary_routes
    )
    if config.enabled and config.shadow_mode and config.shadow_evaluation_enabled:
        return EvaluationEngine.STREAM_SHADOW
    if (
        config.enabled
        and not config.shadow_mode
        and config.execution_enabled
        and enrolled
        and strategy_type is not None
        and stream_supports_new_entries(strategy_type, strategy_config)
    ):
        return EvaluationEngine.STREAM
    return EvaluationEngine.REST


def rest_owns_new_entries(
    account_id: int,
    bot_id: int,
    category_user_id: int,
    config: StreamMarketDataConfig,
    *,
    strategy_type: str | None = None,
    strategy_config: dict | None = None,
    account_eligible: bool | None = None,
    bot_market_type: str | None = "spot",
    bot_exchange_type: str = "cex",
) -> bool:
    """Return whether REST may open positions for the bot under the ownership fence."""
    return get_bot_evaluation_engine(
        account_id,
        bot_id,
        category_user_id,
        config,
        strategy_type=strategy_type,
        strategy_config=strategy_config,
        account_eligible=account_eligible,
        bot_market_type=bot_market_type,
        bot_exchange_type=bot_exchange_type,
    ) is not EvaluationEngine.STREAM
