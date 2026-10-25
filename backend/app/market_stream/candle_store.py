"""Bounded immutable history for closed streaming candles."""

from bisect import bisect_left, bisect_right
from collections import defaultdict
from datetime import datetime, timezone

from app.market_stream.models import ClosedCandle, ProductStreamState, contiguous_candle_suffix
from app.utils.candle_utils import TIMEFRAME_MAP


UNCHANGED_CONTENT_CONFIRMATIONS_REQUIRED = 3


def _start_of(candle: ClosedCandle) -> int:
    return candle.start


class PublishedCandleConflict(ValueError):
    """A closed candle would overwrite or reorder published history."""


class CandleStore:
    def __init__(self, *, safety_margin: int = 20, max_history_candles: int = 50_000) -> None:
        if safety_margin < 0:
            raise ValueError("safety_margin cannot be negative")
        if max_history_candles <= safety_margin:
            raise ValueError("max_history_candles must exceed safety_margin")
        self.safety_margin = safety_margin
        self.max_history_candles = max_history_candles
        self._requirements: dict[tuple[str, str], int] = {}
        self._retention: dict[tuple[str, str], int] = {}
        self._history: dict[tuple[str, str], list[ClosedCandle]] = defaultdict(list)
        self._forced_gaps: dict[tuple[str, str], set[int] | None] = {}
        self._change_required_gaps: dict[tuple[str, str], dict[int, ClosedCandle]] = {}
        self._unchanged_change_confirmations: dict[tuple[str, str], dict[int, int]] = {}
        self._parity_quarantines: set[tuple[str, str]] = set()
        self._updated_at: dict[tuple[str, str], datetime] = {}
        # Start of each history's newest contiguous run, kept current on append
        # so readiness checks never rebuild a suffix copy just to measure it.
        # Absent = recompute lazily (after a wholesale replace). Trimming can't
        # stale it: trimmed candles are always older than the retained ones.
        self._contiguous_from: dict[tuple[str, str], int] = {}

    def set_requirement(self, product_id: str, timeframe: str, lookback: int) -> None:
        if timeframe not in TIMEFRAME_MAP:
            raise ValueError(f"unsupported candle timeframe: {timeframe}")
        if not product_id or lookback <= 0:
            raise ValueError("product_id and positive lookback are required")
        key = (product_id, timeframe)
        if max(lookback, self._retention.get(key, 0)) + self.safety_margin > self.max_history_candles:
            raise ValueError("lookback exceeds maximum candle history")
        self._requirements[key] = lookback
        self._trim(key)

    def set_retention(self, product_id: str, timeframe: str, candle_count: int) -> None:
        if timeframe not in TIMEFRAME_MAP:
            raise ValueError(f"unsupported candle timeframe: {timeframe}")
        if not product_id or candle_count <= 0:
            raise ValueError("product_id and positive retention candle_count are required")
        key = (product_id, timeframe)
        if max(candle_count, self._requirements.get(key, 0)) + self.safety_margin > self.max_history_candles:
            raise ValueError("retention exceeds maximum candle history")
        self._retention[key] = candle_count
        self._trim(key)

    def replace_configuration(
        self,
        requirements: dict[tuple[str, str], int],
        retention: dict[tuple[str, str], int],
    ) -> None:
        keys = set(requirements) | set(retention)
        for product_id, timeframe in keys:
            if timeframe not in TIMEFRAME_MAP or not product_id:
                raise ValueError("candle configuration requires a product and supported timeframe")
            requirement = requirements.get((product_id, timeframe), 0)
            retained = retention.get((product_id, timeframe), 0)
            if requirement < 0 or retained < 0 or max(requirement, retained) <= 0:
                raise ValueError("candle configuration values must be positive")
            if max(requirement, retained) + self.safety_margin > self.max_history_candles:
                raise ValueError("candle configuration exceeds maximum history")

        stale = (set(self._requirements) | set(self._retention) | set(self._history)) - keys
        self._requirements = dict(requirements)
        self._retention = dict(retention)
        for key in stale:
            self._history.pop(key, None)
            self._contiguous_from.pop(key, None)
            self._forced_gaps.pop(key, None)
            self._change_required_gaps.pop(key, None)
            self._unchanged_change_confirmations.pop(key, None)
            self._parity_quarantines.discard(key)
            self._updated_at.pop(key, None)
        for key in keys:
            self._trim(key)

    def append(self, candle: ClosedCandle, *, recorded_at: datetime | None = None) -> bool:
        self._validate_candle(candle)
        update_time = self._validated_time(recorded_at)
        key = (candle.product_id, candle.timeframe)
        history = self._history[key]
        if history and candle.start <= history[-1].start:
            existing = next((item for item in history if item.start == candle.start), None)
            if candle == existing:
                return False
            raise PublishedCandleConflict(
                f"closed candle conflicts with published {candle.product_id} {candle.timeframe} history"
            )
        if not history or candle.start - history[-1].start != TIMEFRAME_MAP[candle.timeframe]:
            self._contiguous_from[key] = candle.start
        history.append(candle)
        self._updated_at[key] = update_time
        self._trim(key)
        return True

    def replace_history(
        self,
        candles: list[ClosedCandle] | tuple[ClosedCandle, ...],
        *,
        recorded_at: datetime | None = None,
        repaired_starts: set[int] | None = None,
        repaired_window: tuple[int, int] | None = None,
        authoritative_empty_starts: set[int] | frozenset[int] | None = None,
    ) -> None:
        if not candles:
            raise ValueError("replacement candle history cannot be empty")
        update_time = self._validated_time(recorded_at)
        ordered = sorted(candles, key=lambda candle: candle.start)
        key = (ordered[0].product_id, ordered[0].timeframe)
        for candle in ordered:
            self._validate_candle(candle)
            if (candle.product_id, candle.timeframe) != key:
                raise ValueError("replacement candles must belong to one product/timeframe")
        if repaired_window is not None:
            repaired_window = self._validate_repair_window(key[1], repaired_window)
        if len({candle.start for candle in ordered}) != len(ordered):
            raise PublishedCandleConflict("replacement candle history contains duplicate starts")

        incoming = {candle.start: candle for candle in ordered}
        authoritative_starts = repaired_starts if repaired_starts is not None else {candle.start for candle in ordered}
        authoritative_empty_starts = authoritative_empty_starts or set()
        if (
            not authoritative_empty_starts <= authoritative_starts
            or any(start not in incoming or not incoming[start]._synthetic for start in authoritative_empty_starts)
        ):
            raise ValueError("authoritative empty starts must identify repaired synthetic candles")
        # Only a fully validated replacement may prove gap buckets: a rejected
        # one writes nothing, so its window must not clear a gap (fail closed).
        if repaired_window is not None:
            self.record_repair_window(*key, repaired_window)
        authoritative_nonsynthetic = {
            start: candle for start, candle in incoming.items()
            if start in authoritative_starts and not candle._synthetic
        }
        change_required = self._change_required_gaps.get(key, {})
        for start, baseline in change_required.items():
            candidate = incoming.get(start)
            if (
                candidate is not None
                and candidate._synthetic
                and (start not in authoritative_empty_starts or not baseline._synthetic)
            ):
                incoming[start] = baseline
        ordered = [incoming[start] for start in sorted(incoming)]
        required_starts = self._forced_gaps.get(key)
        changed_starts = {
            start for start, baseline in change_required.items()
            if start in authoritative_nonsynthetic
            and any(
                getattr(authoritative_nonsynthetic[start], field) != getattr(baseline, field)
                for field in ("open", "high", "low", "close", "volume")
            )
        }
        confirmations = self._unchanged_change_confirmations.setdefault(key, {})
        for start in (set(authoritative_nonsynthetic) & set(change_required)) - changed_starts:
            confirmations[start] = confirmations.get(start, 0) + 1
        settled_starts = {
            start for start, count in confirmations.items()
            if count >= UNCHANGED_CONTENT_CONFIRMATIONS_REQUIRED
        }
        authoritative_empty_proven_starts = {
            start for start in authoritative_empty_starts
            if change_required.get(start) is not None and change_required[start]._synthetic
        }
        proven_starts = (
            (authoritative_starts - set(change_required))
            | changed_starts
            | settled_starts
            | authoritative_empty_proven_starts
        )
        if repaired_window is not None and required_starts is not None:
            window_start, window_end = repaired_window
            proven_starts.update(
                start for start in required_starts
                if start not in change_required and window_start <= start < window_end
            )
        self._history[key] = ordered
        self._contiguous_from.pop(key, None)
        self._updated_at[key] = update_time
        self._trim(key)
        self._record_proven_starts(key, proven_starts)

    def record_repair_window(
        self,
        product_id: str,
        timeframe: str,
        repaired_window: tuple[int, int],
    ) -> None:
        if not product_id or timeframe not in TIMEFRAME_MAP:
            raise ValueError("repair window requires a product and supported timeframe")
        window_start, window_end = self._validate_repair_window(timeframe, repaired_window)
        key = (product_id, timeframe)
        required_starts = self._forced_gaps.get(key)
        if key not in self._forced_gaps or required_starts is None:
            return
        change_required = self._change_required_gaps.get(key, {})
        proven_starts = {
            start for start in required_starts
            if start not in change_required and window_start <= start < window_end
        }
        self._record_proven_starts(key, proven_starts)

    def get_gap_bucket_start(self, product_id: str, timeframe: str) -> int | None:
        """Return the oldest exact bucket needing proof, if the gap is bounded."""
        required_starts = self._forced_gaps.get((product_id, timeframe))
        if not required_starts:
            return None
        return min(required_starts)

    def get_gap_bucket_starts(self, product_id: str, timeframe: str) -> frozenset[int] | None:
        """Return the exact buckets needing proof, or None for no bounded gap."""
        required_starts = self._forced_gaps.get((product_id, timeframe))
        if not required_starts:
            return None
        return frozenset(required_starts)

    def get_gap_bucket_window(self, product_id: str, timeframe: str) -> tuple[int, int] | None:
        """Return the full bounded gap span, including the latest required bucket."""
        required_starts = self._forced_gaps.get((product_id, timeframe))
        if not required_starts:
            return None
        return min(required_starts), max(required_starts) + TIMEFRAME_MAP[timeframe]

    def _record_proven_starts(
        self,
        key: tuple[str, str],
        proven_starts: set[int],
    ) -> None:
        if key not in self._forced_gaps:
            return
        required_starts = self._forced_gaps[key]
        if required_starts is None:
            self._forced_gaps.pop(key, None)
            self._change_required_gaps.pop(key, None)
            self._unchanged_change_confirmations.pop(key, None)
            return
        unresolved = required_starts - proven_starts
        if unresolved:
            self._forced_gaps[key] = unresolved
            change_required = self._change_required_gaps.get(key)
            if change_required is not None:
                self._change_required_gaps[key] = {
                    start: candle for start, candle in change_required.items() if start in unresolved
                }
            confirmations = self._unchanged_change_confirmations.get(key)
            if confirmations is not None:
                self._unchanged_change_confirmations[key] = {
                    start: count for start, count in confirmations.items() if start in unresolved
                }
            return
        self._forced_gaps.pop(key, None)
        self._change_required_gaps.pop(key, None)
        self._unchanged_change_confirmations.pop(key, None)

    @staticmethod
    def _validate_repair_window(
        timeframe: str,
        repaired_window: tuple[int, int],
    ) -> tuple[int, int]:
        interval = TIMEFRAME_MAP[timeframe]
        if (
            not isinstance(repaired_window, tuple)
            or len(repaired_window) != 2
            or any(not isinstance(value, int) or isinstance(value, bool) for value in repaired_window)
            or repaired_window[0] < 0
            or repaired_window[0] >= repaired_window[1]
            or any(value % interval for value in repaired_window)
        ):
            raise ValueError("replacement repair window is invalid")
        return repaired_window

    def mark_gap(
        self,
        product_id: str,
        timeframe: str,
        *,
        bucket_start: int | None = None,
        require_change: bool = False,
    ) -> None:
        if not product_id or timeframe not in TIMEFRAME_MAP:
            raise ValueError("gap marker requires a product and supported timeframe")
        if bucket_start is not None and (bucket_start < 0 or bucket_start % TIMEFRAME_MAP[timeframe]):
            raise ValueError("gap bucket start must be non-negative and timeframe-aligned")
        if require_change and bucket_start is None:
            raise ValueError("content-change repair requires a bucket start")
        key = (product_id, timeframe)
        existing = self._forced_gaps.get(key)
        if key in self._forced_gaps and existing is None:
            return
        if bucket_start is None:
            self._forced_gaps[key] = None
            self._change_required_gaps.pop(key, None)
            return
        self._forced_gaps.setdefault(key, set()).add(bucket_start)
        if require_change:
            baseline = next(
                (candle for candle in self._history.get(key, ()) if candle.start == bucket_start),
                None,
            )
            if baseline is not None:
                self._change_required_gaps.setdefault(key, {}).setdefault(bucket_start, baseline)

    def set_parity_quarantine(self, product_id: str, timeframe: str, quarantined: bool) -> None:
        if not product_id or timeframe not in TIMEFRAME_MAP:
            raise ValueError("parity quarantine requires a product and supported timeframe")
        key = (product_id, timeframe)
        if quarantined:
            self._parity_quarantines.add(key)
        else:
            self._parity_quarantines.discard(key)

    # Histories are strictly ascending by start (append rejects anything at or
    # before the newest start; replace_history writes an ordered list), so the
    # accessors below use bisection and never copy the history. Hot paths
    # (per-window rollups) must use these instead of get_history().

    def bounds(self, product_id: str, timeframe: str) -> tuple[ClosedCandle, ClosedCandle] | None:
        """(oldest, newest) candle of a history, or None when empty."""
        history = self._history.get((product_id, timeframe))
        return (history[0], history[-1]) if history else None

    def candle_at(self, product_id: str, timeframe: str, start: int) -> ClosedCandle | None:
        history = self._history.get((product_id, timeframe)) or ()
        index = bisect_left(history, start, key=_start_of)
        return history[index] if index < len(history) and history[index].start == start else None

    def window(self, product_id: str, timeframe: str, start: int, end: int) -> tuple[ClosedCandle, ...]:
        """Candles with start in [start, end), oldest first."""
        history = self._history.get((product_id, timeframe)) or ()
        lo = bisect_left(history, start, key=_start_of)
        hi = bisect_left(history, end, lo=lo, key=_start_of)
        return tuple(history[lo:hi])

    def last_before(self, product_id: str, timeframe: str, start: int) -> ClosedCandle | None:
        """Newest candle whose start is strictly before ``start``."""
        history = self._history.get((product_id, timeframe)) or ()
        index = bisect_left(history, start, key=_start_of)
        return history[index - 1] if index > 0 else None

    def checkpoint_history_edges(
        self, product_id: str, timeframe: str, *, indexes: tuple[int, ...]
    ) -> tuple[int, tuple[ClosedCandle | None, ...]]:
        """Return immutable requested entries and length for trusted checkpoint planning.

        Positive indexes are from the head; negative indexes are from the
        tail. This avoids copying a full retained window just to inspect its
        second candle or the first two rows of a trimmed catch-up window.
        """
        history = self._history.get((product_id, timeframe)) or ()
        size = len(history)
        entries = tuple(
            history[index if index >= 0 else size + index]
            if 0 <= (index if index >= 0 else size + index) < size else None
            for index in indexes
        )
        return size, entries

    def checkpoint_window_after(
        self,
        product_id: str,
        timeframe: str,
        *,
        after: int,
        before: int,
        limit: int,
    ) -> tuple[ClosedCandle, ...] | None:
        """Return a bounded trusted range ``after < start < before``.

        Binary search finds the range in O(log H); None means the range is
        larger than ``limit`` and should take the ordinary full-heal path.
        """
        if limit < 0:
            raise ValueError("checkpoint window limit cannot be negative")
        history = self._history.get((product_id, timeframe)) or ()
        lo = bisect_right(history, after, key=_start_of)
        hi = bisect_left(history, before, lo=lo, key=_start_of)
        if hi - lo > limit:
            return None
        return tuple(history[lo:hi])

    def window_ending_before(
        self, product_id: str, timeframe: str, *, before: int, limit: int,
    ) -> tuple[ClosedCandle, ...]:
        """Up to ``limit`` newest candles with ``start < before``, oldest first.

        Bisects instead of copying and filtering the whole retained history —
        an as-of snapshot only ever needs its trailing lookback window, not a
        rescan of every stored candle (see the capture-CPU-saturation fix:
        this replaced an O(history length) copy+filter per snapshot).
        """
        if limit <= 0:
            return ()
        history = self._history.get((product_id, timeframe)) or ()
        hi = bisect_left(history, before, key=_start_of)
        lo = max(0, hi - limit)
        return tuple(history[lo:hi])

    def contiguous_count(self, product_id: str, timeframe: str, limit: int | None = None) -> int:
        """len(get_history(limit=limit, contiguous=True)) without building it."""
        key = (product_id, timeframe)
        history = self._history.get(key)
        if not history:
            return 0
        start = self._contiguous_from.get(key)
        if start is None:
            start = contiguous_candle_suffix(history)[0].start
            self._contiguous_from[key] = start
        count = len(history) - bisect_left(history, start, key=_start_of)
        return count if limit is None else max(0, min(count, limit))

    def get_history(
        self,
        product_id: str,
        timeframe: str,
        *,
        limit: int | None = None,
        contiguous: bool = False,
    ) -> tuple[ClosedCandle, ...]:
        history = self._history.get((product_id, timeframe), [])
        if limit is not None:
            if limit <= 0:
                return ()
            history = history[-limit:]
        return contiguous_candle_suffix(history) if contiguous else tuple(history)

    def start_times(self, product_id: str, timeframe: str, *, limit: int | None = None) -> tuple[int, ...]:
        """Return candle starts, optionally bounded to the newest ``limit`` rows."""
        history = self._history.get((product_id, timeframe), ())
        if limit is not None and limit <= 0:
            return ()
        first = max(0, len(history) - limit) if limit is not None else 0
        return tuple(history[index].start for index in range(first, len(history)))

    def get_health(
        self,
        product_id: str,
        timeframe: str,
        *,
        now: datetime | None = None,
        stale_after_seconds: float | None = None,
        include_parity_quarantine: bool = True,
    ) -> ProductStreamState:
        if timeframe not in TIMEFRAME_MAP:
            return ProductStreamState.UNSUPPORTED
        key = (product_id, timeframe)
        if (
            key in self._forced_gaps
            or (include_parity_quarantine and key in self._parity_quarantines)
        ):
            return ProductStreamState.GAP
        required = self._requirements.get(key, 1)
        if self.contiguous_count(product_id, timeframe, required) < required:
            return ProductStreamState.WARMING
        if stale_after_seconds is not None:
            if stale_after_seconds <= 0:
                raise ValueError("stale_after_seconds must be positive")
            checked_at = self._validated_time(now)
            if (checked_at - self._updated_at[key]).total_seconds() > stale_after_seconds:
                return ProductStreamState.STALE
        return ProductStreamState.HEALTHY

    @staticmethod
    def _validate_candle(candle: ClosedCandle) -> None:
        if candle.timeframe not in TIMEFRAME_MAP:
            raise ValueError(f"unsupported candle timeframe: {candle.timeframe}")
        interval = TIMEFRAME_MAP[candle.timeframe]
        if candle.start < 0 or candle.start % interval != 0:
            raise ValueError(f"candle start must be non-negative and aligned to {candle.timeframe}")

    @staticmethod
    def _validated_time(value: datetime | None) -> datetime:
        checked = value or datetime.now(timezone.utc)
        if checked.tzinfo is None or checked.utcoffset() is None:
            raise ValueError("candle store timestamps must be timezone-aware")
        return checked

    def capacity(self, product_id: str, timeframe: str) -> int:
        """Public bound on stored candles for a series (requirement/retention + margin)."""
        if timeframe not in TIMEFRAME_MAP:
            raise ValueError(f"unsupported candle timeframe: {timeframe}")
        if not product_id:
            raise ValueError("product_id is required")
        return self._capacity((product_id, timeframe))

    def _trim(self, key: tuple[str, str]) -> None:
        capacity = self._capacity(key)
        history = self._history.get(key)
        if history is not None and len(history) > capacity:
            del history[:-capacity]
        self._forget_forced_gaps_before_retained_history(key)

    def _forget_forced_gaps_before_retained_history(self, key: tuple[str, str]) -> None:
        required_starts = self._forced_gaps.get(key)
        if not required_starts:
            return
        history = self._history.get(key) or []
        if not history:
            return
        oldest_retained = history[0].start
        change_required = self._change_required_gaps.get(key, {})
        stale_change = {
            start for start in required_starts
            if start < oldest_retained and start in change_required
        }
        if not stale_change:
            return
        remaining = required_starts - stale_change
        if remaining:
            self._forced_gaps[key] = remaining
        else:
            self._forced_gaps.pop(key, None)
        kept_change = {
            start: candle for start, candle in change_required.items() if start in remaining
        }
        if kept_change:
            self._change_required_gaps[key] = kept_change
        else:
            self._change_required_gaps.pop(key, None)
        confirmations = self._unchanged_change_confirmations.get(key)
        if confirmations is not None:
            kept_confirmations = {
                start: count for start, count in confirmations.items() if start in remaining
            }
            if kept_confirmations:
                self._unchanged_change_confirmations[key] = kept_confirmations
            else:
                self._unchanged_change_confirmations.pop(key, None)

    def _capacity(self, key: tuple[str, str]) -> int:
        return max(self._requirements.get(key, 1), self._retention.get(key, 0)) + self.safety_margin
