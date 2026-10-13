"""Typed internal records for Coinbase streaming market data."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import Enum
import re
from typing import Optional

from app.utils.candle_utils import TIMEFRAME_MAP


_PRODUCT_ID_PATTERN = re.compile(r"^[A-Z0-9]+(?:-[A-Z0-9]+)+$")

RestartGapBuckets = dict[tuple[str, str], frozenset[int]]


def is_valid_product_id(product_id: object) -> bool:
    return isinstance(product_id, str) and _PRODUCT_ID_PATTERN.fullmatch(product_id) is not None


class ProductStreamState(str, Enum):
    WARMING = "warming"
    HEALTHY = "healthy"
    STALE = "stale"
    GAP = "gap"
    UNSUPPORTED = "unsupported"


@dataclass(frozen=True)
class TradeEvent:
    product_id: str
    trade_id: str
    price: Decimal
    size: Decimal
    side: str
    event_time: datetime
    sequence_num: Optional[int]
    snapshot: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.product_id, str) or not self.product_id:
            raise ValueError("trade product_id and trade_id must be non-empty strings")
        if not isinstance(self.trade_id, str) or not self.trade_id:
            raise ValueError("trade product_id and trade_id must be non-empty")
        if not self.price.is_finite() or self.price <= 0 or not self.size.is_finite() or self.size <= 0:
            raise ValueError("trade price and size must be finite and positive")
        if self.side not in {"BUY", "SELL"}:
            raise ValueError("trade side must be BUY or SELL")
        if self.event_time.tzinfo is None or self.event_time.utcoffset() is None:
            raise ValueError("trade event_time must be timezone-aware")
        if self.sequence_num is not None and self.sequence_num < 0:
            raise ValueError("trade sequence_num cannot be negative")
        if not isinstance(self.snapshot, bool):
            raise ValueError("trade snapshot must be boolean")


@dataclass(frozen=True)
class TickerEvent:
    product_id: str
    price: Decimal
    best_bid: Optional[Decimal]
    best_ask: Optional[Decimal]
    event_time: datetime

    def __post_init__(self) -> None:
        if not isinstance(self.product_id, str) or not self.product_id:
            raise ValueError("ticker product_id must be non-empty")
        values = (self.price, self.best_bid, self.best_ask)
        if any(value is not None and (not value.is_finite() or value <= 0) for value in values):
            raise ValueError("ticker prices must be finite and positive")
        if self.best_bid is not None and self.best_ask is not None and self.best_bid > self.best_ask:
            raise ValueError("ticker best_bid cannot exceed best_ask")
        if self.event_time.tzinfo is None or self.event_time.utcoffset() is None:
            raise ValueError("ticker event_time must be timezone-aware")


@dataclass(frozen=True)
class ProductStatusEvent:
    product_id: str
    status: str
    trading_disabled: bool
    event_time: datetime

    def __post_init__(self) -> None:
        if not isinstance(self.product_id, str) or not self.product_id:
            raise ValueError("status product_id and status must be non-empty strings")
        if not isinstance(self.status, str) or not self.status:
            raise ValueError("status product_id and status must be non-empty")
        if not isinstance(self.trading_disabled, bool):
            raise ValueError("status trading_disabled must be boolean")
        if self.event_time.tzinfo is None or self.event_time.utcoffset() is None:
            raise ValueError("status event_time must be timezone-aware")


@dataclass(frozen=True)
class ClosedCandle:
    product_id: str
    timeframe: str
    start: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    trade_count: int
    _synthetic: bool = False
    _synthetic_count: int = 0
    _synthetic_total: int = 0
    # Exchange-native provenance (T-cutover2): True when this candle IS the
    # exchange's own candle of its granularity. Absent/False == provisional.
    _exchange_native: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.start, int) or isinstance(self.start, bool) or self.start < 0:
            raise ValueError("candle start must be a non-negative integer")
        if not self.product_id or not self.timeframe:
            raise ValueError("candle product_id and timeframe must be non-empty")
        prices = (self.open, self.high, self.low, self.close)
        if any(not value.is_finite() or value <= 0 for value in prices):
            raise ValueError("candle prices must be finite and positive")
        if self.high < max(self.open, self.low, self.close) or self.low > min(self.open, self.high, self.close):
            raise ValueError("candle OHLC values are inconsistent")
        if not self.volume.is_finite() or self.volume < 0:
            raise ValueError("candle volume must be finite and non-negative")
        if not isinstance(self.trade_count, int) or isinstance(self.trade_count, bool) or self.trade_count < 0:
            raise ValueError("trade_count cannot be negative")
        if not isinstance(self._synthetic, bool):
            raise ValueError("candle synthetic flag must be boolean")
        if not isinstance(self._exchange_native, bool):
            raise ValueError("candle exchange-native flag must be boolean")
        metadata_counts = (self._synthetic_count, self._synthetic_total)
        if any(not isinstance(value, int) or isinstance(value, bool) or value < 0 for value in metadata_counts):
            raise ValueError("candle synthetic counts must be non-negative integers")
        if self._synthetic_count > self._synthetic_total:
            raise ValueError("candle synthetic count cannot exceed its total")


def contiguous_candle_suffix(candles: Sequence[ClosedCandle]) -> tuple[ClosedCandle, ...]:
    """Return only the newest uninterrupted aligned window; never invent missing candles."""
    if not candles:
        return ()
    interval = TIMEFRAME_MAP[candles[-1].timeframe]
    start = len(candles) - 1
    while start > 0 and candles[start].start - candles[start - 1].start == interval:
        start -= 1
    return tuple(candles[start:])


@dataclass(frozen=True)
class AsOfCandleSeries:
    timeframe: str
    required_lookback: int
    health: ProductStreamState
    candles: tuple[ClosedCandle, ...]

    def __post_init__(self) -> None:
        if self.timeframe not in TIMEFRAME_MAP:
            raise ValueError("snapshot series timeframe is unsupported")
        if (
            not isinstance(self.required_lookback, int)
            or isinstance(self.required_lookback, bool)
            or self.required_lookback <= 0
        ):
            raise ValueError("snapshot series lookback must be a positive integer")
        if not isinstance(self.health, ProductStreamState):
            raise ValueError("snapshot series health is invalid")
        if any(candle.timeframe != self.timeframe for candle in self.candles):
            raise ValueError("snapshot series candles must share its timeframe")
        starts = tuple(candle.start for candle in self.candles)
        if starts != tuple(sorted(starts)) or len(starts) != len(set(starts)):
            raise ValueError("snapshot series candles must be unique and ordered")
        if len(self.candles) > self.required_lookback:
            raise ValueError("snapshot series exceeds its requested lookback")

    @classmethod
    def from_trusted(
        cls,
        timeframe: str,
        required_lookback: int,
        health: ProductStreamState,
        candles: tuple[ClosedCandle, ...],
    ) -> "AsOfCandleSeries":
        """Build a series without walking every candle's invariants.

        Callers must guarantee ``candles`` is a trailing slice of a window
        this module already validated (e.g. a tail of another
        ``AsOfCandleSeries.candles`` for the same timeframe) — never raw,
        unverified input. The one exception is the blocked path in
        ``build_as_of_series``: when cheap-metadata reasons already prove the
        snapshot blocked, validation is skipped while ``blocked_reasons`` stay
        identical, and no consumer reads the unvalidated candles. Used only
        inside the market_stream pipeline to
        narrow an already-validated shared snapshot per subscription without
        re-paying its O(candles) construction cost.
        """
        series = object.__new__(cls)
        object.__setattr__(series, "timeframe", timeframe)
        object.__setattr__(series, "required_lookback", required_lookback)
        object.__setattr__(series, "health", health)
        object.__setattr__(series, "candles", candles)
        return series


def build_as_of_series(
    timeframe: str,
    lookback: int,
    as_of_end: int,
    candles: tuple[ClosedCandle, ...],
    health: ProductStreamState,
    *,
    trusted: bool = False,
) -> tuple[AsOfCandleSeries, tuple[str, ...]]:
    """Single authoritative per-timeframe as-of series + blocked-reason logic.

    Shared by ``StreamCandlePipeline.snapshot_as_of`` (computes directly from
    the candle store, once per shared window) and
    ``StreamCandlePipeline.narrow_snapshot`` (slices an already-computed
    shared window per subscription). ``trusted=True`` skips per-candle
    invariant re-validation via ``AsOfCandleSeries.from_trusted`` — only use
    it when ``candles`` is already a validated trailing slice. A non-empty
    ``reasons`` takes the same path: the snapshot is blocked, so no consumer
    reads its candles (only counts/health/last-start metadata and the
    reasons themselves) — paying O(candles) validation for a discarded
    snapshot starved the event loop, so it is skipped while ``reasons`` stay
    identical.
    """
    interval = TIMEFRAME_MAP[timeframe]
    if health is ProductStreamState.WARMING and len(candles) >= lookback:
        health = ProductStreamState.HEALTHY
    reasons: list[str] = []
    if health is not ProductStreamState.HEALTHY:
        reasons.append(f"{timeframe}:{health.value}")
    if len(candles) < lookback:
        reasons.append(f"{timeframe}:insufficient_history")
    expected_start = ((as_of_end // interval) * interval) - interval
    if expected_start < 0 or not candles or candles[-1].start != expected_start:
        reasons.append(f"{timeframe}:latest_closed_bucket_missing")
    series = (
        AsOfCandleSeries.from_trusted(timeframe, lookback, health, candles)
        if trusted or reasons
        else AsOfCandleSeries(timeframe, lookback, health, candles)
    )
    return series, tuple(reasons)


@dataclass(frozen=True)
class AsOfCandleSnapshot:
    product_id: str
    as_of_end: int
    series: tuple[AsOfCandleSeries, ...]
    blocked_reasons: tuple[str, ...]
    best_bid: Decimal | None = None
    best_ask: Decimal | None = None

    def __post_init__(self) -> None:
        if not is_valid_product_id(self.product_id):
            raise ValueError("snapshot product is invalid")
        if not isinstance(self.as_of_end, int) or isinstance(self.as_of_end, bool) or self.as_of_end <= 0:
            raise ValueError("snapshot as-of end must be a positive integer")
        timeframes = tuple(item.timeframe for item in self.series)
        if not self.series or len(timeframes) != len(set(timeframes)):
            raise ValueError("snapshot requires unique candle series")
        for item in self.series:
            if any(candle.product_id != self.product_id for candle in item.candles):
                raise ValueError("snapshot candles must share its product")
            if any(candle.start + TIMEFRAME_MAP[item.timeframe] > self.as_of_end for candle in item.candles):
                raise ValueError("snapshot contains a candle beyond its as-of boundary")
        if (
            len(self.blocked_reasons) != len(set(self.blocked_reasons))
            or any(not isinstance(reason, str) or not reason for reason in self.blocked_reasons)
        ):
            raise ValueError("snapshot blocked reasons must be unique non-empty strings")
        for quote in (self.best_bid, self.best_ask):
            if quote is not None and (not quote.is_finite() or quote <= 0):
                raise ValueError("snapshot ticker quotes must be finite and positive")
        if (
            self.best_bid is not None
            and self.best_ask is not None
            and self.best_bid > self.best_ask
        ):
            raise ValueError("snapshot best_bid cannot exceed best_ask")
        if not self.blocked_reasons:
            for item in self.series:
                interval = TIMEFRAME_MAP[item.timeframe]
                expected_start = ((self.as_of_end // interval) * interval) - interval
                if (
                    item.health is not ProductStreamState.HEALTHY
                    or len(item.candles) != item.required_lookback
                    or len(contiguous_candle_suffix(item.candles)) != item.required_lookback
                    or not item.candles
                    or item.candles[-1].start != expected_start
                ):
                    raise ValueError("ready snapshot must contain complete healthy latest series")

    @classmethod
    def from_trusted(
        cls,
        *,
        product_id: str,
        as_of_end: int,
        series: tuple["AsOfCandleSeries", ...],
        blocked_reasons: tuple[str, ...],
        best_bid: Decimal | None,
        best_ask: Decimal | None,
    ) -> "AsOfCandleSnapshot":
        """Build a snapshot without re-walking every series' candles.

        Callers must guarantee ``series`` was built (directly or via
        ``AsOfCandleSeries.from_trusted``) from an already-validated shared
        ``AsOfCandleSnapshot`` sharing this ``as_of_end`` — never raw,
        unverified input. The one exception is the blocked path in
        ``StreamCandlePipeline.snapshot_as_of``: a snapshot proven blocked
        from cheap metadata skips per-candle validation while carrying
        identical ``blocked_reasons``. Used only by ``StreamCandlePipeline.narrow_snapshot``
        to give each subscription its own view of a shared batch snapshot in
        O(timeframes), not O(candles) — and by ``snapshot_as_of`` itself for
        a ready snapshot, whose series were just built from the store's own
        validated history (caller re-checks only O(1) scalars).
        """
        snapshot = object.__new__(cls)
        object.__setattr__(snapshot, "product_id", product_id)
        object.__setattr__(snapshot, "as_of_end", as_of_end)
        object.__setattr__(snapshot, "series", series)
        object.__setattr__(snapshot, "blocked_reasons", blocked_reasons)
        object.__setattr__(snapshot, "best_bid", best_bid)
        object.__setattr__(snapshot, "best_ask", best_ask)
        return snapshot

    @property
    def ready(self) -> bool:
        return not self.blocked_reasons

    def candles_for(self, timeframe: str, lookback: int) -> tuple[ClosedCandle, ...]:
        if not isinstance(lookback, int) or isinstance(lookback, bool) or lookback <= 0:
            raise ValueError("snapshot candle lookback must be a positive integer")
        for item in self.series:
            if item.timeframe == timeframe:
                if lookback > item.required_lookback:
                    raise ValueError("snapshot candle lookback exceeds captured requirements")
                if len(item.candles) < lookback:
                    raise ValueError("snapshot does not contain the requested candle lookback")
                return item.candles[-lookback:]
        raise KeyError(f"snapshot has no {timeframe} series")


@dataclass(frozen=True)
class ProductStreamHealth:
    product_id: str
    state: ProductStreamState
    last_event_at: Optional[datetime] = None
    last_sequence_num: Optional[int] = None
    reason: Optional[str] = None

    def __post_init__(self) -> None:
        if not self.product_id:
            raise ValueError("health product_id must be non-empty")
        if self.last_event_at is not None:
            if self.last_event_at.tzinfo is None or self.last_event_at.utcoffset() is None:
                raise ValueError("health last_event_at must be timezone-aware")
        if self.last_sequence_num is not None and self.last_sequence_num < 0:
            raise ValueError("health last_sequence_num cannot be negative")
