import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest

from app.market_stream.gap_repair import BoundedCandleBackfill
from app.market_stream.models import ClosedCandle
from app.market_stream.parity import CandleParityService, ParityStatus, compare_candles


BASE_TIME = datetime(2026, 7, 12, 12, 0, tzinfo=timezone.utc)


def _candle(
    start: int,
    *,
    product_id: str = "BTC-USD",
    timeframe: str = "ONE_MINUTE",
    close: str = "100",
    volume: str = "10",
) -> ClosedCandle:
    close_value = Decimal(close)
    return ClosedCandle(
        product_id=product_id,
        timeframe=timeframe,
        start=start,
        open=close_value,
        high=close_value,
        low=close_value,
        close=close_value,
        volume=Decimal(volume),
        trade_count=1,
    )


def test_compare_candles_uses_documented_relative_and_absolute_tolerances():
    stream = _candle(60, close="100", volume="10")
    within = _candle(60, close="100.00005", volume="10.005")
    outside = _candle(60, close="100.01", volume="10.1")

    matched = compare_candles(stream, within)
    diverged = compare_candles(stream, outside)

    assert matched.status is ParityStatus.MATCH
    assert diverged.status is ParityStatus.DIVERGED
    assert set(diverged.differing_fields) == {"open", "high", "low", "close", "volume"}


def test_compare_candles_rejects_wrong_bucket_even_when_values_match():
    result = compare_candles(_candle(60), _candle(120))

    assert result.status is ParityStatus.DIVERGED
    assert result.differing_fields == ("start",)


@pytest.mark.asyncio
async def test_default_reference_loader_fetches_the_exact_closed_rest_bucket():
    fetch = AsyncMock(return_value=[{
        "start": "60",
        "open": "100",
        "high": "100",
        "low": "100",
        "close": "100",
        "volume": "10",
    }])
    service = CandleParityService(
        reference_backfill=BoundedCandleBackfill(
            fetch_candles=fetch,
            max_concurrency=1,
            max_requests_per_run=1,
            request_owner="parity",
        ),
        recovery_threshold=1,
    )
    service.enqueue_candles((_candle(60),))

    results = await service.run_ready(now=datetime.fromtimestamp(125, tz=timezone.utc))

    assert results[0].status is ParityStatus.MATCH
    fetch.assert_awaited_once_with("BTC-USD", 60, 120, "ONE_MINUTE")


@pytest.mark.asyncio
async def test_global_sample_budget_carries_ready_candidates_into_next_minute():
    loader = AsyncMock(side_effect=lambda candle: candle)
    service = CandleParityService(reference_loader=loader, max_requests_per_minute=2)
    candles = tuple(_candle(60, product_id=product) for product in ("BTC-USD", "ETH-USD", "SOL-USD"))
    service.enqueue_candles(candles)

    first = await service.run_ready(now=datetime.fromtimestamp(125, tz=timezone.utc))
    same_window = await service.run_ready(now=datetime.fromtimestamp(150, tz=timezone.utc))
    next_window = await service.run_ready(now=datetime.fromtimestamp(185, tz=timezone.utc))

    assert len(first) == 2
    assert same_window == ()
    assert len(next_window) == 1
    assert loader.await_count == 3
    assert service.pending_count == 0


@pytest.mark.asyncio
async def test_pending_queue_coalesces_to_latest_candle_per_public_series():
    loader = AsyncMock(side_effect=lambda candle: candle)
    service = CandleParityService(reference_loader=loader, max_requests_per_minute=1)
    service.enqueue_candles((_candle(60), _candle(120)))

    results = await service.run_ready(now=datetime.fromtimestamp(185, tz=timezone.utc))

    assert service.pending_count == 0
    assert results[0].start == 120
    assert loader.await_args.args[0].start == 120


@pytest.mark.asyncio
async def test_missing_reference_inside_publication_grace_is_retried_not_diverged():
    stream = _candle(60)
    loader = AsyncMock(side_effect=[None, stream])
    service = CandleParityService(
        reference_loader=loader,
        max_requests_per_minute=2,
        publication_lag_seconds=30,
        recovery_threshold=1,
    )
    service.enqueue_candles((stream,))

    lag = await service.run_ready(now=datetime.fromtimestamp(125, tz=timezone.utc))
    matched = await service.run_ready(now=datetime.fromtimestamp(151, tz=timezone.utc))

    assert lag[0].status is ParityStatus.PUBLICATION_LAG
    assert matched[0].status is ParityStatus.MATCH
    assert service.pending_count == 0
    assert not service.is_quarantined("BTC-USD", "ONE_MINUTE")


@pytest.mark.asyncio
async def test_removed_validated_series_restarts_fail_closed_when_readded():
    service = CandleParityService(
        reference_loader=AsyncMock(side_effect=lambda candle: candle),
        recovery_threshold=1,
    )
    service.enqueue_candles((_candle(60),))
    await service.run_ready(now=datetime.fromtimestamp(125, tz=timezone.utc))
    service.drain_quarantine_transitions()
    assert not service.is_quarantined("BTC-USD", "ONE_MINUTE")

    service.retain_series(())

    assert service.snapshot()["series"] == {}
    assert service.is_quarantined("BTC-USD", "ONE_MINUTE")
    service.enqueue_candles((_candle(120),))
    await service.run_ready(now=datetime.fromtimestamp(185, tz=timezone.utc))
    assert service.drain_quarantine_transitions() == (("BTC-USD", "ONE_MINUTE", False),)


@pytest.mark.asyncio
@pytest.mark.parametrize("loader_result", [None, RuntimeError("REST unavailable")])
async def test_deferred_or_failed_reference_does_not_refresh_comparison_progress(loader_result):
    loader = AsyncMock(
        side_effect=loader_result if isinstance(loader_result, Exception) else None,
        return_value=loader_result if loader_result is None else None,
    )
    service = CandleParityService(
        reference_loader=loader,
        publication_lag_seconds=30,
    )
    service.enqueue_candles((_candle(60),))

    await service.run_ready(now=datetime.fromtimestamp(125, tz=timezone.utc))

    assert service.snapshot()["last_comparison_at"] is None


@pytest.mark.asyncio
async def test_persistent_divergence_quarantines_and_three_matches_recover():
    references = [
        _candle(start, close="101") for start in (60, 120, 180)
    ] + [
        _candle(start, close="100") for start in (240, 300, 360)
    ]
    loader = AsyncMock(side_effect=references)
    service = CandleParityService(
        reference_loader=loader,
        max_requests_per_minute=20,
        divergence_threshold=3,
        recovery_threshold=3,
    )

    for start in (60, 120, 180):
        service.enqueue_candles((_candle(start),))
        await service.run_ready(now=datetime.fromtimestamp(start + 65, tz=timezone.utc))

    assert service.is_quarantined("BTC-USD", "ONE_MINUTE")
    assert service.snapshot()["series"]["BTC-USD|ONE_MINUTE"]["quarantined"] is True
    assert service.drain_quarantine_transitions() == ()

    for start in (240, 300, 360):
        service.enqueue_candles((_candle(start),))
        await service.run_ready(now=datetime.fromtimestamp(start + 65, tz=timezone.utc))

    assert not service.is_quarantined("BTC-USD", "ONE_MINUTE")
    assert service.drain_quarantine_transitions() == (("BTC-USD", "ONE_MINUTE", False),)


@pytest.mark.asyncio
async def test_missing_reference_after_grace_counts_as_persistent_divergence():
    loader = AsyncMock(return_value=None)
    service = CandleParityService(
        reference_loader=loader,
        max_requests_per_minute=20,
        publication_lag_seconds=5,
        divergence_threshold=2,
    )

    for start in (60, 120):
        service.enqueue_candles((_candle(start),))
        results = await service.run_ready(now=datetime.fromtimestamp(start + 66, tz=timezone.utc))
        assert results[0].status is ParityStatus.MISSING

    assert service.is_quarantined("BTC-USD", "ONE_MINUTE")


@pytest.mark.asyncio
async def test_snapshot_and_publish_keep_bounded_rolling_series_metrics():
    loader = AsyncMock(side_effect=lambda candle: candle)
    redis = AsyncMock()
    service = CandleParityService(reference_loader=loader, max_requests_per_minute=20, rolling_window=2)
    for start in (60, 120, 180):
        service.enqueue_candles((_candle(start),))
        await service.run_ready(now=datetime.fromtimestamp(start + 65, tz=timezone.utc))

    snapshot = service.snapshot(now=BASE_TIME + timedelta(minutes=1))
    await service.publish(redis, ttl_seconds=180)

    series = snapshot["series"]["BTC-USD|ONE_MINUTE"]
    assert series["sample_count"] == 2
    assert series["match_rate"] == 1.0
    assert snapshot["last_comparison_at"] == datetime.fromtimestamp(245, tz=timezone.utc).isoformat()
    redis.set.assert_awaited_once()
    assert redis.set.await_args.kwargs["ex"] == 180


@pytest.mark.asyncio
async def test_restore_snapshot_reinstates_quarantine_before_new_samples():
    redis = AsyncMock()
    redis.get.return_value = json.dumps({
        "series": {
            "BTC-USD|ONE_MINUTE": {
                "last_status": "diverged",
                "consecutive_divergences": 3,
                "consecutive_matches": 0,
                "quarantined": True,
            },
        },
    })
    service = CandleParityService(reference_loader=AsyncMock())

    restored = await service.restore_snapshot(redis)

    assert restored == 1
    assert service.is_quarantined("BTC-USD", "ONE_MINUTE")
    assert service.snapshot()["series"]["BTC-USD|ONE_MINUTE"]["quarantined"] is True
    assert service.drain_quarantine_transitions() == (("BTC-USD", "ONE_MINUTE", True),)


@pytest.mark.asyncio
async def test_restore_snapshot_reopens_only_validated_series_without_replaying_transient_capacity_latch():
    redis = AsyncMock()
    redis.get.return_value = json.dumps({
        "capacity_exhausted": True,
        "series": {
            "BTC-USD|ONE_MINUTE": {
                "last_status": "match",
                "consecutive_divergences": 0,
                "consecutive_matches": 3,
                "quarantined": False,
                "validated": True,
            },
        },
    })
    service = CandleParityService(reference_loader=AsyncMock())

    restored = await service.restore_snapshot(redis)

    assert restored == 1
    assert service.capacity_exhausted is False
    assert not service.is_quarantined("BTC-USD", "ONE_MINUTE")
    assert service.drain_quarantine_transitions() == (("BTC-USD", "ONE_MINUTE", False),)


@pytest.mark.asyncio
async def test_series_metrics_evict_old_non_quarantined_entries_at_hard_cap():
    loader = AsyncMock(side_effect=lambda candle: candle)
    service = CandleParityService(
        reference_loader=loader,
        max_requests_per_minute=20,
        max_series=2,
    )
    for product in ("BTC-USD", "ETH-USD", "SOL-USD"):
        service.enqueue_candles((_candle(60, product_id=product),))
        await service.run_ready(now=datetime.fromtimestamp(125, tz=timezone.utc))

    snapshot = service.snapshot()

    assert len(snapshot["series"]) == 2
    assert snapshot["dropped_series"] == 0
    assert snapshot["evicted_series"] == 1
    assert len(json.dumps(snapshot)) < 2_000


@pytest.mark.asyncio
async def test_all_quarantined_capacity_exhaustion_fails_closed_globally():
    loader = AsyncMock(side_effect=[_candle(60, product_id="BTC-USD", close="101"), _candle(60, product_id="ETH-USD")])
    service = CandleParityService(
        reference_loader=loader,
        max_requests_per_minute=20,
        divergence_threshold=1,
        max_series=1,
    )
    service.enqueue_candles((_candle(60, product_id="BTC-USD"),))
    await service.run_ready(now=datetime.fromtimestamp(125, tz=timezone.utc))
    service.enqueue_candles((_candle(60, product_id="ETH-USD"),))
    await service.run_ready(now=datetime.fromtimestamp(125, tz=timezone.utc))

    snapshot = service.snapshot()

    assert snapshot["capacity_exhausted"] is True
    assert snapshot["dropped_series"] == 1
    assert service.pending_count == 1
    assert service.is_quarantined("ETH-USD", "ONE_MINUTE")


@pytest.mark.asyncio
async def test_capacity_exhaustion_recovers_without_marking_untracked_sample_complete():
    loader = AsyncMock(side_effect=[
        _candle(60, product_id="BTC-USD", close="101"),
        _candle(60, product_id="ETH-USD"),
        _candle(60, product_id="ETH-USD"),
        _candle(120, product_id="BTC-USD"),
        _candle(60, product_id="ETH-USD"),
    ])
    service = CandleParityService(
        reference_loader=loader,
        max_requests_per_minute=20,
        divergence_threshold=1,
        recovery_threshold=1,
        max_series=1,
    )
    service.enqueue_candles((_candle(60, product_id="BTC-USD"),))
    await service.run_ready(now=datetime.fromtimestamp(125, tz=timezone.utc))
    service.enqueue_candles((_candle(60, product_id="ETH-USD"),))
    await service.run_ready(now=datetime.fromtimestamp(125, tz=timezone.utc))

    assert service.capacity_exhausted is True
    assert service.pending_count == 1

    service.enqueue_candles((_candle(120, product_id="BTC-USD"),))
    await service.run_ready(now=datetime.fromtimestamp(185, tz=timezone.utc))
    assert service.capacity_exhausted is True

    await service.run_ready(now=datetime.fromtimestamp(191, tz=timezone.utc))

    snapshot = service.snapshot()
    assert service.capacity_exhausted is False
    assert service.pending_count == 0
    assert service.is_quarantined("BTC-USD", "ONE_MINUTE")
    assert not service.is_quarantined("ETH-USD", "ONE_MINUTE")
    assert snapshot["evicted_series"] == 1
    assert snapshot["series"]["ETH-USD|ONE_MINUTE"]["validated"] is True
    assert ("ETH-USD", "ONE_MINUTE", False) in service.drain_quarantine_transitions()
