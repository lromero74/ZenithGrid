"""Once-a-minute public-request health telemetry (T-prod-stall-fix-v3).

Loop-lag sample plus per-endpoint-class minute counts plus the ordinary
reservation queue depth, one log line per minute. Additive only: nothing
here paces, limits, or otherwise touches request flow. The queue depth is
supplied by the pacer owner via :func:`set_queue_depth_provider`, so this
module never imports pacer state (no import cycles).
"""

import asyncio
import logging
import threading
import time
from typing import Callable

logger = logging.getLogger(__name__)

# Same seam as public_market_data: deterministic-clock callers may replace
# this module's ``asyncio`` reference.
_asyncio = asyncio

# Minute buckets guarded by their own tiny lock so the hot request path
# never contends with the pacer lock.
_endpoint_telemetry_lock = threading.Lock()
_endpoint_minute_counts: dict[str, int] = {
    "ticker": 0,
    "candles": 0,
    "products": 0,
    "other": 0,
}
_endpoint_minute_started: float = 0.0

_queue_depth_provider: Callable[[], int] = lambda: 0


def set_queue_depth_provider(fn: Callable[[], int]) -> None:
    """Register the ordinary-reservation queue-depth source."""
    global _queue_depth_provider
    _queue_depth_provider = fn


def _endpoint_class(endpoint: str) -> str:
    """Classify a public endpoint for the per-minute telemetry line."""
    if endpoint.endswith("/ticker"):
        return "ticker"
    if "/candles" in endpoint:
        return "candles"
    if endpoint.endswith("/market/products") or "product_book" in endpoint:
        return "products"
    return "other"


def _record_endpoint_request(endpoint: str) -> None:
    """Count one public request into the current minute bucket."""
    with _endpoint_telemetry_lock:
        global _endpoint_minute_started
        now = time.monotonic()
        if _endpoint_minute_started == 0.0:
            _endpoint_minute_started = now
        _endpoint_minute_counts[_endpoint_class(endpoint)] += 1


def _snapshot_endpoint_minute() -> dict[str, int]:
    """Snapshot and reset the current minute bucket (one line per minute)."""
    with _endpoint_telemetry_lock:
        global _endpoint_minute_started
        snapshot = dict(_endpoint_minute_counts)
        for key in _endpoint_minute_counts:
            _endpoint_minute_counts[key] = 0
        _endpoint_minute_started = time.monotonic()
        return snapshot


async def log_public_request_health(
    sample_delay: float = 1.0,
    lag_warning_threshold: float = 2.0,
) -> str:
    """Log one health line: loop-lag sample, per-class minute counts, and
    the ordinary-reservation queue depth. Returns the minute line.

    The lag sample sleeps ``sample_delay`` and reports overshoot; an
    overshoot beyond ``lag_warning_threshold`` warns immediately (a blocked
    loop). Intended to run once a minute (see
    :func:`public_request_health_probe`); tests drive it with tiny delays.
    """
    start = time.monotonic()
    await _asyncio.sleep(sample_delay)
    lag = time.monotonic() - start - sample_delay
    if lag > lag_warning_threshold:
        logger.warning(
            "Public request loop-lag %.2fs over a %.2fs sleep "
            "(event loop blocked; public requests may be self-queued)",
            lag,
            sample_delay,
        )
    queue_depth = _queue_depth_provider()
    counts = _snapshot_endpoint_minute()
    line = (
        "Public request health: loop-lag %.2fs, minute counts "
        "ticker=%d candles=%d products=%d other=%d, ordinary_queue_depth=%d"
        % (
            lag,
            counts["ticker"],
            counts["candles"],
            counts["products"],
            counts["other"],
            queue_depth,
        )
    )
    logger.info(line)
    return line


async def public_request_health_probe(interval_seconds: float = 60.0) -> None:
    """Run :func:`log_public_request_health` forever, once per interval.

    NOT started automatically: the trader wires this with
    ``asyncio.create_task(public_request_health_probe())`` on its loop
    when it wants the minute line. Cancelling the task stops the probe.
    """
    while True:
        await _asyncio.sleep(interval_seconds)
        await log_public_request_health()
