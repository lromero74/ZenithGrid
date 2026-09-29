"""Durable per-series window of closed streaming candles for restart resume.

Each series keeps its effective lookback plus the forming/live-edge candle, so
a restart reloads stored closes and leaves only the live edge and in-window
holes to the existing repair path (warming/repair requirements -> backfill ->
apply_backfill).

The lookback always arrives as a caller-supplied argument, taken from the SAME
requirement set the pipeline configured (built by
``build_bot_candle_requirements`` / ``build_phase_candle_requirements`` in
``app.services.candle_requirements`` and expanded by
``StreamCandlePipeline.configure_requirements``). This module defines no
per-timeframe numbers of its own.
"""

from collections.abc import Callable, Iterable, Mapping
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, desc, select

from app.market_stream.models import ClosedCandle
from app.models.trading import StreamCandleHistory


def history_window_limit(lookback: int) -> int:
    """Newest rows kept per series: the lookback plus the forming candle."""
    if not isinstance(lookback, int) or isinstance(lookback, bool) or lookback <= 0:
        raise ValueError("history lookback must be a positive integer")
    return lookback + 1


def _decimal(value: Any) -> Decimal:
    return value if isinstance(value, Decimal) else Decimal(str(value))


def _to_record(candle: ClosedCandle) -> StreamCandleHistory:
    return StreamCandleHistory(
        product_id=candle.product_id,
        timeframe=candle.timeframe,
        start=candle.start,
        open=candle.open,
        high=candle.high,
        low=candle.low,
        close=candle.close,
        volume=candle.volume,
        trade_count=candle.trade_count,
        is_synthetic=candle._synthetic,
        synthetic_count=candle._synthetic_count,
        synthetic_total=candle._synthetic_total,
    )


def _to_candle(row: StreamCandleHistory) -> ClosedCandle:
    return ClosedCandle(
        product_id=row.product_id,
        timeframe=row.timeframe,
        start=row.start,
        open=_decimal(row.open),
        high=_decimal(row.high),
        low=_decimal(row.low),
        close=_decimal(row.close),
        volume=_decimal(row.volume),
        trade_count=row.trade_count,
        _synthetic=bool(row.is_synthetic),
        _synthetic_count=row.synthetic_count or 0,
        _synthetic_total=row.synthetic_total or 0,
    )


def _series_of(candles: Iterable[ClosedCandle]) -> dict[tuple[str, str], list[ClosedCandle]]:
    grouped: dict[tuple[str, str], list[ClosedCandle]] = {}
    for candle in candles:
        grouped.setdefault((candle.product_id, candle.timeframe), []).append(candle)
    return grouped


async def persist_closed_candles(
    session_factory: Callable[[], Any],
    candles: Iterable[ClosedCandle],
    lookbacks: Mapping[tuple[str, str], int],
) -> int:
    """Upsert closed candles, then trim every touched series to its window.

    Series without a lookback entry are skipped; returns the rows written.
    """
    grouped = _series_of(candles)
    if not grouped:
        return 0
    written = 0
    async with session_factory() as session:
        async with session.begin():
            for key, series_candles in grouped.items():
                if key not in lookbacks:
                    continue
                for candle in series_candles:
                    await session.merge(_to_record(candle))
                    written += 1
                await _trim_series(session, *key, lookbacks[key])
    return written


async def _trim_series(session: Any, product_id: str, timeframe: str, lookback: int) -> None:
    window = history_window_limit(lookback)
    kept = (
        (
            await session.execute(
                select(StreamCandleHistory.start)
                .where(
                    StreamCandleHistory.product_id == product_id,
                    StreamCandleHistory.timeframe == timeframe,
                )
                .order_by(desc(StreamCandleHistory.start))
                .limit(window)
            )
        )
        .scalars()
        .all()
    )
    if kept:
        await session.execute(
            delete(StreamCandleHistory).where(
                StreamCandleHistory.product_id == product_id,
                StreamCandleHistory.timeframe == timeframe,
                StreamCandleHistory.start.notin_(kept),
            )
        )


async def load_history_windows(
    session_factory: Callable[[], Any],
    lookbacks: Mapping[tuple[str, str], int],
) -> dict[tuple[str, str], tuple[ClosedCandle, ...]]:
    """Newest stored window per series, oldest first; missing series map to ()."""
    windows: dict[tuple[str, str], tuple[ClosedCandle, ...]] = {}
    async with session_factory() as session:
        for (product_id, timeframe), lookback in lookbacks.items():
            rows = (
                (
                    await session.execute(
                        select(StreamCandleHistory)
                        .where(
                            StreamCandleHistory.product_id == product_id,
                            StreamCandleHistory.timeframe == timeframe,
                        )
                        .order_by(desc(StreamCandleHistory.start))
                        .limit(history_window_limit(lookback))
                    )
                )
                .scalars()
                .all()
            )
            windows[(product_id, timeframe)] = tuple(
                _to_candle(row) for row in reversed(rows)
            )
    return windows
