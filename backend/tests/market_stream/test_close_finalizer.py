from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.market_stream.close_finalizer import (
    CANONICAL_CLOSE_CONFIRMATION_LOOKBACK,
    CANONICAL_CLOSE_PUBLICATION_GRACE_SECONDS,
    CanonicalCloseFinalizer,
)
from app.market_stream.gap_repair import BoundedCandleBackfill, RequirementBackfillResult
from app.market_stream.models import ClosedCandle


BASE_TIME = datetime(2026, 8, 9, 17, 20, tzinfo=timezone.utc)


@pytest.mark.asyncio
async def test_finalizer_preserves_authoritative_quiet_minutes_between_queued_closes():
    raw = tuple(_candle(start=start) for start in (120, 240))
    fetch = AsyncMock(return_value=[{
        "start": str(candle.start), "open": "99", "high": "101", "low": "98",
        "close": "100", "volume": "2",
    } for candle in raw])
    finalizer = CanonicalCloseFinalizer(
        BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=1, request_owner="canonical"),
        settle_delay_seconds=0,
    )
    finalizer.queue_canonical_closes(raw, queued_at=BASE_TIME)

    result = await finalizer.finalize_ready_candles(now=BASE_TIME)

    assert tuple(candle.start for candle in result.finalized) == (120, 180, 240)
    assert result.finalized[1]._synthetic
    assert result.finalized[1].volume == 0
    assert tuple(candle for candle, _reference in result.comparisons) == raw


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [300, 301])
async def test_finalizer_coalesced_windows_respect_page_boundary(count):
    candles = tuple(_candle(start=60 * index) for index in range(1, count + 1))
    backfill = SimpleNamespace(
        max_requests_per_run=1,
        backfill_requirements=AsyncMock(return_value=RequirementBackfillResult(
            completed={("BTC-USD", "ONE_MINUTE"): candles[-300:]},
            deferred=(), errors={}, request_count=1,
        )),
    )
    finalizer = CanonicalCloseFinalizer(backfill, settle_delay_seconds=0, max_requests_per_minute=1)
    finalizer.queue_canonical_closes(candles, queued_at=BASE_TIME)

    result = await finalizer.finalize_ready_candles(now=BASE_TIME)

    assert result.finalized == candles[-300:]
    assert finalizer.finalization_telemetry(now=BASE_TIME)["pending"] == count - 300
    backfill.backfill_requirements.assert_awaited_once_with(
        {("BTC-USD", "ONE_MINUTE"): 300}, end=candles[-1].start + 60, request_limit=1,
    )


@pytest.mark.asyncio
async def test_finalizer_recovers_newer_exact_reference_after_unseeded_range():
    newer = _candle()
    fetch = AsyncMock(return_value=[{
        "start": str(newer.start), "open": "99", "high": "101", "low": "98",
        "close": "100", "volume": "2",
    }])
    finalizer = CanonicalCloseFinalizer(
        BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=1, request_owner="canonical"),
        settle_delay_seconds=0,
    )
    finalizer.queue_canonical_closes((_candle(start=newer.start - 60), newer), queued_at=BASE_TIME)

    first = await finalizer.finalize_ready_candles(now=BASE_TIME, request_limit=1)
    assert first.finalized == ()
    recovered = await finalizer.finalize_ready_candles(now=BASE_TIME + timedelta(seconds=6), request_limit=1)
    assert tuple(candle.start for candle in recovered.finalized) == (newer.start,)
    assert finalizer.finalization_telemetry(now=BASE_TIME + timedelta(seconds=6))["pending"] == 1
    fetch.assert_awaited_with("BTC-USD", newer.start, newer.start + 60, "ONE_MINUTE")


@pytest.mark.asyncio
async def test_finalizer_coalesces_queued_minutes_into_one_reference_request():
    candles = tuple(_candle(start=start) for start in (120, 180, 240))
    fetch = AsyncMock(return_value=[{
        "start": str(candle.start), "open": "99", "high": "101", "low": "98",
        "close": "100", "volume": "2",
    } for candle in candles])
    finalizer = CanonicalCloseFinalizer(
        BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=1, request_owner="canonical"),
        settle_delay_seconds=0,
        max_requests_per_minute=1,
    )
    finalizer.queue_canonical_closes(candles, queued_at=BASE_TIME)

    result = await finalizer.finalize_ready_candles(now=BASE_TIME)

    assert tuple(candle.start for candle in result.finalized) == (120, 180, 240)
    assert tuple(raw for raw, _reference in result.comparisons) == candles
    assert finalizer.pending_series == set()
    fetch.assert_awaited_once_with("BTC-USD", 120, 300, "ONE_MINUTE")


@pytest.mark.asyncio
async def test_finalizer_bounds_each_publication_pass_without_spending_the_minute_budget():
    fetch = AsyncMock(return_value=[{
        "start": "120", "open": "99", "high": "101", "low": "98",
        "close": "100", "volume": "2",
    }])
    finalizer = CanonicalCloseFinalizer(
        BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=240),
        settle_delay_seconds=0,
        max_requests_per_minute=10,
    )
    candles = tuple(_candle(product_id=f"COIN{i}-USD", start=120) for i in range(12))
    finalizer.queue_canonical_closes(candles, queued_at=BASE_TIME)

    first = await finalizer.finalize_ready_candles(now=BASE_TIME)
    assert len(first.finalized) == 8
    assert fetch.await_count == 8

    second = await finalizer.finalize_ready_candles(now=BASE_TIME + timedelta(seconds=6))
    assert len(second.finalized) == 2
    assert fetch.await_count == 10
    assert set(first.finalized).isdisjoint(second.finalized)

    exhausted = await finalizer.finalize_ready_candles(now=BASE_TIME + timedelta(seconds=12))
    assert exhausted.finalized == ()
    assert fetch.await_count == 10


@pytest.mark.asyncio
async def test_finalizer_coalescing_preserves_failed_and_unsettled_minutes():
    ready = tuple(_candle(start=start) for start in (120, 180))
    unsettled = _candle(start=240)
    fetch = AsyncMock(side_effect=TimeoutError("reference unavailable"))
    finalizer = CanonicalCloseFinalizer(
        BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=8, request_owner="canonical"),
        settle_delay_seconds=5,
    )
    finalizer.queue_canonical_closes(ready, queued_at=BASE_TIME)
    finalizer.queue_canonical_closes((unsettled,), queued_at=BASE_TIME + timedelta(seconds=5))

    failed = await finalizer.finalize_ready_candles(now=BASE_TIME + timedelta(seconds=5))
    assert failed.finalized == ()
    assert failed.skipped == ()
    assert failed.deferred == (("BTC-USD", "ONE_MINUTE", 120), ("BTC-USD", "ONE_MINUTE", 180))
    fetch.assert_awaited_once_with("BTC-USD", 120, 240, "ONE_MINUTE")
    assert finalizer.finalization_telemetry(now=BASE_TIME + timedelta(seconds=5))["pending"] == 3


def test_canonical_publication_grace_waits_for_coinbase_candle_finalization():
    assert CANONICAL_CLOSE_PUBLICATION_GRACE_SECONDS == 120


def test_canonical_confirmation_requests_only_the_exact_target_minute():
    assert CANONICAL_CLOSE_CONFIRMATION_LOOKBACK == 1


def _candle(*, product_id="BTC-USD", start=1786281600, close="100"):
    return ClosedCandle(
        product_id=product_id,
        timeframe="ONE_MINUTE",
        start=start,
        open=Decimal("99"),
        high=Decimal("101"),
        low=Decimal("98"),
        close=Decimal(close),
        volume=Decimal("2"),
        trade_count=1,
    )


@pytest.mark.asyncio
async def test_finalizer_accepts_exact_canonical_candle_without_a_quiet_prior_minute():
    raw = _candle(start=120)
    fetch = AsyncMock(return_value=[{
        "start": "120",
        "open": "99",
        "high": "101",
        "low": "98",
        "close": "100.5",
        "volume": "2",
    }])
    finalizer = CanonicalCloseFinalizer(
        BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=1),
        settle_delay_seconds=0,
    )
    finalizer.queue_canonical_closes((raw,), queued_at=BASE_TIME)

    result = await finalizer.finalize_ready_candles(now=BASE_TIME)

    assert result.finalized[0].start == raw.start
    assert result.finalized[0].close == Decimal("100.5")
    assert result.deferred == ()
    fetch.assert_awaited_once_with("BTC-USD", 120, 180, "ONE_MINUTE")


@pytest.mark.asyncio
async def test_finalizer_returns_canonical_candle_and_raw_comparison_pair():
    raw = _candle()
    canonical = _candle(close="100.5")
    backfill = SimpleNamespace(backfill_requirements=AsyncMock(return_value=RequirementBackfillResult(
        completed={("BTC-USD", "ONE_MINUTE"): (canonical,)},
        deferred=(),
        errors={},
        request_count=1,
    )))
    finalizer = CanonicalCloseFinalizer(backfill, settle_delay_seconds=0)
    finalizer.queue_canonical_closes((raw,), queued_at=BASE_TIME)

    result = await finalizer.finalize_ready_candles(now=BASE_TIME)

    assert result.finalized == (canonical,)
    assert result.comparisons == ((raw, canonical),)
    assert result.deferred == ()
    assert result.skipped == ()
    assert finalizer.pending_series == set()
    assert finalizer.finalization_telemetry(now=BASE_TIME) == {
        "pending": 0,
        "ready": 0,
        "attempted": 1,
        "finalized": 1,
        "deferred": 0,
        "capacity_deferred": 0,
        "rest_errors": 0,
        "exact_candle_missing": 0,
        "requests": 1,
    }


@pytest.mark.asyncio
async def test_finalizer_canonicalizes_only_one_minute_source_candles():
    raw = _candle()
    raw_rollup = raw.__class__(**{**raw.__dict__, "timeframe": "FIVE_MINUTE"})
    canonical = _candle(close="100.5")
    backfill = SimpleNamespace(backfill_requirements=AsyncMock(return_value=RequirementBackfillResult(
        completed={("BTC-USD", "ONE_MINUTE"): (canonical,)},
        deferred=(),
        errors={},
        request_count=1,
    )))
    finalizer = CanonicalCloseFinalizer(backfill, settle_delay_seconds=0)
    finalizer.queue_canonical_closes((raw, raw_rollup), queued_at=BASE_TIME)

    result = await finalizer.finalize_ready_candles(now=BASE_TIME)

    assert result.finalized == (canonical,)
    assert result.comparisons == ((raw, canonical),)
    assert finalizer.pending_series == set()
    backfill.backfill_requirements.assert_awaited_once_with(
        {("BTC-USD", "ONE_MINUTE"): CANONICAL_CLOSE_CONFIRMATION_LOOKBACK},
        end=raw.start + 60,
        request_limit=8,
    )


@pytest.mark.asyncio
async def test_finalizer_defers_unavailable_reference_without_dispatching_raw_candle():
    raw = _candle()
    backfill = SimpleNamespace(backfill_requirements=AsyncMock(return_value=RequirementBackfillResult(
        completed={},
        deferred=(),
        errors={("BTC-USD", "ONE_MINUTE"): "REST candle unavailable"},
        request_count=1,
    )))
    finalizer = CanonicalCloseFinalizer(backfill, settle_delay_seconds=0)
    finalizer.queue_canonical_closes((raw,), queued_at=BASE_TIME)

    result = await finalizer.finalize_ready_candles(now=BASE_TIME)

    assert result.finalized == ()
    assert result.comparisons == ()
    assert result.deferred == (("BTC-USD", "ONE_MINUTE", raw.start),)
    assert result.skipped == ()
    assert finalizer.ready_at == BASE_TIME + timedelta(seconds=5)
    assert finalizer.finalization_telemetry(now=BASE_TIME) == {
        "pending": 1,
        "ready": 0,
        "attempted": 1,
        "finalized": 0,
        "deferred": 1,
        "capacity_deferred": 0,
        "rest_errors": 1,
        "exact_candle_missing": 0,
        "requests": 1,
    }


@pytest.mark.asyncio
async def test_finalizer_marks_repeated_unavailable_reference_as_terminal_skip():
    raw = _candle()
    backfill = SimpleNamespace(backfill_requirements=AsyncMock(return_value=RequirementBackfillResult(
        completed={},
        deferred=(),
        errors={("BTC-USD", "ONE_MINUTE"): "REST backfill returned no candles for BTC-USD ONE_MINUTE"},
        request_count=1,
    )))
    finalizer = CanonicalCloseFinalizer(
        backfill,
        settle_delay_seconds=0,
        retry_delay_seconds=5,
        max_reference_attempts=2,
    )
    finalizer.queue_canonical_closes((raw,), queued_at=BASE_TIME)

    first = await finalizer.finalize_ready_candles(now=BASE_TIME)
    second = await finalizer.finalize_ready_candles(now=BASE_TIME + timedelta(seconds=5))

    assert first.deferred == (("BTC-USD", "ONE_MINUTE", raw.start),)
    assert first.skipped == ()
    assert second.deferred == ()
    assert second.skipped == (("BTC-USD", "ONE_MINUTE", raw.start),)
    assert finalizer.pending_series == set()
    assert backfill.backfill_requirements.await_count == 2


@pytest.mark.asyncio
async def test_finalizer_retries_confirmed_empty_reference_before_newer_close_under_capacity_limit():
    oldest = _candle(product_id="BTC-USD", start=1_786_281_600)
    newer = _candle(product_id="ETH-USD", start=1_786_281_660)
    backfill = SimpleNamespace(backfill_requirements=AsyncMock(return_value=RequirementBackfillResult(
        completed={},
        deferred=(),
        errors={("BTC-USD", "ONE_MINUTE"): "REST backfill returned no candles for BTC-USD ONE_MINUTE"},
        request_count=1,
    )))
    finalizer = CanonicalCloseFinalizer(
        backfill,
        settle_delay_seconds=0,
        retry_delay_seconds=5,
        max_requests_per_minute=1,
        max_reference_attempts=2,
    )
    finalizer.queue_canonical_closes((oldest,), queued_at=BASE_TIME)

    first = await finalizer.finalize_ready_candles(now=BASE_TIME)
    finalizer.queue_canonical_closes((newer,), queued_at=BASE_TIME + timedelta(seconds=5))
    second = await finalizer.finalize_ready_candles(now=BASE_TIME + timedelta(minutes=1))

    assert first.deferred == (("BTC-USD", "ONE_MINUTE", oldest.start),)
    assert second.skipped == (("BTC-USD", "ONE_MINUTE", oldest.start),)
    assert finalizer.pending_series == {("ETH-USD", "ONE_MINUTE")}
    assert backfill.backfill_requirements.await_args_list[1].args[0] == {
        ("BTC-USD", "ONE_MINUTE"): CANONICAL_CLOSE_CONFIRMATION_LOOKBACK,
    }


@pytest.mark.asyncio
async def test_finalizer_retries_confirmed_empty_reference_before_fresh_candidate_in_same_close_batch():
    retry = _candle(product_id="BTC-USD")
    fresh = _candle(product_id="ETH-USD")
    backfill = SimpleNamespace(backfill_requirements=AsyncMock(side_effect=(
        RequirementBackfillResult(
            completed={},
            deferred=(),
            errors={("BTC-USD", "ONE_MINUTE"): "REST backfill returned no candles for BTC-USD ONE_MINUTE"},
            request_count=1,
        ),
        RequirementBackfillResult(
            completed={},
            deferred=(),
            errors={("BTC-USD", "ONE_MINUTE"): "REST backfill returned no candles for BTC-USD ONE_MINUTE"},
            request_count=1,
        ),
    )))
    finalizer = CanonicalCloseFinalizer(
        backfill,
        settle_delay_seconds=0,
        retry_delay_seconds=5,
        max_requests_per_minute=1,
        max_reference_attempts=2,
    )
    finalizer.queue_canonical_closes((retry,), queued_at=BASE_TIME)

    await finalizer.finalize_ready_candles(now=BASE_TIME)
    finalizer.queue_canonical_closes((fresh,), queued_at=BASE_TIME + timedelta(seconds=5))
    second = await finalizer.finalize_ready_candles(now=BASE_TIME + timedelta(minutes=1))

    assert second.skipped == (("BTC-USD", "ONE_MINUTE", retry.start),)
    assert finalizer.pending_series == {("ETH-USD", "ONE_MINUTE")}
    assert backfill.backfill_requirements.await_args_list[1].args[0] == {
        ("BTC-USD", "ONE_MINUTE"): CANONICAL_CLOSE_CONFIRMATION_LOOKBACK,
    }


@pytest.mark.asyncio
async def test_finalizer_counts_only_confirmed_empty_references_toward_terminal_skip():
    raw = _candle()
    backfill = SimpleNamespace(backfill_requirements=AsyncMock(side_effect=(
        RequirementBackfillResult(
            completed={},
            deferred=(),
            errors={("BTC-USD", "ONE_MINUTE"): "REST backfill returned no candles for BTC-USD ONE_MINUTE"},
            request_count=1,
        ),
        RequirementBackfillResult(
            completed={},
            deferred=(),
            errors={("BTC-USD", "ONE_MINUTE"): "REST candle unavailable"},
            request_count=1,
        ),
        RequirementBackfillResult(
            completed={},
            deferred=(),
            errors={("BTC-USD", "ONE_MINUTE"): "REST backfill returned no candles for BTC-USD ONE_MINUTE"},
            request_count=1,
        ),
        RequirementBackfillResult(
            completed={},
            deferred=(),
            errors={("BTC-USD", "ONE_MINUTE"): "REST backfill returned no candles for BTC-USD ONE_MINUTE"},
            request_count=1,
        ),
    )))
    finalizer = CanonicalCloseFinalizer(
        backfill,
        settle_delay_seconds=0,
        retry_delay_seconds=5,
        max_reference_attempts=3,
    )
    finalizer.queue_canonical_closes((raw,), queued_at=BASE_TIME)

    first = await finalizer.finalize_ready_candles(now=BASE_TIME)
    second = await finalizer.finalize_ready_candles(now=BASE_TIME + timedelta(seconds=5))
    third = await finalizer.finalize_ready_candles(now=BASE_TIME + timedelta(seconds=10))
    fourth = await finalizer.finalize_ready_candles(now=BASE_TIME + timedelta(seconds=15))

    assert first.skipped == ()
    assert second.skipped == ()
    assert third.skipped == ()
    assert fourth.skipped == (("BTC-USD", "ONE_MINUTE", raw.start),)


@pytest.mark.asyncio
async def test_finalizer_keeps_retrying_transient_reference_errors_after_attempt_limit():
    raw = _candle()
    backfill = SimpleNamespace(backfill_requirements=AsyncMock(return_value=RequirementBackfillResult(
        completed={},
        deferred=(),
        errors={("BTC-USD", "ONE_MINUTE"): "REST candle unavailable"},
        request_count=1,
    )))
    finalizer = CanonicalCloseFinalizer(
        backfill,
        settle_delay_seconds=0,
        retry_delay_seconds=5,
        max_reference_attempts=2,
    )
    finalizer.queue_canonical_closes((raw,), queued_at=BASE_TIME)

    await finalizer.finalize_ready_candles(now=BASE_TIME)
    await finalizer.finalize_ready_candles(now=BASE_TIME + timedelta(seconds=5))
    third = await finalizer.finalize_ready_candles(now=BASE_TIME + timedelta(seconds=10))

    assert third.deferred == (("BTC-USD", "ONE_MINUTE", raw.start),)
    assert third.skipped == ()
    assert finalizer.pending_series == {("BTC-USD", "ONE_MINUTE")}
    assert backfill.backfill_requirements.await_count == 3


@pytest.mark.asyncio
async def test_finalizer_does_not_block_newer_ready_candles_behind_unavailable_oldest_reference():
    oldest = _candle(product_id="BTC-USD", start=1_786_281_600)
    newer = _candle(product_id="ETH-USD", start=1_786_281_660)
    canonical_newer = _candle(product_id="ETH-USD", start=newer.start, close="100.5")

    async def backfill_requirements(requirements, *, end, request_limit):
        if requirements == {("ETH-USD", "ONE_MINUTE"): CANONICAL_CLOSE_CONFIRMATION_LOOKBACK}:
            assert end == newer.start + 60
            assert request_limit == 2
            return RequirementBackfillResult(
                completed={("ETH-USD", "ONE_MINUTE"): (canonical_newer,)},
                deferred=(),
                errors={},
                request_count=1,
            )
        assert requirements == {("BTC-USD", "ONE_MINUTE"): CANONICAL_CLOSE_CONFIRMATION_LOOKBACK}
        assert end == oldest.start + 60
        assert request_limit == 1
        return RequirementBackfillResult(
            completed={},
            deferred=(),
            errors={("BTC-USD", "ONE_MINUTE"): "REST candle unavailable"},
            request_count=1,
        )

    backfill = SimpleNamespace(
        max_requests_per_run=2,
        backfill_requirements=AsyncMock(side_effect=backfill_requirements),
    )
    finalizer = CanonicalCloseFinalizer(backfill, settle_delay_seconds=0, max_requests_per_minute=2)
    finalizer.queue_canonical_closes((oldest, newer), queued_at=BASE_TIME)

    result = await finalizer.finalize_ready_candles(now=BASE_TIME)

    assert result.finalized == (canonical_newer,)
    assert result.comparisons == ((newer, canonical_newer),)
    assert result.deferred == (("BTC-USD", "ONE_MINUTE", oldest.start),)
    assert finalizer.pending_series == {("BTC-USD", "ONE_MINUTE")}
    assert backfill.backfill_requirements.await_count == 2


@pytest.mark.asyncio
async def test_finalizer_prioritizes_newest_ready_close_when_canonical_capacity_is_exhausted():
    oldest = _candle(product_id="BTC-USD", start=1_786_281_600)
    newest = _candle(product_id="ETH-USD", start=1_786_281_660)
    canonical_newest = _candle(product_id="ETH-USD", start=newest.start, close="100.5")

    async def backfill_requirements(requirements, *, end, request_limit):
        assert requirements == {("ETH-USD", "ONE_MINUTE"): CANONICAL_CLOSE_CONFIRMATION_LOOKBACK}
        assert end == newest.start + 60
        assert request_limit == 1
        return RequirementBackfillResult(
            completed={("ETH-USD", "ONE_MINUTE"): (canonical_newest,)},
            deferred=(),
            errors={},
            request_count=1,
        )

    backfill = SimpleNamespace(max_requests_per_run=1, backfill_requirements=AsyncMock(
        side_effect=backfill_requirements,
    ))
    finalizer = CanonicalCloseFinalizer(backfill, settle_delay_seconds=0, max_requests_per_minute=1)
    finalizer.queue_canonical_closes((oldest, newest), queued_at=BASE_TIME)

    result = await finalizer.finalize_ready_candles(now=BASE_TIME)

    assert result.finalized == (canonical_newest,)
    assert result.comparisons == ((newest, canonical_newest),)
    assert result.deferred == ()
    assert finalizer.pending_series == {("BTC-USD", "ONE_MINUTE")}


@pytest.mark.asyncio
async def test_finalizer_retries_capacity_deferred_candidates_after_the_shared_rest_budget_is_spent():
    first = _candle(product_id="BTC-USD")
    second = _candle(product_id="ETH-USD")
    backfill = SimpleNamespace(
        max_requests_per_run=1,
        backfill_requirements=AsyncMock(side_effect=(
            RequirementBackfillResult(
                completed={("BTC-USD", "ONE_MINUTE"): (first,)},
                deferred=(("ETH-USD", "ONE_MINUTE"),),
                errors={},
                request_count=1,
            ),
            RequirementBackfillResult(
                completed={("ETH-USD", "ONE_MINUTE"): (second,)},
                deferred=(),
                errors={},
                request_count=1,
            ),
        )),
    )
    finalizer = CanonicalCloseFinalizer(backfill, settle_delay_seconds=0, max_requests_per_minute=2)
    finalizer.queue_canonical_closes((first, second), queued_at=BASE_TIME)

    first_result = await finalizer.finalize_ready_candles(now=BASE_TIME)
    second_result = await finalizer.finalize_ready_candles(now=BASE_TIME + timedelta(seconds=5))

    assert first_result.finalized == (first,)
    assert first_result.deferred == (("ETH-USD", "ONE_MINUTE", second.start),)
    assert first_result.skipped == ()
    assert second_result.finalized == (second,)
    assert second_result.skipped == ()
    assert finalizer.pending_series == set()
    backfill.backfill_requirements.assert_any_await(
        {
            ("BTC-USD", "ONE_MINUTE"): CANONICAL_CLOSE_CONFIRMATION_LOOKBACK,
            ("ETH-USD", "ONE_MINUTE"): CANONICAL_CLOSE_CONFIRMATION_LOOKBACK,
        },
        end=first.start + 60,
        request_limit=1,
    )
    backfill.backfill_requirements.assert_any_await(
        {("ETH-USD", "ONE_MINUTE"): CANONICAL_CLOSE_CONFIRMATION_LOOKBACK},
        end=second.start + 60,
        request_limit=1,
    )


@pytest.mark.asyncio
async def test_finalizer_tracks_capacity_and_exact_candle_deferrals_separately():
    capacity_deferred = _candle(product_id="BTC-USD")
    exact_missing = _candle(product_id="ETH-USD")
    backfill = SimpleNamespace(
        max_requests_per_run=1,
        backfill_requirements=AsyncMock(return_value=RequirementBackfillResult(
            completed={("ETH-USD", "ONE_MINUTE"): ()},
            deferred=(("BTC-USD", "ONE_MINUTE"),),
            errors={},
            request_count=1,
        )),
    )
    finalizer = CanonicalCloseFinalizer(backfill, settle_delay_seconds=0)
    finalizer.queue_canonical_closes((capacity_deferred, exact_missing), queued_at=BASE_TIME)

    await finalizer.finalize_ready_candles(now=BASE_TIME)

    assert finalizer.finalization_telemetry(now=BASE_TIME) == {
        "pending": 2,
        "ready": 0,
        "attempted": 2,
        "finalized": 0,
        "deferred": 2,
        "capacity_deferred": 1,
        "rest_errors": 0,
        "exact_candle_missing": 1,
        "requests": 1,
    }


@pytest.mark.asyncio
async def test_finalizer_respects_the_live_owner_allocation_before_backfill_selection():
    raw = _candle()
    backfill = SimpleNamespace(
        max_requests_per_run=15,
        backfill_requirements=AsyncMock(return_value=RequirementBackfillResult(
            completed={("BTC-USD", "ONE_MINUTE"): (raw,)},
            deferred=(),
            errors={},
            request_count=1,
        )),
    )
    finalizer = CanonicalCloseFinalizer(backfill, settle_delay_seconds=0, max_requests_per_minute=15)
    finalizer.queue_canonical_closes((raw,), queued_at=BASE_TIME)

    await finalizer.finalize_ready_candles(now=BASE_TIME, request_limit=3)

    backfill.backfill_requirements.assert_awaited_once_with(
        {("BTC-USD", "ONE_MINUTE"): CANONICAL_CLOSE_CONFIRMATION_LOOKBACK},
        end=raw.start + 60,
        request_limit=3,
    )
