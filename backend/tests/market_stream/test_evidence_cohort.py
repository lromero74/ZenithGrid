from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.market_stream.evidence_cohort import (
    EVIDENCE_GENERATION,
    EVIDENCE_GENERATION_REDIS_KEY,
    restore_evidence_cohort,
)


def test_evidence_generation_invalidates_startup_gap_sla_breached_acceptance_cohorts():
    assert EVIDENCE_GENERATION == "canonical-one-minute-cohort-v10"


@pytest.mark.asyncio
async def test_generation_change_resets_acceptance_and_parity_without_restoring_stale_snapshots():
    requirements = {("BTC-USD", "ONE_MINUTE"): 20}
    started_at = datetime(2026, 8, 11, 17, 30, tzinfo=timezone.utc)
    acceptance = MagicMock()
    acceptance.window_started_at = datetime(2026, 8, 11, 12, tzinfo=timezone.utc)
    acceptance.evidence_started_at = None
    parity = MagicMock()
    parity.drain_quarantine_transitions.return_value = ()
    parity.capacity_exhausted = False
    redis = AsyncMock()
    redis.get.return_value = "previous-canonical-generation"
    pipeline = AsyncMock()

    await restore_evidence_cohort(
        acceptance_tracker=acceptance,
        parity_service=parity,
        redis=redis,
        requirements=requirements,
        candle_pipeline=pipeline,
        started_at=started_at,
        logger=MagicMock(),
    )

    acceptance.configure_series.assert_called_once_with(
        requirements,
        started_at=started_at,
        reset_reason="evidence_generation_changed",
    )
    acceptance.restore_snapshot.assert_not_called()
    parity.restore_snapshot.assert_not_called()
    parity.retain_series.assert_called_once_with(requirements, evidence_started_at=started_at)
    parity.reset_evidence.assert_called_once_with(started_at)
    redis.set.assert_awaited_once_with(EVIDENCE_GENERATION_REDIS_KEY, EVIDENCE_GENERATION)
    pipeline.apply_parity_quarantine.assert_awaited_once_with(
        (("BTC-USD", "ONE_MINUTE", True),),
    )


@pytest.mark.asyncio
async def test_restore_uses_acceptance_readiness_as_the_parity_evidence_boundary():
    requirements = {("BTC-USD", "ONE_MINUTE"): 20}
    started_at = datetime(2026, 8, 11, 17, 30, tzinfo=timezone.utc)
    readiness_at = started_at + timedelta(minutes=2)
    acceptance = MagicMock()
    acceptance.window_started_at = started_at
    acceptance.evidence_started_at = readiness_at
    acceptance.restore_snapshot = AsyncMock(return_value=True)
    parity = MagicMock()
    parity.drain_quarantine_transitions.return_value = ()
    parity.capacity_exhausted = False
    parity.restore_snapshot = AsyncMock(return_value=0)
    redis = AsyncMock()
    redis.get.return_value = EVIDENCE_GENERATION
    pipeline = AsyncMock()

    await restore_evidence_cohort(
        acceptance_tracker=acceptance,
        parity_service=parity,
        redis=redis,
        requirements=requirements,
        candle_pipeline=pipeline,
        started_at=started_at,
        logger=MagicMock(),
    )

    acceptance.restore_snapshot.assert_awaited_once_with(redis, requirements, now=started_at)
    parity.retain_series.assert_called_once_with(requirements, evidence_started_at=readiness_at)
    parity.restore_snapshot.assert_awaited_once_with(redis, now=started_at)
    parity.reset_evidence.assert_not_called()
