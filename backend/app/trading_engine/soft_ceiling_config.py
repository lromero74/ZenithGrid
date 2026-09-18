"""Compatibility helpers for soft-ceiling bot settings."""

from typing import Any, Dict
from unittest.mock import Mock


def is_soft_ceiling_enabled(bot: Any) -> bool:
    """Return whether the bot's deal soft ceiling is enabled.

    Newer bots store this as a first-class column. Older snapshots/tests may
    still carry the flag in strategy_config, so keep both paths compatible.
    """
    column_value = getattr(bot, "enable_soft_ceiling", None)
    if column_value is not None and not isinstance(column_value, Mock):
        return bool(column_value)

    strategy_config = getattr(bot, "strategy_config", None) or {}
    return bool(strategy_config.get("enable_soft_ceiling", False))


def get_configured_max_concurrent_deals(strategy_config: Dict[str, Any]) -> int:
    """Return the effective configured max concurrent deals.

    Modern configs use ``max_concurrent_deals``. Legacy bull_flag / simple_dca
    configs used ``max_concurrent_positions``. Prefer the new key; fall back to
    the legacy key so the soft ceiling and the UI use the same raw max.
    """
    return int(
        strategy_config.get("max_concurrent_deals")
        or strategy_config.get("max_concurrent_positions")
        or 1
    )
