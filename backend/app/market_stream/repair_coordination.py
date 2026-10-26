"""Retry backoff and result logging for bounded stream candle repair."""

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable, Iterable, Mapping
from datetime import datetime, timezone
from typing import Any

from app.market_stream.rest_budget import (
    STREAM_HISTORY_REPAIR_REQUESTS_PER_MINUTE,
    STREAM_LIVE_GAP_REPAIR_REQUESTS_PER_MINUTE,
    STREAM_PARITY_DIAGNOSTIC_REQUESTS_PER_MINUTE,
    STREAM_RECOVERY_EXERCISE_REPAIR_REQUESTS_PER_MINUTE,
    STREAM_REPLAY_REQUESTS_PER_MINUTE,
    STREAM_RESTART_RECOVERY_CANONICAL_FLOOR_REQUESTS_PER_MINUTE,
    STREAM_RESTART_RECOVERY_CANONICAL_REQUESTS_PER_MINUTE,
)


logger = logging.getLogger(__name__)

# Consecutive live-gap repairs that complete without healing the gap, after
# which the gap backs off like a quiet series and stops holding the budget in
# live-repair mode. REST can complete without ever proving a bucket
# (Coinbase's one-minute candles can miss trades its live feed and coarser
# candles carry), and an unhealable gap must not starve history warmup.
LIVE_GAP_STUCK_ATTEMPTS = 3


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


def update_unhealed_live_gaps(
    unhealed: dict[tuple[str, str], int],
    *,
    live_gap_keys: set[tuple[str, str]],
    completed: set[tuple[str, str]],
    degraded: set[tuple[str, str]],
) -> None:
    """Count consecutive completed-but-still-degraded repairs per live gap."""
    for key in tuple(unhealed):
        if key not in live_gap_keys:
            del unhealed[key]
    for key in live_gap_keys & completed:
        if key in degraded:
            unhealed[key] = unhealed.get(key, 0) + 1
        else:
            unhealed.pop(key, None)


def stuck_live_gaps(unhealed: dict[tuple[str, str], int]) -> set[tuple[str, str]]:
    return {key for key, count in unhealed.items() if count >= LIVE_GAP_STUCK_ATTEMPTS}


# Bounded work-conserving allowance for live-gap repairs: when many live gaps
# wait while global REST capacity sits unused, repair may borrow above the
# unconditional base (one extra request per waiting gap beyond base) up to
# this max. The base stays unconditional and canonical keeps its reserve, so
# a zero/unused allowance leaves the split byte-identical on every profile.
STREAM_LIVE_GAP_REPAIR_WORKCONSERVING_EXTRA_MAX = 12
# Floor canonical never drops below while the allowance borrows: even the
# conservative profile (whose warmup reserve is 0) keeps finalization alive.
STREAM_LIVE_GAP_REPAIR_CANONICAL_RESERVE_MINIMUM = 1


def live_gap_repair_workconserving_extra(
    *,
    base_repair: int,
    live_gap_count: int,
    budget_snapshot: Mapping[str, Any],
    max_requests_per_minute: int,
    canonical_reserve: int,
    available: int,
) -> int:
    """Extra live-gap repair requests fundable from unused global capacity.

    Work-conserving: one extra request per waiting live gap beyond the
    unconditional base, bounded by the extra max, the trailing-60s global
    headroom, and whatever remains after the explicit canonical reserve —
    always under the existing global cap (repair + canonical + replay still
    sums to at most the effective maximum). Any 429/pacer feedback (a
    throttled effective limit or a nonzero cooldown) or unreadable usage
    fails closed to zero, leaving the base split byte-identical.
    """
    if base_repair < 0 or live_gap_count <= base_repair:
        return 0
    if not isinstance(budget_snapshot, Mapping):
        return 0
    effective = budget_snapshot.get("effective_max_requests_per_minute")
    if not isinstance(effective, int) or isinstance(effective, bool) or effective <= 0:
        effective = max_requests_per_minute
    if not isinstance(max_requests_per_minute, int) or isinstance(max_requests_per_minute, bool):
        return 0
    if effective < max_requests_per_minute:
        return 0
    window_requests = budget_snapshot.get("window_requests")
    if not isinstance(window_requests, int) or isinstance(window_requests, bool) or window_requests < 0:
        return 0
    cooldown = budget_snapshot.get("cooldown_remaining_seconds")
    if isinstance(cooldown, bool):
        return 0
    if isinstance(cooldown, (int, float)) and cooldown > 0:
        return 0
    headroom = effective - window_requests
    if headroom <= 0:
        return 0
    if not isinstance(canonical_reserve, int) or isinstance(canonical_reserve, bool) or canonical_reserve < 0:
        canonical_reserve = 0
    reserve = max(canonical_reserve, STREAM_LIVE_GAP_REPAIR_CANONICAL_RESERVE_MINIMUM)
    room = available - base_repair - reserve
    if room <= 0:
        return 0
    demand = live_gap_count - base_repair
    return max(0, min(STREAM_LIVE_GAP_REPAIR_WORKCONSERVING_EXTRA_MAX, demand, headroom, room))


def rebalance_rest_budget(
    rest_budget: Any,
    candle_pipeline: Any,
    repair_not_before: dict[tuple[str, str], float],
    *,
    at: datetime | None = None,
    stuck_live_gap_keys: set[tuple[str, str]] | frozenset[tuple[str, str]] = frozenset(),
    restart_recovery_pending: bool = False,
    recovery_exercise_pending: bool = False,
    canonical_product_count: int = 0,
    warmup_boost_enabled: bool = False,
    warmup_canonical_reserve_per_minute: int = 0,
) -> None:
    if rest_budget is None:
        return
    checked_at = at or datetime.now(timezone.utc)
    gaps = set(candle_pipeline.get_gap_requirements())
    restart_gaps = set(candle_pipeline.get_gap_requirements(restart_only=True))
    # A stuck live gap waits out its backoff like a stale series instead.
    live_gaps = gaps - restart_gaps - set(stuck_live_gap_keys)
    pending = candle_pipeline.get_repair_requirements(now=checked_at)
    live_repair_pending = any(key in live_gaps for key in pending)
    restart_repair_pending = any(
        key in restart_gaps
        and repair_not_before.get(key, 0) <= checked_at.timestamp()
        for key in pending
    )
    background_repair_pending = any(
        key not in gaps and repair_not_before.get(key, 0) <= checked_at.timestamp()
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
        repair += live_gap_repair_workconserving_extra(
            base_repair=repair,
            live_gap_count=sum(1 for key in pending if key in live_gaps),
            budget_snapshot=budget_snapshot,
            max_requests_per_minute=rest_budget.max_requests_per_minute,
            canonical_reserve=warmup_canonical_reserve_per_minute,
            available=available,
        )
        rest_budget.set_owner_limits(repair=repair, canonical=available - repair, parity=0, replay=replay)
    elif live_repair_pending:
        repair = min(STREAM_LIVE_GAP_REPAIR_REQUESTS_PER_MINUTE, available - 1)
        repair += live_gap_repair_workconserving_extra(
            base_repair=repair,
            live_gap_count=sum(1 for key in pending if key in live_gaps),
            budget_snapshot=budget_snapshot,
            max_requests_per_minute=rest_budget.max_requests_per_minute,
            canonical_reserve=warmup_canonical_reserve_per_minute,
            available=available,
        )
        rest_budget.set_owner_limits(repair=repair, canonical=available - repair, parity=0, replay=replay)
    elif restart_recovery_pending and restart_repair_pending:
        canonical = min(
            max(
                STREAM_RESTART_RECOVERY_CANONICAL_REQUESTS_PER_MINUTE,
                available // 2,
            ),
            STREAM_RESTART_RECOVERY_CANONICAL_FLOOR_REQUESTS_PER_MINUTE,
            max(0, available - 1),
        )
        rest_budget.set_owner_limits(repair=available - canonical, canonical=canonical, parity=0, replay=replay)
    elif restart_repair_pending or background_repair_pending:
        repair = min(STREAM_HISTORY_REPAIR_REQUESTS_PER_MINUTE, available - 1)
        remaining = available - repair
        parity = min(STREAM_PARITY_DIAGNOSTIC_REQUESTS_PER_MINUTE, max(0, remaining - 1))
        if background_repair_pending and canonical_product_count > 0:
            if warmup_boost_enabled:
                # Spend spare capacity on histories still warming, but keep one
                # current-candle request per physical product: canonical closes
                # are the only proof of quiet minutes, and starving them reopens
                # holes in histories that were already warm (repair then chases
                # its own tail). The boost self-releases: as the due set drains,
                # repair shrinks and canonical gets the capacity back.
                background_due = sum(
                    1 for key in pending
                    if key not in gaps and repair_not_before.get(key, 0) <= checked_at.timestamp()
                )
                reserve = max(0, warmup_canonical_reserve_per_minute, canonical_product_count)
                boost = min(background_due, max(0, available - parity - reserve))
                repair = max(repair, boost)
            else:
                # Reserve one current-candle request per physical product before
                # assigning spare capacity to strategy histories still warming.
                repair = max(repair, available - parity - canonical_product_count)
            remaining = available - repair
        rest_budget.set_owner_limits(repair=repair, canonical=remaining - parity, parity=parity, replay=replay)
    else:
        parity = min(STREAM_PARITY_DIAGNOSTIC_REQUESTS_PER_MINUTE, max(0, available - 1))
        rest_budget.set_owner_limits(repair=0, canonical=available - parity, parity=parity, replay=replay)


# Fillability verdicts for parked series, from local data only (repair
# history plus the cached product listing — never a new network call). A
# parked series whose product is missing from the cached exchange listing
# is delisted (or never had exchange history), so repair can never fill
# it: parked-exempt. A still-listed series may heal on its own: transient,
# keep bounded repair. An unknown or empty listing never exempts — without
# a listing there is no evidence of delisting, so repair continues.
PARKED_EXEMPT = "exempt"
PARKED_TRANSIENT = "transient"


def fillability_verdict(key: tuple[str, str], *, eligible_products: Any) -> str:
    """Classify one parked series from the cached product listing only."""
    listed = set(eligible_products or ())
    if listed and key[0] not in listed:
        return PARKED_EXEMPT
    return PARKED_TRANSIENT


# Consecutive repair cycles with 404-class failures before a product counts
# as confirmed-dead (P1d). At the default repair cadence this is ~5 minutes
# of unfillability — long enough that a transient outage never parks a live
# pair, short enough that a delisting stops holding warmup open promptly.
DEAD_PRODUCT_CONFIRM_CYCLES = 5
# P1d round 3: high-rate price-path observations bucket into windows of this
# length (one strike max per product per window). Five windows ≈ 25 minutes,
# inside the ~30-minute acceptance for PARKED_EXEMPT after a trader start.
DEAD_PRODUCT_OBSERVATION_WINDOW_SECONDS = 300


_UNFILLABLE_404_RE = re.compile(r"\b404\b")
# Coinbase answers candles for a delisted product with 400 INVALID_ARGUMENT
# "valid product_id is required" while the product endpoint 404s (verified
# 2026-10-02: GRT-BTC, OMNI-USD, IOTX-USD, COMP-BTC). Our product ids are
# always well-formed, and the strike threshold still applies. Any other
# INVALID_ARGUMENT stays neutral.
_UNFILLABLE_INVALID_PRODUCT = "valid product_id is required"


def is_unfillable_error(message: Any) -> bool:
    """Whether a repair error means the exchange has no such product.

    Counts 404-class failures only (missing product/ticker/candles). The
    404 match is word-boundaried: window timestamps like 1790404000 contain
    the digit run "404" and must never count. Generic INVALID_ARGUMENT is
    deliberately excluded (only the delisted-product text above counts): it signals a bad request on our side, and a
    client bug must never park a series. Non-404 errors are neither
    strikes nor resets — callers treat them as neutral.
    """
    text = str(message or "").lower()
    return (
        _UNFILLABLE_404_RE.search(text) is not None
        or "not_found" in text
        or "not found" in text
        or "no such product" in text
        or "unknown product" in text
        or _UNFILLABLE_INVALID_PRODUCT in text
    )


class DeadProductTracker:
    """Consecutive-404 confirmation that a product is dead (P1d).

    Stream-global by design, like the listing it corroborates: whether
    Coinbase lists OMNI-USD is exchange truth, not per-account state (the
    account-scoped position handling this feeds is a separate round).
    In-memory only — a restart re-detects within a few cycles, so nothing
    can get stuck parked by stale state.
    """

    def __init__(self, confirm_cycles: int = DEAD_PRODUCT_CONFIRM_CYCLES) -> None:
        self._confirm_cycles = confirm_cycles
        self._strikes: dict[str, int] = {}
        self._windows: dict[str, int] = {}

    def note_failure(self, product_id: str, message: Any) -> None:
        """Record one repair-cycle failure; counts only 404-class errors."""
        if is_unfillable_error(message):
            self._strikes[product_id] = self._strikes.get(product_id, 0) + 1

    def note_observation(self, product_id: str, message: Any, *, now_timestamp: float) -> None:
        """Fold one high-rate price-path observation (P1d round 3): at most
        ONE strike per product per observation window, so a per-tick 404 storm
        cannot fast-track confirmation. Same strikes, same threshold, same
        clearing as the repair-cycle path — both signals share the count."""
        if not is_unfillable_error(message):
            return
        window = int(now_timestamp // DEAD_PRODUCT_OBSERVATION_WINDOW_SECONDS)
        if self._windows.get(product_id) == window:
            return
        self._windows[product_id] = window
        self._strikes[product_id] = self._strikes.get(product_id, 0) + 1

    def note_cycle(
        self,
        errors: Mapping[tuple[str, str], Any],
        *,
        completed_keys: Iterable[tuple[str, str]] = (),
        quiet_keys: Iterable[tuple[str, str]] = (),
    ) -> None:
        """Fold one repair cycle's outcomes: at most ONE strike per product
        no matter how many of its timeframes failed (B1: the contract counts
        consecutive cycles, not failing series). Any completed or
        quiet-but-alive series for the product clears it — any sign of life
        wins. A 404-class error on any timeframe strikes when nothing
        cleared; anything else is neutral."""
        succeeded = {key[0] for key in completed_keys} | {key[0] for key in quiet_keys}
        for product in succeeded:
            self.note_success(product)
        by_product: dict[str, Any] = {}
        for (product, _timeframe), message in (errors or {}).items():
            if product in succeeded:
                continue
            if product not in by_product or is_unfillable_error(message):
                by_product[product] = message
        for product, message in by_product.items():
            self.note_failure(product, message)

    def note_success(self, product_id: str) -> None:
        """Reset on any success (backfilled data or a quiet-but-alive
        window): the product proved fillable, and a relist auto-clears."""
        self._strikes.pop(product_id, None)

    def confirmed(self, product_id: str) -> bool:
        """Whether the product reached the confirmation threshold."""
        return self._strikes.get(product_id, 0) >= self._confirm_cycles

    def confirmed_products(self) -> set[str]:
        """All currently confirmed-dead products."""
        return {product for product, strikes in self._strikes.items() if strikes >= self._confirm_cycles}


# Stream-global shared instance (P1d round 3): the repair loop and the
# high-rate price path feed the same counts. In-memory only, like the
# listing it corroborates — a restart re-detects, so nothing can get stuck
# parked by stale state. Tests use fresh instances; never touch this global
# except through monkeypatching.
dead_product_tracker = DeadProductTracker()

# Poll-noise fix: a product confirmed dead (DeadProductTracker) is quarantined
# for this long. Market data is account-agnostic, so the quarantine is
# stream-global and in-memory; a restart simply re-confirms within a few cycles.
DELISTED_PRODUCT_QUARANTINE_SECONDS = 6 * 3600


class DelistedProductQuarantine:
    """Stops repair from polling (and logging) confirmed-dead products for a TTL.

    Confirmation stays with DeadProductTracker; this class only remembers the
    verdict. A quarantined product is dropped from repair pending, and it is
    re-eligible when the TTL lapses. A success on that re-poll clears it via
    release(), so a relisted product recovers.
    """

    def __init__(self, ttl_seconds: float = DELISTED_PRODUCT_QUARANTINE_SECONDS) -> None:
        self._ttl_seconds = ttl_seconds
        self._until: dict[str, float] = {}

    def add(self, product_id: str, *, now: float) -> bool:
        """Quarantine a product. True only when it was not already quarantined (log once)."""
        if self.is_quarantined(product_id, now=now):
            return False
        self._until[product_id] = now + self._ttl_seconds
        return True

    def is_quarantined(self, product_id: str, *, now: float) -> bool:
        until = self._until.get(product_id)
        if until is None:
            return False
        if now >= until:
            self._until.pop(product_id, None)
            return False
        return True

    def release(self, product_id: str) -> None:
        self._until.pop(product_id, None)

    def filter_pending(
        self, pending: dict[tuple[str, str], int], *, now: float
    ) -> dict[tuple[str, str], int]:
        return {
            key: lookback
            for key, lookback in pending.items()
            if not self.is_quarantined(key[0], now=now)
        }

    def sync(
        self,
        tracker: DeadProductTracker,
        *,
        now: float,
        fresh_products: Iterable[str],
    ) -> list[str]:
        """Quarantine confirmed-dead products that failed in THIS cycle; return the new ones.

        The tracker's confirmation is stored state, so it alone must not renew a
        quarantine: an expired product that was deferred (not probed) stays
        eligible until a real attempt fails again. fresh_products is the set of
        products with a 404-class error in the current repair cycle.
        """
        fresh = set(fresh_products)
        return sorted(
            product
            for product in tracker.confirmed_products()
            if product in fresh and self.add(product, now=now)
        )


def prior_close_unfillable_keys(errors: Mapping[tuple[str, str], str]) -> set[tuple[str, str]]:
    """Series whose backfill failed only because the requested window starts
    before any stored candle and no prior close exists (young coins with no
    history yet). There is nothing to fetch until the coin ages, so these
    wait out the quiet backoff like proven-quiet series instead of retrying
    every cycle. A later success clears the marker through the normal
    completed path."""
    return {key for key, error in errors.items() if "prior close" in str(error)}


def select_due_repairs(
    pending: dict[tuple[str, str], int],
    *,
    live_gap_keys: set[tuple[str, str]],
    quiet_keys: set[tuple[str, str]],
    not_before: dict[tuple[str, str], float],
    now_timestamp: float,
) -> dict[tuple[str, str], int]:
    """Filter repair requirements to the series owed an attempt right now.

    Live gaps bypass backoff — unless the series already proved itself quiet
    (REST returned zero candles without error), in which case it waits out
    its backoff like any stale series.
    """
    return {
        key: lookback
        for key, lookback in pending.items()
        if (key in live_gap_keys and key not in quiet_keys)
        or not_before.get(key, 0) <= now_timestamp
    }


def update_repair_backoff(
    attempted: set[tuple[str, str]],
    degraded: dict[tuple[str, str], int],
    *,
    failures: dict[tuple[str, str], int],
    not_before: dict[tuple[str, str], float],
    interval_seconds: int,
    checked_at: datetime,
    live_gap_keys: set[tuple[str, str]] | None = None,
    quiet_keys: set[tuple[str, str]] | None = None,
) -> None:
    live_gap_keys = live_gap_keys or set()
    quiet_keys = quiet_keys or set()
    for key in attempted:
        if key not in degraded:
            failures.pop(key, None)
            not_before.pop(key, None)
            continue
        failure_count = failures.get(key, 0) + 1
        failures[key] = failure_count
        # Live gaps retry at full cadence — unless the series just proved
        # itself quiet (REST returned zero candles without error), in which
        # case it backs off like any stale series. Any real trade closes the
        # gap, clears the requirement, and resets this state.
        delay = interval_seconds if key in live_gap_keys and key not in quiet_keys else min(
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


class StreamCandleRepairMixin:
    """Run bounded repair and parity maintenance for the stream supervisor."""

    async def _repair_candles(self) -> None:
        while True:
            iteration_started_at = self.monotonic()
            checked_at = datetime.now(timezone.utc)
            pending, gap_windows = {}, {}
            live_gap_keys = attempted_live_keys = active_recovery_gap_keys = set()
            backfill_started = backfill_returned = False
            repair_progress_pending = False
            try:
                pending = self.candle_pipeline.get_repair_requirements(now=checked_at)
                get_gaps = self.candle_pipeline.get_gap_requirements
                gap_keys = set(get_gaps()) & set(pending) if pending else set()
                restart_gap_keys = set(get_gaps(restart_only=True)) & gap_keys if gap_keys else set()
                live_gap_keys = gap_keys - restart_gap_keys
                restart_recovery_pending = bool(
                    self.acceptance_tracker is not None
                    and self.acceptance_tracker.restart_recovery_pending
                )
                active_recovery_gap_keys = (
                    live_gap_keys | restart_gap_keys if restart_recovery_pending else live_gap_keys
                )
                self.repair_telemetry.retain(live_gap_keys)
                # Poll-noise fix: confirmed-dead products are not polled during quarantine.
                quarantine = getattr(self, "_delisted_quarantine", None)
                if quarantine is not None:
                    pending = quarantine.filter_pending(pending, now=checked_at.timestamp())
                requested = set(pending)
                stuck = stuck_live_gaps(self._live_gap_unhealed)
                pending = select_due_repairs(
                    pending, live_gap_keys=live_gap_keys, quiet_keys=self._repair_quiet_keys | stuck,
                    not_before=self._repair_not_before, now_timestamp=checked_at.timestamp(),
                )
                restart_gap_keys &= set(pending)
                batch_request_limit = None
                if self.rest_budget is not None:
                    # A per-minute allowance sizes the next batch; it must not
                    # make a supported multi-page plan permanently ineligible.
                    # Each physical request still waits for its shared permit.
                    self._rebalance_rest_budget(at=checked_at)
                    budget_snapshot = self.rest_budget.snapshot()
                    batch_request_limit = min(
                        budget_snapshot["effective_max_requests_per_minute"],
                        budget_snapshot["owner_limits"]["repair"],
                    )
                if pending and batch_request_limit != 0:
                    repair_end = int(checked_at.timestamp() // 60) * 60
                    repair_fences = self.candle_pipeline.get_repair_fences(pending)
                    gap_windows = self.candle_pipeline.get_repair_gap_windows(pending, now=checked_at)
                    prior_candles = self.candle_pipeline.get_restart_repair_prior_candles(
                        restart_gap_keys,
                    )
                    backfill_started = True
                    result = await self.backfill.backfill_requirements(
                        pending, end=repair_end, gap_windows=gap_windows,
                        prior_candles=prior_candles,
                        priority_keys=restart_gap_keys if restart_recovery_pending else live_gap_keys,
                        secondary_priority_keys=live_gap_keys if restart_recovery_pending else restart_gap_keys,
                        batch_request_limit=batch_request_limit,
                    )
                    backfill_returned = True
                    repair_progress_pending = bool(result.completed and result.deferred)
                    attempted_live_keys = live_gap_keys & (set(result.completed) | set(result.errors))
                    degraded_after_apply = await self.candle_pipeline.apply_backfill(
                        result.completed,
                        recorded_at=datetime.fromtimestamp(repair_end, tz=timezone.utc),
                        repair_fences=repair_fences,
                        repair_windows=result.coverage_windows,
                        authoritative_empty_starts=result.authoritative_empty_starts,
                    )
                    log_repair_result(result, logger=logger)
                    # Remember proven-quiet and not-yet-fillable series across
                    # cycles; drop the marker as soon as a series produces
                    # data or its requirement clears (e.g. a real trade
                    # closes the gap, or a young coin ages into history).
                    unfillable = prior_close_unfillable_keys(result.errors)
                    self._repair_quiet_keys |= set(result.quiet_windows) | unfillable
                    self._repair_quiet_keys -= set(result.completed)
                    self._repair_quiet_keys &= requested
                    # Young listings: REST holds nothing older than the first
                    # candle, so warmup must not wait for history that cannot exist.
                    self._repair_young_keys |= unfillable
                    self._repair_young_keys -= set(result.completed)
                    self._repair_young_keys &= requested
                    # P1d: fold the cycle into the dead-product tracker: one
                    # strike per product no matter how many timeframes
                    # failed; any completed or quiet-but-alive series
                    # clears (relist auto-clears). Anything else is neutral.
                    dead = getattr(self, "_dead_tracker", None)
                    if dead is not None:
                        dead.note_cycle(
                            result.errors or {},
                            completed_keys=set(result.completed),
                            quiet_keys=set(result.quiet_windows),
                        )
                        if quarantine is not None:
                            # Any data for a product proves it listed: lift its quarantine.
                            for product in {key[0] for key in result.completed}:
                                quarantine.release(product)
                            fresh_dead = {
                                key[0] for key, message in (result.errors or {}).items()
                                if is_unfillable_error(message)
                            }
                            for product in quarantine.sync(
                                dead, now=checked_at.timestamp(), fresh_products=fresh_dead,
                            ):
                                logger.warning(
                                    "Streaming candle repair quarantined delisted product: product=%s ttl_seconds=%s",
                                    product,
                                    DELISTED_PRODUCT_QUARANTINE_SECONDS,
                                )
                    update_repair_backoff(
                        set(result.completed) | set(result.errors), degraded_after_apply,
                        failures=self._repair_failures, not_before=self._repair_not_before,
                        interval_seconds=self.config.repair_interval_seconds,
                        checked_at=checked_at,
                        live_gap_keys=active_recovery_gap_keys | (gap_keys & set(result.completed)),
                        quiet_keys=set(result.quiet_windows) | unfillable | stuck,
                    )
                    update_unhealed_live_gaps(
                        self._live_gap_unhealed, live_gap_keys=live_gap_keys,
                        completed=set(result.completed), degraded=set(degraded_after_apply),
                    )
                    self.repair_telemetry.record_result(
                        live_gap_keys=live_gap_keys, gap_windows=gap_windows,
                        completed=set(result.completed), deferred=set(result.deferred), errors=set(result.errors),
                        degraded=set(degraded_after_apply), checked_at=checked_at,
                    )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                repair_progress_pending = False
                update_repair_backoff(
                    set(pending), pending, failures=self._repair_failures, not_before=self._repair_not_before,
                    interval_seconds=self.config.repair_interval_seconds, checked_at=checked_at,
                    live_gap_keys=active_recovery_gap_keys,
                )
                if backfill_started and not backfill_returned:
                    attempted_live_keys = set(live_gap_keys)
                self.repair_telemetry.record_iteration_failure(
                    live_gap_keys=live_gap_keys, attempted_live_keys=attempted_live_keys, gap_windows=gap_windows,
                    checked_at=checked_at,
                )
                logger.warning("Streaming candle repair iteration failed: %s", exc)
            elapsed = max(0.0, self.monotonic() - iteration_started_at)
            interval = min(1, self.config.repair_interval_seconds) if repair_progress_pending else (
                self.config.repair_interval_seconds
            )
            await self.sleep(max(0.0, interval - elapsed))

    async def _run_parity(self) -> None:
        while True:
            try:
                if self.rest_budget is not None:
                    self._rebalance_rest_budget()
                await self.parity_service.run_ready()
                transitions = self.parity_service.drain_quarantine_transitions()
                if self.parity_service.capacity_exhausted is True:
                    transitions += tuple(
                        (product_id, timeframe, True)
                        for product_id, timeframe in self._requirements
                    )
                await self.candle_pipeline.apply_parity_quarantine(
                    transitions,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Streaming candle parity iteration failed: %s", exc)
            self._parity_ticks += 1
            await self.sleep(5)
