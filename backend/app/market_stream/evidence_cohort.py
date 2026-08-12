"""Phase 3 acceptance and parity evidence cohort lifecycle."""

from datetime import datetime
from typing import Any


EVIDENCE_GENERATION_REDIS_KEY = "zenith:market-stream:evidence-generation"
EVIDENCE_GENERATION = "canonical-one-minute-cohort-v25"


async def restore_evidence_cohort(
    *,
    acceptance_tracker: Any,
    parity_service: Any,
    redis: Any,
    requirements: dict[tuple[str, str], int],
    candle_pipeline: Any,
    started_at: datetime,
    logger: Any,
) -> bool:
    """Restore a bounded shadow cohort or initialize its fail-closed evidence."""
    try:
        stored_generation = await redis.get(EVIDENCE_GENERATION_REDIS_KEY)
    except Exception as exc:
        logger.warning("Streaming evidence generation lookup failed; resetting evidence: %s", exc)
        stored_generation = None
    generation_changed = stored_generation != EVIDENCE_GENERATION

    if acceptance_tracker is not None:
        if generation_changed and requirements:
            acceptance_tracker.configure_series(
                requirements,
                started_at=started_at,
                reset_reason="evidence_generation_changed",
            )
        elif requirements:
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
        if generation_changed:
            try:
                await redis.set(EVIDENCE_GENERATION_REDIS_KEY, EVIDENCE_GENERATION)
            except Exception as exc:
                logger.warning("Streaming evidence generation update failed: %s", exc)
        return generation_changed
    evidence_started_at = (
        started_at if generation_changed else acceptance_tracker.evidence_started_at
        if acceptance_tracker is not None and isinstance(acceptance_tracker.evidence_started_at, datetime)
        else started_at
    )
    canonical_requirements = {
        key: value for key, value in requirements.items() if key[1] == "ONE_MINUTE"
    }
    parity_service.retain_series(canonical_requirements, evidence_started_at=evidence_started_at)
    transitions = tuple((product_id, timeframe, True) for product_id, timeframe in canonical_requirements)
    if generation_changed:
        parity_service.reset_evidence(started_at)
    else:
        try:
            await parity_service.restore_snapshot(redis, now=started_at)
        except Exception as exc:
            logger.warning("Streaming candle parity snapshot restore failed; retaining fail-closed state: %s", exc)
    transitions += parity_service.drain_quarantine_transitions()
    if parity_service.capacity_exhausted is True:
        transitions += tuple((product_id, timeframe, True) for product_id, timeframe in requirements)
    await candle_pipeline.apply_parity_quarantine(transitions)
    if generation_changed:
        try:
            await redis.set(EVIDENCE_GENERATION_REDIS_KEY, EVIDENCE_GENERATION)
        except Exception as exc:
            logger.warning("Streaming evidence generation update failed: %s", exc)
    return generation_changed
