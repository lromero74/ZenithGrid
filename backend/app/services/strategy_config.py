"""Authoritative runtime strategy configuration resolution."""

from typing import Any


_SPLIT_PERCENTAGE_KEYS = (
    "base_order_percentage",
    "safety_order_percentage",
    "max_btc_usage_percentage",
)


def build_effective_strategy_config(bot: Any, position: Any | None) -> dict:
    """Build the exact config passed to strategy analysis without mutating ORM state."""
    frozen = getattr(position, "strategy_config_snapshot", None) if position is not None else None
    config = dict(frozen if frozen is not None else (bot.strategy_config or {}))
    if frozen is None and bot.split_budget_across_pairs and not config.get("auto_calculate_order_sizes", False):
        max_concurrent_deals = max(int(config.get("max_concurrent_deals", 1) or 1), 1)
        for key in _SPLIT_PERCENTAGE_KEYS:
            if key in config:
                config[key] = config[key] / max_concurrent_deals
    config["user_id"] = bot.user_id
    return config
