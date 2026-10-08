"""Bounded canonical REST finalization for stream-triggered candle closes."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from app.market_stream.gap_repair import BoundedCandleBackfill
from app.market_stream.models import ClosedCandle, is_valid_product_id
from app.utils.candle_utils import MAX_COINBASE_CANDLES_PER_REQUEST, TIMEFRAME_MAP


CANONICAL_CLOSE_PUBLICATION_GRACE_SECONDS = 120
CANONICAL_CLOSE_LOOKBACK = 2
CANONICAL_CLOSE_CONFIRMATION_LOOKBACK = 1
# Publish between small request batches instead of holding an entire minute's
# allocation behind the shared REST rate limiter.
CANONICAL_CLOSE_REQUESTS_PER_PASS = 24


@dataclass(frozen=True)
class CanonicalCloseFinalization:
    """Canonical references completed during one finalization pass."""

    finalized: tuple[ClosedCandle, ...]
    comparisons: tuple[tuple[ClosedCandle, ClosedCandle], ...]
    deferred: tuple[tuple[str, str, int], ...]
    skipped: tuple[tuple[str, str, int], ...]


def merge_canonical_finalizations(results: Iterable[CanonicalCloseFinalization]) -> CanonicalCloseFinalization:
    """Combine passes into one publication; a later pass wins for the same candle."""
    finalized: dict[tuple[int, str, int], ClosedCandle] = {}
    comparisons: list[tuple[ClosedCandle, ClosedCandle]] = []
    deferred: set[tuple[str, str, int]] = set()
    skipped: set[tuple[str, str, int]] = set()
    for result in results:
        for candle in result.finalized:
            finalized[(candle.start, candle.product_id, TIMEFRAME_MAP[candle.timeframe])] = candle
        comparisons.extend(result.comparisons)
        deferred.update(result.deferred)
        skipped.update(result.skipped)
    return CanonicalCloseFinalization(
        finalized=tuple(finalized[key] for key in sorted(finalized)),
        comparisons=tuple(sorted(comparisons, key=lambda pair: (
            pair[0].start, pair[0].product_id, TIMEFRAME_MAP[pair[0].timeframe]))),
        deferred=tuple(sorted(deferred)),
        skipped=tuple(sorted(skipped)),
    )


@dataclass(frozen=True)
class _PendingCanonicalClose:
    candle: ClosedCandle
    ready_at: datetime
    reference_attempts: int = 0
    authoritative_empty_reference: bool = False
    exact_reference_required: bool = False
    reference_only: bool = False


class CanonicalCloseFinalizer:
    """Finalize bounded raw-close samples before parity or strategy dispatch."""

    def __init__(
        self,
        backfill: BoundedCandleBackfill,
        *,
        settle_delay_seconds: float = 5,
        retry_delay_seconds: float = 5,
        max_requests_per_minute: int = 20,
        max_reference_attempts: int = 3,
    ) -> None:
        if (
            settle_delay_seconds < 0
            or retry_delay_seconds <= 0
            or not isinstance(max_requests_per_minute, int)
            or isinstance(max_requests_per_minute, bool)
            or max_requests_per_minute <= 0
            or not isinstance(max_reference_attempts, int)
            or isinstance(max_reference_attempts, bool)
            or max_reference_attempts <= 0
        ):
            raise ValueError("canonical close delays must be positive")
        self.backfill = backfill
        self.settle_delay_seconds = settle_delay_seconds
        self.retry_delay_seconds = retry_delay_seconds
        self.max_requests_per_minute = max_requests_per_minute
        self.max_reference_attempts = max_reference_attempts
        self._pending: dict[tuple[str, str, int], _PendingCanonicalClose] = {}
        self._canonical_priors: dict[tuple[str, str], ClosedCandle] = {}
        self._window_minute: int | None = None
        self._window_requests = 0
        self._attempted_closes = 0
        self._finalized_closes = 0
        self._deferred_closes = 0
        self._capacity_deferred_closes = 0
        self._rest_error_closes = 0
        self._exact_candle_missing_closes = 0
        self._request_count = 0

    @property
    def pending_series(self) -> set[tuple[str, str]]:
        return {(product_id, timeframe) for product_id, timeframe, _start in self._pending}

    @property
    def ready_at(self) -> datetime | None:
        if not self._pending:
            return None
        return min(pending.ready_at for pending in self._pending.values())

    def finalization_telemetry(self, *, now: datetime) -> dict[str, int]:
        """Return canonical-close queue and outcome counters for stream health."""
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("canonical close telemetry time must be timezone-aware")
        return {
            "pending": len(self._pending),
            "ready": sum(pending.ready_at <= now for pending in self._pending.values()),
            "attempted": self._attempted_closes,
            "finalized": self._finalized_closes,
            "deferred": self._deferred_closes,
            "capacity_deferred": self._capacity_deferred_closes,
            "rest_errors": self._rest_error_closes,
            "exact_candle_missing": self._exact_candle_missing_closes,
            "requests": self._request_count,
        }

    def seed_canonical_priors(self, candles: Iterable[ClosedCandle]) -> int:
        """Restore verified prior closes so quiet windows can resume after restart."""
        restored = 0
        for candle in candles:
            if not isinstance(candle, ClosedCandle):
                raise ValueError("canonical prior seed requires closed candles")
            if candle.timeframe != "ONE_MINUTE":
                continue
            key = (candle.product_id, candle.timeframe)
            previous = self._canonical_priors.get(key)
            if previous is None or candle.start >= previous.start:
                self._canonical_priors[key] = candle
                restored += 1
        return restored

    def queue_canonical_closes(
        self,
        candles: tuple[ClosedCandle, ...],
        *,
        queued_at: datetime,
    ) -> None:
        if queued_at.tzinfo is None or queued_at.utcoffset() is None:
            raise ValueError("canonical close queue time must be timezone-aware")
        ready_at = queued_at + timedelta(seconds=self.settle_delay_seconds)
        for candle in candles:
            if candle.timeframe not in TIMEFRAME_MAP:
                raise ValueError("canonical close timeframe is invalid")
            if candle.timeframe != "ONE_MINUTE":
                continue
            key = (candle.product_id, candle.timeframe, candle.start)
            existing = self._pending.get(key)
            if existing is None or existing.reference_only:
                self._pending[key] = _PendingCanonicalClose(candle, ready_at)

    def queue_quiet_closes(
        self,
        product_ids: Iterable[str],
        *,
        queued_at: datetime,
        close_watermarks: Mapping[str, datetime | None] | None = None,
    ) -> None:
        """Queue bounded REST-only verification; placeholder prices are never published."""
        if queued_at.tzinfo is None or queued_at.utcoffset() is None:
            raise ValueError("quiet close queue time must be timezone-aware")
        products = set(product_ids)
        if any(not is_valid_product_id(product) for product in products):
            raise ValueError("quiet close products are invalid")
        start = (int((queued_at.timestamp() - self.settle_delay_seconds) // 60) - 1) * 60
        self._canonical_priors = {key: prior for key, prior in self._canonical_priors.items() if key[0] in products}
        self._pending = {
            key: pending for key, pending in self._pending.items()
            if key[0] in products and (not pending.reference_only or key[2] >= start)
        }
        if start < 0:
            return
        for product in sorted(products):
            watermark = (close_watermarks or {}).get(product)
            if watermark is None or watermark.timestamp() < start + 60:
                continue
            prior = self._canonical_priors.get((product, "ONE_MINUTE"))
            if prior is None:
                # Without a causally preceding canonical close there is no
                # verified price to carry forward for a quiet minute. Real
                # traded candles still enter through queue_canonical_closes().
                continue
            if prior.start >= start:
                continue
            # The candidate identifies a window, not a market observation.
            # Only REST's response and a causally preceding verified close
            # may supply the resulting candle's price and volume.
            marker = ClosedCandle(
                product_id=product, timeframe="ONE_MINUTE", start=start,
                open=Decimal(1), high=Decimal(1), low=Decimal(1), close=Decimal(1),
                volume=Decimal(0), trade_count=0, _synthetic=True,
            )
            self._pending.setdefault((product, "ONE_MINUTE", start), _PendingCanonicalClose(
                marker, queued_at, reference_only=True,
            ))

    def _ready_close_batches(self, now: datetime) -> dict[int, list[_PendingCanonicalClose]]:
        """Combine ready minutes of each series into bounded reference windows."""
        by_series: dict[tuple[str, str], list[_PendingCanonicalClose]] = {}
        by_end: dict[int, list[_PendingCanonicalClose]] = {}
        for pending in self._pending.values():
            if pending.ready_at > now:
                continue
            candle = pending.candle
            interval = TIMEFRAME_MAP[candle.timeframe]
            if pending.authoritative_empty_reference or pending.exact_reference_required:
                # Keep exact empty-reference retries separate: an older quiet
                # minute must not invalidate a newer populated reference window.
                by_end.setdefault(candle.start + interval, []).append(pending)
            else:
                by_series.setdefault((candle.product_id, candle.timeframe), []).append(pending)
        for candidates in by_series.values():
            end = None
            for pending in sorted(candidates, key=lambda item: item.candle.start, reverse=True):
                candle = pending.candle
                interval = TIMEFRAME_MAP[candle.timeframe]
                if end is None or end - candle.start > MAX_COINBASE_CANDLES_PER_REQUEST * interval:
                    end = candle.start + interval
                by_end.setdefault(end, []).append(pending)
        return by_end

    async def finalize_ready_candles(
        self,
        *,
        now: datetime,
        request_limit: int | None = None,
    ) -> CanonicalCloseFinalization:
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("canonical close finalization time must be timezone-aware")
        if request_limit is not None and (
            not isinstance(request_limit, int)
            or isinstance(request_limit, bool)
            or request_limit < 0
        ):
            raise ValueError("canonical close request limit must be a non-negative integer")
        minute = int(now.timestamp() // 60)
        if minute != self._window_minute:
            self._window_minute = minute
            self._window_requests = 0
        available = min(
            CANONICAL_CLOSE_REQUESTS_PER_PASS,
            max(0, self.max_requests_per_minute - self._window_requests),
        )
        if request_limit is not None:
            available = min(available, request_limit)
        by_end = self._ready_close_batches(now)

        finalized: list[ClosedCandle] = []
        comparisons: list[tuple[ClosedCandle, ClosedCandle]] = []
        deferred: list[tuple[str, str, int]] = []
        skipped: list[tuple[str, str, int]] = []
        ordered_ends = sorted(
            by_end,
            key=lambda end: (
                not any(candidate.authoritative_empty_reference for candidate in by_end[end]),
                -end,
            ),
        )
        stop_finalization = False
        for end in ordered_ends:
            if available <= 0:
                break
            priority_candidates = [
                candidate for candidate in by_end[end] if candidate.authoritative_empty_reference
            ]
            fresh_candidates = [
                candidate for candidate in by_end[end] if not candidate.authoritative_empty_reference
            ]
            for candidates in (priority_candidates, fresh_candidates):
                if not candidates or available <= 0:
                    continue
                requirements = {}
                for candidate in candidates:
                    candle = candidate.candle
                    key = (candle.product_id, candle.timeframe)
                    requirements[key] = max(
                        requirements.get(key, CANONICAL_CLOSE_CONFIRMATION_LOOKBACK),
                        (end - candle.start) // TIMEFRAME_MAP[candle.timeframe],
                    )
                prior_candles = {}
                for key, count in tuple(requirements.items()):
                    prior = self._canonical_priors.get(key)
                    continuity = (end - prior.start - 60) // 60 if prior is not None else 0
                    if 0 < continuity <= MAX_COINBASE_CANDLES_PER_REQUEST:
                        count = max(count, continuity)
                        requirements[key] = count
                        if end - count * 60 == prior.start + 60:
                            prior_candles[key] = prior
                    if key not in prior_candles and any(
                        candidate.reference_only and candidate.candle.product_id == key[0]
                        for candidate in candidates
                    ):
                        requirements[key] = max(requirements[key], CANONICAL_CLOSE_LOOKBACK)
                backfill_limit = getattr(self.backfill, "max_requests_per_run", available)
                if (
                    not isinstance(backfill_limit, int)
                    or isinstance(backfill_limit, bool)
                    or backfill_limit <= 0
                ):
                    backfill_limit = available
                # Series with an unconfirmed quiet minute have no candle yet and
                # block evaluation; minutes the stream already built only need
                # confirmation. Under REST capacity limits fill the holes first.
                hole_keys = {
                    (candidate.candle.product_id, candidate.candle.timeframe)
                    for candidate in candidates if candidate.reference_only
                }
                result = await self.backfill.backfill_requirements(
                    requirements,
                    end=end,
                    request_limit=min(available, backfill_limit),
                    **({"prior_candles": prior_candles} if prior_candles else {}),
                    **({"priority_keys": hole_keys} if hole_keys else {}),
                )
                self._window_requests += result.request_count
                self._request_count += result.request_count
                available = max(0, available - result.request_count)
                capacity_deferred = set(result.deferred)
                # Retain validated intermediate minutes as well as queued raw
                # closes. Quiet minutes have no raw event to queue, but their
                # authoritative fills are required by downstream candle history.
                for key, references in result.completed.items():
                    if key in requirements:
                        finalized.extend(references)
                        if references:
                            newest = max(references, key=lambda candle: candle.start)
                            previous = self._canonical_priors.get(key)
                            if previous is None or newest.start >= previous.start:
                                self._canonical_priors[key] = newest
                for candidate in candidates:
                    self._attempted_closes += 1
                    raw = candidate.candle
                    key = (raw.product_id, raw.timeframe)
                    pending_key = (*key, raw.start)
                    current = self._pending.get(pending_key, candidate)
                    if candidate.reference_only and not current.reference_only:
                        if current.ready_at > now:
                            continue
                        candidate = current
                        raw = current.candle
                    reference = next(
                        (candle for candle in result.completed.get(key, ()) if candle.start == raw.start),
                        None,
                    )
                    if reference is not None:
                        self._finalized_closes += 1
                        if not candidate.reference_only:
                            comparisons.append((raw, reference))
                        self._pending.pop(pending_key, None)
                        continue
                    error = result.errors.get(key)
                    authoritative_empty_reference = (
                        error is not None and error.startswith("REST backfill returned no candles")
                    )
                    reference_attempts = candidate.reference_attempts + int(authoritative_empty_reference)
                    if (
                        authoritative_empty_reference
                        and reference_attempts >= self.max_reference_attempts
                    ):
                        skipped.append(pending_key)
                        self._pending.pop(pending_key, None)
                        continue
                    deferred.append(pending_key)
                    self._deferred_closes += 1
                    if key in capacity_deferred:
                        self._capacity_deferred_closes += 1
                    elif error is not None:
                        self._rest_error_closes += 1
                    else:
                        self._exact_candle_missing_closes += 1
                    self._pending[pending_key] = _PendingCanonicalClose(
                        raw,
                        now + timedelta(seconds=self.retry_delay_seconds),
                        reference_attempts=reference_attempts,
                        authoritative_empty_reference=(
                            candidate.authoritative_empty_reference or authoritative_empty_reference
                        ),
                        reference_only=candidate.reference_only,
                        exact_reference_required=(
                            candidate.exact_reference_required
                            or (error is not None and "prior close" in error)
                        ),
                    )
                if result.request_count == 0:
                    stop_finalization = True
                    break
            if stop_finalization:
                break

        def order_key(candle: ClosedCandle) -> tuple[int, str, int]:
            return candle.start, candle.product_id, TIMEFRAME_MAP[candle.timeframe]

        return CanonicalCloseFinalization(
            finalized=tuple(sorted({order_key(candle): candle for candle in finalized}.values(), key=order_key)),
            comparisons=tuple(sorted(comparisons, key=lambda pair: order_key(pair[0]))),
            deferred=tuple(sorted(deferred)),
            skipped=tuple(sorted(skipped)),
        )
