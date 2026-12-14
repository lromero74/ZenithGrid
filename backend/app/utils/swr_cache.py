"""
Stale-while-revalidate on top of ``api_cache``.

``SimpleCache.get_or_fetch`` already gives single-flight (concurrent cold callers
share one fetch) but it only knows "fresh or gone": once a value expires every
caller waits for the refetch, and a failed refetch loses the last good value.
This module adds the missing layer without a second cache or a second
single-flight: values live in ``api_cache`` wrapped in a small envelope, and EVERY
fetch (cold miss or background refresh) goes through ``get_or_fetch`` under one
per-key "flight" slot, so a miss and a refresh can never run side by side.

Contract for ``fetch_fn(reason) -> (value, usable)``:
  * ``reason`` is ``"miss"`` (a caller is waiting) or ``"refresh"`` (background).
  * ``usable=False`` means "a result, but not a trustworthy one" (for example a
    wallet read that reported an error). It is handed to a waiting caller but is
    never stored, and a background refresh that returns it keeps the last good value.
  * An exception is never stored either: a cold caller gets the exception, a
    background refresh logs the exception class (never its text, which can carry
    secrets such as an RPC URL with an API key) and keeps the last good value.

The returned value is shared between callers (single-flight): callers that mutate
it must copy it first.
"""

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, Tuple

from app.cache import api_cache

logger = logging.getLogger(__name__)

FetchFn = Callable[[str], Awaitable[Tuple[Any, bool]]]

# Indirection so tests can drive time without touching the global clock.
_monotonic = time.monotonic

# One background refresh per (event loop, key); strongly referenced because
# asyncio only holds tasks weakly.
_refresh_tasks: Dict[tuple, asyncio.Task] = {}


@dataclass(frozen=True)
class _Entry:
    value: Any
    fresh_until: float
    stale_until: float


async def swr_peek(key: str) -> Tuple[Any, str]:
    """Look at the cache without fetching. Returns ``(value, state)``.

    ``state`` is ``"fresh"`` (serve it), ``"stale"`` (serve it and refresh) or
    ``"none"`` (value is ``None``: nothing usable cached).
    """
    entry = await api_cache.get(key)
    if entry is None:
        return None, "none"
    now = _monotonic()
    if now >= entry.stale_until:
        return None, "none"
    return entry.value, "fresh" if now < entry.fresh_until else "stale"


async def swr_get(
    key: str,
    fetch_fn: FetchFn,
    *,
    fresh_seconds: float,
    stale_seconds: float,
    label: str = "swr",
) -> Tuple[Any, str]:
    """Return ``(value, status)`` with ``status`` in ``hit`` / ``stale`` / ``miss``.

    ``hit``: fresh value, no fetch. ``stale``: last good value served at once while
    one background refresh runs. ``miss``: nothing usable cached, the caller waited
    for a (single-flight) fetch. ``label`` is used in log lines; it must not contain
    secrets.
    """
    value, state = await swr_peek(key)
    if state == "fresh":
        return value, "hit"
    if state == "stale":
        _ensure_refresh(key, fetch_fn, fresh_seconds, stale_seconds, label)
        return value, "stale"
    value, _usable = await _fetch_shared(key, fetch_fn, "miss", fresh_seconds, stale_seconds)
    return value, "miss"


async def _fetch_shared(
    key: str, fetch_fn: FetchFn, reason: str, fresh_seconds: float, stale_seconds: float
) -> Tuple[Any, bool]:
    """Run ``fetch_fn`` under the key's single-flight slot; store usable results."""

    async def run() -> Tuple[Any, bool]:
        value, usable = await fetch_fn(reason)
        if usable:
            now = _monotonic()
            total = fresh_seconds + stale_seconds
            await api_cache.set(key, _Entry(value, now + fresh_seconds, now + total), total)
        return value, usable

    flight_key = f"{key}#flight"
    try:
        # ttl 0: get_or_fetch is used purely for its single-flight slot; the real
        # entry is written by run() only when the result is usable.
        return await api_cache.get_or_fetch(flight_key, run, 0)
    finally:
        await api_cache.delete(flight_key)


def _ensure_refresh(
    key: str, fetch_fn: FetchFn, fresh_seconds: float, stale_seconds: float, label: str
) -> None:
    """Start the background refresh for ``key`` unless one is already running."""
    loop = asyncio.get_running_loop()
    slot = (id(loop), key)
    if slot in _refresh_tasks:
        return
    task = loop.create_task(_refresh(key, fetch_fn, fresh_seconds, stale_seconds, label))
    _refresh_tasks[slot] = task

    def _release(done: asyncio.Task) -> None:
        if _refresh_tasks.get(slot) is done:
            del _refresh_tasks[slot]

    task.add_done_callback(_release)


async def _refresh(
    key: str, fetch_fn: FetchFn, fresh_seconds: float, stale_seconds: float, label: str
) -> None:
    try:
        _value, usable = await _fetch_shared(key, fetch_fn, "refresh", fresh_seconds, stale_seconds)
    except Exception as exc:
        # Class name only: the message of an RPC/HTTP error can embed a keyed URL.
        logger.warning("%s: background refresh failed (%s); serving last good value", label, type(exc).__name__)
        return
    if not usable:
        logger.warning("%s: background refresh returned an unusable result; serving last good value", label)
