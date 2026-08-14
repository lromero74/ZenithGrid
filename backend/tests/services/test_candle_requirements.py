from unittest.mock import MagicMock, patch
from types import SimpleNamespace

from app.services.candle_requirements import (
    BATCH_CANDLE_REQUIREMENTS,
    base_order_phase_is_applicable,
    build_phase_candle_requirements,
    build_bot_candle_requirements,
    merge_candle_requirements,
)


def test_base_order_phase_applicability_preserves_simultaneous_deal_gate():
    position = SimpleNamespace(direction="long", trades=[])

    assert base_order_phase_is_applicable({}, ()) is True
    assert base_order_phase_is_applicable({"max_simultaneous_same_pair": 1}, (position,)) is False
    assert base_order_phase_is_applicable({
        "max_simultaneous_same_pair": 2,
        "max_safety_orders": 0,
    }, (position,)) is True


def _bot(*, config, strategy_type="indicator_based", pairs=("BTC-USD",)):
    bot = MagicMock()
    bot.strategy_type = strategy_type
    bot.strategy_config = config
    bot.user_id = 7
    bot.get_trading_pairs.return_value = list(pairs)
    return bot


def test_indicator_requirements_use_authoritative_warmup_lookbacks_for_every_pair():
    bot = _bot(
        config={
            "base_order_conditions": [
                {"indicator": "rsi", "timeframe": "ONE_MINUTE"},
                {"indicator": "macd", "timeframe": "FOUR_HOUR"},
            ],
        },
        pairs=("BTC-USD", "ETH-USD"),
    )

    requirements = build_bot_candle_requirements(bot, bot.get_trading_pairs())

    assert requirements == {
        ("BTC-USD", "ONE_MINUTE"): 200,
        ("BTC-USD", "FOUR_HOUR"): 74,
        ("ETH-USD", "ONE_MINUTE"): 200,
        ("ETH-USD", "FOUR_HOUR"): 74,
    }


def test_synthetic_requirements_fit_one_coinbase_base_candle_request():
    bot = _bot(config={
        "base_order_conditions": [
            {"indicator": "rsi", "timeframe": "THREE_MINUTE"},
            {"indicator": "rsi", "timeframe": "TEN_MINUTE"},
        ],
    })

    assert build_phase_candle_requirements(bot, "BTC-USD", []) == {
        ("BTC-USD", "THREE_MINUTE"): 99,
        ("BTC-USD", "TEN_MINUTE"): 149,
    }


def test_batch_requirements_reuse_shared_batch_timeframe_contract():
    bot = _bot(config={}, strategy_type="ai_autonomous")
    strategy = MagicMock()
    strategy.analyze_multiple_pairs_batch = MagicMock()

    with patch("app.services.candle_requirements.StrategyRegistry.get_strategy", return_value=strategy):
        requirements = build_bot_candle_requirements(bot, ["BTC-USD", "ETH-USD"])

    assert requirements == {
        (product_id, timeframe): lookback
        for product_id in ("BTC-USD", "ETH-USD")
        for timeframe, lookback in BATCH_CANDLE_REQUIREMENTS
    }


def test_position_snapshot_config_can_derive_frozen_requirements_without_mutating_bot():
    bot = _bot(config={
        "base_order_conditions": [{"indicator": "rsi", "timeframe": "ONE_MINUTE"}],
    })
    frozen = {
        "take_profit_conditions": [{"indicator": "macd", "timeframe": "FOUR_HOUR"}],
    }

    requirements = build_bot_candle_requirements(bot, ["BTC-USD"], strategy_config=frozen)

    assert requirements == {("BTC-USD", "FOUR_HOUR"): 74}
    assert bot.strategy_config["base_order_conditions"][0]["timeframe"] == "ONE_MINUTE"


def test_merge_requirements_keeps_largest_multi_bot_lookback():
    merged = merge_candle_requirements([
        {("BTC-USD", "ONE_MINUTE"): 100, ("ETH-USD", "FIVE_MINUTE"): 50},
        {("BTC-USD", "ONE_MINUTE"): 300, ("SOL-USD", "ONE_HOUR"): 75},
    ])

    assert merged == {
        ("BTC-USD", "ONE_MINUTE"): 300,
        ("ETH-USD", "FIVE_MINUTE"): 50,
        ("SOL-USD", "ONE_HOUR"): 75,
    }


def test_volatility_multiplier_adds_daily_atr_candles():
    bot = _bot(config={
        "base_order_conditions": [{"indicator": "macd", "timeframe": "FIFTEEN_MINUTE"}],
        "volatility_multiplier": 0.5,
    })

    requirements = build_phase_candle_requirements(bot, "BTC-USD", [])

    assert requirements[("BTC-USD", "FIFTEEN_MINUTE")] == 150
    assert requirements[("BTC-USD", "ONE_DAY")] == 100


def test_missing_volatility_multiplier_does_not_fetch_daily_candles():
    bot = _bot(config={
        "base_order_conditions": [{"indicator": "macd", "timeframe": "FIFTEEN_MINUTE"}],
    })

    requirements = build_phase_candle_requirements(bot, "BTC-USD", [])

    assert ("BTC-USD", "ONE_DAY") not in requirements


def test_bull_flag_remains_explicitly_rest_only():
    bot = _bot(config={}, strategy_type="bull_flag")

    assert build_bot_candle_requirements(bot, ["BTC-USD"]) == {}


def test_phase_requirements_use_entry_timeframes_without_an_open_position():
    bot = _bot(config={
        "base_order_conditions": [{"indicator": "rsi", "timeframe": "FIVE_MINUTE"}],
        "safety_order_conditions": [{"indicator": "rsi", "timeframe": "ONE_MINUTE"}],
        "take_profit_conditions": [{"indicator": "rsi", "timeframe": "FIFTEEN_MINUTE"}],
    })

    assert build_phase_candle_requirements(bot, "BTC-USD", []) == {
        ("BTC-USD", "FIVE_MINUTE"): 200,
    }


def test_phase_requirements_use_dca_and_exit_timeframes_for_active_position():
    bot = _bot(config={
        "base_order_conditions": [{"indicator": "rsi", "timeframe": "FIVE_MINUTE"}],
        "safety_order_conditions": [{"indicator": "rsi", "timeframe": "ONE_MINUTE"}],
        "take_profit_conditions": [{"indicator": "rsi", "timeframe": "FIFTEEN_MINUTE"}],
        "max_safety_orders": 3,
        "max_simultaneous_same_pair": 1,
    })
    position = SimpleNamespace(direction="long", trades=[])

    assert build_phase_candle_requirements(bot, "BTC-USD", [position]) == {
        ("BTC-USD", "ONE_MINUTE"): 200,
        ("BTC-USD", "FIFTEEN_MINUTE"): 150,
    }
