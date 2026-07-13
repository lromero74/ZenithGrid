"""Bounded immutable history for closed streaming candles."""

from collections import defaultdict

from app.market_stream.models import ClosedCandle, ProductStreamState
from app.utils.candle_utils import TIMEFRAME_MAP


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
        self._history: dict[tuple[str, str], list[ClosedCandle]] = defaultdict(list)
        self._gaps: set[tuple[str, str]] = set()

    def set_requirement(self, product_id: str, timeframe: str, lookback: int) -> None:
        if timeframe not in TIMEFRAME_MAP:
            raise ValueError(f"unsupported candle timeframe: {timeframe}")
        if not product_id or lookback <= 0:
            raise ValueError("product_id and positive lookback are required")
        if lookback + self.safety_margin > self.max_history_candles:
            raise ValueError("lookback exceeds maximum candle history")
        key = (product_id, timeframe)
        self._requirements[key] = lookback
        self._trim(key)

    def append(self, candle: ClosedCandle) -> bool:
        if candle.timeframe not in TIMEFRAME_MAP:
            raise ValueError(f"unsupported candle timeframe: {candle.timeframe}")
        interval = TIMEFRAME_MAP[candle.timeframe]
        if candle.start < 0 or candle.start % interval != 0:
            raise ValueError(f"candle start must be non-negative and aligned to {candle.timeframe}")
        key = (candle.product_id, candle.timeframe)
        history = self._history[key]
        if history and candle.start <= history[-1].start:
            existing = next((item for item in history if item.start == candle.start), None)
            if candle == existing:
                return False
            raise PublishedCandleConflict(
                f"closed candle conflicts with published {candle.product_id} {candle.timeframe} history"
            )
        if history and candle.start != history[-1].start + TIMEFRAME_MAP[candle.timeframe]:
            self._gaps.add(key)
        history.append(candle)
        self._trim(key)
        return True

    def get_history(
        self,
        product_id: str,
        timeframe: str,
        *,
        limit: int | None = None,
    ) -> tuple[ClosedCandle, ...]:
        history = self._history.get((product_id, timeframe), [])
        if limit is None:
            return tuple(history)
        if limit <= 0:
            return ()
        return tuple(history[-limit:])

    def get_health(self, product_id: str, timeframe: str) -> ProductStreamState:
        if timeframe not in TIMEFRAME_MAP:
            return ProductStreamState.UNSUPPORTED
        key = (product_id, timeframe)
        if key in self._gaps:
            return ProductStreamState.GAP
        required = self._requirements.get(key, 1)
        if len(self._history.get(key, [])) < required:
            return ProductStreamState.WARMING
        return ProductStreamState.HEALTHY

    def _trim(self, key: tuple[str, str]) -> None:
        capacity = self._requirements.get(key, 1) + self.safety_margin
        history = self._history.get(key)
        if history is not None and len(history) > capacity:
            del history[:-capacity]
