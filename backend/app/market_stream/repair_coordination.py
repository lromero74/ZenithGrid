"""Retry backoff and result logging for bounded stream candle repair."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any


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
