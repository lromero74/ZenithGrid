"""Finalizer pass sizing: a large mixed backlog drains in bounded passes.

T-native-mirror prerequisite (1), deferred at v3.62.7 enable-time
(docs/HANDOFF.md "finalizer pass sizing/3.49M fix DEFERRED"): with
STREAM_NATIVE_CANONICAL on, slow-native closes must not starve behind the
one-minute backlog. The per-pass budget (CANONICAL_CLOSE_REQUESTS_PER_PASS)
is shared: natives are capped at half, and one-minute ends must leave that
half untouched while native ends wait. Failing = native backlog never
drains under continuous one-minute arrivals, or pass count unbounded.
"""

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

from app.market_stream.close_finalizer import (
    CANONICAL_CLOSE_REQUESTS_PER_PASS,
    CanonicalCloseFinalizer,
)
from app.market_stream.gap_repair import RequirementBackfillResult
from app.market_stream.models import ClosedCandle
from app.utils.candle_utils import TIMEFRAME_MAP

T0 = datetime(2026, 10, 4, 0, 0, tzinfo=timezone.utc)
PRODUCTS = tuple(f"P{i:02d}-USD" for i in range(20))


def _candle(product_id, timeframe, start, close="100"):
    value = Decimal(close)
    return ClosedCandle(
        product_id=product_id, timeframe=timeframe, start=start, open=value,
        high=value, low=value, close=value, volume=Decimal(1), trade_count=1,
    )


def _page_backfill(calls):
    """Faithful bounded backfill: one request per series key, capped per call.

    Completes every served key over its required window (so intermediate
    pending minutes pop, like the real page cache); keys beyond the call's
    request_limit come back capacity-deferred for a later pass.
    """
    backfill = SimpleNamespace(max_requests_per_run=100)

    async def _run(requirements, *, end, request_limit=None, **kwargs):
        calls.append((dict(requirements), end, request_limit))
        limit = len(requirements) if request_limit is None else request_limit
        completed, deferred = {}, []
        served = sorted(requirements)[:limit]
        for key in sorted(requirements)[len(served):]:
            deferred.append(key)
        for product_id, timeframe in served:
            interval = TIMEFRAME_MAP[timeframe]
            count = requirements[(product_id, timeframe)]
            completed[(product_id, timeframe)] = tuple(
                _candle(product_id, timeframe, end - interval * index)
                for index in range(1, count + 1)
            )
        return RequirementBackfillResult(
            completed=completed, deferred=tuple(deferred), errors={},
            request_count=len(served),
        )

    backfill.backfill_requirements = _run
    return backfill


def _make_finalizer(calls):
    return CanonicalCloseFinalizer(
        _page_backfill(calls),
        settle_delay_seconds=120,
        retry_delay_seconds=5,
        max_requests_per_minute=48,
        native_canonical_enabled=True,
    )


def _queue_backlog(finalizer, *, one_minute_windows, native_closes):
    queued_at = T0 - timedelta(days=2)
    for product_id in PRODUCTS:
        base = int(queued_at.timestamp() // 60) * 60
        finalizer.queue_canonical_closes(
            tuple(
                _candle(product_id, "ONE_MINUTE", base - 60 * index)
                for index in range(one_minute_windows)
            ),
            queued_at=queued_at,
        )
    # Queue consecutive PAST windows per series: each call files the last
    # closed window relative to its own now, so walk now forward from a past
    # base (reset per series) and leave every ready_at before the passes.
    base = T0 - timedelta(days=2)
    for product_id, timeframe, windows in native_closes:
        interval = TIMEFRAME_MAP[timeframe]
        now = base
        for _ in range(windows):
            now += timedelta(seconds=interval)
            finalizer.queue_native_closes({(product_id, timeframe): None}, now=now)


def _telemetry(finalizer, now):
    return finalizer.finalization_telemetry(now=now)


async def _drain(finalizer, *, now, max_passes, arrival=None):
    """Run passes on fresh minute windows; arrival() queues live 1m traffic."""
    first_native_pass = None
    passes = 0
    while passes < max_passes:
        now += timedelta(seconds=61)
        if arrival is not None:
            arrival(now)
        result = await finalizer.finalize_ready_candles(now=now)
        passes += 1
        if first_native_pass is None and any(
            candle.timeframe != "ONE_MINUTE" for candle in result.finalized
        ):
            first_native_pass = passes
        tele = _telemetry(finalizer, now)
        if tele["pending"] == 0:
            break
    return passes, first_native_pass, tele


def test_mixed_backlog_drains_with_natives_served_early():
    calls = []
    finalizer = _make_finalizer(calls)
    _queue_backlog(
        finalizer, one_minute_windows=600,
        native_closes=[(p, "FIVE_MINUTE", 48) for p in PRODUCTS]
        + [(p, "ONE_HOUR", 10) for p in PRODUCTS],
    )
    now = T0 + timedelta(hours=1)

    passes, first_native_pass, tele = asyncio.run(
        _drain(finalizer, now=now, max_passes=60))

    assert tele["pending"] == 0, f"backlog never drains: {tele}"
    # 600 1m minutes x 20 products need ~40 series-ends of work; at the full
    # 24-request pass budget that is a handful of passes, not dozens.
    assert passes <= 12, f"pass count unbounded: {passes} passes"
    # Natives share the very first pass instead of waiting behind the whole
    # one-minute backlog (the reservation leaves half of every pass for
    # pending native ends).
    assert first_native_pass == 1, (
        f"natives starved behind 1m backlog: first native pass={first_native_pass}")


async def test_native_backlog_drains_under_continuous_one_minute_arrivals():
    # A wider universe than PRODUCTS so live one-minute arrivals alone (one
    # new key per product per pass) fill the whole 24-request pass budget —
    # the production shape when the universe outgrows the budget.
    wide = tuple(f"W{i:03d}-USD" for i in range(60))
    calls = []
    finalizer = _make_finalizer(calls)
    queued_at = T0 - timedelta(days=2)
    base = int(queued_at.timestamp() // 60) * 60
    finalizer.queue_canonical_closes(
        tuple(
            _candle(p, "ONE_MINUTE", base - 60 * index)
            for p in wide for index in range(60)
        ),
        queued_at=queued_at,
    )
    native_specs = [(p, "FIVE_MINUTE", 12) for p in wide[:20]] + [(p, "ONE_HOUR", 4) for p in wide[:20]]
    base_native = T0 - timedelta(days=2)
    for product_id, timeframe, windows in native_specs:
        interval = TIMEFRAME_MAP[timeframe]
        now = base_native
        for _ in range(windows):
            now += timedelta(seconds=interval)
            finalizer.queue_native_closes({(product_id, timeframe): None}, now=now)
    now = T0 + timedelta(hours=1)
    minute = [int(now.timestamp() // 60) * 60]
    one_minute_finalized_every_pass = True

    def arrive(at):
        minute[0] += 60
        finalizer.queue_canonical_closes(
            tuple(_candle(p, "ONE_MINUTE", minute[0] - 60) for p in wide),
            queued_at=at,
        )

    passes = 0
    first_native_pass = None
    while passes < 40:
        now += timedelta(seconds=61)
        arrive(now)
        result = await finalizer.finalize_ready_candles(now=now)
        passes += 1
        if not any(candle.timeframe == "ONE_MINUTE" for candle in result.finalized):
            one_minute_finalized_every_pass = False
        if first_native_pass is None and any(
            candle.timeframe != "ONE_MINUTE" for candle in result.finalized
        ):
            first_native_pass = passes
    native_pending = sum(
        1 for key in finalizer._pending if key[1] != "ONE_MINUTE")

    assert native_pending == 0, (
        f"native backlog never drains under live 1m traffic: {native_pending} left after {passes} passes")
    assert first_native_pass is not None and first_native_pass <= 4, (
        f"natives starved behind live 1m traffic: first native pass={first_native_pass}")
    # The reservation must not invert the starvation: 1m still finalizes.
    assert one_minute_finalized_every_pass, "one-minute closes starved by the native reservation"


def test_one_minute_only_backlog_keeps_full_pass_budget():
    calls = []
    finalizer = _make_finalizer(calls)
    _queue_backlog(finalizer, one_minute_windows=600, native_closes=[])
    now = T0 + timedelta(hours=1)

    passes, _, tele = asyncio.run(_drain(finalizer, now=now, max_passes=60))

    assert tele["pending"] == 0
    # No native ends pending: one-minute ends may spend the whole pass, so a
    # pure 1m backlog drains at the same rate as before the reservation.
    first_pass_limit = calls[0][2]
    assert first_pass_limit == CANONICAL_CLOSE_REQUESTS_PER_PASS, (
        f"1m-only pass budget shrank: {first_pass_limit}")
    assert passes <= 6, f"1m-only drain regressed: {passes} passes"
