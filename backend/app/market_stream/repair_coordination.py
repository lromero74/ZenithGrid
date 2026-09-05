"""Retry backoff and result logging for bounded stream candle repair."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any

from app.market_stream.rest_budget import (
    STREAM_HISTORY_REPAIR_REQUESTS_PER_MINUTE,
    STREAM_LIVE_GAP_REPAIR_REQUESTS_PER_MINUTE,
    STREAM_PARITY_DIAGNOSTIC_REQUESTS_PER_MINUTE,
    STREAM_RECOVERY_EXERCISE_REPAIR_REQUESTS_PER_MINUTE,
    STREAM_REPLAY_REQUESTS_PER_MINUTE,
    STREAM_RESTART_RECOVERY_CANONICAL_REQUESTS_PER_MINUTE,
)


class LiveRepairTelemetry:
    """Bounded process-local accounting that cannot affect repair scheduling."""

    def __init__(self, *, logger: logging.Logger) -> None:
        self.logger = logger
        self.counters = {
            "live_gap_attempts": 0,
            "live_gap_completed": 0,
            "live_gap_repaired": 0,
            "live_gap_still_degraded": 0,
            "live_gap_errors": 0,
            "live_gap_deferred": 0,
            "iteration_failures": 0,
            "telemetry_failures": 0,
        }
        self.active: dict[tuple[str, str], dict[str, Any]] = {}

    def retain(self, live_gap_keys: set[tuple[str, str]]) -> None:
        self.active = {key: state for key, state in self.active.items() if key in live_gap_keys}

    def record_result(
        self,
        *,
        live_gap_keys: set[tuple[str, str]],
        gap_windows: dict[tuple[str, str], tuple[int, int]],
        completed: set[tuple[str, str]],
        deferred: set[tuple[str, str]],
        errors: set[tuple[str, str]],
        degraded: set[tuple[str, str]],
        checked_at: datetime,
    ) -> None:
        try:
            self._record_result(
                live_gap_keys=live_gap_keys, gap_windows=gap_windows, completed=completed,
                deferred=deferred, errors=errors, degraded=degraded, checked_at=checked_at,
            )
        except Exception as exc:
            self.counters["telemetry_failures"] += 1
            self.logger.warning("Streaming candle repair telemetry failed: %s", exc)

    def _record_result(
        self,
        *,
        live_gap_keys: set[tuple[str, str]],
        gap_windows: dict[tuple[str, str], tuple[int, int]],
        completed: set[tuple[str, str]],
        deferred: set[tuple[str, str]],
        errors: set[tuple[str, str]],
        degraded: set[tuple[str, str]],
        checked_at: datetime,
    ) -> None:
        attempted = live_gap_keys & (completed | errors)
        completed_live = live_gap_keys & completed
        repaired = completed_live - degraded
        still_degraded = completed_live & degraded
        for name, count in (
            ("live_gap_attempts", len(attempted)),
            ("live_gap_completed", len(completed_live)),
            ("live_gap_repaired", len(repaired)),
            ("live_gap_still_degraded", len(still_degraded)),
            ("live_gap_errors", len(live_gap_keys & errors)),
            ("live_gap_deferred", len(live_gap_keys & deferred)),
        ):
            self.counters[name] += count
        for key in live_gap_keys & degraded:
            previous = self.active.get(key, {})
            outcome = "completed_degraded" if key in completed else "error" if key in errors else "deferred"
            self.active[key] = {
                "attempts": previous.get("attempts", 0) + (1 if key in attempted else 0),
                "last_outcome": outcome,
                "last_attempt_at": checked_at.isoformat(),
                "gap_window": list(gap_windows[key]) if key in gap_windows else None,
            }
        for key in repaired:
            self.active.pop(key, None)

    def record_iteration_failure(
        self,
        *,
        live_gap_keys: set[tuple[str, str]],
        attempted_live_keys: set[tuple[str, str]],
        gap_windows: dict[tuple[str, str], tuple[int, int]],
        checked_at: datetime,
    ) -> None:
        try:
            self._record_iteration_failure(
                live_gap_keys=live_gap_keys, attempted_live_keys=attempted_live_keys,
                gap_windows=gap_windows, checked_at=checked_at,
            )
        except Exception as exc:
            self.counters["telemetry_failures"] += 1
            self.logger.warning("Streaming candle repair telemetry failed: %s", exc)

    def _record_iteration_failure(
        self,
        *,
        live_gap_keys: set[tuple[str, str]],
        attempted_live_keys: set[tuple[str, str]],
        gap_windows: dict[tuple[str, str], tuple[int, int]],
        checked_at: datetime,
    ) -> None:
        self.counters["iteration_failures"] += 1
        self.counters["live_gap_attempts"] += len(attempted_live_keys)
        self.counters["live_gap_errors"] += len(attempted_live_keys)
        for key in live_gap_keys:
            previous = self.active.get(key, {})
            self.active[key] = {
                "attempts": previous.get("attempts", 0) + (1 if key in attempted_live_keys else 0),
                "last_outcome": "iteration_failed",
                "last_attempt_at": checked_at.isoformat(),
                "gap_window": list(gap_windows[key]) if key in gap_windows else None,
            }

    def __call__(self) -> dict[str, Any]:
        sampled = dict(sorted(self.active.items())[:100])
        return {
            **self.counters,
            "active_live_gap_count": len(self.active),
            "active_live_gaps": {
                f"{product_id}|{timeframe}": {
                    **state,
                    "gap_window": list(state["gap_window"]) if state["gap_window"] is not None else None,
                }
                for (product_id, timeframe), state in sampled.items()
            },
        }


def rebalance_rest_budget(
    rest_budget: Any,
    candle_pipeline: Any,
    repair_not_before: dict[tuple[str, str], float],
    *,
    at: datetime | None = None,
    restart_recovery_pending: bool = False,
    recovery_exercise_pending: bool = False,
    canonical_product_count: int = 0,
) -> None:
    if rest_budget is None:
        return
    checked_at = at or datetime.now(timezone.utc)
    warming = bool(candle_pipeline.get_warming_requirements())
    gaps = set(candle_pipeline.get_gap_requirements())
    restart_gaps = set(candle_pipeline.get_gap_requirements(restart_only=True))
    live_gaps = gaps - restart_gaps
    pending = candle_pipeline.get_repair_requirements(now=checked_at)
    live_repair_pending = any(key in live_gaps for key in pending)
    restart_repair_pending = any(
        key in restart_gaps
        and repair_not_before.get(key, 0) <= checked_at.timestamp()
        for key in pending
    )
    background_repair_pending = any(
        warming and key not in gaps and repair_not_before.get(key, 0) <= checked_at.timestamp()
        for key in pending
    )
    budget_snapshot = rest_budget.snapshot()
    effective_maximum = budget_snapshot.get("effective_max_requests_per_minute")
    maximum = (
        effective_maximum
        if isinstance(effective_maximum, int) and not isinstance(effective_maximum, bool) and effective_maximum > 0
        else rest_budget.max_requests_per_minute
    )
    replay = min(STREAM_REPLAY_REQUESTS_PER_MINUTE, maximum - 1)
    available = maximum - replay
    if recovery_exercise_pending and live_repair_pending:
        repair = min(STREAM_RECOVERY_EXERCISE_REPAIR_REQUESTS_PER_MINUTE, available - 1)
        rest_budget.set_owner_limits(repair=repair, canonical=available - repair, parity=0, replay=replay)
    elif live_repair_pending:
        repair = min(STREAM_LIVE_GAP_REPAIR_REQUESTS_PER_MINUTE, available - 1)
        rest_budget.set_owner_limits(repair=repair, canonical=available - repair, parity=0, replay=replay)
    elif restart_recovery_pending and restart_repair_pending:
        canonical = min(STREAM_RESTART_RECOVERY_CANONICAL_REQUESTS_PER_MINUTE, max(0, available - 1))
        rest_budget.set_owner_limits(repair=available - canonical, canonical=canonical, parity=0, replay=replay)
    elif restart_repair_pending or background_repair_pending:
        repair = min(STREAM_HISTORY_REPAIR_REQUESTS_PER_MINUTE, available - 1)
        remaining = available - repair
        parity = min(STREAM_PARITY_DIAGNOSTIC_REQUESTS_PER_MINUTE, max(0, remaining - 1))
        if background_repair_pending and canonical_product_count > 0:
            # Reserve one current-candle request per physical product before
            # assigning spare capacity to strategy histories still warming.
            repair = max(repair, available - parity - canonical_product_count)
            remaining = available - repair
        rest_budget.set_owner_limits(repair=repair, canonical=remaining - parity, parity=parity, replay=replay)
    else:
        parity = min(STREAM_PARITY_DIAGNOSTIC_REQUESTS_PER_MINUTE, max(0, available - 1))
        rest_budget.set_owner_limits(repair=0, canonical=available - parity, parity=parity, replay=replay)


def update_repair_backoff(
    attempted: set[tuple[str, str]],
    degraded: dict[tuple[str, str], int],
    *,
    failures: dict[tuple[str, str], int],
    not_before: dict[tuple[str, str], float],
    interval_seconds: int,
    checked_at: datetime,
    live_gap_keys: set[tuple[str, str]] | None = None,
) -> None:
    live_gap_keys = live_gap_keys or set()
    for key in attempted:
        if key not in degraded:
            failures.pop(key, None)
            not_before.pop(key, None)
            continue
        failure_count = failures.get(key, 0) + 1
        failures[key] = failure_count
        delay = interval_seconds if key in live_gap_keys else min(
            interval_seconds * (2 ** min(failure_count - 1, 6)),
            3600,
        )
        not_before[key] = checked_at.timestamp() + delay


def log_repair_result(result: Any, *, logger: logging.Logger) -> None:
    if result.errors:
        samples = "; ".join(
            f"{product_id}/{timeframe}: {str(error)[:160]}"
            for (product_id, timeframe), error in sorted(result.errors.items())[:3]
        )
        logger.warning(
            "Streaming candle repair errors: series=%s samples=%s",
            len(result.errors),
            samples,
        )
    if result.deferred:
        logger.info("Streaming candle repair deferred by request budget: series=%s", len(result.deferred))


async def publish_parity_forever(
    parity_service: Any,
    redis: Any,
    *,
    sleep: Callable[[float], Awaitable[None]],
    logger: logging.Logger,
) -> None:
    while True:
        try:
            await parity_service.publish(redis, ttl_seconds=180)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Streaming candle parity publish failed: %s", exc)
        await sleep(60)
