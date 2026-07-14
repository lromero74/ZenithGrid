from unittest.mock import AsyncMock

import pytest

from app.market_stream.execution_fence import ExecutionDecision, ExecutionDecisionFence


@pytest.mark.asyncio
async def test_execution_claim_is_set_nx_and_duplicate_safe():
    redis = AsyncMock()
    redis.set.side_effect = [True, None]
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

    assert await fence.claim(decision, token="worker-1") is True
    assert await fence.claim(decision, token="worker-1") is False

    assert redis.set.await_args_list[0].args == (decision.redis_key, "worker-1")
    assert redis.set.await_args_list[0].kwargs == {"nx": True, "ex": 3600}


@pytest.mark.asyncio
async def test_execution_claim_keys_isolate_same_user_second_account_and_different_user():
    redis = AsyncMock()
    redis.set.return_value = True
    fence = ExecutionDecisionFence(redis)
    decisions = (
        ExecutionDecision(10, 41, 7, "BTC-USD", "ONE_MINUTE", 1_784_067_000, "base_order"),
        ExecutionDecision(11, 41, 7, "BTC-USD", "ONE_MINUTE", 1_784_067_000, "base_order"),
        ExecutionDecision(10, 41, 8, "BTC-USD", "ONE_MINUTE", 1_784_067_000, "base_order"),
    )

    for index, decision in enumerate(decisions):
        assert await fence.claim(decision, token=f"worker-{index}") is True

    keys = [item.args[0] for item in redis.set.await_args_list]
    assert len(set(keys)) == 3
    assert "{account:10}" in keys[0] and ":user:7:" in keys[0]
    assert "{account:11}" in keys[1] and ":user:7:" in keys[1]
    assert "{account:10}" in keys[2] and ":user:8:" in keys[2]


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
