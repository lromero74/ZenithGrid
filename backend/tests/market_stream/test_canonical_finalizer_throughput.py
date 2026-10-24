"""Canonical finalizer throughput: REST fetch must not idle behind publication."""

import asyncio
from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.market_stream.close_finalizer import (
    CanonicalCloseFinalization,
    merge_canonical_finalizations,
)
from app.market_stream.config import StreamMarketDataConfig
from app.market_stream.models import ClosedCandle
from app.market_stream.supervisor import CoinbaseStreamSupervisor

T0 = datetime(2026, 10, 3, 16, 0, tzinfo=timezone.utc)


def _candle(product="BTC-USD", start=60, close="1"):
    value = Decimal(close)
    return ClosedCandle(
        product_id=product, timeframe="ONE_MINUTE", start=start, open=value, high=value,
        low=value, close=value, volume=Decimal(1), trade_count=1,
    )


def test_merge_keeps_every_candle_and_the_latest_pass_for_duplicates():
    first = _candle(start=60, close="1")
    second = _candle(product="ETH-USD", start=60)
    newer = _candle(start=60, close="2")
    a = CanonicalCloseFinalization((first, second), ((first, first),), (("A", "ONE_MINUTE", 1),), ())
    b = CanonicalCloseFinalization((newer,), (), (), (("B", "ONE_MINUTE", 2),))

    merged = merge_canonical_finalizations([a, b])

    assert {(c.product_id, c.close) for c in merged.finalized} == {
        ("BTC-USD", Decimal(2)), ("ETH-USD", Decimal(1))}
    assert merged.comparisons == ((first, first),)
    assert merged.deferred == (("A", "ONE_MINUTE", 1),)
    assert merged.skipped == (("B", "ONE_MINUTE", 2),)


def test_merge_of_nothing_is_empty():
    merged = merge_canonical_finalizations([])
    assert (merged.finalized, merged.comparisons, merged.deferred, merged.skipped) == ((), (), (), ())


@pytest.mark.asyncio
async def test_slow_publication_does_not_gate_the_next_rest_fetch_pass():
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True), redis=AsyncMock(),
        candle_pipeline=AsyncMock(), sleep=lambda _s: asyncio.sleep(0.001),
    )
    fetched, published = [], []

    async def fetch(*, now):
        candle = _candle(start=60 * (len(fetched) + 1))
        fetched.append(candle)
        return CanonicalCloseFinalization((candle,), (), (), ())

    async def publish(result, *, now):
        await asyncio.sleep(0.2)
        published.extend(result.finalized)

    supervisor._fetch_canonical_closes = fetch
    supervisor._publish_canonical_closes = publish
    task = asyncio.create_task(supervisor._run_canonical_close_finalizer())
    await asyncio.sleep(0.5)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)

    # Serial fetch->publish would manage at most ~3 passes in 0.5s.
    assert len(fetched) > 20
    # Passes queued behind a publication are merged into the next one, never dropped.
    assert 0 < len(published) <= len(fetched)
    assert len({c.start for c in published}) == len(published)


@pytest.mark.asyncio
async def test_canonical_finalizer_poll_interval_remains_one_tenth_second():
    intervals = []
    waiting = asyncio.Event()

    async def sleep(interval):
        intervals.append(interval)
        waiting.set()
        await asyncio.Future()

    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True), redis=AsyncMock(),
        candle_pipeline=AsyncMock(), sleep=sleep,
    )
    task = asyncio.create_task(supervisor._run_canonical_close_finalizer())
    await waiting.wait()
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)

    assert intervals == [0.1]


@pytest.mark.asyncio
async def test_publication_failure_does_not_stop_fetching():
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True), redis=AsyncMock(),
        candle_pipeline=AsyncMock(), sleep=lambda _s: asyncio.sleep(0.001),
    )
    calls = {"fetch": 0, "publish": 0}

    async def fetch(*, now):
        calls["fetch"] += 1
        return CanonicalCloseFinalization((_candle(),), (), (), ())

    async def publish(result, *, now):
        calls["publish"] += 1
        raise RuntimeError("boom")

    supervisor._fetch_canonical_closes = fetch
    supervisor._publish_canonical_closes = publish
    task = asyncio.create_task(supervisor._run_canonical_close_finalizer())
    await asyncio.sleep(0.1)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)

    assert calls["publish"] >= 2 and calls["fetch"] >= calls["publish"]


def test_supervisor_fetch_stage_returns_none_without_a_finalizer():
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True), redis=AsyncMock(), candle_pipeline=MagicMock(),
    )
    supervisor.canonical_close_finalizer = None
    assert asyncio.run(supervisor._fetch_canonical_closes(now=T0)) is None
