"""Typed internal records for Coinbase streaming market data."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import Enum
import re
from typing import Optional


_PRODUCT_ID_PATTERN = re.compile(r"^[A-Z0-9]+(?:-[A-Z0-9]+)+$")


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
