import pytest

from app.market_stream.config import StreamMarketDataConfig
from app.market_stream.ownership import (
    EvaluationEngine,
    get_bot_evaluation_engine,
    rest_owns_new_entries,
    stream_supports_new_entries,
    stream_supports_position_phase,
)


@pytest.mark.parametrize(
    ("config", "scope", "expected"),
    [
        (StreamMarketDataConfig(), (10, 41, 7), EvaluationEngine.REST),
        (
            StreamMarketDataConfig(enabled=True, shadow_mode=True, shadow_evaluation_enabled=True),
            (10, 41, 7),
            EvaluationEngine.STREAM_SHADOW,
        ),
        (
            StreamMarketDataConfig(
                enabled=True, shadow_mode=False, execution_enabled=True, canary_routes=((10, 41, 7),)
            ),
            (10, 41, 7),
            EvaluationEngine.STREAM,
        ),
        (
            StreamMarketDataConfig(
                enabled=True, shadow_mode=False, execution_enabled=True, canary_routes=((10, 41, 7),)
            ),
            (10, 42, 7),
            EvaluationEngine.REST,
        ),
        (
            StreamMarketDataConfig(enabled=True, shadow_mode=False, canary_routes=((10, 41, 7),)),
            (10, 41, 7),
            EvaluationEngine.REST,
        ),
        (
            StreamMarketDataConfig(
                enabled=True, shadow_mode=False, execution_enabled=True, canary_routes=((10, 41, 7),)
            ),
            (11, 41, 7),
            EvaluationEngine.REST,
        ),
        (
            StreamMarketDataConfig(
                enabled=True, shadow_mode=False, execution_enabled=True, canary_routes=((10, 41, 7),)
            ),
            (10, 41, 8),
            EvaluationEngine.REST,
        ),
    ],
)
def test_authoritative_bot_engine_selection(config, scope, expected):
    strategy = {
        "strategy_type": "indicator_based",
        "strategy_config": {"base_order_conditions": [{"type": "rsi"}]},
    }
    assert get_bot_evaluation_engine(*scope, config, **strategy) is expected
    assert rest_owns_new_entries(*scope, config, **strategy) is (expected is not EvaluationEngine.STREAM)


@pytest.mark.parametrize("scope", [(0, 41, 7), (10, -1, 7), (10, 41, True), (10, 41, "7")])
def test_authoritative_bot_engine_selection_rejects_invalid_scope(scope):
    with pytest.raises(ValueError, match="scope ids"):
        get_bot_evaluation_engine(*scope, StreamMarketDataConfig())


def test_exact_stream_route_without_strategy_metadata_falls_back_to_rest():
    config = StreamMarketDataConfig(
        enabled=True,
        shadow_mode=False,
        execution_enabled=True,
        canary_routes=((10, 41, 7),),
    )

    assert get_bot_evaluation_engine(10, 41, 7, config) is EvaluationEngine.REST


@pytest.mark.parametrize(
    ("strategy_type", "strategy_config", "expected"),
    [
        (
            "indicator_based",
            {"base_order_conditions": [{"type": "rsi", "operator": "<", "value": 30}]},
            True,
        ),
        ("conditional_dca", {}, True),
        ("bull_flag", {}, False),
        ("indicator_based", {"base_order_conditions": [{"type": "spread_pct"}]}, True),
        ("indicator_based", {"base_order_conditions": [{"type": "ai_buy"}]}, False),
        ("indicator_based", {"base_order_conditions": [{"type": "fear_greed"}]}, False),
    ],
)
def test_stream_entry_support_matches_local_evaluator_requirements(strategy_type, strategy_config, expected):
    assert stream_supports_new_entries(strategy_type, strategy_config) is expected


def test_unsupported_strategy_keeps_rest_ownership_on_exact_stream_route():
    config = StreamMarketDataConfig(
        enabled=True,
        shadow_mode=False,
        execution_enabled=True,
        canary_routes=((10, 41, 7),),
    )

    assert get_bot_evaluation_engine(
        10,
        41,
        7,
        config,
        strategy_type="bull_flag",
        strategy_config={},
    ) is EvaluationEngine.REST
    assert rest_owns_new_entries(
        10,
        41,
        7,
        config,
        strategy_type="bull_flag",
        strategy_config={},
    ) is True


@pytest.mark.parametrize("scope", [(11, 41, 7), (10, 41, 8)])
def test_compatible_strategy_does_not_transfer_ownership_across_accounts_or_users(scope):
    config = StreamMarketDataConfig(
        enabled=True,
        shadow_mode=False,
        execution_enabled=True,
        canary_routes=((10, 41, 7),),
    )

    assert get_bot_evaluation_engine(
        *scope,
        config,
        strategy_type="indicator_based",
        strategy_config={"base_order_conditions": [{"type": "rsi"}]},
    ) is EvaluationEngine.REST


@pytest.mark.parametrize('indicator', ['ai_buy', 'ai_sell', 'fear_greed'])
@pytest.mark.parametrize('phase', ['short_base_order_conditions', 'short_take_profit_conditions'])
@pytest.mark.parametrize('grouped', [False, True])
@pytest.mark.parametrize('bidirectional,auto_mirror,expected', [
    (True, False, False), (False, False, True), (True, True, True),
])
def test_manual_short_external_indicators_remain_rest_owned(
    indicator, phase, grouped, bidirectional, auto_mirror, expected,
):
    conditions = [{'type': indicator}]
    config = {
        'enable_bidirectional': bidirectional, 'auto_mirror_conditions': auto_mirror,
        phase: {'groups': [{'conditions': conditions}]} if grouped else conditions,
    }
    assert stream_supports_new_entries('indicator_based', config) is expected


@pytest.mark.parametrize('preference,allowlisted,expected', [
    (True, False, EvaluationEngine.STREAM),
    (False, True, EvaluationEngine.REST),
    (None, True, EvaluationEngine.STREAM),
    (None, False, EvaluationEngine.REST),
    ('true', False, EvaluationEngine.REST),
    (1, False, EvaluationEngine.REST),
])
def test_bot_preference_overrides_legacy_enrollment(preference, allowlisted, expected):
    config = StreamMarketDataConfig(
        enabled=True, shadow_mode=False, execution_enabled=True,
        canary_routes=((10, 41, 7),) if allowlisted else (),
    )
    strategy = {} if preference is None else {'streaming_enabled': preference}
    assert get_bot_evaluation_engine(
        10, 41, 7, config, strategy_type='indicator_based', strategy_config=strategy, account_eligible=True,
    ) is expected


@pytest.mark.parametrize('config', [StreamMarketDataConfig(), StreamMarketDataConfig(enabled=True)])
def test_bot_preference_cannot_override_global_execution_gate(config):
    assert get_bot_evaluation_engine(
        10, 41, 7, config, strategy_type='indicator_based', strategy_config={'streaming_enabled': True},
    ) is EvaluationEngine.REST


def test_ineligible_account_never_loses_rest_ownership():
    config = StreamMarketDataConfig(enabled=True, shadow_mode=False, execution_enabled=True)
    assert rest_owns_new_entries(
        10, 41, 7, config, strategy_type='indicator_based', strategy_config={'streaming_enabled': True},
        account_eligible=False,
    )


@pytest.mark.parametrize('market,exchange', [('perps', 'cex'), ('spot', 'dex')])
def test_stream_opt_in_cannot_claim_unsupported_execution_market(market, exchange):
    config = StreamMarketDataConfig(enabled=True, shadow_mode=False, execution_enabled=True)
    assert rest_owns_new_entries(
        10, 41, 7, config, strategy_type='indicator_based', strategy_config={'streaming_enabled': True},
        account_eligible=True, bot_market_type=market, bot_exchange_type=exchange,
    )


@pytest.mark.parametrize("phase,enabled,expected", [
    ("safety_order", True, True),
    ("safety_order", False, False),
    ("take_profit", True, True),
    ("take_profit", False, False),
    ("safety_order", None, False),
    ("take_profit", None, False),
    ("base_order", True, False),
    ("unknown_phase", True, False),
])
def test_stream_supports_position_phase_respects_toggles(phase, enabled, expected):
    key_map = {
        "safety_order": "stream_safety_orders_enabled",
        "take_profit": "stream_take_profit_enabled",
    }
    config = {}
    if enabled is not None and phase in key_map:
        config[key_map[phase]] = enabled
    assert stream_supports_position_phase(config, phase) is expected


@pytest.mark.parametrize("phase", ["safety_order", "take_profit"])
def test_stream_supports_position_phase_rejects_non_dict_config(phase):
    assert stream_supports_position_phase(None, phase) is False
    assert stream_supports_position_phase("not-a-dict", phase) is False


@pytest.mark.parametrize("phase", ["safety_order", "take_profit"])
def test_stream_supports_position_phase_requires_exact_boolean_true(phase):
    assert stream_supports_position_phase({f"stream_{phase}s_enabled": 1}, phase) is False
    assert stream_supports_position_phase({f"stream_{phase}s_enabled": "true"}, phase) is False
