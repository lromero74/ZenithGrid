import json
from unittest.mock import AsyncMock
from uuid import UUID

import pytest

from app.market_stream.execution_fence import (
    ExecutionClaimOutcome,
    ExecutionCompleteOutcome,
    ExecutionDecision,
    ExecutionDecisionFence,
    execution_decision_from_candles,
)


@pytest.mark.asyncio
async def test_execution_claim_maps_new_resume_busy_and_completed_outcomes():
    redis = AsyncMock()
    redis.eval.side_effect = [1, 2, 0, 3]
    fence = ExecutionDecisionFence(redis, ttl_seconds=3600)
    decision = ExecutionDecision(
        account_id=10,
        bot_id=41,
        category_user_id=7,
        product_id="BTC-USD",
        timeframe="ONE_MINUTE",
        candle_start=1_784_067_000,
        phase="base_order",
    )

    assert await fence.claim(decision, token="worker-1") is ExecutionClaimOutcome.CLAIMED
    assert await fence.claim(decision, token="worker-1") is ExecutionClaimOutcome.RESUMED
    assert await fence.claim(decision, token="worker-2") is ExecutionClaimOutcome.BUSY
    assert await fence.claim(decision, token="worker-1") is ExecutionClaimOutcome.COMPLETED

    assert redis.eval.await_args_list[0].args[1:5] == (1, decision.redis_key, "worker-1", 3600)


@pytest.mark.asyncio
async def test_execution_complete_is_token_checked_and_idempotent():
    redis = AsyncMock()
    redis.eval.side_effect = [1, 2, 0, 3]
    fence = ExecutionDecisionFence(redis)
    decision = ExecutionDecision(10, 41, 7, "BTC-USD", "ONE_MINUTE", 1_784_067_000, "base_order")

    assert await fence.complete(decision, token="worker-1") is ExecutionCompleteOutcome.COMPLETED
    assert await fence.complete(decision, token="worker-1") is ExecutionCompleteOutcome.ALREADY_COMPLETED
    assert await fence.complete(decision, token="worker-2") is ExecutionCompleteOutcome.MISSING
    assert await fence.complete(decision, token="worker-2") is ExecutionCompleteOutcome.BUSY


@pytest.mark.asyncio
async def test_execution_claim_keys_isolate_same_user_second_account_and_different_user():
    redis = AsyncMock()
    redis.eval.return_value = 1
    fence = ExecutionDecisionFence(redis)
    decisions = (
        ExecutionDecision(10, 41, 7, "BTC-USD", "ONE_MINUTE", 1_784_067_000, "base_order"),
        ExecutionDecision(11, 41, 7, "BTC-USD", "ONE_MINUTE", 1_784_067_000, "base_order"),
        ExecutionDecision(10, 41, 8, "BTC-USD", "ONE_MINUTE", 1_784_067_000, "base_order"),
    )

    for index, decision in enumerate(decisions):
        assert await fence.claim(decision, token=f"worker-{index}") is ExecutionClaimOutcome.CLAIMED

    keys = [item.args[2] for item in redis.eval.await_args_list]
    assert len(set(keys)) == 3
    assert "{account:10}" in keys[0] and ":user:7:" in keys[0]
    assert "{account:11}" in keys[1] and ":user:7:" in keys[1]
    assert "{account:10}" in keys[2] and ":user:8:" in keys[2]


@pytest.mark.parametrize(
    "phase",
    [
        "safety_order",
        "take_profit",
    ],
)
def test_execution_decision_accepts_position_phases(phase):
    decision = ExecutionDecision(
        account_id=10,
        bot_id=41,
        category_user_id=7,
        product_id="BTC-USD",
        timeframe="ONE_MINUTE",
        candle_start=1_784_067_000,
        phase=phase,
    )
    assert decision.phase == phase


@pytest.mark.parametrize(
    "overrides",
    [
        {"account_id": 0},
        {"bot_id": 0},
        {"category_user_id": 0},
        {"product_id": "bad"},
        {"timeframe": "BAD"},
        {"candle_start": 1},
        {"phase": "hold"},
    ],
)
def test_execution_decision_rejects_invalid_scope_or_identity(overrides):
    values = {
        "account_id": 10,
        "bot_id": 41,
        "category_user_id": 7,
        "product_id": "BTC-USD",
        "timeframe": "ONE_MINUTE",
        "candle_start": 1_784_067_000,
        "phase": "base_order",
    }
    values.update(overrides)

    with pytest.raises(ValueError):
        ExecutionDecision(**values)


def test_execution_decision_stable_order_identity_is_deterministic_and_scope_exact():
    decision = ExecutionDecision(10, 41, 7, "BTC-USD", "ONE_MINUTE", 1_784_067_000, "base_order")
    variants = (
        ExecutionDecision(11, 41, 7, "BTC-USD", "ONE_MINUTE", 1_784_067_000, "base_order"),
        ExecutionDecision(10, 42, 7, "BTC-USD", "ONE_MINUTE", 1_784_067_000, "base_order"),
        ExecutionDecision(10, 41, 8, "BTC-USD", "ONE_MINUTE", 1_784_067_000, "base_order"),
        ExecutionDecision(10, 41, 7, "ETH-USD", "ONE_MINUTE", 1_784_067_000, "base_order"),
        ExecutionDecision(10, 41, 7, "BTC-USD", "ONE_HOUR", 1_784_066_400, "base_order"),
        ExecutionDecision(10, 41, 7, "BTC-USD", "ONE_MINUTE", 1_784_067_060, "base_order"),
    )

    assert decision.stable_order_identity == decision.stable_order_identity
    assert str(UUID(decision.stable_order_identity)) == decision.stable_order_identity
    assert len({decision.stable_order_identity, *(item.stable_order_identity for item in variants)}) == 7


def test_execution_decision_from_candles_uses_fastest_latest_closed_series():
    decision = execution_decision_from_candles(
        account_id=10,
        bot_id=41,
        category_user_id=7,
        product_id="BTC-USD",
        candles_by_timeframe={
            "ONE_HOUR": [{"start": 1_784_066_400}],
            "ONE_MINUTE": [{"start": 1_784_067_000}],
        },
        as_of_timestamp=1_784_067_060,
    )

    assert decision == ExecutionDecision(
        10, 41, 7, "BTC-USD", "ONE_MINUTE", 1_784_067_000, "base_order",
    )


def test_execution_decision_from_candles_can_ignore_rest_trailing_open_candle():
    decision = execution_decision_from_candles(
        account_id=10,
        bot_id=41,
        category_user_id=7,
        product_id="BTC-USD",
        candles_by_timeframe={
            "ONE_MINUTE": [
                {"start": 1_784_067_000},
                {"start": 1_784_067_060},
            ],
        },
        as_of_timestamp=1_784_067_090,
        allow_trailing_open=True,
    )

    assert decision.candle_start == 1_784_067_000


def test_execution_decision_from_candles_rest_mode_fails_when_no_candle_is_closed():
    with pytest.raises(ValueError, match="no closed candle"):
        execution_decision_from_candles(
            account_id=10,
            bot_id=41,
            category_user_id=7,
            product_id="BTC-USD",
            candles_by_timeframe={"ONE_MINUTE": [{"start": 1_784_067_060}]},
            as_of_timestamp=1_784_067_090,
            allow_trailing_open=True,
        )


@pytest.mark.parametrize(
    "candles_by_timeframe",
    [
        {},
        {"BAD": [{"start": 1_784_067_000}]},
        {"ONE_MINUTE": []},
        {"ONE_MINUTE": [{"start": "bad"}]},
        {"ONE_MINUTE": [{"start": 1_784_067_001}]},
        {"ONE_MINUTE": [{"start": 1_784_067_060}]},
    ],
)
def test_execution_decision_from_candles_fails_closed_on_missing_invalid_or_open_series(
    candles_by_timeframe,
):
    with pytest.raises(ValueError):
        execution_decision_from_candles(
            account_id=10,
            bot_id=41,
            category_user_id=7,
            product_id="BTC-USD",
            candles_by_timeframe=candles_by_timeframe,
            as_of_timestamp=1_784_067_060,
        )


@pytest.mark.asyncio
async def test_real_redis_resumes_same_token_blocks_foreign_token_and_commits(real_market_stream_redis):
    fence = ExecutionDecisionFence(real_market_stream_redis, ttl_seconds=60)
    decision = ExecutionDecision(10, 41, 7, "BTC-USD", "ONE_MINUTE", 1_784_067_000, "base_order")

    assert await fence.complete(decision, token="stable-token") is ExecutionCompleteOutcome.MISSING
    assert await fence.claim(decision, token="stable-token") is ExecutionClaimOutcome.CLAIMED
    assert await fence.claim(decision, token="stable-token") is ExecutionClaimOutcome.RESUMED
    assert await fence.claim(decision, token="other-token") is ExecutionClaimOutcome.BUSY
    assert await fence.complete(decision, token="other-token") is ExecutionCompleteOutcome.BUSY
    assert await fence.complete(decision, token="stable-token") is ExecutionCompleteOutcome.COMPLETED
    assert await fence.complete(decision, token="stable-token") is ExecutionCompleteOutcome.ALREADY_COMPLETED
    assert await fence.complete(decision, token="other-token") is ExecutionCompleteOutcome.BUSY
    assert await fence.claim(decision, token="stable-token") is ExecutionClaimOutcome.COMPLETED


@pytest.mark.asyncio
async def test_real_redis_keeps_every_exact_scope_dimension_independent(real_market_stream_redis):
    fence = ExecutionDecisionFence(real_market_stream_redis)
    decisions = (
        ExecutionDecision(10, 41, 7, "BTC-USD", "ONE_MINUTE", 1_784_067_000, "base_order"),
        ExecutionDecision(11, 41, 7, "BTC-USD", "ONE_MINUTE", 1_784_067_000, "base_order"),
        ExecutionDecision(10, 41, 8, "BTC-USD", "ONE_MINUTE", 1_784_067_000, "base_order"),
        ExecutionDecision(10, 42, 7, "BTC-USD", "ONE_MINUTE", 1_784_067_000, "base_order"),
        ExecutionDecision(10, 41, 7, "ETH-USD", "ONE_MINUTE", 1_784_067_000, "base_order"),
        ExecutionDecision(10, 41, 7, "BTC-USD", "ONE_HOUR", 1_784_066_400, "base_order"),
        ExecutionDecision(10, 41, 7, "BTC-USD", "ONE_MINUTE", 1_784_067_060, "base_order"),
    )

    outcomes = [await fence.claim(decision, token="stable-token") for decision in decisions]

    assert outcomes == [ExecutionClaimOutcome.CLAIMED] * len(decisions)


@pytest.mark.asyncio
async def test_real_redis_malformed_state_fails_closed_without_overwrite(real_market_stream_redis):
    fence = ExecutionDecisionFence(real_market_stream_redis)
    decision = ExecutionDecision(10, 41, 7, "BTC-USD", "ONE_MINUTE", 1_784_067_000, "base_order")
    await real_market_stream_redis.set(decision.redis_key, '{"status":"claimed","token":"stable-token"}')

    with pytest.raises(RuntimeError, match="malformed"):
        await fence.claim(decision, token="stable-token")

    assert await real_market_stream_redis.get(decision.redis_key) == '{"status":"claimed","token":"stable-token"}'


@pytest.mark.parametrize(
    ("field", "cross_scope_value"),
    [
        ("account_id", 11),
        ("bot_id", 42),
        ("category_user_id", 8),
        ("product_id", "ETH-USD"),
        ("timeframe", "ONE_HOUR"),
        ("candle_start", 1_784_067_060),
    ],
)
@pytest.mark.asyncio
async def test_real_redis_cross_scope_payload_fails_claim_and_complete_closed(
    real_market_stream_redis,
    field,
    cross_scope_value,
):
    fence = ExecutionDecisionFence(real_market_stream_redis)
    decision = ExecutionDecision(10, 41, 7, "BTC-USD", "ONE_MINUTE", 1_784_067_000, "base_order")
    payload = {
        "account_id": 10,
        "bot_id": 41,
        "category_user_id": 7,
        "product_id": "BTC-USD",
        "timeframe": "ONE_MINUTE",
        "candle_start": 1_784_067_000,
        "phase": "base_order",
        "token": "stable-token",
        "status": "claimed",
    }
    payload[field] = cross_scope_value
    cross_scope = json.dumps(payload, separators=(",", ":"))
    await real_market_stream_redis.set(decision.redis_key, cross_scope)

    with pytest.raises(RuntimeError, match="malformed"):
        await fence.claim(decision, token="stable-token")
    with pytest.raises(RuntimeError, match="malformed"):
        await fence.complete(decision, token="stable-token")

    assert await real_market_stream_redis.get(decision.redis_key) == cross_scope
