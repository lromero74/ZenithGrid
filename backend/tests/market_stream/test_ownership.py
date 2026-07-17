import pytest

from app.market_stream.config import StreamMarketDataConfig
from app.market_stream.ownership import EvaluationEngine, get_bot_evaluation_engine, rest_owns_new_entries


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
    assert get_bot_evaluation_engine(*scope, config) is expected
    assert rest_owns_new_entries(*scope, config) is (expected is not EvaluationEngine.STREAM)


@pytest.mark.parametrize("scope", [(0, 41, 7), (10, -1, 7), (10, 41, True), (10, 41, "7")])
def test_authoritative_bot_engine_selection_rejects_invalid_scope(scope):
    with pytest.raises(ValueError, match="scope ids"):
        get_bot_evaluation_engine(*scope, StreamMarketDataConfig())
