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
import random
from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest

import app.market_stream.models as stream_models
from app.market_stream.candle_store import CandleStore
from app.market_stream.evaluation_coordinator import ShadowEvaluationCoordinator
from app.market_stream.models import AsOfCandleSnapshot, ClosedCandle, TradeEvent, contiguous_candle_suffix
from app.market_stream.pipeline import StreamCandlePipeline
from app.market_stream.subscriptions import BotStreamSubscription, StreamSubscriptionIndex
from app.utils.candle_utils import TIMEFRAME_MAP


NOW = datetime(2026, 9, 27, 12, 0, tzinfo=timezone.utc)
ONE_MINUTE_LOOKBACK = 1_440
FIVE_MINUTE_LOOKBACK = 288
PRODUCT_COUNT = 200
SUBSCRIPTIONS_PER_PRODUCT = 4  # -> 800 subscriptions, prod-scale ratio (~4x products)

# Real-shape scale: ~500 products, ~2,000 subscriptions, varied lookbacks per
# timeframe (20-200) across six timeframes, full per-timeframe histories.
VARIED_TIMEFRAMES = (
    "ONE_MINUTE", "FIVE_MINUTE", "FIFTEEN_MINUTE", "ONE_HOUR", "FOUR_HOUR", "ONE_DAY",
)
VARIED_PRODUCT_COUNT = 500
VARIED_SUBSCRIPTIONS_PER_PRODUCT = 4  # -> 2,000 subscriptions
VARIED_MIN_LOOKBACK = 20
VARIED_MAX_LOOKBACK = 200
# Comfortably above the 20-200 lookback range on every timeframe, so every
# subscription's window is a genuine slice of a real, full history rather
# than the whole thing.
VARIED_HISTORY_CANDLES = 260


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


def _build_varied_lookback_pipeline_and_index():
    """Prod-shape fixture: many products, varied per-subscription lookbacks.

    Unlike ``_build_prod_scale_pipeline_and_index`` (every subscription on a
    product wants the identical lookback, so even a naive per-subscription
    cache keyed on requirements would coincidentally hit), every subscription
    here gets its own random subset of timeframes and its own lookback
    (20-200) per timeframe — the shape that made the real per-(product,
    requirements, as-of) cache barely hit in production.
    """
    rng = random.Random(20260927)
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    subscriptions = []
    product_max_requirements: dict[tuple[str, str], int] = {}
    bot_id = 0
    for product_index in range(VARIED_PRODUCT_COUNT):
        product_id = f"COIN{product_index}-USD"
        for _bot_offset in range(VARIED_SUBSCRIPTIONS_PER_PRODUCT):
            bot_id += 1
            # Every subscription requires ONE_MINUTE (as prod bots do — the
            # fastest timeframe is always what routes a close event to a
            # subscription; see StreamSubscriptionIndex.subscriptions_for_close),
            # plus a random subset of the slower timeframes.
            other_timeframes = VARIED_TIMEFRAMES[1:]
            extra_count = rng.randint(1, len(other_timeframes))
            chosen = ["ONE_MINUTE", *rng.sample(other_timeframes, k=extra_count)]
            requirements = tuple(
                (product_id, timeframe, rng.randint(VARIED_MIN_LOOKBACK, VARIED_MAX_LOOKBACK))
                for timeframe in sorted(chosen, key=TIMEFRAME_MAP.__getitem__)
            )
            for _product_id, timeframe, lookback in requirements:
                key = (product_id, timeframe)
                product_max_requirements[key] = max(product_max_requirements.get(key, 0), lookback)
            subscriptions.append(BotStreamSubscription(
                bot_id=bot_id,
                account_id=bot_id,
                category_user_id=1,
                strategy_type="indicator_based",
                requirements=requirements,
                open_position_product_ids=(),
            ))
    index = StreamSubscriptionIndex(tuple(subscriptions))
    pipeline.configure_requirements(index.requirements)

    as_of_end = None
    for product_index in range(VARIED_PRODUCT_COUNT):
        product_id = f"COIN{product_index}-USD"
        for timeframe in VARIED_TIMEFRAMES:
            key = (product_id, timeframe)
            if key not in product_max_requirements:
                continue
            interval = TIMEFRAME_MAP[timeframe]
            # A single shared wall-clock instant, expressed per timeframe via
            # the same floor-alignment formula production uses to compute a
            # snapshot's expected latest bucket — so every timeframe's
            # freshest candle lines up with one common as_of_end below.
            anchor = 10_000_000 * TIMEFRAME_MAP["ONE_MINUTE"]
            latest_start = ((anchor // interval) * interval) - interval
            for i in range(VARIED_HISTORY_CANDLES):
                start = latest_start - (VARIED_HISTORY_CANDLES - 1 - i) * interval
                pipeline.store.append(_make_candle(product_id, timeframe, start), recorded_at=NOW)
            if timeframe == "ONE_MINUTE":
                as_of_end = latest_start + interval
    return pipeline, index, subscriptions, as_of_end


def _varied_closing_candles(as_of_end: int) -> tuple[ClosedCandle, ...]:
    start = as_of_end - TIMEFRAME_MAP["ONE_MINUTE"]
    return tuple(
        _make_candle(f"COIN{product_index}-USD", "ONE_MINUTE", start)
        for product_index in range(VARIED_PRODUCT_COUNT)
    )


@pytest.mark.asyncio
async def test_capture_closes_prod_shape_shares_work_by_product_not_subscription():
    """Real prod shape: varied per-subscription lookbacks must still share
    store reads and candle/snapshot validation across a batch by (product,
    timeframe), not degrade to one read+validation per subscription.

    Fails on a naive per-(product, requirements, as-of) cache: since every
    subscription here has its own random lookback/timeframe subset, that
    cache key is different for almost every subscription, so its hit rate
    collapses and read/validation counts scale with subscription count
    again — exactly the production incident this guards against.
    """
    pipeline, index, subscriptions, as_of_end = _build_varied_lookback_pipeline_and_index()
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
            started = asyncio.get_event_loop().time()
            report = await coordinator.capture_closes(_varied_closing_candles(as_of_end))
            elapsed = asyncio.get_event_loop().time() - started
        finally:
            CandleStore.window_ending_before = original_window

        assert report.reserved == len(subscriptions)
        # One store read per distinct (product, timeframe) the batch
        # actually needs (union across all subscriptions on that product),
        # never once per subscription. There are at most
        # VARIED_PRODUCT_COUNT * len(VARIED_TIMEFRAMES) distinct series, and
        # subscription count (2,000) is far higher, so this is the work-based
        # assertion that fails on the pre-fix per-subscription cache.
        max_possible_distinct_series = VARIED_PRODUCT_COUNT * len(VARIED_TIMEFRAMES)
        assert read_calls <= max_possible_distinct_series
        # Each subscription needs 2-6 timeframes, so total per-subscription
        # store reads (the pre-fix cost, since almost no requirement tuples
        # collide) would be several times subscription count; bounding to
        # products x timeframes catches a regression back to that shape.
        assert read_calls < len(subscriptions) * 2
        # Wall-clock backstop: comfortably below a minute of CPU for a
        # minute's worth of candles at real scale.
        assert elapsed < 10.0
        await coordinator.scheduler.join()
    finally:
        await coordinator.stop()


@pytest.mark.asyncio
async def test_narrow_snapshot_matches_direct_snapshot():
    """Slicing a shared union window must be value-identical to a direct read.

    The shared-window optimization only pays off if ``narrow_snapshot`` of a
    union snapshot returns exactly what ``snapshot_as_of`` would have built
    per subscription — same series, health, blocked reasons, readiness — on
    both the healthy path and the insufficient-history path.
    """
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    product_id = "COIN0-USD"
    pipeline.configure_requirements({
        (product_id, "ONE_MINUTE"): 200,
        (product_id, "FIVE_MINUTE"): 200,
    })
    one_minute_interval = TIMEFRAME_MAP["ONE_MINUTE"]
    latest_start = 10_000_000 * one_minute_interval
    for i in range(260):
        start = latest_start - (260 - 1 - i) * one_minute_interval
        pipeline.store.append(_make_candle(product_id, "ONE_MINUTE", start), recorded_at=NOW)
    as_of_end = latest_start + one_minute_interval
    five_minute_interval = TIMEFRAME_MAP["FIVE_MINUTE"]
    latest_five_start = ((as_of_end // five_minute_interval) * five_minute_interval) - five_minute_interval
    # Short on purpose: exercises the insufficient-history path.
    for i in range(30):
        start = latest_five_start - (30 - 1 - i) * five_minute_interval
        pipeline.store.append(_make_candle(product_id, "FIVE_MINUTE", start), recorded_at=NOW)

    union = {"ONE_MINUTE": 200, "FIVE_MINUTE": 200}
    shared = await pipeline.snapshot_as_of(product_id, union, as_of_end=as_of_end)
    cases = [
        {"ONE_MINUTE": 200, "FIVE_MINUTE": 200},  # identical to the shared window
        {"ONE_MINUTE": 20},  # subset of timeframes, smaller lookback
        {"ONE_MINUTE": 50, "FIVE_MINUTE": 200},  # mixed: healthy + blocked
    ]
    for requirements in cases:
        narrowed = pipeline.narrow_snapshot(shared, requirements)
        direct = await pipeline.snapshot_as_of(product_id, requirements, as_of_end=as_of_end)
        assert narrowed.product_id == direct.product_id
        assert narrowed.as_of_end == direct.as_of_end
        assert narrowed.blocked_reasons == direct.blocked_reasons
        assert narrowed.ready == direct.ready
        assert [
            (item.timeframe, item.required_lookback, item.health, item.candles)
            for item in narrowed.series
        ] == [
            (item.timeframe, item.required_lookback, item.health, item.candles)
            for item in direct.series
        ]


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


# --- T-trader-stale: close-path CPU (ready-snapshot re-validation) ---

def _seed_ready_history(pipeline: StreamCandlePipeline, product_id: str, anchor: int) -> int:
    """Contiguous prod-depth histories on every timeframe; return the common as_of_end."""
    latest_one_minute = ((anchor // 60) * 60) - 60
    for i in range(200):
        pipeline.store.append(
            _make_candle(product_id, "ONE_MINUTE", latest_one_minute - (200 - 1 - i) * 60),
            recorded_at=NOW,
        )
    as_of_end = latest_one_minute + 60
    latest_five_minute = ((as_of_end // 300) * 300) - 300
    for i in range(100):
        pipeline.store.append(
            _make_candle(product_id, "FIVE_MINUTE", latest_five_minute - (100 - 1 - i) * 300),
            recorded_at=NOW,
        )
    return as_of_end


@pytest.mark.asyncio
async def test_snapshot_as_of_ready_path_skips_per_candle_revalidation(monkeypatch):
    """A ready group snapshot must not re-walk every candle to validate itself.

    The series were just built from the store's own validated, ordered
    history (product match and as-of boundary hold by construction of
    ``window_ending_before``), so the snapshot-level per-candle walks
    (product/boundary/contiguity over up to 1,440 one-minute candles per
    product per batch) are pure overhead. Fails while ``snapshot_as_of``
    constructs the ready path through the fully-validating constructor.
    """
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    product_id = "COIN0-USD"
    pipeline.configure_requirements({(product_id, "ONE_MINUTE"): 200, (product_id, "FIVE_MINUTE"): 100})
    anchor = int(NOW.timestamp()) // 300 * 300
    as_of_end = _seed_ready_history(pipeline, product_id, anchor)

    suffix_calls = 0
    original_suffix = stream_models.contiguous_candle_suffix

    def _counting_suffix(candles):
        nonlocal suffix_calls
        suffix_calls += 1
        return original_suffix(candles)

    # Only the models-internal reference is counted: the pipeline's own
    # window-slicing call keeps working uncounted through its own import.
    monkeypatch.setattr(stream_models, "contiguous_candle_suffix", _counting_suffix)
    snapshot = await pipeline.snapshot_as_of(
        product_id, {"ONE_MINUTE": 200, "FIVE_MINUTE": 100}, as_of_end=as_of_end,
    )
    assert snapshot.ready
    assert suffix_calls == 0
    # The trusted construction must be value-identical to full validation:
    # rebuilding through the validating constructor must accept the same
    # series and compare equal (raises if any invariant actually broke).
    assert snapshot == AsOfCandleSnapshot(
        product_id=product_id,
        as_of_end=as_of_end,
        series=snapshot.series,
        blocked_reasons=(),
        best_bid=snapshot.best_bid,
        best_ask=snapshot.best_ask,
    )


class _OnceClock:
    """Duck-typed close clock recording how often the rollup scan reads it."""

    def __init__(self, timestamp: float) -> None:
        self._timestamp = timestamp
        self.timestamp_calls = 0

    def timestamp(self) -> float:
        self.timestamp_calls += 1
        return self._timestamp


def test_rollup_scan_reads_close_clock_once_per_call():
    """The rollup sweep must not recompute clock-derived bounds per product.

    ``current_target_start`` depends only on the close clock, the timeframe
    interval, and builder delays — identical for every product — so a
    steady-state scan over P products x T targets must read the clock once,
    not P x T times. Fails while the timestamp read sits in the per-target
    loop (close_sweep runs this scan every 100ms over every product).
    """
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    product_ids = tuple(f"COIN{index}-USD" for index in range(6))
    pipeline.configure_requirements({
        **{(product_id, "ONE_MINUTE"): 60 for product_id in product_ids},
        **{(product_id, "FIVE_MINUTE"): 12 for product_id in product_ids},
    })
    anchor = int(NOW.timestamp()) // 300 * 300
    for product_id in product_ids:
        latest_one_minute = ((anchor // 60) * 60) - 60
        for i in range(60):
            pipeline.store.append(
                _make_candle(product_id, "ONE_MINUTE", latest_one_minute - (60 - 1 - i) * 60),
                recorded_at=NOW,
            )
        latest_five_minute = ((anchor // 300) * 300) - 300
        for i in range(12):
            pipeline.store.append(
                _make_candle(product_id, "FIVE_MINUTE", latest_five_minute - (12 - 1 - i) * 300),
                recorded_at=NOW,
            )
    clock = _OnceClock(float(anchor))
    published = pipeline._rollup_ready_candles(
        (),
        recorded_at=NOW,
        close_observed_at=clock,  # type: ignore[arg-type]
        product_ids=product_ids,
    )
    assert published == ()
    assert clock.timestamp_calls == 1


@pytest.mark.asyncio
async def test_close_reconciliation_looks_up_candles_without_copying_histories(monkeypatch):
    """Reconciling minute closes must bisect for the stored candle, not copy.

    The per-close ``reversed(get_history(...))`` scan copies each product's
    entire retained history (up to ~1,460 candles) for every closed candle on
    every minute boundary. Fails while the close path copies histories to
    find one candle by start.
    """
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    product_ids = tuple(f"COIN{index}-USD" for index in range(3))
    pipeline.configure_requirements({(product_id, "ONE_MINUTE"): 300 for product_id in product_ids})
    anchor = int(NOW.timestamp()) // 60 * 60
    for product_id in product_ids:
        for i in range(300):
            pipeline.store.append(
                _make_candle(product_id, "ONE_MINUTE", anchor - (300 - i) * 60),
                recorded_at=NOW,
            )
    live_trades = [
        TradeEvent(
            product_id=product_id,
            trade_id=f"live-{product_id}",
            price=Decimal("100"),
            size=Decimal("0.01"),
            side="BUY",
            event_time=datetime.fromtimestamp(anchor + 1, tz=timezone.utc),
            sequence_num=None,
        )
        for product_id in product_ids
    ]
    await pipeline.process_trades(
        live_trades,
        received_at=datetime.fromtimestamp(anchor + 2, tz=timezone.utc),
        product_ids=product_ids,
        sweep_rollups=False,
    )
    history_copies = 0
    original_get_history = pipeline.store.get_history

    def _counting_get_history(*args, **kwargs):
        nonlocal history_copies
        history_copies += 1
        return original_get_history(*args, **kwargs)

    monkeypatch.setattr(pipeline.store, "get_history", _counting_get_history)
    # The background checkpoint writer has its own history reads (a separate
    # subsystem, not the close path); silence its queueing so the count below
    # measures only the close-reconciliation lookup under test.
    monkeypatch.setattr(pipeline, "_queue_checkpoints", lambda candles: None)
    closers = [
        TradeEvent(
            product_id=product_id,
            trade_id=f"close-{product_id}",
            price=Decimal("100"),
            size=Decimal("0.01"),
            side="BUY",
            event_time=datetime.fromtimestamp(anchor + 61, tz=timezone.utc),
            sequence_num=None,
        )
        for product_id in product_ids
    ]
    published = await pipeline.process_trades(
        closers,
        received_at=datetime.fromtimestamp(anchor + 60 + 30, tz=timezone.utc),
        product_ids=product_ids,
        sweep_rollups=False,
    )
    assert len([candle for candle in published if candle.timeframe == "ONE_MINUTE"]) == len(product_ids)
    assert history_copies == 0
