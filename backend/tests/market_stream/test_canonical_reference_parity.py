"""Verified REST-only closes can recover canonical readiness without fake raw evidence."""
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from app.market_stream.models import ClosedCandle
from app.market_stream.parity import CandleParityService


@pytest.fixture
def references():
    return tuple(
        ClosedCandle(
            product_id="ETH-BTC", timeframe="ONE_MINUTE", start=start,
            open=Decimal("0.03"), high=Decimal("0.03"), low=Decimal("0.03"),
            close=Decimal("0.03"), volume=Decimal("0"), trade_count=0,
        )
        for start in (180, 240, 300)
    )


def test_verified_references_recover_after_distinct_closes_without_raw_samples(references):
    service = CandleParityService(recovery_threshold=3)
    service.retain_series((("ETH-BTC", "ONE_MINUTE"),))
    now = datetime.fromtimestamp(600, timezone.utc)
    service.record_canonical_references((references[0],) * 3, compared_at=now)
    assert service.is_quarantined("ETH-BTC", "ONE_MINUTE")
    assert service.snapshot()["totals"]["match"] == 1
    service.record_canonical_references(references, compared_at=now)
    assert not service.is_quarantined("ETH-BTC", "ONE_MINUTE")
    snapshot = service.snapshot()
    assert snapshot["totals"]["match"] == 3
    assert sum(snapshot["raw_observation_totals"].values()) == 0
    assert snapshot["requests_this_minute"] == 0
    assert snapshot["series"]["ETH-BTC|ONE_MINUTE"]["raw_last_stream_candle"] is None
    assert snapshot["series"]["ETH-BTC|ONE_MINUTE"]["last_stream_candle"] is None
    assert service.drain_quarantine_transitions() == (("ETH-BTC", "ONE_MINUTE", False),)


def test_reference_evidence_honors_cohort_and_reset(references):
    service = CandleParityService(recovery_threshold=1)
    now = datetime.fromtimestamp(600, timezone.utc)
    service.retain_series((("BTC-USD", "ONE_MINUTE"),))
    assert service.record_canonical_references(references, compared_at=now) == ()
    assert service.snapshot()["series"] == {}
    service.retain_series((("ETH-BTC", "ONE_MINUTE"),))
    service.record_canonical_references(references, compared_at=now)
    service.reset_evidence(now)
    assert service.is_quarantined("ETH-BTC", "ONE_MINUTE")
    assert service.snapshot()["totals"]["match"] == 0


def test_replayed_old_reference_cannot_recover_after_cache_eviction(references):
    service = CandleParityService(recovery_threshold=3, max_pending=1)
    now = datetime.fromtimestamp(600, timezone.utc)
    service.record_canonical_references(references[:2], compared_at=now)
    service.record_canonical_references((references[0],), compared_at=now)
    assert service.is_quarantined("ETH-BTC", "ONE_MINUTE")
    assert service.snapshot()["totals"]["match"] == 2


def test_reference_requires_aware_time_and_closed_bucket(references):
    service = CandleParityService(recovery_threshold=1)
    with pytest.raises(ValueError, match="timezone-aware"):
        service.record_canonical_references(references, compared_at=datetime(2026, 9, 12))
    result = service.record_canonical_references(references, compared_at=datetime.fromtimestamp(180, timezone.utc))
    assert result == ()
    assert service.snapshot()["totals"]["match"] == 0


def test_reference_already_compared_with_raw_is_not_additional_recovery_evidence(references):
    service = CandleParityService(recovery_threshold=3)
    now = datetime.fromtimestamp(600, timezone.utc)
    service.record_canonical_pairs(((references[0], references[0]),), compared_at=now)
    service.record_canonical_references(references[:2], compared_at=now)
    assert service.is_quarantined("ETH-BTC", "ONE_MINUTE")
    assert service.snapshot()["totals"]["match"] == 2
    assert service.snapshot()["raw_observation_totals"]["match"] == 1


def test_reference_recovers_quarantine_only_after_full_threshold(references):
    from app.market_stream.parity import ParityResult, ParityStatus

    service = CandleParityService(recovery_threshold=3, divergence_threshold=1)
    service._record_result(ParityResult("ETH-BTC", "ONE_MINUTE", 120, ParityStatus.MISSING))
    now = datetime.fromtimestamp(600, timezone.utc)
    service.record_canonical_references(references[:2], compared_at=now)
    assert service.is_quarantined("ETH-BTC", "ONE_MINUTE")
    service.record_canonical_references(references[2:], compared_at=now)
    assert not service.is_quarantined("ETH-BTC", "ONE_MINUTE")
    assert service.is_quarantined("LTC-BTC", "ONE_MINUTE")


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy_snapshot", [False, True])
async def test_exact_epoch_restore_retains_distinct_reference_boundary(references, legacy_snapshot):
    import json
    from unittest.mock import AsyncMock

    epoch = datetime.fromtimestamp(100, timezone.utc)
    now = datetime.fromtimestamp(600, timezone.utc)
    cohort = (("ETH-BTC", "ONE_MINUTE"),)
    source = CandleParityService(recovery_threshold=3)
    source.retain_series(cohort, evidence_started_at=epoch)
    source.record_canonical_references(references[:2], compared_at=now)
    snapshot = source.snapshot(now=now)
    assert snapshot["series"]["ETH-BTC|ONE_MINUTE"]["last_stream_candle"] is None
    if legacy_snapshot:
        snapshot["series"]["ETH-BTC|ONE_MINUTE"].pop("last_start")
    restored = CandleParityService(recovery_threshold=3)
    restored.retain_series(cohort, evidence_started_at=epoch)
    assert await restored.restore_snapshot(AsyncMock(get=AsyncMock(return_value=json.dumps(snapshot))), now=now) == 1
    restored.record_canonical_references(references[:2], compared_at=now)
    assert restored.is_quarantined("ETH-BTC", "ONE_MINUTE")
    assert restored.snapshot()["totals"]["match"] == 2
    if legacy_snapshot:
        from dataclasses import replace

        fresh = replace(references[2], start=600)
        restored.record_canonical_references((fresh,), compared_at=datetime.fromtimestamp(900, timezone.utc))
    else:
        restored.record_canonical_references(references[2:], compared_at=now)
    assert not restored.is_quarantined("ETH-BTC", "ONE_MINUTE")
