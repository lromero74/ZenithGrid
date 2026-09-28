"""Regression coverage for the capture_closes CPU-saturation incident.

Prod symptom (2026-09-27): stream evaluation stopped completing for hours
because ``capture_closes`` -> ``_snapshot_for_subscription`` ->
``pipeline.snapshot_as_of`` -> ``CandleStore.get_history`` rescanned each
product's *entire* retained history (up to ~1,460 candles) and rebuilt an
identical snapshot separately for every subscription on that product, with no
yield point — at ~1,990 subscriptions over ~500 products this exceeded a
minute of CPU per minute of candles and starved the event loop.

This module proves, at a size shaped like production, that:
  * ``capture_closes`` builds one snapshot per distinct (product,
    requirements, as-of end) and shares it across subscriptions, instead of
    recomputing an identical snapshot per subscription.
  * ``CandleStore`` never copies/filters a whole retained history to serve a
    lookback window — it bisects for the tail slice it actually needs.
  * ``capture_closes`` yields to the event loop periodically instead of
    monopolizing it for an entire close batch.
  * The optimized slice (``CandleStore.window_ending_before``) returns
    exactly the same candles as the naive full-history filter it replaced,
    across gappy, synthetic, short, and boundary histories.
"""

import asyncio
from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest

from app.market_stream.candle_store import CandleStore
from app.market_stream.evaluation_coordinator import ShadowEvaluationCoordinator
from app.market_stream.models import ClosedCandle, contiguous_candle_suffix
from app.market_stream.pipeline import StreamCandlePipeline
from app.market_stream.subscriptions import BotStreamSubscription, StreamSubscriptionIndex
from app.utils.candle_utils import TIMEFRAME_MAP


NOW = datetime(2026, 9, 27, 12, 0, tzinfo=timezone.utc)
ONE_MINUTE_LOOKBACK = 1_440
FIVE_MINUTE_LOOKBACK = 288
PRODUCT_COUNT = 200
SUBSCRIPTIONS_PER_PRODUCT = 4  # -> 800 subscriptions, prod-scale ratio (~4x products)


def _make_candle(product_id: str, timeframe: str, start: int) -> ClosedCandle:
    return ClosedCandle(
        product_id=product_id,
        timeframe=timeframe,
        start=start,
        open=Decimal("100"),
        high=Decimal("101"),
        low=Decimal("99"),
        close=Decimal("100.5"),
        volume=Decimal("1"),
        trade_count=1,
    )


def _seed_product_history(pipeline: StreamCandlePipeline, product_id: str) -> int:
    """Fill ONE_MINUTE and FIVE_MINUTE history to prod-scale depth; return as_of_end."""
    one_minute_interval = TIMEFRAME_MAP["ONE_MINUTE"]
    five_minute_interval = TIMEFRAME_MAP["FIVE_MINUTE"]
    latest_one_minute_start = 10_000_000 * one_minute_interval
    for i in range(ONE_MINUTE_LOOKBACK):
        start = latest_one_minute_start - (ONE_MINUTE_LOOKBACK - 1 - i) * one_minute_interval
        pipeline.store.append(_make_candle(product_id, "ONE_MINUTE", start), recorded_at=NOW)
    as_of_end = latest_one_minute_start + one_minute_interval
    latest_five_minute_start = ((as_of_end // five_minute_interval) * five_minute_interval) - five_minute_interval
    for i in range(FIVE_MINUTE_LOOKBACK):
        start = latest_five_minute_start - (FIVE_MINUTE_LOOKBACK - 1 - i) * five_minute_interval
        pipeline.store.append(_make_candle(product_id, "FIVE_MINUTE", start), recorded_at=NOW)
    return as_of_end


def _build_prod_scale_pipeline_and_index():
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    subscriptions = []
    as_of_end = None
    requirements: dict[tuple[str, str], int] = {}
    for product_index in range(PRODUCT_COUNT):
        product_id = f"COIN{product_index}-USD"
        requirements[(product_id, "ONE_MINUTE")] = ONE_MINUTE_LOOKBACK
        requirements[(product_id, "FIVE_MINUTE")] = FIVE_MINUTE_LOOKBACK
        for bot_offset in range(SUBSCRIPTIONS_PER_PRODUCT):
            bot_id = product_index * SUBSCRIPTIONS_PER_PRODUCT + bot_offset + 1
            subscriptions.append(BotStreamSubscription(
                bot_id=bot_id,
                account_id=bot_id,
                category_user_id=1,
                strategy_type="indicator_based",
                requirements=(
                    (product_id, "ONE_MINUTE", ONE_MINUTE_LOOKBACK),
                    (product_id, "FIVE_MINUTE", FIVE_MINUTE_LOOKBACK),
                ),
                open_position_product_ids=(),
            ))
    index = StreamSubscriptionIndex(tuple(subscriptions))
    pipeline.configure_requirements(index.requirements)
    for product_index in range(PRODUCT_COUNT):
        product_id = f"COIN{product_index}-USD"
        as_of_end = _seed_product_history(pipeline, product_id)
    return pipeline, index, subscriptions, as_of_end


def _closing_candles(as_of_end: int) -> tuple[ClosedCandle, ...]:
    """The freshly-closed one-minute candle for each product, at as_of_end."""
    start = as_of_end - TIMEFRAME_MAP["ONE_MINUTE"]
    return tuple(
        _make_candle(f"COIN{product_index}-USD", "ONE_MINUTE", start)
        for product_index in range(PRODUCT_COUNT)
    )


class FakeJournal:
    def __init__(self):
        self.pending = {}

    async def reserve_many(self, works):
        from app.market_stream.shadow_work_journal import ShadowReserveResult
        reserved = 0
        for work in works:
            records = self.pending.setdefault(work.route.account_id, {})
            if work.work_field not in records:
                records[work.work_field] = work
                reserved += 1
        return ShadowReserveResult(reserved, ())

    async def acknowledge(self, work):
        records = self.pending.get(work.route.account_id, {})
        removed = records.pop(work.work_field, None) is not None
        if not records:
            self.pending.pop(work.route.account_id, None)
        return removed

    async def load_account(self, account_id):
        return tuple(self.pending.get(account_id, {}).values())

    async def pending_account_ids(self):
        return tuple(sorted(self.pending))


class FakeStateStore:
    pending_lease_ms = 30_000

    async def claim_route(self, route, candle_start, *, token=None):
        from app.market_stream.shadow_state import ShadowClaim
        return ShadowClaim(route, candle_start, token)

    async def commit_result(self, claim, result):
        return True

    async def load_previous_indicators(self, _route):
        return None

    async def load_committed_result(self, route, candle_start):
        return None

    async def release_claim(self, _claim):
        return True


async def _handler(work):
    from app.market_stream.shadow_state import ShadowEvaluationResult
    return ShadowEvaluationResult(
        route=work.shadow_route,
        candle_start=work.trigger_start,
        status="evaluated",
        action="hold",
        reason="conditions_not_met",
        evaluated_at=NOW,
    )


@pytest.mark.asyncio
async def test_capture_closes_shares_one_snapshot_per_product_not_per_subscription():
    """Sharing must cut CandleStore reads from O(subscriptions) to O(products).

    Fails on the pre-fix code: every subscription independently rescanned its
    product's full history via ``get_history`` inside ``snapshot_as_of``, so
    the read count equaled the subscription count, not the product count.
    """
    pipeline, index, subscriptions, as_of_end = _build_prod_scale_pipeline_and_index()
    coordinator = ShadowEvaluationCoordinator(
        index, pipeline, FakeJournal(), FakeStateStore(), _handler,
    )
    await coordinator.start()
    try:
        read_calls = 0
        original_window = CandleStore.window_ending_before

        def _counting_window(self, *args, **kwargs):
            nonlocal read_calls
            read_calls += 1
            return original_window(self, *args, **kwargs)

        CandleStore.window_ending_before = _counting_window
        try:
            report = await coordinator.capture_closes(_closing_candles(as_of_end))
        finally:
            CandleStore.window_ending_before = original_window

        assert report.reserved == len(subscriptions)
        # One ONE_MINUTE + one FIVE_MINUTE slice per distinct product, never
        # once per subscription (subscriptions outnumber products 4:1 here).
        assert read_calls == PRODUCT_COUNT * 2
        await coordinator.scheduler.join()
    finally:
        await coordinator.stop()


@pytest.mark.asyncio
async def test_capture_closes_yields_to_the_event_loop_periodically(monkeypatch):
    """A large batch must not monopolize the loop for its full duration."""
    pipeline, index, _subscriptions, as_of_end = _build_prod_scale_pipeline_and_index()
    coordinator = ShadowEvaluationCoordinator(
        index, pipeline, FakeJournal(), FakeStateStore(), _handler,
    )
    await coordinator.start()
    try:
        sleep_calls = 0
        real_sleep = asyncio.sleep

        async def _counting_sleep(delay, *args, **kwargs):
            nonlocal sleep_calls
            if delay == 0:
                sleep_calls += 1
                return
            await real_sleep(delay, *args, **kwargs)

        monkeypatch.setattr("app.market_stream.evaluation_coordinator.asyncio.sleep", _counting_sleep)

        await coordinator.capture_closes(_closing_candles(as_of_end))

        # PRODUCT_COUNT * SUBSCRIPTIONS_PER_PRODUCT = 800 evaluations; with a
        # yield every 250, expect at least 3 explicit yields.
        assert sleep_calls >= 3
        await coordinator.scheduler.join()
    finally:
        await coordinator.stop()


@pytest.mark.asyncio
async def test_capture_prod_scale_batch_completes_within_a_generous_ceiling():
    """Wall-clock backstop: a prod-sized batch must not take anywhere near a
    minute of CPU for a minute of candles (the original incident's signature).
    """
    pipeline, index, subscriptions, as_of_end = _build_prod_scale_pipeline_and_index()
    coordinator = ShadowEvaluationCoordinator(
        index, pipeline, FakeJournal(), FakeStateStore(), _handler,
    )
    await coordinator.start()
    try:
        started = asyncio.get_event_loop().time()
        report = await coordinator.capture_closes(_closing_candles(as_of_end))
        elapsed = asyncio.get_event_loop().time() - started

        assert report.reserved == len(subscriptions)
        assert elapsed < 5.0
        await coordinator.scheduler.join()
    finally:
        await coordinator.stop()


# --- Equivalence: optimized bisect slice vs. the naive full-history filter ---

def _naive_slice(store: CandleStore, product_id: str, timeframe: str, *, as_of_end: int, lookback: int):
    """The exact computation snapshot_as_of used before the fix."""
    interval = TIMEFRAME_MAP[timeframe]
    history = tuple(
        candle
        for candle in store.get_history(product_id, timeframe)
        if candle.start + interval <= as_of_end
    )
    return contiguous_candle_suffix(history[-lookback:])


def _optimized_slice(store: CandleStore, product_id: str, timeframe: str, *, as_of_end: int, lookback: int):
    interval = TIMEFRAME_MAP[timeframe]
    return contiguous_candle_suffix(
        store.window_ending_before(product_id, timeframe, before=as_of_end - interval + 1, limit=lookback)
    )


@pytest.mark.parametrize("as_of_end,lookback", [
    (600, 10),      # as-of end at the tail of a contiguous history
    (360, 10),      # as-of end before the tail (mid-history)
    (600, 3),       # lookback much shorter than stored history
    (600, 500),     # lookback exceeds stored history length
    (60, 10),       # as-of end at the very first bucket
])
def test_optimized_slice_matches_naive_full_history_filter_on_contiguous_history(as_of_end, lookback):
    store = CandleStore(max_history_candles=2_000)
    store.set_requirement("BTC-USD", "ONE_MINUTE", 500)
    for i in range(10):
        store.append(_make_candle("BTC-USD", "ONE_MINUTE", (i + 1) * 60), recorded_at=NOW)

    assert _optimized_slice(store, "BTC-USD", "ONE_MINUTE", as_of_end=as_of_end, lookback=lookback) == (
        _naive_slice(store, "BTC-USD", "ONE_MINUTE", as_of_end=as_of_end, lookback=lookback)
    )


def test_optimized_slice_matches_naive_filter_across_a_gap():
    store = CandleStore(max_history_candles=2_000)
    store.set_requirement("BTC-USD", "ONE_MINUTE", 500)
    for start in (60, 120, 180, 480, 540, 600):  # gap between 180 and 480
        store.append(_make_candle("BTC-USD", "ONE_MINUTE", start), recorded_at=NOW)

    for as_of_end, lookback in ((660, 10), (240, 10), (660, 2)):
        assert _optimized_slice(store, "BTC-USD", "ONE_MINUTE", as_of_end=as_of_end, lookback=lookback) == (
            _naive_slice(store, "BTC-USD", "ONE_MINUTE", as_of_end=as_of_end, lookback=lookback)
        )


def test_optimized_slice_matches_naive_filter_with_synthetic_candles():
    store = CandleStore(max_history_candles=2_000)
    store.set_requirement("BTC-USD", "ONE_MINUTE", 500)
    for start in (60, 120, 180):
        store.append(_make_candle("BTC-USD", "ONE_MINUTE", start), recorded_at=NOW)
    store.append(
        ClosedCandle(**{**_make_candle("BTC-USD", "ONE_MINUTE", 240).__dict__, "_synthetic": True}),
        recorded_at=NOW,
    )
    store.append(_make_candle("BTC-USD", "ONE_MINUTE", 300), recorded_at=NOW)

    for as_of_end, lookback in ((360, 10), (300, 3), (240, 4)):
        assert _optimized_slice(store, "BTC-USD", "ONE_MINUTE", as_of_end=as_of_end, lookback=lookback) == (
            _naive_slice(store, "BTC-USD", "ONE_MINUTE", as_of_end=as_of_end, lookback=lookback)
        )


def test_optimized_slice_matches_naive_filter_on_empty_and_single_candle_history():
    store = CandleStore(max_history_candles=2_000)
    store.set_requirement("BTC-USD", "ONE_MINUTE", 500)

    assert _optimized_slice(store, "BTC-USD", "ONE_MINUTE", as_of_end=600, lookback=10) == ()
    assert _optimized_slice(store, "BTC-USD", "ONE_MINUTE", as_of_end=600, lookback=10) == (
        _naive_slice(store, "BTC-USD", "ONE_MINUTE", as_of_end=600, lookback=10)
    )

    store.append(_make_candle("BTC-USD", "ONE_MINUTE", 60), recorded_at=NOW)
    for as_of_end, lookback in ((120, 5), (60, 5)):
        assert _optimized_slice(store, "BTC-USD", "ONE_MINUTE", as_of_end=as_of_end, lookback=lookback) == (
            _naive_slice(store, "BTC-USD", "ONE_MINUTE", as_of_end=as_of_end, lookback=lookback)
        )
