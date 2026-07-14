"""Authoritative per-bot evaluation ownership for REST and stream engines."""

from enum import Enum

from app.market_stream.config import StreamMarketDataConfig


class EvaluationEngine(str, Enum):
    REST = "rest"
    STREAM_SHADOW = "stream_shadow"
    STREAM = "stream"


def get_bot_evaluation_engine(
    account_id: int,
    bot_id: int,
    category_user_id: int,
    config: StreamMarketDataConfig,
) -> EvaluationEngine:
    """Resolve one bot's engine from validated operator-controlled configuration."""
    scope_ids = (account_id, bot_id, category_user_id)
    if any(not isinstance(value, int) or isinstance(value, bool) or value <= 0 for value in scope_ids):
        raise ValueError("evaluation engine scope ids must be positive integers")
    if not isinstance(config, StreamMarketDataConfig):
        raise ValueError("evaluation engine config is invalid")
    if config.enabled and config.shadow_mode and config.shadow_evaluation_enabled:
        return EvaluationEngine.STREAM_SHADOW
    if (
        config.enabled
        and not config.shadow_mode
        and config.execution_enabled
        and scope_ids in config.canary_routes
    ):
        return EvaluationEngine.STREAM
    return EvaluationEngine.REST


def rest_owns_new_entries(
    account_id: int,
    bot_id: int,
    category_user_id: int,
    config: StreamMarketDataConfig,
) -> bool:
    """Return whether REST may open positions for the bot under the ownership fence."""
    return get_bot_evaluation_engine(account_id, bot_id, category_user_id, config) is not EvaluationEngine.STREAM
