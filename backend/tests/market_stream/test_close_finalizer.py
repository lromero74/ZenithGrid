from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.market_stream.close_finalizer import (
    CANONICAL_CLOSE_CONFIRMATION_LOOKBACK,
    CANONICAL_CLOSE_PUBLICATION_GRACE_SECONDS,
    CANONICAL_CLOSE_REQUESTS_PER_PASS,
    CanonicalCloseFinalizer,
)
from app.market_stream.gap_repair import BoundedCandleBackfill, RequirementBackfillResult
from app.market_stream.models import ClosedCandle


BASE_TIME = datetime(2026, 8, 9, 17, 20, tzinfo=timezone.utc)
_LEGACY_TELEMETRY_KEYS = (
    "pending", "ready", "attempted", "finalized", "deferred", "capacity_deferred", "rest_errors",
    "exact_candle_missing", "requests",
)


def _legacy(telemetry):
    """The pre-pass-cost counters; timing/cost fields are covered in test_finalizer_pass_cost_telemetry."""
    return {key: telemetry[key] for key in _LEGACY_TELEMETRY_KEYS}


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
        max_requests_per_minute=30,
    )
    candles = tuple(_candle(product_id=f"COIN{i}-USD", start=120) for i in range(36))
    finalizer.queue_canonical_closes(candles, queued_at=BASE_TIME)

    first = await finalizer.finalize_ready_candles(now=BASE_TIME)
    assert len(first.finalized) == CANONICAL_CLOSE_REQUESTS_PER_PASS
    assert fetch.await_count == CANONICAL_CLOSE_REQUESTS_PER_PASS

    second = await finalizer.finalize_ready_candles(now=BASE_TIME + timedelta(seconds=6))
    assert len(second.finalized) == 30 - CANONICAL_CLOSE_REQUESTS_PER_PASS
    assert fetch.await_count == 30
    assert set(first.finalized).isdisjoint(second.finalized)

    exhausted = await finalizer.finalize_ready_candles(now=BASE_TIME + timedelta(seconds=12))
    assert exhausted.finalized == ()
    assert fetch.await_count == 30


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
    assert _legacy(finalizer.finalization_telemetry(now=BASE_TIME)) == {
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
        request_limit=20,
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
    assert _legacy(finalizer.finalization_telemetry(now=BASE_TIME)) == {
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

    assert _legacy(finalizer.finalization_telemetry(now=BASE_TIME)) == {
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


@pytest.mark.asyncio
async def test_finalizer_preserves_quiet_minutes_between_separate_publication_passes():
    async def fetch(_product, start, end, _timeframe):
        return [{'start': str(stamp), 'open': '1', 'high': '1', 'low': '1', 'close': '1', 'volume': '1'}
                for stamp in (180, 300) if start <= stamp < end]

    finalizer = CanonicalCloseFinalizer(
        BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=1, request_owner='canonical'),
        settle_delay_seconds=0,
    )
    finalizer.queue_canonical_closes((_candle(start=180),), queued_at=BASE_TIME)
    first = await finalizer.finalize_ready_candles(now=BASE_TIME)
    assert tuple(c.start for c in first.finalized) == (180,)
    finalizer.queue_canonical_closes((_candle(start=300),), queued_at=BASE_TIME)
    second = await finalizer.finalize_ready_candles(now=BASE_TIME)
    assert tuple(c.start for c in second.finalized) == (240, 300)
    assert second.finalized[0]._synthetic
    assert second.finalized[0].close == 1
    assert len(second.comparisons) == 1


@pytest.mark.asyncio
async def test_quiet_sweep_verifies_closed_windows_and_continues_from_validated_empty_prior():
    fetch = AsyncMock(return_value=[{
        'start': '180', 'open': '1', 'high': '1', 'low': '1', 'close': '1', 'volume': '1',
    }])
    finalizer = CanonicalCloseFinalizer(
        BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=1, request_owner='canonical'),
        settle_delay_seconds=120,
    )
    finalizer.queue_canonical_closes((_candle(start=180),), queued_at=datetime.fromtimestamp(240, timezone.utc))
    await finalizer.finalize_ready_candles(now=datetime.fromtimestamp(360, timezone.utc))
    fetch.return_value = []
    for now_stamp, expected_start in [(420, 240), (480, 300)]:
        now = datetime.fromtimestamp(now_stamp, timezone.utc)
        finalizer.queue_quiet_closes(('BTC-USD',), queued_at=now, close_watermarks={'BTC-USD': now})
        # Work has not published any guessed candle before REST validates it.
        result = await finalizer.finalize_ready_candles(now=now)
        assert tuple(c.start for c in result.finalized) == (expected_start,)
        assert result.finalized[0]._synthetic
        assert result.finalized[0].volume == 0
        assert result.finalized[0].close == 1
        assert result.comparisons == ()
    assert fetch.await_count == 3
    assert finalizer.finalization_telemetry(now=now)['pending'] == 0


@pytest.mark.asyncio
async def test_quiet_window_without_causal_seed_never_publishes_placeholder_price():
    fetch = AsyncMock(return_value=[])
    finalizer = CanonicalCloseFinalizer(
        BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=3, request_owner='canonical'),
        settle_delay_seconds=0,
    )
    now = datetime.fromtimestamp(36_060, timezone.utc)
    finalizer.queue_quiet_closes(('BTC-USD',), queued_at=now, close_watermarks={'BTC-USD': now})
    first = await finalizer.finalize_ready_candles(now=now)
    second = await finalizer.finalize_ready_candles(now=now + timedelta(seconds=10))
    assert first.finalized == second.finalized == ()
    assert first.comparisons == second.comparisons == ()
    assert finalizer.pending_series == set()
    assert finalizer._canonical_priors == {}
    fetch.assert_not_awaited()


@pytest.mark.asyncio
async def test_restored_canonical_prior_resumes_quiet_windows_after_restart():
    fetch = AsyncMock(return_value=[])
    finalizer = CanonicalCloseFinalizer(
        BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=3, request_owner='canonical'),
        settle_delay_seconds=0,
    )
    assert finalizer.seed_canonical_priors((_candle(start=36_000, close="100"),)) == 1

    now = datetime.fromtimestamp(36_120, timezone.utc)
    finalizer.queue_quiet_closes(('BTC-USD',), queued_at=now, close_watermarks={'BTC-USD': now})
    result = await finalizer.finalize_ready_candles(now=now)

    assert tuple(candle.start for candle in result.finalized) == (36_060,)
    assert result.finalized[0]._synthetic
    assert result.finalized[0].close == Decimal("100")
    assert result.finalized[0].volume == 0
    assert result.comparisons == ()
    assert finalizer.pending_series == set()
    fetch.assert_awaited_once()


@pytest.mark.asyncio
async def test_real_raw_close_upgrades_pending_quiet_reference_marker():
    finalizer = CanonicalCloseFinalizer(
        BoundedCandleBackfill(fetch_candles=AsyncMock(return_value=[{
            'start': '180', 'open': '1', 'high': '1', 'low': '1', 'close': '1', 'volume': '1',
        }]), max_requests_per_run=1, request_owner='canonical'), settle_delay_seconds=0,
    )
    now = datetime.fromtimestamp(240, timezone.utc)
    finalizer.queue_quiet_closes(('BTC-USD',), queued_at=now, close_watermarks={'BTC-USD': now})
    raw = _candle(start=180)
    finalizer.queue_canonical_closes((raw,), queued_at=now)
    result = await finalizer.finalize_ready_candles(now=now)
    assert tuple(raw for raw, reference in result.comparisons) == (raw,)


def test_quiet_sweep_requires_current_source_watermark_and_prunes_removed_products():
    finalizer = CanonicalCloseFinalizer(BoundedCandleBackfill(), settle_delay_seconds=0)
    now = datetime.fromtimestamp(240, timezone.utc)
    finalizer.queue_quiet_closes(('BTC-USD',), queued_at=now, close_watermarks={})
    assert finalizer.pending_series == set()
    finalizer.queue_quiet_closes(
        ('BTC-USD',), queued_at=now, close_watermarks={'BTC-USD': datetime.fromtimestamp(239, timezone.utc)},
    )
    assert finalizer.pending_series == set()
    finalizer.queue_quiet_closes(('BTC-USD',), queued_at=now, close_watermarks={'BTC-USD': now})
    assert finalizer.pending_series == set()
    finalizer._canonical_priors[('BTC-USD', 'ONE_MINUTE')] = _candle(start=120)
    finalizer.queue_quiet_closes(('BTC-USD',), queued_at=now, close_watermarks={'BTC-USD': now})
    assert finalizer.pending_series == {('BTC-USD', 'ONE_MINUTE')}
    finalizer.queue_quiet_closes((), queued_at=now)
    assert finalizer.pending_series == set()
    assert finalizer._canonical_priors == {}


@pytest.mark.asyncio
async def test_same_start_rest_correction_updates_price_for_next_quiet_window():
    fetch = AsyncMock(return_value=[{
        'start': '180', 'open': '1', 'high': '1', 'low': '1', 'close': '1', 'volume': '1',
    }])
    finalizer = CanonicalCloseFinalizer(
        BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=1, request_owner='canonical'),
        settle_delay_seconds=0,
    )
    now = datetime.fromtimestamp(240, timezone.utc)
    for price in ('1', '2'):
        fetch.return_value = [{'start': '180', 'open': price, 'high': price, 'low': price,
                               'close': price, 'volume': '1'}]
        finalizer.queue_canonical_closes((_candle(start=180),), queued_at=now)
        await finalizer.finalize_ready_candles(now=now)
    fetch.return_value = []
    now += timedelta(seconds=60)
    finalizer.queue_quiet_closes(('BTC-USD',), queued_at=now, close_watermarks={'BTC-USD': now})
    result = await finalizer.finalize_ready_candles(now=now)
    assert result.finalized[0].close == 2


@pytest.mark.asyncio
async def test_raw_close_after_skipped_seedless_quiet_window_finalizes_normally():
    now = datetime.fromtimestamp(240, timezone.utc)
    raw = _candle(start=180)
    fetch = AsyncMock(return_value=[
        {'start': '180', 'open': '1', 'high': '1', 'low': '1', 'close': '1', 'volume': '1'},
    ])
    finalizer = CanonicalCloseFinalizer(
        BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=1, request_owner='canonical'),
        settle_delay_seconds=0,
    )
    finalizer.queue_quiet_closes(('BTC-USD',), queued_at=now, close_watermarks={'BTC-USD': now})
    skipped = await finalizer.finalize_ready_candles(now=now)
    assert skipped.finalized == ()
    fetch.assert_not_awaited()

    finalizer.queue_canonical_closes((raw,), queued_at=now)
    result = await finalizer.finalize_ready_candles(now=now)
    assert tuple(candle for candle, reference in result.comparisons) == (raw,)


@pytest.mark.asyncio
async def test_authoritative_quiet_minutes_publish_three_minute_candles_without_new_trades():
    from unittest.mock import Mock
    from app.market_stream.pipeline import StreamCandlePipeline

    fetch = AsyncMock(return_value=[{
        'start': '180', 'open': '1', 'high': '1', 'low': '1', 'close': '1', 'volume': '1',
    }])
    finalizer = CanonicalCloseFinalizer(
        BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=1, request_owner='canonical'),
        settle_delay_seconds=120,
    )
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline._queue_checkpoints = Mock()
    pipeline.configure_requirements({('BTC-USD', 'THREE_MINUTE'): 1})
    now = datetime.fromtimestamp(360, timezone.utc)
    finalizer.queue_canonical_closes((_candle(start=180),), queued_at=now - timedelta(seconds=120))
    first = await finalizer.finalize_ready_candles(now=now)
    await pipeline.apply_canonical_backfill({('BTC-USD', 'ONE_MINUTE'): first.finalized}, recorded_at=now)
    fetch.return_value = []
    rollups = []
    for stamp in range(420, 721, 60):
        now = datetime.fromtimestamp(stamp, timezone.utc)
        finalizer.queue_quiet_closes(('BTC-USD',), queued_at=now, close_watermarks={'BTC-USD': now})
        result = await finalizer.finalize_ready_candles(now=now)
        assert result.comparisons == ()
        published = await pipeline.apply_canonical_backfill(
            {('BTC-USD', 'ONE_MINUTE'): result.finalized}, recorded_at=now,
        )
        rollups.extend(c for c in published if c.timeframe == 'THREE_MINUTE')
    assert sorted({c.start for c in rollups}) == [180, 360]
    assert rollups[-1]._synthetic
    assert rollups[-1].volume == 0
    assert rollups[-1].close == 1


def _fetch_by_product(traded_products):
    async def fetch(product, start, end, _timeframe):
        if product not in traded_products:
            return []
        return [{'start': str(stamp), 'open': '1', 'high': '1', 'low': '1', 'close': '1', 'volume': '1'}
                for stamp in range(start, end, 60)]
    return fetch


@pytest.mark.asyncio
async def test_capacity_limited_pass_fills_quiet_hole_before_confirming_traded_minutes():
    liquid = {f"COIN{i}-USD" for i in range(3)}
    finalizer = CanonicalCloseFinalizer(
        BoundedCandleBackfill(
            fetch_candles=_fetch_by_product(liquid), max_requests_per_run=10, request_owner='canonical',
        ),
        settle_delay_seconds=0,
    )
    now = datetime.fromtimestamp(240, timezone.utc)
    finalizer.queue_canonical_closes(
        tuple(_candle(product_id=product, start=180) for product in sorted(liquid)), queued_at=now,
    )
    finalizer.seed_canonical_priors((_candle(product_id="ZZZ-USD", start=120, close="100"),))
    finalizer.queue_quiet_closes(
        (*sorted(liquid), "ZZZ-USD"), queued_at=now, close_watermarks={"ZZZ-USD": now},
    )

    result = await finalizer.finalize_ready_candles(now=now, request_limit=1)

    assert [(c.product_id, c.start) for c in result.finalized] == [("ZZZ-USD", 180)]
    assert result.finalized[0]._synthetic and result.finalized[0].close == Decimal("100")
    assert result.finalized[0].volume == 0


@pytest.mark.asyncio
async def test_quiet_hole_priority_never_replaces_a_minute_with_a_real_trade():
    finalizer = CanonicalCloseFinalizer(
        BoundedCandleBackfill(
            fetch_candles=_fetch_by_product({"ZZZ-USD"}), max_requests_per_run=10, request_owner='canonical',
        ),
        settle_delay_seconds=0,
    )
    now = datetime.fromtimestamp(240, timezone.utc)
    finalizer.seed_canonical_priors((_candle(product_id="ZZZ-USD", start=120, close="100"),))
    finalizer.queue_quiet_closes(("ZZZ-USD",), queued_at=now, close_watermarks={"ZZZ-USD": now})
    finalizer.queue_canonical_closes((_candle(product_id="ZZZ-USD", start=180, close="99"),), queued_at=now)

    result = await finalizer.finalize_ready_candles(now=now)

    assert [(c.start, c._synthetic, c.close) for c in result.finalized] == [(180, False, Decimal("1"))]
    assert len(result.comparisons) == 1


@pytest.mark.asyncio
async def test_restored_synthetic_prior_fills_multi_minute_hole_before_fresh_trade():
    async def fetch(_product, start, end, _timeframe):
        return [{'start': '360', 'open': '99', 'high': '101', 'low': '98', 'close': '99', 'volume': '2'}
                ] if start <= 360 < end else []

    finalizer = CanonicalCloseFinalizer(
        BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=10, request_owner='canonical'),
        settle_delay_seconds=0,
    )
    quiet = ClosedCandle(
        product_id="THIN-USD", timeframe="ONE_MINUTE", start=120, open=Decimal("100"), high=Decimal("100"),
        low=Decimal("100"), close=Decimal("100"), volume=Decimal(0), trade_count=0, _synthetic=True,
    )
    finalizer.seed_canonical_priors((quiet,))
    now = datetime.fromtimestamp(420, timezone.utc)
    finalizer.queue_canonical_closes((_candle(product_id="THIN-USD", start=360, close="99"),), queued_at=now)

    result = await finalizer.finalize_ready_candles(now=now)

    assert [c.start for c in result.finalized] == [180, 240, 300, 360]
    assert [c._synthetic for c in result.finalized] == [True, True, True, False]
    assert [c.close for c in result.finalized[:3]] == [Decimal("100")] * 3
    assert all(c.volume == 0 for c in result.finalized[:3])
