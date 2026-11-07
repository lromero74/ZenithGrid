"""Once-a-minute public-request health telemetry (T-prod-stall-fix-v3).

Loop-lag sample plus per-endpoint-class minute counts plus the ordinary
reservation queue depth, one log line per minute. Additive only: nothing
here paces, limits, or otherwise touches request flow. The queue depth is
supplied by the pacer owner via :func:`set_queue_depth_provider`, so this
module never imports pacer state (no import cycles).

Attribution rules for the per-caller breakdown (T-incr0-caller-counters):

- Innermost label wins: nested :func:`caller_scope` / :func:`with_caller`
  scopes override outer ones and restore them on exit. A paper account's
  fetches made from inside ``process_bot_pair`` therefore count as
  ``paper``, not ``pair_processor`` — read the line with account mode in
  mind.
- Counting happens at ``_public_request`` entry, which runs only AFTER
  ``api_cache`` hits and cache single-flight coalescing. Cache hits and
  coalesced followers never reach ``_public_request`` and are NOT counted;
  the label on a shared fetch is the caller who started the physical fetch
  (the leader). The line measures REST load on the pacer, not demand.
- ContextVars propagate into tasks created inside the scope
  (``asyncio.gather`` / ``create_task`` children inherit the label);
  set the scope at the entry point, not around each fetch.
- The line shows the top 5 callers by total; the tail folds into the
  ``other`` bucket and can merge with the genuine ``other`` label, so
  parsers must treat ``other`` as approximate while ``.callers`` on the
  returned :class:`HealthLine` is exact.
"""

import asyncio
import contextlib
import contextvars
import functools
import logging
import threading
import time
from typing import Callable, Iterator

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

# FIXED caller enum (T-incr0-caller-counters): bounded cardinality — no
# product ids, no account ids, no user input in labels. Anything unknown or
# oversized folds into CALLER_OTHER. Labels carry no account data (rule 12).
CALLER_PAIR_PROCESSOR = "pair_processor"
CALLER_STREAM_REPAIR = "stream_repair"
CALLER_STREAM_CANONICAL = "stream_canonical"
CALLER_GAP_REPAIR = "gap_repair"
CALLER_DELIST_RISK = "delist_risk"
CALLER_PAPER = "paper"
CALLER_REBALANCE = "rebalance"
CALLER_BUY_EXECUTOR = "buy_executor"
CALLER_SELL_EXECUTOR = "sell_executor"
CALLER_STREAM_PARITY = "stream_parity"
CALLER_SIGNAL_PROCESSOR = "signal_processor"
CALLER_ROUTER = "router"
CALLER_OTHER = "other"
CALLER_LABELS = frozenset(
    {
        CALLER_PAIR_PROCESSOR,
        CALLER_STREAM_REPAIR,
        CALLER_STREAM_CANONICAL,
        CALLER_GAP_REPAIR,
        CALLER_DELIST_RISK,
        CALLER_PAPER,
        CALLER_REBALANCE,
        CALLER_BUY_EXECUTOR,
        CALLER_SELL_EXECUTOR,
        CALLER_STREAM_PARITY,
        CALLER_SIGNAL_PROCESSOR,
        CALLER_ROUTER,
        CALLER_OTHER,
    }
)
_MAX_CALLER_LABEL_LEN = 32

# Same pattern as public_request_tier in public_market_data: unlabelled => other.
public_request_caller: contextvars.ContextVar[str] = contextvars.ContextVar(
    "public_request_caller", default=CALLER_OTHER
)

_caller_minute_counts: dict[tuple[str, str], int] = {}


@contextlib.contextmanager
def caller_scope(name: str) -> Iterator[None]:
    """Label public requests made inside the block with a fixed caller name."""
    label = (
        name
        if isinstance(name, str)
        and len(name) <= _MAX_CALLER_LABEL_LEN
        and name in CALLER_LABELS
        else CALLER_OTHER
    )
    token = public_request_caller.set(label)
    try:
        yield
    finally:
        public_request_caller.reset(token)


def with_caller(name: str) -> Callable:
    """Decorate an async entry point so its public requests carry a label.

    Same ContextVar as :func:`caller_scope` (one-line use on large entry
    functions where wrapping the body would reindent everything); nested
    scopes still win and restore correctly.
    """

    def decorate(fn: Callable) -> Callable:
        @functools.wraps(fn)
        async def wrapper(*args: object, **kwargs: object) -> object:
            with caller_scope(name):
                return await fn(*args, **kwargs)

        return wrapper

    return decorate


_queue_depth_provider: Callable[[], int] = lambda: 0
_pool_stats_provider: Callable[[], dict] = lambda: {
    "pool_in_use": 0,
    "pool_idle": 0,
    "pool_loops": 0,
    "active_tickets": 0,
    "client_recycles": 0,
}


def set_queue_depth_provider(fn: Callable[[], int]) -> None:
    """Register the ordinary-reservation queue-depth source."""
    global _queue_depth_provider
    _queue_depth_provider = fn


def set_pool_stats_provider(fn: Callable[[], dict]) -> None:
    """Register the pooled-connection stats source (T-prod-pool-leak-v3643)."""
    global _pool_stats_provider
    _pool_stats_provider = fn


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
    cls = _endpoint_class(endpoint)
    with _endpoint_telemetry_lock:
        _endpoint_minute_counts[cls] += 1
        key = (public_request_caller.get(), cls)
        _caller_minute_counts[key] = _caller_minute_counts.get(key, 0) + 1


def _snapshot_endpoint_minute() -> dict[str, int]:
    """Snapshot and reset the current minute bucket (one line per minute)."""
    with _endpoint_telemetry_lock:
        snapshot = dict(_endpoint_minute_counts)
        for key in _endpoint_minute_counts:
            _endpoint_minute_counts[key] = 0
        return snapshot


def _snapshot_caller_minute() -> dict[tuple[str, str], int]:
    """Snapshot and reset the per-(caller, class) minute bucket."""
    with _endpoint_telemetry_lock:
        snapshot = dict(_caller_minute_counts)
        _caller_minute_counts.clear()
        return snapshot


class HealthLine(str):
    """Minute line plus the exact per-(caller, class) dict for tests."""

    callers: dict[tuple[str, str], int]


_TOP_CALLERS_ON_LINE = 5


def _format_caller_breakdown(
    snapshot: dict[tuple[str, str], int],
) -> str:
    """Compact per-caller totals; tail callers fold into 'other'."""
    totals: dict[str, int] = {}
    for (caller, _cls), count in snapshot.items():
        totals[caller] = totals.get(caller, 0) + count
    ranked = sorted(totals.items(), key=lambda item: (-item[1], item[0]))
    head, tail = ranked[:_TOP_CALLERS_ON_LINE], ranked[_TOP_CALLERS_ON_LINE:]
    parts = [f"{caller}:{count}" for caller, count in head]
    rest = sum(count for _, count in tail)
    if rest:
        merged = next(
            (i for i, part in enumerate(parts) if part.startswith("other:")), None
        )
        if merged is None:
            parts.append(f"other:{rest}")
        else:
            caller, count = head[merged]
            parts[merged] = f"other:{count + rest}"
    return ",".join(parts)


async def log_public_request_health(
    sample_delay: float = 1.0,
    lag_warning_threshold: float = 2.0,
) -> str:
    """Log one health line: loop-lag sample, per-class minute counts, the
    per-caller breakdown, the ordinary-reservation queue depth, and
    pooled-connection stats. Returns the minute line (a HealthLine: str
    with the exact per-(caller, class) dict on .callers).

    Emitted at WARNING: prod leaves LOG_LEVEL unset, where the root level
    stays WARNING and an INFO line would be dropped. The lag sample sleeps
    ``sample_delay`` and reports overshoot; an overshoot beyond
    ``lag_warning_threshold`` warns immediately (a blocked loop). Intended
    to run once a minute (see :func:`public_request_health_probe`); tests
    drive it with tiny delays.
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
    callers = _snapshot_caller_minute()
    pool = _pool_stats_provider()
    line = HealthLine(
        "Public request health: loop-lag %.2fs, minute counts "
        "ticker=%d candles=%d products=%d other=%d, callers=%s, "
        "ordinary_queue_depth=%d, "
        "pool_in_use=%d pool_idle=%d loops=%d, active_tickets=%d, client_recycles=%d"
        % (
            lag,
            counts["ticker"],
            counts["candles"],
            counts["products"],
            counts["other"],
            _format_caller_breakdown(callers),
            queue_depth,
            pool["pool_in_use"],
            pool["pool_idle"],
            pool["pool_loops"],
            pool["active_tickets"],
            pool["client_recycles"],
        )
    )
    line.callers = callers
    logger.warning(line)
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
