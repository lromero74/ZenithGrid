from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.market_stream.evidence_cohort import (
    EVIDENCE_GENERATION,
    EVIDENCE_GENERATION_REDIS_KEY,
    restore_evidence_cohort,
)


@pytest.mark.asyncio
async def test_generation_change_resets_acceptance_and_parity_without_restoring_stale_snapshots():
    requirements = {("BTC-USD", "ONE_MINUTE"): 20}
    started_at = datetime(2026, 8, 11, 17, 30, tzinfo=timezone.utc)
    acceptance = MagicMock()
    acceptance.window_started_at = datetime(2026, 8, 11, 12, tzinfo=timezone.utc)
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
