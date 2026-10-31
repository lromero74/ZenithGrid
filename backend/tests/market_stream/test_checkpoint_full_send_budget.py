import time
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.market_stream import checkpoint as checkpoint_module
from app.market_stream import checkpoint_planner
from app.market_stream.checkpoint import (
    CandleCheckpointStore,
    CheckpointBatchError,
)
from app.market_stream.checkpoint_writer import CheckpointFullSendBudget
from app.market_stream.models import ClosedCandle


def _candle(product_id: str, start: int = 1783857600) -> ClosedCandle:
    return ClosedCandle(
        product_id=product_id,
        timeframe="ONE_MINUTE",
        start=start,
        open=Decimal("1"),
        high=Decimal("1"),
        low=Decimal("1"),
        close=Decimal("1"),
        volume=Decimal("0"),
        trade_count=0,
    )


def test_full_send_budget_allows_one_oversized_send_then_caps_cumulative_bytes():
    budget = CheckpointFullSendBudget(max_bytes=100)

    assert budget.try_consume(150)
    assert budget.used_bytes == 150
    assert not budget.try_consume(1)


@pytest.mark.asyncio
async def test_trusted_flush_defers_over_budget_full_send_but_keeps_later_incremental(monkeypatch):
    monkeypatch.setattr(checkpoint_module, "incremental_enabled", lambda: True)
    planned = {
        ("FIRST-USD", "ONE_MINUTE"): {
            "kind": "forced", "series": ("FIRST-USD", "ONE_MINUTE"), "wire_bytes": 60,
        },
        ("DEFER-USD", "ONE_MINUTE"): {
            "kind": "diverted", "series": ("DEFER-USD", "ONE_MINUTE"), "wire_bytes": 60,
        },
        ("INCR-USD", "ONE_MINUTE"): {
            "kind": "incr", "series": ("INCR-USD", "ONE_MINUTE"), "wire_bytes": 10,
            "shape": 1, "slice_starts": [], "candle_start": 1783857600, "new_hash": "hash",
            "payload": "payload",
        },
    }
    monkeypatch.setattr(
        checkpoint_planner,
        "plan_checkpoint_op",
        lambda _owner, candle, *_args, **_kwargs: planned[(candle.product_id, candle.timeframe)],
    )
    store = CandleCheckpointStore(MagicMock())
    store._op_bytes = lambda op: op["wire_bytes"]
    executed = []

    async def execute(batch, _deadline, _remaining_count):
        executed.extend(op["series"] for op in batch)
        return [1] * len(batch)

    store._execute_batch = execute
    store._heal_batch = AsyncMock()
    candles = tuple(_candle(name) for name in ("FIRST-USD", "DEFER-USD", "INCR-USD"))
    trusted_store = MagicMock()

    with pytest.raises(CheckpointBatchError) as error:
        await store._save_checkpoints_from_store(
            candles,
            trusted_store,
            full_send_budget=CheckpointFullSendBudget(max_bytes=100),
        )

    assert executed == [
        ("FIRST-USD", "ONE_MINUTE"),
        ("INCR-USD", "ONE_MINUTE"),
    ]
    assert error.value.failed_series == (("DEFER-USD", "ONE_MINUTE"),)
    assert error.value.budget_deferred is True
    store._heal_batch.assert_awaited_once()
    telemetry = store.incremental_telemetry()
    assert telemetry["full_deferred"] == 1
    assert telemetry["full_deferred_bytes"] == 60


@pytest.mark.asyncio
async def test_pipeline_shares_full_send_budget_across_checkpoint_chunks():
    from app.market_stream.pipeline import StreamCandlePipeline

    pipeline = StreamCandlePipeline(redis=MagicMock(), checkpoint_store=MagicMock())
    decisions = []

    async def save_chunk(chunk, budget):
        decisions.append(budget.try_consume(700_000))
        if len(decisions) == 1:
            return (chunk[0],), True
        return (), False

    pipeline._save_checkpoint_chunk = save_chunk
    candles = tuple(_candle(f"ASSET-{index}-USD") for index in range(11))

    assert await pipeline._save_checkpoints(candles) == (candles[0],)
    assert decisions == [True, False]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["budget", "redis", "heal"])
async def test_forced_reconciliation_remains_due_when_deferred_or_redis_fails(monkeypatch, failure):
    monkeypatch.setattr(checkpoint_module, "incremental_enabled", lambda: True)
    series = ("FORCED-USD", "ONE_MINUTE")
    store = CandleCheckpointStore(MagicMock())
    store._op_bytes = lambda _op: 60
    forced_op = {
        "kind": "forced", "series": series, "wire_bytes": 60,
    }

    def plan(*_args, **_kwargs):
        # `_forced_due` has consumed this cadence while planning the op.
        store._forced_next[series] = time.monotonic() + 600
        return forced_op

    monkeypatch.setattr(checkpoint_planner, "plan_checkpoint_op", plan)
    store._heal_batch = AsyncMock()
    if failure == "redis":
        async def fail_execute(*_args):
            raise CheckpointBatchError("Redis unavailable", failed_count=1)
        store._execute_batch = fail_execute
        budget = CheckpointFullSendBudget(max_bytes=100)
    elif failure == "heal":
        store._execute_batch = AsyncMock(return_value=[1])
        store._heal_batch.side_effect = CheckpointBatchError("Redis heal unavailable", failed_count=1)
        budget = CheckpointFullSendBudget(max_bytes=100)
    else:
        store._execute_batch = AsyncMock(return_value=[])
        budget = CheckpointFullSendBudget(max_bytes=1)
        assert budget.try_consume(1)

    with pytest.raises(CheckpointBatchError):
        await store._save_checkpoints_from_store(
            (_candle("FORCED-USD"),), MagicMock(), full_send_budget=budget,
        )

    assert store._forced_next[series] <= time.monotonic()


@pytest.mark.asyncio
async def test_forced_heal_cap_does_not_consume_overflow_due_series(monkeypatch):
    monkeypatch.setattr(checkpoint_module, "incremental_enabled", lambda: True)
    store = CandleCheckpointStore(MagicMock())
    series_list = tuple((f"CAP-{index}-USD", "ONE_MINUTE") for index in range(101))
    store.set_history_capacities(dict.fromkeys(series_list, 2))
    current_candles = tuple(_candle(product_id, 1783857660) for product_id, _ in series_list)
    histories = {
        series: (_candle(series[0], 1783857600), candle)
        for series, candle in zip(series_list, current_candles)
    }
    store._forced_next = dict.fromkeys(series_list, 0.0)
    attempted = []

    async def execute(batch, _deadline, _remaining_count):
        attempted.extend((op["series"], op["kind"]) for op in batch)
        return [1] * len(batch)

    store._execute_batch = execute
    store._heal_batch = AsyncMock()

    await store._save_checkpoint_history_batch(current_candles, histories=histories)

    overflow = series_list[-1]
    assert sum(kind == "forced" for _series, kind in attempted) == 100
    assert store._forced_next[overflow] <= time.monotonic()

    attempted.clear()
    await store._save_checkpoint_history_batch(
        (current_candles[-1],), histories={overflow: histories[overflow]},
    )
    assert attempted == [(overflow, "forced")]
