"""Deterministic one-minute candles built from Coinbase trade events."""

import heapq
from collections import defaultdict, deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from app.market_stream.models import ClosedCandle, TradeEvent


ONE_MINUTE_SECONDS = 60


@dataclass(frozen=True)
class TradeIngestResult:
    accepted: bool
    duplicate: bool
    late_after_close: bool
    future_skew: bool
    bucket_start: int


@dataclass(frozen=True)
class CandleRepairEvent:
    product_id: str
    trade_id: str
    bucket_start: int
    event_time: datetime
    received_at: datetime
    reason: str


@dataclass
class _OpenBucket:
    product_id: str
    start: int
    trades: dict[str, TradeEvent] = field(default_factory=dict)
    # Cache invariant: `_version` is bumped by every mutation of `trades`
    # (only `add`); `_cached` holds the candle computed at that version, so
    # an unchanged bucket is never re-sorted or rebuilt.
    _version: int = 0
    _cached: tuple[int, ClosedCandle] | None = None

    def add(self, trade: TradeEvent) -> None:
        self.trades[trade.trade_id] = trade
        self._version += 1

    def close(self) -> ClosedCandle:
        cached = self._cached
        if cached is not None and cached[0] == self._version:
            return cached[1]
        candle = self._build()
        self._cached = (self._version, candle)
        return candle

    def _build(self) -> ClosedCandle:
        ordered = sorted(self.trades.values(), key=_trade_sort_key)
        return ClosedCandle(
            product_id=self.product_id,
            timeframe="ONE_MINUTE",
            start=self.start,
            open=ordered[0].price,
            high=max(trade.price for trade in ordered),
            low=min(trade.price for trade in ordered),
            close=ordered[-1].price,
            volume=sum((trade.size for trade in ordered), start=Decimal("0")),
            trade_count=len(ordered),
        )


def _trade_sort_key(trade: TradeEvent) -> tuple:
    try:
        trade_id_order = (0, int(trade.trade_id))
    except ValueError:
        trade_id_order = (1, trade.trade_id)
    return trade.event_time, trade_id_order


class OneMinuteCandleBuilder:
    def __init__(
        self,
        *,
        allowed_lateness_seconds: float,
        close_settle_delay_seconds: float = 0,
        dedup_window_size: int = 10_000,
        closed_dedup_retention_seconds: float = 3600,
        max_closed_dedup_trade_ids: int = 1_000_000,
        max_future_skew_seconds: float = 5,
    ) -> None:
        if allowed_lateness_seconds < 0:
            raise ValueError("allowed_lateness_seconds cannot be negative")
        if close_settle_delay_seconds < 0:
            raise ValueError("close_settle_delay_seconds cannot be negative")
        if dedup_window_size <= 0:
            raise ValueError("dedup_window_size must be positive")
        if closed_dedup_retention_seconds <= 0:
            raise ValueError("closed_dedup_retention_seconds must be positive")
        if max_closed_dedup_trade_ids <= 0:
            raise ValueError("max_closed_dedup_trade_ids must be positive")
        if max_future_skew_seconds < 0:
            raise ValueError("max_future_skew_seconds cannot be negative")
        self.allowed_lateness_seconds = allowed_lateness_seconds
        self.close_settle_delay_seconds = close_settle_delay_seconds
        self.dedup_window_size = dedup_window_size
        self.closed_dedup_retention_seconds = closed_dedup_retention_seconds
        self.max_closed_dedup_trade_ids = max_closed_dedup_trade_ids
        self.max_future_skew_seconds = max_future_skew_seconds
        self.duplicate_count = 0
        self.late_after_close_count = 0
        self.late_published_source_timely_count = 0
        self.late_published_source_late_count = 0
        self.max_late_source_overage_seconds = 0.0
        self.late_deadline_count = 0
        self._buckets: dict[tuple[str, int], _OpenBucket] = {}
        # Lower bound on the earliest preview deadline across open buckets.
        # Stale-low is always safe (it only skips scans when nothing can be
        # ready); removal paths other than close_ready leave it untouched.
        self._min_preview_deadline: float | None = None
        self._recent_ids: dict[str, set[str]] = defaultdict(set)
        self._recent_order: dict[str, deque[str]] = defaultdict(deque)
        self._last_closed_start: dict[str, int] = {}
        self._closed_bucket_ids: dict[tuple[str, int], tuple[float, set[str]]] = {}
        self._closed_bucket_expiry: list[tuple[float, tuple[str, int]]] = []
        self._closed_dedup_trade_id_count = 0
        self.closed_dedup_capacity_evictions = 0
        self._repair_events: deque[CandleRepairEvent] = deque(maxlen=dedup_window_size)

    def ingest_trade(
        self,
        trade: TradeEvent,
        *,
        received_at: datetime,
        source_published_at: datetime | None = None,
    ) -> TradeIngestResult:
        if received_at.tzinfo is None or received_at.utcoffset() is None:
            raise ValueError("received_at must be timezone-aware")
        if source_published_at is not None and (
            source_published_at.tzinfo is None or source_published_at.utcoffset() is None
        ):
            raise ValueError("source_published_at must be timezone-aware")
        bucket_start = int(trade.event_time.timestamp() // ONE_MINUTE_SECONDS) * ONE_MINUTE_SECONDS
        if trade.snapshot:
            return TradeIngestResult(False, False, False, False, bucket_start)
        key = (trade.product_id, bucket_start)
        bucket = self._buckets.get(key)
        self._expire_closed_dedup(received_at.timestamp())
        if trade.trade_id in self._recent_ids[trade.product_id] or (
            bucket is not None and trade.trade_id in bucket.trades
        ) or (
            key in self._closed_bucket_ids and trade.trade_id in self._closed_bucket_ids[key][1]
        ):
            self.duplicate_count += 1
            return TradeIngestResult(False, True, False, False, bucket_start)

        if trade.event_time.timestamp() > received_at.timestamp() + self.max_future_skew_seconds:
            self._remember_trade_id(trade.product_id, trade.trade_id)
            self._repair_events.append(CandleRepairEvent(
                product_id=trade.product_id,
                trade_id=trade.trade_id,
                bucket_start=bucket_start,
                event_time=trade.event_time,
                received_at=received_at,
                reason="future_skew",
            ))
            return TradeIngestResult(False, False, False, True, bucket_start)
        deadline = self.final_close_deadline(bucket_start)
        deadline_observed_at = min(
            received_at,
            max(trade.event_time, source_published_at or received_at),
        )
        self._remember_trade_id(trade.product_id, trade.trade_id)
        published = bucket_start <= self._last_closed_start.get(trade.product_id, -1)
        source_late = deadline_observed_at.timestamp() >= deadline
        if published or source_late:
            self.late_after_close_count += 1
            if published:
                if source_late:
                    self.late_published_source_late_count += 1
                    self.max_late_source_overage_seconds = max(
                        self.max_late_source_overage_seconds,
                        deadline_observed_at.timestamp() - deadline,
                    )
                else:
                    self.late_published_source_timely_count += 1
            else:
                self.late_deadline_count += 1
            self._repair_events.append(CandleRepairEvent(
                product_id=trade.product_id,
                trade_id=trade.trade_id,
                bucket_start=bucket_start,
                event_time=trade.event_time,
                received_at=received_at,
                reason="late_after_close",
            ))
            return TradeIngestResult(False, False, True, False, bucket_start)

        if bucket is None:
            bucket = _OpenBucket(product_id=trade.product_id, start=bucket_start)
            self._buckets[key] = bucket
            deadline = bucket_start + ONE_MINUTE_SECONDS + self.allowed_lateness_seconds
            if self._min_preview_deadline is None or deadline < self._min_preview_deadline:
                self._min_preview_deadline = deadline
        bucket.add(trade)
        return TradeIngestResult(True, False, False, False, bucket_start)

    def close_ready(
        self,
        *,
        now: datetime,
        product_ids: Iterable[str] | None = None,
    ) -> tuple[ClosedCandle, ...]:
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        now_epoch = now.timestamp()
        if (
            self._min_preview_deadline is not None
            and now_epoch < self._min_preview_deadline
        ):
            return ()
        if product_ids is None:
            permitted = None
        elif isinstance(product_ids, (set, frozenset)):
            permitted = product_ids
        else:
            permitted = set(product_ids)
        ready_keys = sorted(
            key
            for key in self._buckets
            if self.final_close_deadline(key[1]) <= now_epoch
            and (permitted is None or key[0] in permitted)
        )
        closed = []
        for key in ready_keys:
            bucket = self._buckets.pop(key)
            candle = bucket.close()
            closed.append(candle)
            self._last_closed_start[bucket.product_id] = max(
                bucket.start,
                self._last_closed_start.get(bucket.product_id, -1),
            )
            expires_at = self.final_close_deadline(bucket.start) + self.closed_dedup_retention_seconds
            trade_ids = set(bucket.trades)
            self._closed_bucket_ids[key] = (expires_at, trade_ids)
            self._closed_dedup_trade_id_count += len(trade_ids)
            heapq.heappush(self._closed_bucket_expiry, (expires_at, key))
            self._enforce_closed_dedup_capacity()
        if ready_keys:
            preview_offset = ONE_MINUTE_SECONDS + self.allowed_lateness_seconds
            remaining = (
                start + preview_offset
                for _, start in self._buckets
            )
            self._min_preview_deadline = min(remaining, default=None)
        return tuple(closed)

    def preview_ready(
        self,
        *,
        now: datetime,
        product_ids: Iterable[str] | None = None,
    ) -> tuple[ClosedCandle, ...]:
        """Return SLA-timely candle snapshots without closing their mutable buckets."""
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        now_epoch = now.timestamp()
        if (
            self._min_preview_deadline is not None
            and now_epoch < self._min_preview_deadline
        ):
            return ()
        if product_ids is None:
            permitted = None
        elif isinstance(product_ids, (set, frozenset)):
            permitted = product_ids
        else:
            permitted = set(product_ids)
        deadline_offset = ONE_MINUTE_SECONDS + self.allowed_lateness_seconds
        return tuple(
            self._buckets[key].close()
            for key in sorted(self._buckets)
            if key[1] + deadline_offset <= now_epoch
            and (permitted is None or key[0] in permitted)
        )

    def final_close_deadline(self, bucket_start: int) -> float:
        return bucket_start + ONE_MINUTE_SECONDS + self.allowed_lateness_seconds + self.close_settle_delay_seconds

    def drain_repair_events(self) -> tuple[CandleRepairEvent, ...]:
        events = tuple(self._repair_events)
        self._repair_events.clear()
        return events

    def restore_closed(self, candle: ClosedCandle) -> None:
        if candle.timeframe != "ONE_MINUTE" or candle.start % ONE_MINUTE_SECONDS != 0:
            raise ValueError("restored candle must be an aligned one-minute candle")
        self._last_closed_start[candle.product_id] = max(
            candle.start,
            self._last_closed_start.get(candle.product_id, -1),
        )

    def quarantine_open(self, product_ids: Iterable[str]) -> tuple[tuple[str, int], ...]:
        products = set(product_ids)
        return self.quarantine_buckets(key for key in self._buckets if key[0] in products)

    def quarantine_buckets(self, buckets: Iterable[tuple[str, int]]) -> tuple[tuple[str, int], ...]:
        """Drop only the specified open buckets without affecting newer product data."""
        matching = tuple(sorted(set(buckets) & self._buckets.keys()))
        for key in matching:
            del self._buckets[key]
        return matching

    def remove_products(self, product_ids: Iterable[str]) -> None:
        products = set(product_ids)
        for key in tuple(self._buckets):
            if key[0] in products:
                del self._buckets[key]
        for key in tuple(self._closed_bucket_ids):
            if key[0] in products:
                _expires_at, trade_ids = self._closed_bucket_ids.pop(key)
                self._closed_dedup_trade_id_count -= len(trade_ids)
        self._closed_bucket_expiry = [
            item for item in self._closed_bucket_expiry if item[1][0] not in products
        ]
        heapq.heapify(self._closed_bucket_expiry)
        for product_id in products:
            self._recent_ids.pop(product_id, None)
            self._recent_order.pop(product_id, None)
            self._last_closed_start.pop(product_id, None)
        self._repair_events = deque(
            (event for event in self._repair_events if event.product_id not in products),
            maxlen=self.dedup_window_size,
        )

    def _remember_trade_id(self, product_id: str, trade_id: str) -> None:
        recent_ids = self._recent_ids[product_id]
        recent_order = self._recent_order[product_id]
        recent_ids.add(trade_id)
        recent_order.append(trade_id)
        while len(recent_order) > self.dedup_window_size:
            recent_ids.discard(recent_order.popleft())

    def _expire_closed_dedup(self, received_at_epoch: float) -> None:
        while self._closed_bucket_expiry and received_at_epoch > self._closed_bucket_expiry[0][0]:
            expires_at, key = heapq.heappop(self._closed_bucket_expiry)
            current = self._closed_bucket_ids.get(key)
            if current is not None and current[0] == expires_at:
                del self._closed_bucket_ids[key]
                self._closed_dedup_trade_id_count -= len(current[1])

    def _enforce_closed_dedup_capacity(self) -> None:
        while self._closed_dedup_trade_id_count > self.max_closed_dedup_trade_ids:
            expires_at, key = heapq.heappop(self._closed_bucket_expiry)
            current = self._closed_bucket_ids.get(key)
            if current is None or current[0] != expires_at:
                continue
            del self._closed_bucket_ids[key]
            self._closed_dedup_trade_id_count -= len(current[1])
            self.closed_dedup_capacity_evictions += 1

    def dedup_telemetry(self) -> dict[str, int | float]:
        return {
            "duplicate_trades": self.duplicate_count,
            "late_after_close": self.late_after_close_count,
            "late_published_source_timely": self.late_published_source_timely_count,
            "late_published_source_late": self.late_published_source_late_count,
            "max_late_source_overage_seconds": self.max_late_source_overage_seconds,
            "late_deadline": self.late_deadline_count,
            "closed_dedup_trade_ids": self._closed_dedup_trade_id_count,
            "max_closed_dedup_trade_ids": self.max_closed_dedup_trade_ids,
            "closed_dedup_capacity_evictions": self.closed_dedup_capacity_evictions,
        }
