from types import SimpleNamespace

from app.services.strategy_config import build_effective_strategy_config


def test_effective_strategy_config_matches_new_entry_split_without_mutating_bot():
    bot = SimpleNamespace(
        user_id=7,
        split_budget_across_pairs=True,
        strategy_config={
            "max_concurrent_deals": 4,
            "base_order_percentage": 20,
            "safety_order_percentage": 40,
        },
    )

    result = build_effective_strategy_config(bot, None)

    assert result["base_order_percentage"] == 5
    assert result["safety_order_percentage"] == 10
    assert result["user_id"] == 7
    assert bot.strategy_config["base_order_percentage"] == 20


def test_effective_strategy_config_preserves_frozen_position_snapshot():
    bot = SimpleNamespace(
        user_id=7,
        split_budget_across_pairs=True,
        strategy_config={"base_order_percentage": 20},
    )
    position = SimpleNamespace(strategy_config_snapshot={"base_order_percentage": 3})

    assert build_effective_strategy_config(bot, position) == {
        "base_order_percentage": 3,
        "user_id": 7,
    }
