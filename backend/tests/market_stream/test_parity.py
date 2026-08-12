import asyncio
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.coinbase_api.public_market_data import PublicRateLimitError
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
async def test_snapshot_retains_bounded_last_result_diagnostics():
    service = CandleParityService(reference_loader=AsyncMock(return_value=_candle(60, close="101")))
    service.enqueue_candles((_candle(60),))

    await service.run_ready(now=datetime.fromtimestamp(125, tz=timezone.utc))

    diagnostics = service.snapshot()["series"]["BTC-USD|ONE_MINUTE"]
    assert diagnostics["last_start"] == 60
    assert diagnostics["last_differing_fields"] == ["open", "high", "low", "close"]
    assert diagnostics["last_error"] is None


def test_parity_configures_reference_backfill_product_transports():
    backfill = MagicMock()
    service = CandleParityService(reference_backfill=backfill)
    mapping = {"BTC-USD": "BTC-USD", "BTC-USDC": "BTC-USD"}

    service.configure_product_transports(mapping)

    backfill.configure_product_transports.assert_called_once_with(mapping)


def test_canonical_pairs_keep_raw_divergence_observational_while_validating_rest_canonical_close():
    service = CandleParityService(reference_loader=AsyncMock())
    stream = _candle(60, close="100")
    canonical = _candle(60, close="101")

    results = service.record_canonical_pairs(((stream, canonical),), compared_at=BASE_TIME)

    assert results[0].status is ParityStatus.MATCH
    snapshot = service.snapshot(now=BASE_TIME)
    series = snapshot["series"]["BTC-USD|ONE_MINUTE"]
    assert snapshot["totals"]["match"] == 1
    assert series["quarantined"] is False
    assert series["validated"] is False
    assert series["last_differing_fields"] == []
    assert series["raw_last_differing_fields"] == [
        "open", "high", "low", "close",
    ]
    assert series["raw_last_stream_candle"] == {
        "start": 60,
        "open": "100",
        "high": "100",
        "low": "100",
        "close": "100",
        "volume": "10",
        "trade_count": 1,
    }
    assert series["raw_last_reference_candle"]["close"] == "101"


@pytest.mark.asyncio
async def test_evidence_reset_discards_a_parity_result_already_in_flight():
    started = asyncio.Event()
    release = asyncio.Event()

    async def load_reference(candle):
        started.set()
        await release.wait()
        return candle

    service = CandleParityService(reference_loader=load_reference)
    service.retain_series({("BTC-USD", "ONE_MINUTE")}, evidence_started_at=BASE_TIME)
    service.enqueue_candles((_candle(60),))
    run = asyncio.create_task(service.run_ready(now=datetime.fromtimestamp(125, tz=timezone.utc)))

    await started.wait()
    service.reset_evidence(BASE_TIME)
    release.set()
    await run

    snapshot = service.snapshot(now=BASE_TIME)
    assert snapshot["totals"] == {"match": 0, "publication_lag": 0, "missing": 0, "diverged": 0, "error": 0}
    assert snapshot["last_comparison_at"] is None


@pytest.mark.asyncio
async def test_late_repair_invalidation_discards_pending_candidate_before_reference_request():
    reference_loader = AsyncMock(return_value=_candle(60))
    service = CandleParityService(reference_loader=reference_loader)
    service.enqueue_candles((_candle(60),))

    assert service.invalidate_candles(("BTC-USD", "ONE_MINUTE", 60) for _ in range(1)) == 1
    assert service.pending_count == 0
    assert await service.run_ready(now=datetime.fromtimestamp(150, tz=timezone.utc)) == ()
    reference_loader.assert_not_awaited()


@pytest.mark.asyncio
async def test_late_repair_invalidation_reports_an_already_compared_candidate():
    service = CandleParityService(reference_loader=AsyncMock(side_effect=lambda candle: candle))
    service.enqueue_candles((_candle(60),))

    results = await service.run_ready(now=datetime.fromtimestamp(125, tz=timezone.utc))

    assert results[0].status is ParityStatus.MATCH
    assert service.invalidate_candles(("BTC-USD", "ONE_MINUTE", 60) for _ in range(1)) == 1


@pytest.mark.asyncio
async def test_default_reference_loader_fetches_the_exact_closed_rest_bucket():
    fetch = AsyncMock(return_value=[
        {
            "start": "0",
            "open": "99",
            "high": "99",
            "low": "99",
            "close": "99",
            "volume": "1",
        },
        {
            "start": "60",
            "open": "100",
            "high": "100",
            "low": "100",
            "close": "100",
            "volume": "10",
        },
        {
            "start": "120",
            "open": "200",
            "high": "200",
            "low": "200",
            "close": "200",
            "volume": "20",
        },
    ])
    service = CandleParityService(
        reference_backfill=BoundedCandleBackfill(
            fetch_candles=fetch,
            max_concurrency=1,
            max_requests_per_run=1,
            request_owner="parity",
        ),
        max_requests_per_minute=1,
        recovery_threshold=1,
    )
    service.enqueue_candles((_candle(60),))

    results = await service.run_ready(now=datetime.fromtimestamp(125, tz=timezone.utc))

    assert results[0].status is ParityStatus.MATCH
    fetch.assert_awaited_once_with("BTC-USD", 0, 120, "ONE_MINUTE")


@pytest.mark.asyncio
async def test_default_reference_loader_shares_one_physical_page_across_logical_aliases():
    fetch = AsyncMock(return_value=[
        {
            "start": "0",
            "open": "99",
            "high": "99",
            "low": "99",
            "close": "99",
            "volume": "1",
        },
        {
            "start": "60",
            "open": "100",
            "high": "100",
            "low": "100",
            "close": "100",
            "volume": "10",
        },
    ])
    backfill = BoundedCandleBackfill(
        fetch_candles=fetch,
        max_concurrency=1,
        max_requests_per_run=1,
        request_owner="parity",
    )
    service = CandleParityService(
        reference_backfill=backfill,
        max_requests_per_minute=1,
        recovery_threshold=1,
    )
    service.configure_product_transports({"BTC-USD": "BTC-USD", "BTC-USDC": "BTC-USD"})
    service.enqueue_candles((
        _candle(60, product_id="BTC-USD"),
        _candle(60, product_id="BTC-USDC"),
    ))

    results = await service.run_ready(now=datetime.fromtimestamp(125, tz=timezone.utc))

    assert {(result.product_id, result.status) for result in results} == {
        ("BTC-USD", ParityStatus.MATCH),
        ("BTC-USDC", ParityStatus.MATCH),
    }
    fetch.assert_awaited_once_with("BTC-USD", 0, 120, "ONE_MINUTE")
    assert service.pending_count == 0
    assert service.snapshot()["requests_this_minute"] == 1


@pytest.mark.asyncio
async def test_default_reference_loader_requeues_distinct_physical_page_deferred_by_batch_budget():
    fetch = AsyncMock(return_value=[
        {
            "start": "0",
            "open": "99",
            "high": "99",
            "low": "99",
            "close": "99",
            "volume": "1",
        },
        {
            "start": "60",
            "open": "100",
            "high": "100",
            "low": "100",
            "close": "100",
            "volume": "10",
        },
    ])
    service = CandleParityService(
        reference_backfill=BoundedCandleBackfill(
            fetch_candles=fetch,
            max_concurrency=1,
            max_requests_per_run=1,
            request_owner="parity",
        ),
        max_requests_per_minute=1,
        recovery_threshold=1,
    )
    service.enqueue_candles((
        _candle(60, product_id="BTC-USD"),
        _candle(60, product_id="ETH-USD"),
    ))

    first = await service.run_ready(now=datetime.fromtimestamp(125, tz=timezone.utc))
    assert service.snapshot()["requests_this_minute"] == 1
    second = await service.run_ready(now=datetime.fromtimestamp(185, tz=timezone.utc))

    assert len(first) == 1
    assert len(second) == 1
    assert {first[0].product_id, second[0].product_id} == {"BTC-USD", "ETH-USD"}
    assert first[0].status is ParityStatus.MATCH
    assert second[0].status is ParityStatus.MATCH
    assert fetch.await_count == 2
    assert service.pending_count == 0


@pytest.mark.asyncio
async def test_default_reference_loader_uses_alias_savings_for_unrelated_page_in_same_minute():
    fetch = AsyncMock(return_value=[
        {
            "start": "0",
            "open": "99",
            "high": "99",
            "low": "99",
            "close": "99",
            "volume": "1",
        },
        {
            "start": "60",
            "open": "100",
            "high": "100",
            "low": "100",
            "close": "100",
            "volume": "10",
        },
    ])
    backfill = BoundedCandleBackfill(
        fetch_candles=fetch,
        max_concurrency=1,
        max_requests_per_run=1,
        request_owner="parity",
    )
    service = CandleParityService(
        reference_backfill=backfill,
        max_requests_per_minute=2,
        recovery_threshold=1,
    )
    service.configure_product_transports({"BTC-USD": "BTC-USD", "BTC-USDC": "BTC-USD"})
    service.enqueue_candles((
        _candle(60, product_id="BTC-USD"),
        _candle(60, product_id="BTC-USDC"),
        _candle(60, product_id="ETH-USD"),
    ))

    results = await service.run_ready(now=datetime.fromtimestamp(125, tz=timezone.utc))

    assert {result.product_id for result in results} == {"BTC-USD", "BTC-USDC", "ETH-USD"}
    assert all(result.status is ParityStatus.MATCH for result in results)
    assert fetch.await_count == 2
    assert service.snapshot()["requests_this_minute"] == 2
    assert service.pending_count == 0


@pytest.mark.asyncio
async def test_default_reference_loader_fans_shared_transport_failure_to_logical_aliases():
    fetch = AsyncMock(side_effect=RuntimeError("REST unavailable"))
    backfill = BoundedCandleBackfill(
        fetch_candles=fetch,
        max_concurrency=1,
        max_requests_per_run=1,
        request_owner="parity",
    )
    service = CandleParityService(reference_backfill=backfill)
    service.configure_product_transports({"BTC-USD": "BTC-USD", "BTC-USDC": "BTC-USD"})
    service.enqueue_candles((
        _candle(60, product_id="BTC-USD"),
        _candle(60, product_id="BTC-USDC"),
    ))

    results = await service.run_ready(now=datetime.fromtimestamp(125, tz=timezone.utc))

    assert {(result.product_id, result.status, result.error) for result in results} == {
        ("BTC-USD", ParityStatus.ERROR, "REST unavailable"),
        ("BTC-USDC", ParityStatus.ERROR, "REST unavailable"),
    }
    assert fetch.await_count == 1
    assert service.pending_count == 2


@pytest.mark.asyncio
async def test_default_reference_loader_charges_shared_alias_rate_limit_once():
    permit = AsyncMock()
    observe_rate_limit = MagicMock()
    fetch = AsyncMock(side_effect=PublicRateLimitError("throttled"))
    backfill = BoundedCandleBackfill(
        fetch_candles=fetch,
        max_concurrency=1,
        max_requests_per_run=1,
        request_permit=permit,
        request_owner="parity",
        rate_limit_observer=observe_rate_limit,
    )
    service = CandleParityService(reference_backfill=backfill, max_requests_per_minute=1)
    service.configure_product_transports({"BTC-USD": "BTC-USD", "BTC-USDC": "BTC-USD"})
    service.enqueue_candles((
        _candle(60, product_id="BTC-USD"),
        _candle(60, product_id="BTC-USDC"),
    ))

    results = await service.run_ready(now=datetime.fromtimestamp(125, tz=timezone.utc))

    assert {(result.product_id, result.status) for result in results} == {
        ("BTC-USD", ParityStatus.ERROR),
        ("BTC-USDC", ParityStatus.ERROR),
    }
    permit.assert_awaited_once_with("parity")
    observe_rate_limit.assert_called_once_with()
    assert fetch.await_count == 1
    assert service.snapshot()["requests_this_minute"] == 1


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
    service.retain_series((("BTC-USD", "ONE_MINUTE"),))
    for start in (60, 120, 180):
        service.enqueue_candles((_candle(start),))
        await service.run_ready(now=datetime.fromtimestamp(start + 65, tz=timezone.utc))

    snapshot = service.snapshot(now=BASE_TIME + timedelta(minutes=1))
    await service.publish(redis, ttl_seconds=180)

    series = snapshot["series"]["BTC-USD|ONE_MINUTE"]
    assert series["sample_count"] == 2
    assert series["match_rate"] == 1.0
    assert snapshot["last_comparison_at"] == datetime.fromtimestamp(245, tz=timezone.utc).isoformat()
    assert snapshot["required_series_count"] == 1
    assert snapshot["validated_series_count"] == 1
    assert snapshot["required_series"] == ["BTC-USD|ONE_MINUTE"]
    redis.set.assert_awaited_once()
    assert redis.set.await_args.kwargs["ex"] == 180


@pytest.mark.asyncio
async def test_evidence_totals_restore_only_for_exact_requirement_generation():
    service = CandleParityService(reference_loader=AsyncMock(side_effect=lambda candle: candle))
    service.retain_series((("BTC-USD", "ONE_MINUTE"),), evidence_started_at=BASE_TIME)
    first_start = int(BASE_TIME.timestamp())
    for start in (first_start, first_start + 60, first_start + 120):
        service.enqueue_candles((_candle(start),))
        await service.run_ready(now=datetime.fromtimestamp(start + 65, tz=timezone.utc))
    payload = service.snapshot(now=BASE_TIME + timedelta(minutes=4))
    redis = AsyncMock()
    redis.get.return_value = json.dumps(payload)
    restored = CandleParityService(reference_loader=AsyncMock())
    restored.retain_series((("BTC-USD", "ONE_MINUTE"),), evidence_started_at=BASE_TIME)

    assert await restored.restore_snapshot(redis, now=BASE_TIME + timedelta(minutes=5)) == 1
    snapshot = restored.snapshot(now=BASE_TIME + timedelta(minutes=5))
    assert snapshot["totals"]["match"] == 3
    assert snapshot["last_comparison_at"] == payload["last_comparison_at"]
    assert snapshot["evidence_started_at"] == BASE_TIME.isoformat()


@pytest.mark.asyncio
async def test_exact_generation_restores_sparse_live_evidence_for_uncompared_series():
    requirements = (
        ("BTC-USD", "ONE_MINUTE"),
        ("ETH-USD", "ONE_MINUTE"),
    )
    source = CandleParityService(reference_loader=AsyncMock(side_effect=lambda candle: candle))
    source.retain_series(requirements, evidence_started_at=BASE_TIME)
    first_start = int(BASE_TIME.timestamp())
    for start in (first_start, first_start + 60, first_start + 120):
        source.enqueue_candles((_candle(start),))
        await source.run_ready(now=datetime.fromtimestamp(start + 65, tz=timezone.utc))
    payload = source.snapshot(now=BASE_TIME + timedelta(minutes=4))
    assert set(payload["series"]) == {"BTC-USD|ONE_MINUTE"}
    redis = AsyncMock()
    redis.get.return_value = json.dumps(payload)
    restored = CandleParityService(reference_loader=AsyncMock())
    restored.retain_series(requirements, evidence_started_at=BASE_TIME)

    assert await restored.restore_snapshot(redis, now=BASE_TIME + timedelta(minutes=5)) == 1
    snapshot = restored.snapshot(now=BASE_TIME + timedelta(minutes=5))
    assert snapshot["totals"]["match"] == 3
    assert snapshot["validated_series_count"] == 1
    assert restored.is_quarantined("ETH-USD", "ONE_MINUTE") is True


@pytest.mark.asyncio
async def test_generation_restore_retains_parity_totals_across_cohort_change():
    original_requirements = (
        ("BTC-USD", "ONE_MINUTE"),
        ("ETH-USD", "ONE_MINUTE"),
    )
    restored_requirements = (
        ("BTC-USD", "ONE_MINUTE"),
        ("SOL-USD", "ONE_MINUTE"),
    )
    source = CandleParityService(reference_loader=AsyncMock(side_effect=lambda candle: candle))
    source.retain_series(original_requirements, evidence_started_at=BASE_TIME)
    first_start = int(BASE_TIME.timestamp())
    for start in (first_start, first_start + 60, first_start + 120):
        source.enqueue_candles((_candle(start, product_id="BTC-USD"),))
        await source.run_ready(now=datetime.fromtimestamp(start + 65, tz=timezone.utc))
        source.enqueue_candles((_candle(start, product_id="ETH-USD"),))
        await source.run_ready(now=datetime.fromtimestamp(start + 65, tz=timezone.utc))
    redis = AsyncMock()
    redis.get.return_value = json.dumps(source.snapshot(now=BASE_TIME + timedelta(minutes=4)))
    restored = CandleParityService(reference_loader=AsyncMock())
    restored.retain_series(restored_requirements, evidence_started_at=BASE_TIME)

    assert await restored.restore_snapshot(redis, now=BASE_TIME + timedelta(minutes=5)) == 1

    snapshot = restored.snapshot(now=BASE_TIME + timedelta(minutes=5))
    assert snapshot["totals"]["match"] == 6
    assert set(snapshot["series"]) == {"BTC-USD|ONE_MINUTE"}
    assert restored.is_quarantined("SOL-USD", "ONE_MINUTE") is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("evidence_version", True),
        ("evidence_started_at", (BASE_TIME + timedelta(minutes=1)).isoformat()),
        ("required_series", ["ETH-USD|ONE_MINUTE"]),
        ("last_comparison_at", (BASE_TIME + timedelta(days=1)).isoformat()),
        ("totals", {"match": True, "publication_lag": 0, "missing": 0, "diverged": 0, "error": 0}),
        ("series", {
            "BTC-USD|ONE_MINUTE": {
                "sample_count": 1,
                "match_rate": 1.0,
                "last_status": "match",
                "consecutive_divergences": 0,
                "consecutive_matches": 0,
                "quarantined": False,
                "validated": True,
            },
        }),
    ],
)
async def test_malformed_or_wrong_generation_evidence_never_restores_totals_or_validation(field, value):
    source = CandleParityService(reference_loader=AsyncMock(side_effect=lambda candle: candle), recovery_threshold=1)
    source.retain_series((("BTC-USD", "ONE_MINUTE"),), evidence_started_at=BASE_TIME)
    source.enqueue_candles((_candle(60),))
    await source.run_ready(now=BASE_TIME + timedelta(seconds=65))
    payload = source.snapshot(now=BASE_TIME + timedelta(minutes=1))
    payload[field] = value
    redis = AsyncMock()
    redis.get.return_value = json.dumps(payload)
    restored = CandleParityService(reference_loader=AsyncMock(), recovery_threshold=1)
    restored.retain_series((("BTC-USD", "ONE_MINUTE"),), evidence_started_at=BASE_TIME)

    restored_count = await restored.restore_snapshot(redis, now=BASE_TIME + timedelta(minutes=2))

    snapshot = restored.snapshot(now=BASE_TIME + timedelta(minutes=2))
    assert restored_count == 0
    assert snapshot["totals"]["match"] == 0
    assert snapshot["validated_series_count"] == 0
    assert snapshot["last_comparison_at"] is None
    assert snapshot["series"] == {}


@pytest.mark.asyncio
async def test_missing_evidence_version_is_atomic_when_requirements_are_configured():
    source = CandleParityService(reference_loader=AsyncMock(side_effect=lambda candle: candle), recovery_threshold=1)
    source.retain_series((("BTC-USD", "ONE_MINUTE"),), evidence_started_at=BASE_TIME)
    source.enqueue_candles((_candle(60),))
    await source.run_ready(now=BASE_TIME + timedelta(seconds=65))
    payload = source.snapshot(now=BASE_TIME + timedelta(minutes=1))
    payload.pop("evidence_version")
    redis = AsyncMock()
    redis.get.return_value = json.dumps(payload)
    restored = CandleParityService(reference_loader=AsyncMock(), recovery_threshold=1)
    restored.retain_series((("BTC-USD", "ONE_MINUTE"),), evidence_started_at=BASE_TIME)

    assert await restored.restore_snapshot(redis, now=BASE_TIME + timedelta(minutes=2)) == 0
    assert restored.snapshot()["series"] == {}


@pytest.mark.asyncio
async def test_exact_generation_restores_validated_series_during_subthreshold_divergence():
    references = [_candle(start) for start in (60, 120, 180)] + [_candle(240, close="101")]
    source = CandleParityService(reference_loader=AsyncMock(side_effect=references))
    source.retain_series((("BTC-USD", "ONE_MINUTE"),), evidence_started_at=BASE_TIME)
    for start in (60, 120, 180, 240):
        source.enqueue_candles((_candle(start),))
        await source.run_ready(now=BASE_TIME + timedelta(seconds=start + 65))
    payload = source.snapshot(now=BASE_TIME + timedelta(minutes=6))
    assert payload["series"]["BTC-USD|ONE_MINUTE"]["validated"] is True
    assert payload["series"]["BTC-USD|ONE_MINUTE"]["last_status"] == "diverged"
    redis = AsyncMock()
    redis.get.return_value = json.dumps(payload)
    restored = CandleParityService(reference_loader=AsyncMock())
    restored.retain_series((("BTC-USD", "ONE_MINUTE"),), evidence_started_at=BASE_TIME)

    assert await restored.restore_snapshot(redis, now=BASE_TIME + timedelta(minutes=7)) == 1
    assert restored.snapshot()["validated_series_count"] == 1


@pytest.mark.asyncio
async def test_exact_generation_restores_validated_and_quarantined_latches_after_transient_error():
    for should_validate in (True, False):
        references = (
            [_candle(start) for start in (60, 120, 180)]
            if should_validate
            else [_candle(60, close="101"), _candle(120, close="101"), _candle(180, close="101")]
        )
        loader = AsyncMock(side_effect=[*references, RuntimeError("REST unavailable")])
        source = CandleParityService(reference_loader=loader)
        source.retain_series((("BTC-USD", "ONE_MINUTE"),), evidence_started_at=BASE_TIME)
        for start in (60, 120, 180, 240):
            source.enqueue_candles((_candle(start),))
            await source.run_ready(now=BASE_TIME + timedelta(seconds=start + 65))
        payload = source.snapshot(now=BASE_TIME + timedelta(minutes=6))
        redis = AsyncMock()
        redis.get.return_value = json.dumps(payload)
        restored = CandleParityService(reference_loader=AsyncMock())
        restored.retain_series((("BTC-USD", "ONE_MINUTE"),), evidence_started_at=BASE_TIME)

        assert await restored.restore_snapshot(redis, now=BASE_TIME + timedelta(minutes=7)) == 1
        state = restored.snapshot()["series"]["BTC-USD|ONE_MINUTE"]
        assert state["last_status"] == "error"
        assert state["validated"] is should_validate
        assert state["quarantined"] is not should_validate


@pytest.mark.asyncio
async def test_requirement_change_resets_parity_evidence_and_validation():
    service = CandleParityService(reference_loader=AsyncMock(side_effect=lambda candle: candle))
    service.retain_series((("BTC-USD", "ONE_MINUTE"),), evidence_started_at=BASE_TIME)
    first_start = int(BASE_TIME.timestamp())
    for start in (first_start, first_start + 60, first_start + 120):
        service.enqueue_candles((_candle(start),))
        await service.run_ready(now=datetime.fromtimestamp(start + 65, tz=timezone.utc))

    changed_at = BASE_TIME + timedelta(hours=1)
    service.retain_series(
        (("BTC-USD", "ONE_MINUTE"), ("ETH-USD", "ONE_MINUTE")),
        evidence_started_at=changed_at,
    )
    snapshot = service.snapshot(now=changed_at)

    assert snapshot["totals"]["match"] == 0
    assert snapshot["validated_series_count"] == 0
    assert snapshot["last_comparison_at"] is None
    assert snapshot["evidence_started_at"] == changed_at.isoformat()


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
