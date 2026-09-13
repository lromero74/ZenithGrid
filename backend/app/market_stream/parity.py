"""Globally bounded REST parity sampling for shadow streaming candles."""

import json
from collections import defaultdict, deque
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum

from app.market_stream.gap_repair import BoundedCandleBackfill
from app.market_stream.models import ClosedCandle, is_valid_product_id
from app.utils.candle_utils import TIMEFRAME_MAP


PARITY_REDIS_KEY = "zenith:market-stream:parity"
PRICE_ABSOLUTE_TOLERANCE = Decimal("0.00000001")
PRICE_RELATIVE_TOLERANCE = Decimal("0.000001")
VOLUME_ABSOLUTE_TOLERANCE = Decimal("0.00000001")
VOLUME_RELATIVE_TOLERANCE = Decimal("0.001")


class ParityStatus(str, Enum):
    MATCH = "match"
    PUBLICATION_LAG = "publication_lag"
    MISSING = "missing"
    DIVERGED = "diverged"
    ERROR = "error"


@dataclass(frozen=True)
class ParityResult:
    product_id: str
    timeframe: str
    start: int
    status: ParityStatus
    differing_fields: tuple[str, ...] = ()
    error: str | None = None


@dataclass(frozen=True)
class _ParityCandidate:
    candle: ClosedCandle
    ready_at: float
    evidence_epoch: int


def compare_candles(
    stream: ClosedCandle,
    reference: ClosedCandle,
    *,
    price_absolute_tolerance: Decimal = PRICE_ABSOLUTE_TOLERANCE,
    price_relative_tolerance: Decimal = PRICE_RELATIVE_TOLERANCE,
    volume_absolute_tolerance: Decimal = VOLUME_ABSOLUTE_TOLERANCE,
    volume_relative_tolerance: Decimal = VOLUME_RELATIVE_TOLERANCE,
) -> ParityResult:
    """Compare aligned closed candles without considering REST-unknown trade counts."""
    differing = []
    if stream.product_id != reference.product_id:
        differing.append("product_id")
    if stream.timeframe != reference.timeframe:
        differing.append("timeframe")
    if stream.start != reference.start:
        differing.append("start")
    for field in ("open", "high", "low", "close"):
        if not _within_tolerance(
            getattr(stream, field),
            getattr(reference, field),
            price_absolute_tolerance,
            price_relative_tolerance,
        ):
            differing.append(field)
    if not _within_tolerance(
        stream.volume,
        reference.volume,
        volume_absolute_tolerance,
        volume_relative_tolerance,
    ):
        differing.append("volume")
    return ParityResult(
        product_id=stream.product_id,
        timeframe=stream.timeframe,
        start=stream.start,
        status=ParityStatus.DIVERGED if differing else ParityStatus.MATCH,
        differing_fields=tuple(differing),
    )


def _within_tolerance(
    left: Decimal,
    right: Decimal,
    absolute_tolerance: Decimal,
    relative_tolerance: Decimal,
) -> bool:
    difference = abs(left - right)
    allowed = max(absolute_tolerance, relative_tolerance * max(abs(left), abs(right)))
    return difference <= allowed


def _candle_snapshot(candle: ClosedCandle) -> dict[str, str | int]:
    """Return bounded numeric diagnostics for a canonical parity comparison."""
    return {
        "start": candle.start,
        "open": str(candle.open),
        "high": str(candle.high),
        "low": str(candle.low),
        "close": str(candle.close),
        "volume": str(candle.volume),
        "trade_count": candle.trade_count,
    }


class CandleParityService:
    def __init__(
        self,
        *,
        reference_loader: Callable[[ClosedCandle], Awaitable[ClosedCandle | None]] | None = None,
        reference_backfill: BoundedCandleBackfill | None = None,
        max_requests_per_minute: int = 20,
        initial_sample_delay_seconds: int = 5,
        publication_lag_seconds: int = 30,
        divergence_threshold: int = 3,
        recovery_threshold: int = 3,
        rolling_window: int = 100,
        max_pending: int = 10_000,
        max_series: int = 5_000,
        price_absolute_tolerance: Decimal = PRICE_ABSOLUTE_TOLERANCE,
        price_relative_tolerance: Decimal = PRICE_RELATIVE_TOLERANCE,
        volume_absolute_tolerance: Decimal = VOLUME_ABSOLUTE_TOLERANCE,
        volume_relative_tolerance: Decimal = VOLUME_RELATIVE_TOLERANCE,
    ) -> None:
        limits = (
            max_requests_per_minute,
            publication_lag_seconds,
            divergence_threshold,
            recovery_threshold,
            rolling_window,
            max_pending,
            max_series,
        )
        if any(value <= 0 for value in limits):
            raise ValueError("parity budgets, thresholds, windows, and queue size must be positive")
        if initial_sample_delay_seconds < 0 or initial_sample_delay_seconds > publication_lag_seconds:
            raise ValueError("initial parity delay must be between zero and the publication-lag grace")
        self._backfill = reference_backfill or BoundedCandleBackfill(
            max_concurrency=1,
            max_requests_per_run=1,
        )
        self._uses_default_reference_loader = reference_loader is None
        self.reference_loader = reference_loader or self._load_reference
        self.max_requests_per_minute = max_requests_per_minute
        self.initial_sample_delay_seconds = initial_sample_delay_seconds
        self.publication_lag_seconds = publication_lag_seconds
        self.divergence_threshold = divergence_threshold
        self.recovery_threshold = recovery_threshold
        self.rolling_window = rolling_window
        self.max_pending = max_pending
        self.max_series = max_series
        self.price_absolute_tolerance = price_absolute_tolerance
        self.price_relative_tolerance = price_relative_tolerance
        self.volume_absolute_tolerance = volume_absolute_tolerance
        self.volume_relative_tolerance = volume_relative_tolerance
        self._pending_order: deque[tuple[str, str]] = deque()
        self._pending_by_series: dict[tuple[str, str], _ParityCandidate] = {}
        self._recent_completed: deque[tuple[str, str, int]] = deque()
        self._completed_keys: set[tuple[str, str, int]] = set()
        self._window_minute: int | None = None
        self._window_requests = 0
        self._rolling: dict[tuple[str, str], deque[ParityStatus]] = defaultdict(
            lambda: deque(maxlen=self.rolling_window),
        )
        self._last_status: dict[tuple[str, str], ParityStatus] = {}
        self._last_result: dict[tuple[str, str], ParityResult] = {}
        self._last_candle_pairs: dict[tuple[str, str], tuple[ClosedCandle, ClosedCandle]] = {}
        self._raw_observation_totals: dict[ParityStatus, int] = defaultdict(int)
        self._last_raw_result: dict[tuple[str, str], ParityResult] = {}
        self._last_raw_candle_pairs: dict[tuple[str, str], tuple[ClosedCandle, ClosedCandle]] = {}
        self._consecutive_divergences: dict[tuple[str, str], int] = defaultdict(int)
        self._consecutive_matches: dict[tuple[str, str], int] = defaultdict(int)
        self._quarantined: set[tuple[str, str]] = set()
        self._validated: set[tuple[str, str]] = set()
        self._series_order: deque[tuple[str, str]] = deque()
        self._known_series: set[tuple[str, str]] = set()
        self._retained_series: set[tuple[str, str]] = set()
        self._quarantine_transitions: deque[tuple[str, str, bool]] = deque()
        self._evicted_series = 0
        self._dropped_series = 0
        self._capacity_exhausted = False
        self._totals: dict[ParityStatus, int] = defaultdict(int)
        self._last_comparison_at: datetime | None = None
        self._evidence_started_at: datetime | None = None
        self._evidence_epoch = 0

    @property
    def pending_count(self) -> int:
        return len(self._pending_by_series)

    def configure_product_transports(self, mapping: Mapping[str, str]) -> None:
        self._backfill.configure_product_transports(mapping)

    @property
    def canonical_reference_backfill(self) -> BoundedCandleBackfill:
        """Return the shared, rate-limited REST source for canonical close finalization."""
        return self._backfill

    def record_canonical_pairs(
        self,
        pairs: Iterable[tuple[ClosedCandle, ClosedCandle]],
        *,
        compared_at: datetime,
    ) -> tuple[ParityResult, ...]:
        """Record canonical REST evidence and preserve raw-feed differences as diagnostics."""
        if compared_at.tzinfo is None or compared_at.utcoffset() is None:
            raise ValueError("canonical parity comparison time must be timezone-aware")
        results = []
        for stream, reference in pairs:
            raw_result = compare_candles(
                stream,
                reference,
                price_absolute_tolerance=self.price_absolute_tolerance,
                price_relative_tolerance=self.price_relative_tolerance,
                volume_absolute_tolerance=self.volume_absolute_tolerance,
                volume_relative_tolerance=self.volume_relative_tolerance,
            )
            key = (stream.product_id, stream.timeframe)
            self._raw_observation_totals[raw_result.status] += 1
            self._last_raw_result[key] = raw_result
            self._last_raw_candle_pairs[key] = (stream, reference)
            if (
                stream.product_id != reference.product_id
                or stream.timeframe != reference.timeframe
                or stream.start != reference.start
            ):
                result = ParityResult(
                    stream.product_id,
                    stream.timeframe,
                    stream.start,
                    ParityStatus.ERROR,
                    error="canonical REST reference does not align with the finalized stream close",
                )
            else:
                result = compare_candles(
                    reference,
                    reference,
                    price_absolute_tolerance=self.price_absolute_tolerance,
                    price_relative_tolerance=self.price_relative_tolerance,
                    volume_absolute_tolerance=self.volume_absolute_tolerance,
                    volume_relative_tolerance=self.volume_relative_tolerance,
                )
            if self._record_result(result):
                self._mark_completed(stream)
                self._last_candle_pairs[key] = (reference, reference)
            results.append(result)
        if results:
            self._last_comparison_at = compared_at
        return tuple(results)

    def record_canonical_references(
        self,
        references: Iterable[ClosedCandle],
        *,
        compared_at: datetime,
    ) -> tuple[ParityResult, ...]:
        """Accept finalized REST proof without inventing a raw-feed observation.

        Only the canonical finalizer may supply these references: it already
        verifies authoritative REST data and the publication settling window.
        Recovery still requires distinct closes in the current evidence epoch.
        """
        if compared_at.tzinfo is None or compared_at.utcoffset() is None:
            raise ValueError("canonical parity comparison time must be timezone-aware")
        results = []
        for reference in references:
            key = (reference.product_id, reference.timeframe)
            last_result = self._last_result.get(key)
            if (
                reference.start + TIMEFRAME_MAP[reference.timeframe] > compared_at.timestamp()
                or self._candle_key(reference) in self._completed_keys
                or (last_result is not None and reference.start <= last_result.start)
                or (
                    last_result is None
                    and self._consecutive_matches.get(key, 0) > 0
                    and self._last_comparison_at is not None
                    and reference.start + TIMEFRAME_MAP[reference.timeframe]
                    <= self._last_comparison_at.timestamp()
                )
            ):
                continue
            result = ParityResult(*key, reference.start, ParityStatus.MATCH)
            if not self._record_result(result):
                continue
            self._mark_completed(reference)
            self._last_candle_pairs.pop(key, None)
            results.append(result)
        if results:
            self._last_comparison_at = compared_at
        return tuple(results)

    def enqueue_candles(self, candles: Iterable[ClosedCandle]) -> int:
        added = 0
        for candle in candles:
            if candle.timeframe not in TIMEFRAME_MAP:
                continue
            key = (candle.product_id, candle.timeframe, candle.start)
            if key in self._completed_keys:
                continue
            series_key = (candle.product_id, candle.timeframe)
            existing = self._pending_by_series.get(series_key)
            if existing is not None:
                if candle.start > existing.candle.start:
                    ready_at = candle.start + TIMEFRAME_MAP[candle.timeframe] + self.initial_sample_delay_seconds
                    self._pending_by_series[series_key] = _ParityCandidate(candle, ready_at, self._evidence_epoch)
                continue
            if len(self._pending_by_series) >= self.max_pending:
                dropped_key = self._pending_order.popleft()
                self._pending_by_series.pop(dropped_key, None)
            self._pending_order.append(series_key)
            ready_at = candle.start + TIMEFRAME_MAP[candle.timeframe] + self.initial_sample_delay_seconds
            self._pending_by_series[series_key] = _ParityCandidate(candle, ready_at, self._evidence_epoch)
            added += 1
        return added

    def invalidate_candles(self, candles: Iterable[tuple[str, str, int]]) -> int:
        """Report comparisons that authoritative repair invalidates."""
        invalidated = 0
        for product_id, timeframe, start in candles:
            if (product_id, timeframe, start) in self._completed_keys:
                invalidated += 1
                continue
            series_key = (product_id, timeframe)
            pending = self._pending_by_series.get(series_key)
            if pending is None or pending.candle.start != start:
                continue
            self._pending_by_series.pop(series_key)
            try:
                self._pending_order.remove(series_key)
            except ValueError:
                pass
            invalidated += 1
        return invalidated

    async def run_ready(self, *, now: datetime | None = None) -> tuple[ParityResult, ...]:
        checked_at = now or datetime.now(timezone.utc)
        if checked_at.tzinfo is None or checked_at.utcoffset() is None:
            raise ValueError("parity check time must be timezone-aware")
        minute = int(checked_at.timestamp() // 60)
        if minute != self._window_minute:
            self._window_minute = minute
            self._window_requests = 0
        available = max(0, self.max_requests_per_minute - self._window_requests)
        selected = []
        for _ in range(len(self._pending_order)):
            series_key = self._pending_order.popleft()
            candidate = self._pending_by_series[series_key]
            within_budget = available > 0 if self._uses_default_reference_loader else len(selected) < available
            if within_budget and candidate.ready_at <= checked_at.timestamp():
                self._pending_by_series.pop(series_key, None)
                selected.append(candidate)
            else:
                self._pending_order.append(series_key)
        references = {}
        reference_errors = {}
        deferred = set()
        if self._uses_default_reference_loader:
            references, reference_errors, deferred, request_count = await self._load_reference_batch(
                tuple(selected),
                request_limit=available,
            )
            self._window_requests += request_count
        else:
            self._window_requests += len(selected)
        results = []
        for candidate in selected:
            if candidate.evidence_epoch != self._evidence_epoch:
                continue
            stream = candidate.candle
            key = (stream.product_id, stream.timeframe)
            if key in deferred:
                self._requeue(stream, checked_at.timestamp() + 60)
                continue
            if key in reference_errors:
                result = ParityResult(
                    stream.product_id,
                    stream.timeframe,
                    stream.start,
                    ParityStatus.ERROR,
                    error=reference_errors[key],
                )
                self._requeue(stream, checked_at.timestamp() + 60)
            else:
                try:
                    reference = (
                        references.get(key)
                        if self._uses_default_reference_loader
                        else await self.reference_loader(stream)
                    )
                except Exception as exc:
                    if candidate.evidence_epoch != self._evidence_epoch:
                        continue
                    result = ParityResult(
                        stream.product_id,
                        stream.timeframe,
                        stream.start,
                        ParityStatus.ERROR,
                        error=str(exc),
                    )
                    self._requeue(stream, checked_at.timestamp() + 60)
                    self._record_result(result)
                    results.append(result)
                    continue
                if candidate.evidence_epoch != self._evidence_epoch:
                    continue
                if reference is None:
                    deadline = stream.start + TIMEFRAME_MAP[stream.timeframe] + self.publication_lag_seconds
                    if checked_at.timestamp() <= deadline:
                        result = ParityResult(
                            stream.product_id,
                            stream.timeframe,
                            stream.start,
                            ParityStatus.PUBLICATION_LAG,
                        )
                        self._requeue(stream, deadline + 0.001)
                    else:
                        result = ParityResult(
                            stream.product_id,
                            stream.timeframe,
                            stream.start,
                            ParityStatus.MISSING,
                        )
                else:
                    result = compare_candles(
                        stream,
                        reference,
                        price_absolute_tolerance=self.price_absolute_tolerance,
                        price_relative_tolerance=self.price_relative_tolerance,
                        volume_absolute_tolerance=self.volume_absolute_tolerance,
                        volume_relative_tolerance=self.volume_relative_tolerance,
                    )
            tracked = self._record_result(result)
            if result.status in {ParityStatus.MATCH, ParityStatus.MISSING, ParityStatus.DIVERGED}:
                if tracked:
                    self._mark_completed(stream)
                else:
                    self._requeue(stream, checked_at.timestamp() + self.initial_sample_delay_seconds)
            results.append(result)
        if any(
            result.status in {ParityStatus.MATCH, ParityStatus.MISSING, ParityStatus.DIVERGED}
            for result in results
        ):
            self._last_comparison_at = checked_at
        return tuple(results)

    def is_quarantined(self, product_id: str, timeframe: str) -> bool:
        key = (product_id, timeframe)
        return self._capacity_exhausted or key in self._quarantined or key not in self._validated

    @property
    def capacity_exhausted(self) -> bool:
        return self._capacity_exhausted

    def drain_quarantine_transitions(self) -> tuple[tuple[str, str, bool], ...]:
        transitions = tuple(self._quarantine_transitions)
        self._quarantine_transitions.clear()
        return transitions

    def retain_series(
        self,
        series: Iterable[tuple[str, str]],
        *,
        evidence_started_at: datetime | None = None,
    ) -> None:
        retained = set(series)
        if evidence_started_at is not None:
            if evidence_started_at.tzinfo is None or evidence_started_at.utcoffset() is None:
                raise ValueError("parity evidence start time must be timezone-aware")
            if (
                retained != self._retained_series
                or evidence_started_at != self._evidence_started_at
            ):
                self.reset_evidence(evidence_started_at)
        self._retained_series = retained
        self._pending_by_series = {
            key: candidate for key, candidate in self._pending_by_series.items() if key in retained
        }
        self._pending_order = deque(key for key in self._pending_order if key in retained)
        self._recent_completed = deque(
            key for key in self._recent_completed if key[:2] in retained
        )
        self._completed_keys = {key for key in self._completed_keys if key[:2] in retained}
        for state in (
            self._rolling,
            self._last_status,
            self._last_result,
            self._last_candle_pairs,
            self._last_raw_result,
            self._last_raw_candle_pairs,
            self._consecutive_divergences,
            self._consecutive_matches,
        ):
            for key in tuple(state):
                if key not in retained:
                    state.pop(key, None)
        self._quarantined.intersection_update(retained)
        self._validated.intersection_update(retained)
        self._known_series.intersection_update(retained)
        self._series_order = deque(key for key in self._series_order if key in retained)
        self._quarantine_transitions = deque(
            transition for transition in self._quarantine_transitions if transition[:2] in retained
        )
        if len(self._known_series) < self.max_series:
            self._capacity_exhausted = False

    def reset_evidence(self, started_at: datetime | None = None) -> None:
        if started_at is not None and (started_at.tzinfo is None or started_at.utcoffset() is None):
            raise ValueError("parity evidence start time must be timezone-aware")
        self._evidence_started_at = started_at or datetime.now(timezone.utc)
        self._evidence_epoch += 1
        self._pending_order.clear()
        self._pending_by_series.clear()
        self._recent_completed.clear()
        self._completed_keys.clear()
        self._rolling.clear()
        self._last_status.clear()
        self._last_result.clear()
        self._last_candle_pairs.clear()
        self._raw_observation_totals.clear()
        self._last_raw_result.clear()
        self._last_raw_candle_pairs.clear()
        self._consecutive_divergences.clear()
        self._consecutive_matches.clear()
        self._validated.clear()
        self._quarantine_transitions.extend(
            (product_id, timeframe, True)
            for product_id, timeframe in sorted(self._retained_series)
        )
        self._totals.clear()
        self._last_comparison_at = None

    def snapshot(self, *, now: datetime | None = None) -> dict[str, object]:
        checked_at = now or datetime.now(timezone.utc)
        series = {}
        for key in sorted(self._known_series):
            statuses = self._rolling.get(key, ())
            comparable = len(statuses)
            matches = sum(status is ParityStatus.MATCH for status in statuses)
            last_result = self._last_result.get(key)
            last_pair = self._last_candle_pairs.get(key)
            raw_last_result = self._last_raw_result.get(key)
            raw_last_pair = self._last_raw_candle_pairs.get(key)
            series[f"{key[0]}|{key[1]}"] = {
                "sample_count": comparable,
                "match_rate": round(matches / comparable, 6) if comparable else None,
                "last_status": self._last_status.get(key).value if key in self._last_status else None,
                "last_start": last_result.start if last_result is not None else None,
                "last_differing_fields": list(last_result.differing_fields) if last_result is not None else [],
                "last_error": last_result.error[:160] if last_result and last_result.error else None,
                "last_stream_candle": _candle_snapshot(last_pair[0]) if last_pair else None,
                "last_reference_candle": _candle_snapshot(last_pair[1]) if last_pair else None,
                "raw_last_status": raw_last_result.status.value if raw_last_result else None,
                "raw_last_differing_fields": (
                    list(raw_last_result.differing_fields) if raw_last_result is not None else []
                ),
                "raw_last_error": raw_last_result.error[:160] if raw_last_result and raw_last_result.error else None,
                "raw_last_stream_candle": _candle_snapshot(raw_last_pair[0]) if raw_last_pair else None,
                "raw_last_reference_candle": _candle_snapshot(raw_last_pair[1]) if raw_last_pair else None,
                "consecutive_divergences": self._consecutive_divergences[key],
                "consecutive_matches": self._consecutive_matches[key],
                "quarantined": key in self._quarantined,
                "validated": key in self._validated,
            }
        return {
            "evidence_version": 1,
            "evidence_started_at": (
                self._evidence_started_at.isoformat() if self._evidence_started_at else None
            ),
            "checked_at": checked_at.isoformat(),
            "last_comparison_at": self._last_comparison_at.isoformat() if self._last_comparison_at else None,
            "pending_count": len(self._pending_by_series),
            "requests_this_minute": self._window_requests,
            "max_series": self.max_series,
            "evicted_series": self._evicted_series,
            "dropped_series": self._dropped_series,
            "capacity_exhausted": self._capacity_exhausted,
            "required_series_count": len(self._retained_series),
            "validated_series_count": len(self._validated & self._retained_series),
            "required_series": [f"{product_id}|{timeframe}" for product_id, timeframe in sorted(self._retained_series)],
            "totals": {status.value: self._totals[status] for status in ParityStatus},
            "raw_observation_totals": {
                status.value: self._raw_observation_totals[status] for status in ParityStatus
            },
            "series": series,
        }

    async def publish(self, redis: object, *, ttl_seconds: int) -> None:
        if ttl_seconds <= 0:
            raise ValueError("parity metrics TTL must be positive")
        payload = json.dumps(self.snapshot(), separators=(",", ":"))
        await redis.set(PARITY_REDIS_KEY, payload, ex=ttl_seconds)

    async def restore_snapshot(self, redis: object, *, now: datetime | None = None) -> int:
        checked_at = now or datetime.now(timezone.utc)
        if checked_at.tzinfo is None or checked_at.utcoffset() is None:
            raise ValueError("parity restore time must be timezone-aware")
        payload = await redis.get(PARITY_REDIS_KEY)
        if not payload:
            return 0
        data = json.loads(payload)
        required_series = [f"{product_id}|{timeframe}" for product_id, timeframe in sorted(self._retained_series)]
        snapshot_required_series = data.get("required_series")
        snapshot_required_set = (
            set(snapshot_required_series)
            if isinstance(snapshot_required_series, list)
            and all(isinstance(series, str) for series in snapshot_required_series)
            else set()
        )
        snapshot_requirements_valid = (
            isinstance(snapshot_required_series, list)
            and len(snapshot_required_set) == len(snapshot_required_series)
            and snapshot_required_series == sorted(snapshot_required_set)
            and data.get("required_series_count") == len(snapshot_required_series)
            and all(
                is_valid_product_id(product_id) and separator == "|" and timeframe in TIMEFRAME_MAP
                for product_id, separator, timeframe in (
                    series.rpartition("|") for series in snapshot_required_series
                )
            )
            and bool(snapshot_required_set & set(required_series))
        )
        evidence_started_at = _parse_aware_timestamp(data.get("evidence_started_at"))
        last_comparison_at = _parse_aware_timestamp(data.get("last_comparison_at"))
        totals = data.get("totals")
        evidence_matches = (
            self._evidence_started_at is not None
            and data.get("evidence_version") == 1
            and not isinstance(data.get("evidence_version"), bool)
            and evidence_started_at == self._evidence_started_at
            and evidence_started_at <= checked_at
            and last_comparison_at is not None
            and evidence_started_at <= last_comparison_at <= checked_at
            and snapshot_requirements_valid
            and _valid_evidence_series(
                data.get("series"),
                snapshot_required_series,
                divergence_threshold=self.divergence_threshold,
                recovery_threshold=self.recovery_threshold,
            )
            and isinstance(totals, dict)
            and set(totals) == {status.value for status in ParityStatus}
            and all(
                isinstance(totals[status.value], int)
                and not isinstance(totals[status.value], bool)
                and totals[status.value] >= 0
                for status in ParityStatus
            )
        )
        if self._retained_series and not evidence_matches:
            return 0
        restored = 0
        for serialized_key, state in data.get("series", {}).items():
            if not isinstance(serialized_key, str) or "|" not in serialized_key or not isinstance(state, dict):
                continue
            product_id, timeframe = serialized_key.rsplit("|", 1)
            if self._retained_series and (product_id, timeframe) not in self._retained_series:
                continue
            if not product_id or timeframe not in TIMEFRAME_MAP or not self._ensure_series((product_id, timeframe)):
                continue
            key = (product_id, timeframe)
            try:
                self._last_status[key] = ParityStatus(state["last_status"])
                self._consecutive_divergences[key] = max(0, int(state.get("consecutive_divergences", 0)))
                self._consecutive_matches[key] = max(0, int(state.get("consecutive_matches", 0)))
            except (KeyError, TypeError, ValueError):
                continue
            last_start = state.get("last_start")
            if (
                evidence_matches
                and isinstance(last_start, int)
                and not isinstance(last_start, bool)
                and last_start >= 0
                and last_start % TIMEFRAME_MAP[timeframe] == 0
                and last_start + TIMEFRAME_MAP[timeframe] <= checked_at.timestamp()
            ):
                self._last_result[key] = ParityResult(
                    product_id, timeframe, last_start, self._last_status[key],
                )
            if state.get("quarantined") is True:
                self._quarantined.add(key)
                self._quarantine_transitions.append((product_id, timeframe, True))
            elif (
                not self._retained_series or evidence_matches
            ) and (state.get("validated") is True or self._consecutive_matches[key] >= self.recovery_threshold):
                self._validated.add(key)
                self._quarantine_transitions.append((product_id, timeframe, False))
            restored += 1
        if evidence_matches:
            self._totals = defaultdict(int, {
                status: totals[status.value] for status in ParityStatus
            })
            self._last_comparison_at = last_comparison_at
        return restored

    async def _load_reference(self, candle: ClosedCandle) -> ClosedCandle | None:
        key = (candle.product_id, candle.timeframe)
        result = await self._backfill.backfill_requirements(
            {key: 2},
            end=candle.start + TIMEFRAME_MAP[candle.timeframe],
        )
        if key in result.errors:
            raise RuntimeError(result.errors[key])
        candles = result.completed.get(key, ())
        return next((reference for reference in candles if reference.start == candle.start), None)

    async def _load_reference_batch(
        self,
        candidates: tuple[_ParityCandidate, ...],
        *,
        request_limit: int,
    ) -> tuple[
        dict[tuple[str, str], ClosedCandle | None],
        dict[tuple[str, str], str],
        set[tuple[str, str]],
        int,
    ]:
        grouped = defaultdict(list)
        for candidate in candidates:
            candle = candidate.candle
            grouped[candle.start + TIMEFRAME_MAP[candle.timeframe]].append(candle)
        references = {}
        errors = {}
        deferred = set()
        request_count = 0
        for end, candles in grouped.items():
            requirements = {(candle.product_id, candle.timeframe): 2 for candle in candles}
            candidate_starts = {
                (candle.product_id, candle.timeframe): candle.start for candle in candles
            }
            while requirements and request_count < request_limit:
                remaining = request_limit - request_count
                try:
                    result = await self._backfill.backfill_requirements(
                        requirements,
                        end=end,
                        request_limit=min(remaining, self._backfill.max_requests_per_run),
                    )
                except Exception as exc:
                    errors.update({key: str(exc) for key in requirements})
                    request_count += 1
                    requirements = {}
                    break
                request_count += result.request_count
                errors.update(result.errors)
                for key, completed in result.completed.items():
                    references[key] = next(
                        (reference for reference in completed if reference.start == candidate_starts[key]),
                        None,
                    )
                requirements = {
                    key: requirements[key]
                    for key in result.deferred
                }
                if result.request_count == 0:
                    break
            deferred.update(requirements)
        return references, errors, deferred, request_count

    def _record_result(self, result: ParityResult) -> bool:
        key = (result.product_id, result.timeframe)
        if self._retained_series and key not in self._retained_series:
            return False
        self._totals[result.status] += 1
        if not self._ensure_series(key):
            return False
        self._last_status[key] = result.status
        self._last_result[key] = result
        if result.status not in {ParityStatus.MATCH, ParityStatus.MISSING, ParityStatus.DIVERGED}:
            return True
        self._rolling[key].append(result.status)
        if result.status is ParityStatus.MATCH:
            self._consecutive_divergences[key] = 0
            self._consecutive_matches[key] += 1
            if self._consecutive_matches[key] >= self.recovery_threshold:
                was_blocked = key in self._quarantined or key not in self._validated
                self._quarantined.discard(key)
                self._validated.add(key)
                if was_blocked:
                    self._quarantine_transitions.append((key[0], key[1], False))
            return True
        self._consecutive_matches[key] = 0
        self._consecutive_divergences[key] += 1
        if self._consecutive_divergences[key] >= self.divergence_threshold:
            was_blocked = key in self._quarantined or key not in self._validated
            self._validated.discard(key)
            if key not in self._quarantined:
                self._quarantined.add(key)
            if not was_blocked:
                self._quarantine_transitions.append((key[0], key[1], True))
        return True

    def _ensure_series(self, key: tuple[str, str]) -> bool:
        if key in self._known_series:
            return True
        was_capacity_exhausted = self._capacity_exhausted
        if len(self._known_series) >= self.max_series:
            evicted = None
            for _ in range(len(self._series_order)):
                candidate = self._series_order.popleft()
                if candidate not in self._quarantined and candidate not in self._pending_by_series:
                    evicted = candidate
                    break
                self._series_order.append(candidate)
            if evicted is None:
                self._dropped_series += 1
                self._capacity_exhausted = True
                return False
            if evicted in self._validated:
                self._quarantine_transitions.append((evicted[0], evicted[1], True))
            self._known_series.discard(evicted)
            self._rolling.pop(evicted, None)
            self._last_status.pop(evicted, None)
            self._last_result.pop(evicted, None)
            self._consecutive_divergences.pop(evicted, None)
            self._consecutive_matches.pop(evicted, None)
            self._validated.discard(evicted)
            self._evicted_series += 1
        self._known_series.add(key)
        self._series_order.append(key)
        if was_capacity_exhausted:
            self._capacity_exhausted = False
            self._quarantine_transitions.extend(
                (product_id, timeframe, False)
                for product_id, timeframe in self._validated
                if (product_id, timeframe) not in self._quarantined
            )
        return True

    def _requeue(self, candle: ClosedCandle, ready_at: float) -> None:
        series_key = (candle.product_id, candle.timeframe)
        existing = self._pending_by_series.get(series_key)
        if existing is not None:
            if candle.start > existing.candle.start:
                self._pending_by_series[series_key] = _ParityCandidate(candle, ready_at, self._evidence_epoch)
            return
        if len(self._pending_by_series) >= self.max_pending:
            return
        self._pending_order.append(series_key)
        self._pending_by_series[series_key] = _ParityCandidate(candle, ready_at, self._evidence_epoch)

    def _mark_completed(self, candle: ClosedCandle) -> None:
        key = self._candle_key(candle)
        if len(self._recent_completed) >= self.max_pending:
            self._completed_keys.discard(self._recent_completed.popleft())
        self._recent_completed.append(key)
        self._completed_keys.add(key)

    @staticmethod
    def _candle_key(candle: ClosedCandle) -> tuple[str, str, int]:
        return candle.product_id, candle.timeframe, candle.start


def _parse_aware_timestamp(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed


def _valid_evidence_series(
    raw_series: object,
    required_series: list[str],
    *,
    divergence_threshold: int,
    recovery_threshold: int,
) -> bool:
    if not isinstance(raw_series, dict) or not set(raw_series).issubset(required_series):
        return False
    for key, state in raw_series.items():
        if not isinstance(state, dict):
            return False
        divergences = state.get("consecutive_divergences")
        matches = state.get("consecutive_matches")
        if (
            not isinstance(divergences, int)
            or isinstance(divergences, bool)
            or divergences < 0
            or not isinstance(matches, int)
            or isinstance(matches, bool)
            or matches < 0
            or not isinstance(state.get("quarantined"), bool)
            or not isinstance(state.get("validated"), bool)
        ):
            return False
        try:
            last_status = ParityStatus(state.get("last_status"))
        except (TypeError, ValueError):
            return False
        quarantined = state["quarantined"]
        validated = state["validated"]
        if quarantined and validated:
            return False
        validated_latch = (
            divergences == 0 and matches >= recovery_threshold
        ) or (
            matches == 0 and 0 < divergences < divergence_threshold
        )
        quarantined_latch = (
            matches == 0 and divergences >= divergence_threshold
        ) or (
            divergences == 0 and 0 < matches < recovery_threshold
        )
        if validated and not validated_latch:
            return False
        if quarantined and not quarantined_latch:
            return False
        if not validated and not quarantined and (
            matches >= recovery_threshold or divergences >= divergence_threshold
        ):
            return False
        if last_status is ParityStatus.MATCH and (matches == 0 or divergences != 0):
            return False
        if last_status in {ParityStatus.MISSING, ParityStatus.DIVERGED} and (
            divergences == 0 or matches != 0
        ):
            return False
    return True
