"""Phase 3 acceptance and parity evidence cohort lifecycle."""

from datetime import datetime
from typing import Any


async def restore_evidence_cohort(
    *,
    acceptance_tracker: Any,
    parity_service: Any,
    redis: Any,
    requirements: dict[tuple[str, str], int],
    candle_pipeline: Any,
    started_at: datetime,
    logger: Any,
) -> None:
    """Restore a bounded shadow cohort or initialize its fail-closed evidence."""
    if acceptance_tracker is not None:
        if requirements:
            try:
                await acceptance_tracker.restore_snapshot(redis, requirements, now=started_at)
            except Exception as exc:
                logger.warning("Streaming acceptance snapshot restore failed; starting a new window: %s", exc)
                acceptance_tracker.configure_series(
                    requirements,
                    started_at=started_at,
                    reset_reason="snapshot_restore_failed",
                )
        else:
            acceptance_tracker.clear_series()
    if parity_service is None:
        return
    evidence_started_at = (
        acceptance_tracker.window_started_at
        if acceptance_tracker is not None and isinstance(acceptance_tracker.window_started_at, datetime)
        else started_at
    )
    parity_service.retain_series(requirements, evidence_started_at=evidence_started_at)
    transitions = tuple((product_id, timeframe, True) for product_id, timeframe in requirements)
    try:
        await parity_service.restore_snapshot(redis, now=started_at)
    except Exception as exc:
        logger.warning("Streaming candle parity snapshot restore failed; retaining fail-closed state: %s", exc)
    transitions += parity_service.drain_quarantine_transitions()
    if parity_service.capacity_exhausted is True:
        transitions += tuple((product_id, timeframe, True) for product_id, timeframe in requirements)
    await candle_pipeline.apply_parity_quarantine(transitions)
