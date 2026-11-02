"""
Public (unauthenticated) Coinbase market data API.

These endpoints require NO API credentials and return the same JSON format
as the authenticated /brokerage/products/ endpoints.  This module is used as
the fallback for paper-trading accounts that have no Coinbase API keys.

Public endpoints used:
  GET /api/v3/brokerage/market/products
  GET /api/v3/brokerage/market/products/{product_id}
  GET /api/v3/brokerage/market/products/{product_id}/ticker
  GET /api/v3/brokerage/market/products/{product_id}/candles
"""

import asyncio
import contextlib
import contextvars
import json
import logging
import re
import threading
import time
import weakref
from asyncio import get_running_loop
from typing import Any, Callable, Dict, List, Optional

import httpx

from app.cache import api_cache
from app.constants import (
    NEGATIVE_CACHE_TTL,
    PRICE_CACHE_TTL,
    PRODUCT_STATS_CACHE_TTL,
    get_usd_equivalent_pair_price,
)

logger = logging.getLogger(__name__)

# Keep stable access to task primitives: a few compatibility callers replace
# the module's ``asyncio.sleep`` for deterministic clocks.
_asyncio = asyncio

BASE_URL = "https://api.coinbase.com"
PUBLIC_REQUEST_MIN_INTERVAL_SECONDS = 0.2
PUBLIC_REQUEST_MAX_PRIORITY_BURST = 4
PUBLIC_REQUEST_MAX_PHYSICAL_IN_FLIGHT = 4
# Consecutive held emissions allowed while any non-held request is queued.
PUBLIC_REQUEST_MAX_HELD_BURST = 8
TIER_ORDINARY = 0
TIER_PRIORITY = 1
TIER_HELD = 2
# Top tier: exits/DCA checks on pairs with an open position must never wait
# behind bulk stream backfill. Set via held_position_requests(); propagates into
# tasks created inside the block (asyncio.gather / wait_for copy the context).
# Known limitation: a held fetch coalescing onto an in-flight ordinary fetch of
# the same key waits at that fetch's tier.
public_request_tier: contextvars.ContextVar[int] = contextvars.ContextVar(
    "public_request_tier", default=TIER_ORDINARY
)
PUBLIC_RATE_LIMIT_COOLDOWN_SECONDS = 60.0
_PUBLIC_SSL_CONTEXT = httpx.create_ssl_context()
_PUBLIC_HTTP_CLIENTS: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, httpx.AsyncClient
] = weakref.WeakKeyDictionary()
_public_http_client_lock = threading.Lock()
# Loops that opted into the shared pool (main + secondary, registered at
# startup). Any other loop (one-shot asyncio.run scripts/CLIs) gets a
# short-lived per-request client in _public_request instead, so nothing
# pooled is ever left un-closed on a loop nobody shuts down.
_REGISTERED_POOL_LOOPS: weakref.WeakSet[asyncio.AbstractEventLoop] = weakref.WeakSet()

# Module-level pacing shared by every public Coinbase caller.
# threading.Lock (not asyncio.Lock) so this is safe from both the main event
# loop and the secondary event loop without cross-loop RuntimeErrors.
_rate_lock = threading.Lock()
_last_request_time: float = 0.0
_next_ordinary_reservation_id = 0
_pending_ordinary_reservations: dict[int, dict[str, Any]] = {}
_last_physical_request_time: float = 0.0
_next_physical_ticket = 0
_pending_physical_requests: dict[int, int] = {}
_active_physical_tickets: set[int] = set()
_consecutive_priority_requests = 0
_consecutive_held_requests = 0
_public_rate_limit_cooldown_until = 0.0
_priority_request_waiters = 0
_rate_limit_observer_lock = threading.Lock()
_rate_limit_observers: dict[object, Callable[[], None]] = {}

# Per-endpoint-class request telemetry for the once-a-minute health line
# (T-prod-stall-fix-v3): minute buckets guarded by their own tiny lock so
# the hot request path never contends with the pacer lock. Additive only.
_endpoint_telemetry_lock = threading.Lock()
_endpoint_minute_counts: dict[str, int] = {
    "ticker": 0, "candles": 0, "products": 0, "other": 0,
}
_endpoint_minute_started: float = 0.0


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
    loop). Intended to run once a minute (see ``public_request_health_probe``);
    tests drive this directly with tiny delays.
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
    with _rate_lock:
        queue_depth = len(_pending_ordinary_reservations)
    counts = _snapshot_endpoint_minute()
    line = (
        "Public request health: loop-lag %.2fs, minute counts "
        "ticker=%d candles=%d products=%d other=%d, ordinary_queue_depth=%d"
        % (
            lag,
            counts["ticker"], counts["candles"],
            counts["products"], counts["other"],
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


def _new_public_market_data_client() -> httpx.AsyncClient:
    """Build one bounded public HTTP client (pooled or short-lived)."""
    return httpx.AsyncClient(
        timeout=10.0,
        verify=_PUBLIC_SSL_CONTEXT,
        limits=httpx.Limits(
            max_connections=PUBLIC_REQUEST_MAX_PHYSICAL_IN_FLIGHT,
            max_keepalive_connections=PUBLIC_REQUEST_MAX_PHYSICAL_IN_FLIGHT,
            keepalive_expiry=60.0,
        ),
    )


def register_public_market_data_loop(loop: Optional[asyncio.AbstractEventLoop] = None) -> None:
    """Opt a long-lived loop into the shared pool.

    Call at startup for loops whose shutdown awaits
    :func:`close_public_market_data_clients` (today: main + secondary).
    Idempotent.
    """
    if loop is None:
        loop = get_running_loop()
    with _public_http_client_lock:
        _REGISTERED_POOL_LOOPS.add(loop)


def unregister_public_market_data_loop(loop: Optional[asyncio.AbstractEventLoop] = None) -> None:
    """Drop a loop's pool opt-in (shutdown path; also runs inside close)."""
    if loop is None:
        loop = get_running_loop()
    with _public_http_client_lock:
        _REGISTERED_POOL_LOOPS.discard(loop)


def _get_public_market_data_client() -> httpx.AsyncClient:
    """Return the persistent, bounded HTTP pool for the current event loop.

    Fail-closed: the loop must have opted in via
    :func:`register_public_market_data_loop`. Ad-hoc ``asyncio.run``
    callers go through :func:`_public_request`, which gives them a
    short-lived client instead of a pooled one nobody closes.
    """
    loop = get_running_loop()
    with _public_http_client_lock:
        if loop not in _REGISTERED_POOL_LOOPS:
            raise RuntimeError(
                "event loop is not registered for the pooled public market data client; "
                "call register_public_market_data_loop() at startup, or use _public_request "
                "(short-lived client) on one-shot loops"
            )
        client = _PUBLIC_HTTP_CLIENTS.get(loop)
        if client is None:
            client = _new_public_market_data_client()
            _PUBLIC_HTTP_CLIENTS[loop] = client
        return client


async def close_public_market_data_clients() -> None:
    """Close this event loop's public HTTP pool during application shutdown."""
    loop = get_running_loop()
    with _public_http_client_lock:
        client = _PUBLIC_HTTP_CLIENTS.pop(loop, None)
        _REGISTERED_POOL_LOOPS.discard(loop)
    if client is not None and not client.is_closed:
        await client.aclose()


@contextlib.contextmanager
def held_position_requests():
    """Run public requests in this block (and tasks it spawns) at the held tier."""
    token = public_request_tier.set(TIER_HELD)
    try:
        yield
    finally:
        public_request_tier.reset(token)


class CandleCoverageUnavailable(ValueError):
    """A candle request did not authoritatively describe the requested window."""

    def __init__(self, message: str, *, not_found: bool = False) -> None:
        super().__init__(message)
        self.not_found = not_found


class PublicProductNotFoundError(httpx.HTTPStatusError):
    """Coinbase answered a public request for a delisted product.

    The candles endpoint answers a delisted product with 400 INVALID_ARGUMENT
    "valid product_id is required" while the product endpoint 404s (verified
    2026-10-02: GRT-BTC, OMNI-USD, IOTX-USD, COMP-BTC). The explanation lives
    only in the response body, which the raised HTTPStatusError text omits, so
    it is classified here, where the body is visible. The message says "not
    found" so the dead-product classifier (is_unfillable_error) recognises it.
    """


_DELISTED_PRODUCT_BODY = "valid product_id is required"

#: Max live entries in the in-process dead-product set (pairs come and go;
#: oldest evicted first once full).
_DEAD_PRODUCT_MAX_ENTRIES = 512

# product_id -> (cause, monotonic expiry). Public market data only: every
# writer of this set reads Coinbase-sourced venues (Bybit/DEX/MT5 clients hit
# their own APIs; paper either delegates to its real client or reads Coinbase
# public), so one process-global set keyed by product_id is venue-correct.
_DEAD_PRODUCTS: Dict[str, Any] = {}
_dead_product_lock = threading.Lock()


def _matches_retired_product_phrasing(product_id: str, text: str) -> bool:
    """Whether text states THIS product id is retired, in a known phrasing.

    Only the two retired-product phrasings observed on prod match
    (case-insensitive), with the product id bounded on both sides — i.e.
    not preceded/followed by [A-Za-z0-9-] — so ETH-USD never matches inside
    WETH-USD and vice versa:
      (1) ProductID "<PID>" could not be found (quotes optional)
      (2) Product <PID> not supported
    """
    if not product_id or not isinstance(text, str):
        return False
    pid = re.escape(product_id)
    before, after = r"(?<![A-Za-z0-9-])", r"(?![A-Za-z0-9-])"
    patterns = [
        rf"productid\s+\"?{before}{pid}{after}\"?\s+could\s+not\s+be\s+found",
        rf"product\s+{before}{pid}{after}\s+not\s+supported",
    ]
    return any(re.search(p, text, re.IGNORECASE) for p in patterns)


def _is_dead_product_answer(status_code: int, body_text: str, product_id: str) -> bool:
    """Whether an HTTP answer proves THIS product itself is retired.

    400 counts ONLY with the exact INVALID_ARGUMENT delisted-product text
    (the real 400 body names no product, so the exact-text rule stands;
    any other 400 is a bad request on our side and must never park a pair).
    404 counts ONLY when the body parses as JSON with error == NOT_FOUND
    AND error_details or message matches a known retired-product phrasing
    for the requested product id. Anything else — a coverage gap
    ('Candles for BTC-USD not found'), a route 404, an unknown phrasing —
    simply does NOT cache: the safe default, so a future Coinbase wording
    change fails open (keeps polling) until this matcher is consciously
    extended. 429/5xx/timeouts/connection errors never count.
    """
    if status_code == 400:
        return _DELISTED_PRODUCT_BODY in (body_text or "")
    if status_code != 404:
        return False
    try:
        payload = json.loads(body_text or "")
    except (ValueError, TypeError):
        return False
    if not isinstance(payload, dict) or payload.get("error") != "NOT_FOUND":
        return False
    return any(
        _matches_retired_product_phrasing(product_id, payload.get(key))
        for key in ("error_details", "message")
    )


def is_product_dead(product_id: str) -> Optional[str]:
    """Live dead-record cause ("invalid_argument"/"not_found"), or None.

    Lazily evicts expired entries, so the set stays bounded without a
    reaper. No account/user data is involved.
    """
    now = time.monotonic()
    with _dead_product_lock:
        record = _DEAD_PRODUCTS.get(product_id)
        if record is None:
            return None
        kind, expiry = record
        if expiry <= now:
            del _DEAD_PRODUCTS[product_id]
            return None
        return kind


def note_product_dead(product_id: str, kind: str) -> None:
    """Record a proven-dead product; skips HTTP + pacer for DEAD_PRODUCT_TTL_SECONDS.

    Logs WARNING on first detection per product per TTL (re-records inside the
    window are DEBUG-only). Refreshes the entry after expiry, which is how a
    re-listed pair comes back.
    """
    from app.constants import DEAD_PRODUCT_TTL_SECONDS

    now = time.monotonic()
    with _dead_product_lock:
        existing = _DEAD_PRODUCTS.get(product_id)
        if existing is not None and existing[1] > now:
            logger.debug("Dead-product re-record for %s (already cached)", product_id)
            return
        for key in [k for k, (_, exp) in _DEAD_PRODUCTS.items() if exp <= now]:
            del _DEAD_PRODUCTS[key]
        while len(_DEAD_PRODUCTS) >= _DEAD_PRODUCT_MAX_ENTRIES:
            _DEAD_PRODUCTS.pop(next(iter(_DEAD_PRODUCTS)))
        _DEAD_PRODUCTS[product_id] = (kind, now + DEAD_PRODUCT_TTL_SECONDS)
    logger.warning(
        "Marking dead product %s (%s); skipping upstream calls for %ds",
        product_id, kind, DEAD_PRODUCT_TTL_SECONDS,
    )


def clear_product_dead(product_id: str) -> None:
    """Drop the dead record after a success (a re-listed pair works at once)."""
    with _dead_product_lock:
        _DEAD_PRODUCTS.pop(product_id, None)


def _raise_dead_product(
    product_id: str, path: str, kind: str, granularity: str = ""
) -> None:
    """Raise what the live path raised for this product, without any network.

    Kind mirrors the recorded detection, so paper's PublicProductNotFoundError
    branch (delisted must not look like an empty window) keeps working:
    "invalid_argument" re-raises the 400 form, "not_found" the 404 form,
    each in the shape the corresponding function raises today.
    """
    logger.debug("Short-circuiting dead product %s (%s path)", product_id, path)
    if kind == "invalid_argument":
        if path == "ticker":
            endpoint = f"/api/v3/brokerage/market/products/{product_id}/ticker"
            status, detail = 400, "HTTP 400 INVALID_ARGUMENT"
        elif path == "candles":
            endpoint = f"/api/v3/brokerage/market/products/{product_id}/candles"
            status, detail = 400, "HTTP 400 INVALID_ARGUMENT"
        else:
            endpoint = f"/api/v3/brokerage/market/products/{product_id}"
            status, detail = 400, "HTTP 400 INVALID_ARGUMENT"
        request = httpx.Request("GET", f"{BASE_URL}{endpoint}")
        raise PublicProductNotFoundError(
            f"Public API product not found for {endpoint} ({detail}, negative cached)",
            request=request,
            response=httpx.Response(status, request=request),
        )
    if path == "ticker":
        raise ValueError(f"{product_id} ticker not found (negative cached)")
    if path == "candles":
        raise CandleCoverageUnavailable(
            f"Public candles unavailable for {product_id}/{granularity} (negative cached)",
            not_found=True,
        )
    request = httpx.Request(
        "GET", f"{BASE_URL}/api/v3/brokerage/market/products/{product_id}"
    )
    raise httpx.HTTPStatusError(
        f"Client error '404 Not Found' for url '{request.url}' (negative cached)",
        request=request,
        response=httpx.Response(404, request=request),
    )


class PublicRateLimitError(RuntimeError):
    """A physical public request was throttled and must be retried by its coordinator."""


def subscribe_public_rate_limits(observer: Callable[[], None]) -> Callable[[], None]:
    """Subscribe to physical public API 429s and return an idempotent unsubscriber."""
    if not callable(observer):
        raise TypeError("public rate-limit observer must be callable")
    token = object()
    with _rate_limit_observer_lock:
        _rate_limit_observers[token] = observer

    def unsubscribe() -> None:
        with _rate_limit_observer_lock:
            _rate_limit_observers.pop(token, None)

    return unsubscribe


def _notify_public_rate_limit() -> None:
    with _rate_limit_observer_lock:
        observers = tuple(_rate_limit_observers.values())
    for observer in observers:
        try:
            observer()
        except Exception:
            logger.exception("Public API rate-limit observer failed")


def _notify_ordinary_reservation(reservation: dict[str, Any]) -> None:
    """Wake one pacing waiter without assuming its loop is still alive."""
    try:
        reservation["loop"].call_soon_threadsafe(reservation["event"].set)
    except RuntimeError:
        # The loop may close after its is_closed() check; its successor will
        # prune this ticket on the bounded recheck.
        pass


def _live_ordinary_reservation_head_locked() -> tuple[Optional[int], Optional[dict[str, Any]], bool]:
    """Return the first live ticket, compacting slots owned by closed loops.

    Caller holds _rate_lock. The reservation mapping preserves admission order,
    so reading its head is O(1); only a closed head requires compacting later
    deadlines.
    """
    global _last_request_time

    removed_closed_head = False
    while _pending_ordinary_reservations:
        head_id = next(iter(_pending_ordinary_reservations))
        head = _pending_ordinary_reservations[head_id]
        if not head["loop"].is_closed():
            return head_id, head, removed_closed_head

        _pending_ordinary_reservations.pop(head_id)
        interval = head["interval"]
        for waiter in _pending_ordinary_reservations.values():
            waiter["deadline"] -= interval
            waiter["previous"] = max(head["previous"], waiter["previous"] - interval)
        _last_request_time = max(head["previous"], _last_request_time - interval)
        removed_closed_head = True

    return None, None, removed_closed_head


async def _wait_for_ordinary_reservation(
    ticket_id: int,
    reservation: dict[str, Any],
    wake_event: asyncio.Event,
) -> None:
    """Wait for an ordinary reservation, then release its slot and wake its successor."""
    while True:
        with _rate_lock:
            current_reservation = _pending_ordinary_reservations.get(ticket_id)
            if current_reservation is None:
                break
            first_id, first_reservation, removed_closed_head = _live_ordinary_reservation_head_locked()
            wake_after_prune = (
                first_reservation if removed_closed_head and first_id != ticket_id else None
            )
            delay = max(0.0, reservation["deadline"] - time.monotonic())
            is_head = first_id == ticket_id
            if not is_head and not removed_closed_head:
                wake_event.clear()
        if removed_closed_head:
            if wake_after_prune is not None:
                _notify_ordinary_reservation(wake_after_prune)
            continue
        if not is_head:
            if delay <= 0.0:
                try:
                    await _asyncio.wait_for(
                        wake_event.wait(), timeout=max(PUBLIC_REQUEST_MIN_INTERVAL_SECONDS, 1.0)
                    )
                except TimeoutError:
                    pass
                continue
            current_task = _asyncio.current_task()
            task_name = current_task.get_name() if current_task is not None else ""
            sleeper = _asyncio.create_task(asyncio.sleep(delay), name=f"{task_name}-pacer-sleep")
            wake = _asyncio.create_task(wake_event.wait())
            try:
                await _asyncio.wait(
                    (sleeper, wake),
                    timeout=max(PUBLIC_REQUEST_MIN_INTERVAL_SECONDS, 1.0),
                    return_when=_asyncio.FIRST_COMPLETED,
                )
            finally:
                for waiter_task in (sleeper, wake):
                    if not waiter_task.done():
                        waiter_task.cancel()
                await _asyncio.gather(sleeper, wake, return_exceptions=True)
            continue
        if delay > 0.0:
            await asyncio.sleep(delay)
        with _rate_lock:
            current_reservation = _pending_ordinary_reservations.get(ticket_id)
            if current_reservation is not reservation:
                continue
            _pending_ordinary_reservations.pop(ticket_id)
            _, next_reservation, _ = _live_ordinary_reservation_head_locked()
        if next_reservation is not None:
            _notify_ordinary_reservation(next_reservation)
        break


def _release_cancelled_ordinary_reservation(ticket_id: int) -> Optional[dict[str, Any]]:
    """Remove a cancelled reservation, compact later slots, and return its successor."""
    global _last_request_time

    with _rate_lock:
        pending_items = list(_pending_ordinary_reservations.items())
        cancelled_index = next(
            (index for index, (ticket, _) in enumerate(pending_items) if ticket == ticket_id),
            None,
        )
        cancelled = _pending_ordinary_reservations.pop(ticket_id, None)
        if cancelled is None:
            return None

        interval = cancelled["interval"]
        later_items = pending_items[cancelled_index + 1:] if cancelled_index is not None else ()
        for ticket, waiter in later_items:
            if ticket in _pending_ordinary_reservations:
                waiter["deadline"] -= interval
                waiter["previous"] = max(cancelled["previous"], waiter["previous"] - interval)
        _last_request_time = max(cancelled["previous"], _last_request_time - interval)
        return next(
            (waiter for ticket, waiter in later_items if ticket in _pending_ordinary_reservations),
            None,
        )


async def _public_request(
    endpoint: str,
    params: Optional[Dict[str, str]] = None,
    *,
    retry_on_failure: bool = True,
    notify_rate_limit: bool = True,
    priority: bool = False,
) -> Dict[str, Any]:
    """
    Make a rate-limited GET request to a public Coinbase endpoint.

    By default, retries once after a 429 or transport failure. Coordinated stream
    callers disable retries so every physical request consumes a fresh permit.
    """
    global _last_request_time, _last_physical_request_time, _priority_request_waiters
    global _next_physical_ticket, _consecutive_priority_requests, _consecutive_held_requests
    global _next_ordinary_reservation_id
    global _public_rate_limit_cooldown_until

    url = f"{BASE_URL}{endpoint}"
    _record_endpoint_request(endpoint)  # minute telemetry bucket (additive)
    tier = TIER_PRIORITY if priority else public_request_tier.get()
    held = tier == TIER_HELD

    # One-shot loops (scripts/CLIs via asyncio.run) never opted into the
    # pool: serve them with a short-lived client closed after the call, so
    # no pooled client is left open on a loop nobody shuts down.
    with _public_http_client_lock:
        pooled = get_running_loop() in _REGISTERED_POOL_LOOPS
    own_client: Optional[httpx.AsyncClient] = None
    if pooled:
        client = _get_public_market_data_client()
    else:
        own_client = client = _new_public_market_data_client()
    try:
        for attempt in range(2):
            priority_registered = False
            ordinary_reservation_id: Optional[int] = None
            if priority:
                with _rate_lock:
                    _priority_request_waiters += 1
                    priority_registered = True
            try:
                # Legacy callers reserve future slots so simultaneous cache misses
                # spread out. Coordinated stream requests already own a separate
                # configured budget, so they skip that unbounded tail and compete only
                # for the next physical slot.
                if tier == TIER_ORDINARY:
                    loop = get_running_loop()
                    wake_event = _asyncio.Event()
                    with _rate_lock:
                        now = time.monotonic()
                        wait = max(0.0, PUBLIC_REQUEST_MIN_INTERVAL_SECONDS - (now - _last_request_time))
                        reservation_time = now + wait
                        previous_time = _last_request_time
                        _last_request_time = reservation_time
                        if wait > 0.0:
                            ordinary_reservation_id = _next_ordinary_reservation_id
                            _next_ordinary_reservation_id += 1
                            _pending_ordinary_reservations[ordinary_reservation_id] = {
                                "deadline": reservation_time,
                                "previous": previous_time,
                                "interval": PUBLIC_REQUEST_MIN_INTERVAL_SECONDS,
                                "event": wake_event,
                                "loop": loop,
                            }
                    if ordinary_reservation_id is not None:
                        try:
                            await _wait_for_ordinary_reservation(
                                ordinary_reservation_id,
                                _pending_ordinary_reservations[ordinary_reservation_id],
                                wake_event,
                            )
                        except BaseException:
                            wake_target = _release_cancelled_ordinary_reservation(ordinary_reservation_id)
                            if wake_target is not None:
                                _notify_ordinary_reservation(wake_target)
                            raise

                try:
                    with _rate_lock:
                        physical_ticket = _next_physical_ticket
                        _next_physical_ticket += 1
                        _pending_physical_requests[physical_ticket] = tier
                    try:
                        # Keep a bounded pool of physical response turns active.
                        # Emissions stay paced >=0.2s apart (per-host pacing
                        # preserved), so concurrent turns only overlap while a
                        # response is actually in flight. Priority requests may
                        # pass queued normal callers for a bounded burst, but
                        # never beyond the pool size.
                        while True:
                            with _rate_lock:
                                now = time.monotonic()
                                held_ticket = min(
                                    (t for t, q in _pending_physical_requests.items() if q == TIER_HELD),
                                    default=None,
                                )
                                others = {
                                    t: q for t, q in _pending_physical_requests.items() if q != TIER_HELD
                                }
                                ordinary_ticket = min(
                                    (t for t, q in others.items() if q == TIER_ORDINARY),
                                    default=None,
                                )
                                if held_ticket is not None and (
                                    not others or _consecutive_held_requests < PUBLIC_REQUEST_MAX_HELD_BURST
                                ):
                                    next_ticket = held_ticket
                                elif (
                                    ordinary_ticket is not None
                                    and _consecutive_priority_requests >= PUBLIC_REQUEST_MAX_PRIORITY_BURST
                                ):
                                    next_ticket = ordinary_ticket
                                else:
                                    next_ticket = min(
                                        others,
                                        key=lambda ticket: (others[ticket] != TIER_PRIORITY, ticket),
                                    )
                                if (
                                    len(_active_physical_tickets) >= PUBLIC_REQUEST_MAX_PHYSICAL_IN_FLIGHT
                                    or physical_ticket != next_ticket
                                ):
                                    emission_wait = PUBLIC_REQUEST_MIN_INTERVAL_SECONDS
                                else:
                                    emission_wait = max(
                                        0.0,
                                        PUBLIC_REQUEST_MIN_INTERVAL_SECONDS - (now - _last_physical_request_time),
                                    )
                                emission_wait = max(
                                    emission_wait,
                                    _public_rate_limit_cooldown_until - now,
                                )
                                if emission_wait == 0.0:
                                    _last_physical_request_time = now
                                    _active_physical_tickets.add(physical_ticket)
                                    if held:
                                        _consecutive_held_requests += 1
                                    else:
                                        _consecutive_held_requests = 0
                                        _consecutive_priority_requests = (
                                            min(PUBLIC_REQUEST_MAX_PRIORITY_BURST,
                                                _consecutive_priority_requests + 1)
                                            if priority else 0
                                        )
                                    _pending_physical_requests.pop(physical_ticket, None)
                                    if priority_registered:
                                        _priority_request_waiters -= 1
                                        priority_registered = False
                                    break
                            await asyncio.sleep(emission_wait)
                        resp = await client.get(url, params=params)
                    finally:
                        with _rate_lock:
                            _active_physical_tickets.discard(physical_ticket)
                            _pending_physical_requests.pop(physical_ticket, None)

                    if resp.status_code == 429:
                        logger.warning("Public API rate-limited (429) for %s", endpoint)
                        with _rate_lock:
                            cooldown_deadline = time.monotonic() + PUBLIC_RATE_LIMIT_COOLDOWN_SECONDS
                            _public_rate_limit_cooldown_until = max(
                                _public_rate_limit_cooldown_until,
                                cooldown_deadline,
                            )
                        if notify_rate_limit:
                            _notify_public_rate_limit()
                        if not retry_on_failure:
                            raise PublicRateLimitError(f"Public API rate-limited (429) for {endpoint}")
                        await asyncio.sleep(PUBLIC_RATE_LIMIT_COOLDOWN_SECONDS)
                        with _rate_lock:
                            if _public_rate_limit_cooldown_until <= cooldown_deadline:
                                _public_rate_limit_cooldown_until = 0.0
                        continue

                    resp.raise_for_status()
                    return resp.json()

                except PublicRateLimitError:
                    raise
                except httpx.HTTPStatusError as exc:
                    logger.error(
                        "Public API HTTP %s for %s (%s): %s",
                        exc.response.status_code,
                        endpoint,
                        type(exc).__name__,
                        exc.response.text[:200],
                    )
                    if exc.response.status_code == 400 and _DELISTED_PRODUCT_BODY in str(exc.response.text):
                        raise PublicProductNotFoundError(
                            f"Public API product not found for {endpoint} (HTTP 400 INVALID_ARGUMENT)",
                            request=exc.request,
                            response=exc.response,
                        ) from exc
                    raise
                except Exception as exc:
                    if retry_on_failure and attempt == 0:
                        logger.warning(
                            "Public API request failed (%s %s), retrying: %r",
                            endpoint,
                            type(exc).__name__,
                            exc,
                        )
                        await asyncio.sleep(0.5)
                        continue
                    raise
            finally:
                if priority_registered:
                    with _rate_lock:
                        _priority_request_waiters -= 1

    finally:
        # Duck-typed test doubles may lack is_closed/aclose; only real
        # clients need closing, and only when still open.
        if own_client is not None and getattr(own_client, "is_closed", False) is False:
            aclose = getattr(own_client, "aclose", None)
            if aclose is not None:
                await aclose()
    raise RuntimeError(f"Public API request failed after retries: {endpoint}")


# ---------------------------------------------------------------------------
# Product list
# ---------------------------------------------------------------------------

async def list_products(bypass_cache: bool = False) -> List[Dict[str, Any]]:
    """Fetch all products (cached 1 hour)."""
    async def _fetch() -> List[Dict[str, Any]]:
        result = await _public_request("/api/v3/brokerage/market/products")
        return result.get("products", [])

    if bypass_cache:
        return await _fetch()
    return await api_cache.get_or_fetch("public_all_products", _fetch, ttl_seconds=3600)


# ---------------------------------------------------------------------------
# Bulk price resolution
# ---------------------------------------------------------------------------


async def bulk_prices_for_products(product_ids: List[str]) -> Dict[str, float]:
    """Resolve current prices for many products in one cached fetch.

    Uses the 1-hour-cached ``list_products()`` endpoint to get ALL Coinbase
    product prices, then filters to the requested IDs. Replaces the naive
    pattern of N serial ``get_current_price(pid)`` calls, each of which
    pays a ~150ms rate-limit lock on the authenticated ticker endpoint —
    on cold cache that pattern costs 11+ seconds for 74 products.

    Behavior:
      * Empty input → ``{}`` with NO upstream call.
      * Products missing from the bulk list → silently omitted. Caller
        must fall back (e.g. use ``position.average_buy_price``).
      * Products with price=0 / empty / missing → filtered out. A zero
        price would poison downstream valuation math, so treat it as
        "no price available" just like a missing product.
      * Any exception from ``list_products()`` → ``{}``. The caller's
        fallback path keeps the endpoint responsive on Coinbase outages.

    Returns: ``{product_id: price_float}`` for products with valid prices.
    """
    if not product_ids:
        return {}

    try:
        products = await list_products()
    except Exception:
        logger.exception("bulk_prices_for_products: list_products failed")
        return {}

    wanted = set(product_ids)
    prices: Dict[str, float] = {}
    for p in products:
        pid = p.get("product_id")
        if not pid or pid not in wanted:
            continue
        raw = p.get("price")
        if raw in (None, "", 0, "0"):
            continue
        try:
            price = float(raw)
        except (TypeError, ValueError):
            continue
        if price > 0:
            prices[pid] = price
    return prices


# ---------------------------------------------------------------------------
# Single product
# ---------------------------------------------------------------------------

async def get_product(product_id: str) -> Dict[str, Any]:
    """Fetch product details, skipping upstream when the shared dead-product cache has proof."""
    stable_price = get_usd_equivalent_pair_price(product_id)
    if stable_price is not None:
        base, quote = product_id.split("-", 1)
        return {
            "product_id": product_id,
            "base_currency_id": base,
            "quote_currency_id": quote,
            "price": str(stable_price),
            "status": "online",
            "trading_disabled": True,
        }
    dead_kind = is_product_dead(product_id)
    if dead_kind is not None:
        _raise_dead_product(product_id, "product", dead_kind)
    try:
        result = await _public_request(f"/api/v3/brokerage/market/products/{product_id}")
    except httpx.HTTPStatusError as exc:
        if _is_dead_product_answer(exc.response.status_code, exc.response.text, product_id):
            note_product_dead(
                product_id,
                "invalid_argument" if exc.response.status_code == 400 else "not_found",
            )
        raise
    # A success means the pair is (re-)listed: clear immediately.
    clear_product_dead(product_id)
    return result


# ---------------------------------------------------------------------------
# Ticker (best bid/ask)
# ---------------------------------------------------------------------------

async def get_ticker(product_id: str) -> Dict[str, Any]:
    """Fetch best bid/ask for a product.

    Delisted products negative-cache (ported from the retired authed
    module) so repeated lookups skip the upstream call.
    """
    cache_key = f"ticker_{product_id}"

    # Skip API call if we already know this product is delisted
    if await api_cache.is_not_found(cache_key):
        raise ValueError(f"{product_id} ticker not found (negative cached)")

    dead_kind = is_product_dead(product_id)
    if dead_kind is not None:
        _raise_dead_product(product_id, "ticker", dead_kind)

    try:
        result = await _public_request(
            f"/api/v3/brokerage/market/products/{product_id}/ticker"
        )
    except httpx.HTTPStatusError as exc:
        if _is_dead_product_answer(exc.response.status_code, exc.response.text, product_id):
            note_product_dead(
                product_id,
                "invalid_argument" if exc.response.status_code == 400 else "not_found",
            )
        if exc.response.status_code == 404:
            await api_cache.mark_not_found(cache_key, NEGATIVE_CACHE_TTL)
        raise
    else:
        # A success means the pair is (re-)listed: clear immediately.
        clear_product_dead(product_id)
        return result


# ---------------------------------------------------------------------------
# Current price (mid-price from bid/ask, cached)
# ---------------------------------------------------------------------------

async def get_current_price(product_id: str) -> float:
    """
    Return the mid-price for *product_id* (cached for PRICE_CACHE_TTL seconds).

    Falls back to most-recent trade price if bid/ask unavailable.
    """
    stable_price = get_usd_equivalent_pair_price(product_id)
    if stable_price is not None:
        return stable_price

    cache_key = f"price_{product_id}"

    if await api_cache.is_not_found(cache_key):
        raise ValueError(f"{product_id} not found (negative cached)")

    async def fetch_price() -> float:
        if await api_cache.is_not_found(cache_key):
            raise ValueError(f"{product_id} not found (negative cached)")
        try:
            ticker = await get_ticker(product_id)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                await api_cache.mark_not_found(cache_key, NEGATIVE_CACHE_TTL)
            raise

        best_bid = float(ticker.get("best_bid", 0))
        best_ask = float(ticker.get("best_ask", 0))

        if best_bid > 0 and best_ask > 0:
            price = (best_bid + best_ask) / 2.0
        else:
            trades = ticker.get("trades", [])
            if trades:
                price = float(trades[0].get("price", 0))
            else:
                price = 0.0

        if price <= 0:
            raise ValueError(
                f"Invalid/missing price for {product_id} (got {price}); refusing to return 0.0"
            )

        return price

    return await api_cache.get_or_fetch(cache_key, fetch_price, PRICE_CACHE_TTL)


async def get_btc_usd_price() -> float:
    """Convenience: BTC-USD mid-price."""
    return await get_current_price("BTC-USD")


async def get_eth_usd_price() -> float:
    """Convenience: ETH-USD mid-price."""
    return await get_current_price("ETH-USD")


# ---------------------------------------------------------------------------
# Product stats (24h data, cached)
# ---------------------------------------------------------------------------

async def get_product_stats(product_id: str) -> Dict[str, Any]:
    """
    24-hour stats extracted from the product endpoint (cached 10 min).
    """
    cache_key = f"stats_{product_id}"
    cached = await api_cache.get(cache_key)
    if cached is not None:
        return cached

    result = await get_product(product_id)

    # volume_24h is BASE units; thresholds (min_daily_volume) are QUOTE
    # currency per the UI. Prefer the exchange's quote estimate, falling
    # back to base volume * last price when the estimate is absent.
    base_volume = float(result.get("volume_24h", 0) or 0)
    quote_volume = result.get("approximate_quote_24h_volume")
    try:
        quote_volume = float(quote_volume) if quote_volume is not None else None
    except (TypeError, ValueError):
        quote_volume = None
    if quote_volume is None:
        try:
            quote_volume = base_volume * float(result.get("price", 0) or 0)
        except (TypeError, ValueError):
            quote_volume = 0.0

    stats = {
        "volume_24h": base_volume,
        "quote_volume_24h": quote_volume,
        "volume_percentage_change_24h": float(
            result.get("volume_percentage_change_24h", 0)
        ),
        "price_percentage_change_24h": float(
            result.get("price_percentage_change_24h", 0)
        ),
    }

    await api_cache.set(cache_key, stats, PRODUCT_STATS_CACHE_TTL)
    return stats


# ---------------------------------------------------------------------------
# Candles (OHLCV)
# ---------------------------------------------------------------------------

async def get_candles(
    product_id: str,
    start: int,
    end: int,
    granularity: str = "FIVE_MINUTE",
) -> List[Dict[str, Any]]:
    """Fetch candles, preserving the legacy not-found-to-empty behavior."""
    try:
        return await get_candles_strict(product_id, start, end, granularity)
    except CandleCoverageUnavailable as exc:
        if exc.not_found:
            return []
        raise


async def get_candles_strict(
    product_id: str,
    start: int,
    end: int,
    granularity: str = "FIVE_MINUTE",
    *,
    retry_on_failure: bool = True,
    notify_rate_limit: bool = True,
    priority: bool = False,
) -> List[Dict[str, Any]]:
    """Fetch candles only when Coinbase authoritatively describes the window."""
    cache_key = f"candles_{product_id}_{granularity}"

    if await api_cache.is_not_found(cache_key):
        raise CandleCoverageUnavailable(
            f"Public candles unavailable for {product_id}/{granularity} (negative cached)",
            not_found=True,
        )

    dead_kind = is_product_dead(product_id)
    if dead_kind is not None:
        _raise_dead_product(product_id, "candles", dead_kind, granularity=granularity)

    try:
        params = {
            "start": str(start),
            "end": str(end),
            "granularity": granularity,
        }
        request_kwargs = {
            "retry_on_failure": retry_on_failure,
            "notify_rate_limit": notify_rate_limit,
        }
        if priority:
            request_kwargs["priority"] = True
        result = await _public_request(
            f"/api/v3/brokerage/market/products/{product_id}/candles",
            params=params,
            **request_kwargs,
        )
        # A successful upstream answer means the pair is (re-)listed.
        clear_product_dead(product_id)
        if not isinstance(result, dict) or not isinstance(result.get("candles"), list):
            raise CandleCoverageUnavailable(
                f"Public candles response for {product_id}/{granularity} did not contain a candles list"
            )
        candles = result["candles"]
        if not candles:
            logger.warning(
                "Public empty candles response (200 no candles) for %s/%s window %s-%s",
                product_id, granularity, start, end,
            )
        return candles
    except httpx.HTTPStatusError as exc:
        if _is_dead_product_answer(exc.response.status_code, exc.response.text, product_id):
            note_product_dead(
                product_id,
                "invalid_argument" if exc.response.status_code == 400 else "not_found",
            )
        if exc.response.status_code == 404:
            await api_cache.mark_not_found(cache_key, NEGATIVE_CACHE_TTL)
            logger.warning(
                "Public candles 404 for %s/%s (unsupported or delisted) — negative cached",
                product_id, granularity,
            )
            raise CandleCoverageUnavailable(
                f"Public candles 404 for {product_id}/{granularity}",
                not_found=True,
            ) from exc
        raise


# ---------------------------------------------------------------------------
# Order book (Level 2)
# ---------------------------------------------------------------------------


async def get_product_book(product_id: str, limit: int = 50) -> Dict[str, Any]:
    """Fetch the Level 2 order book (ported from the retired authed module).

    Returns a dict with 'pricebook' containing bids and asks arrays.
    Cached briefly — the book changes rapidly.
    """
    cache_key = f"orderbook_{product_id}_{limit}"

    async def _fetch() -> Dict[str, Any]:
        return await _public_request(
            "/api/v3/brokerage/market/product_book",
            params={"product_id": product_id, "limit": str(limit)},
        )

    return await api_cache.get_or_fetch(cache_key, _fetch, 2)


# ---------------------------------------------------------------------------
# PublicMarketDataClient — duck-types CoinbaseClient for market_data_router
# ---------------------------------------------------------------------------

class PublicMarketDataClient:
    """
    Drop-in replacement for CoinbaseClient that uses only public endpoints.

    Implements the subset of methods used by market_data_router.py so that
    ``get_coinbase()`` can return this when no credentials are available.
    """

    async def list_products(self, bypass_cache: bool = False) -> List[Dict[str, Any]]:
        return await list_products(bypass_cache=bypass_cache)

    async def get_current_price(self, product_id: str = "ETH-BTC") -> float:
        return await get_current_price(product_id)

    async def get_btc_usd_price(self) -> float:
        return await get_btc_usd_price()

    async def get_eth_usd_price(self) -> float:
        return await get_eth_usd_price()

    async def get_candles(
        self,
        product_id: str,
        start: int,
        end: int,
        granularity: str = "FIVE_MINUTE",
    ) -> List[Dict[str, Any]]:
        return await get_candles(product_id, start, end, granularity)

    async def get_product_book(
        self, product_id: str, limit: int = 50
    ) -> Dict[str, Any]:
        return await get_product_book(product_id, limit=limit)
