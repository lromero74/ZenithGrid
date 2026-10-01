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

from sqlalchemy import delete, desc, func, select

from app.market_stream.models import ClosedCandle
from app.models.trading import StreamCandleHistory

_PK_COLUMNS = ("product_id", "timeframe", "start")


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


def group_closed_candles(
    candles: Iterable[ClosedCandle],
) -> dict[tuple[str, str], list[ClosedCandle]]:
    """Group closes by (product_id, timeframe) series for per-chunk writes."""
    grouped: dict[tuple[str, str], list[ClosedCandle]] = {}
    for candle in candles:
        grouped.setdefault((candle.product_id, candle.timeframe), []).append(candle)
    return grouped


def _upsert_statement(dialect_name: str, record: StreamCandleHistory) -> Any:
    """Single-statement upsert for one candle row.

    The live close writer and the repair backfill can persist the same
    (product, timeframe, start) concurrently; SELECT-then-INSERT (merge)
    loses that race with a primary-key violation. ON CONFLICT DO UPDATE
    resolves it atomically on both Postgres and sqlite.
    """
    table = StreamCandleHistory.__table__
    values = {
        column.name: getattr(record, column.name)
        for column in table.columns
        if column.name != "updated_at"
    }
    if dialect_name == "sqlite":
        from sqlalchemy.dialects.sqlite import insert as dialect_insert
    else:
        from sqlalchemy.dialects.postgresql import insert as dialect_insert
    update = {key: value for key, value in values.items() if key not in _PK_COLUMNS}
    update["updated_at"] = func.now()
    return (
        dialect_insert(StreamCandleHistory)
        .values(**values)
        .on_conflict_do_update(index_elements=list(_PK_COLUMNS), set_=update)
    )


async def persist_closed_candles(
    session_factory: Callable[[], Any],
    candles: Iterable[ClosedCandle],
    lookbacks: Mapping[tuple[str, str], int],
) -> int:
    """Upsert closed candles, then trim every touched series to its window.

    Series without a lookback entry are skipped; returns the rows written.
    Commits per series (one transaction each): a failure raises after the
    earlier series stay committed.
    """
    grouped = group_closed_candles(candles)
    if not grouped:
        return 0
    written = 0
    # Series in sorted key order for the same lock-ordering reason as the
    # per-candle sort: every writer touches series identically.
    for (product_id, timeframe), series_candles in sorted(grouped.items()):
        if (product_id, timeframe) not in lookbacks:
            continue
        written += await persist_one_series(
            session_factory, product_id, timeframe, series_candles,
            lookbacks[(product_id, timeframe)],
        )
    return written


async def persist_one_series(
    session_factory: Callable[[], Any],
    product_id: str,
    timeframe: str,
    candles: Iterable[ClosedCandle],
    lookback: int,
) -> int:
    """Upsert one series' closes plus its trim in a single transaction.

    One transaction per chunk (v3.57.29): a big-batch timeout loses the
    in-flight chunk, not the batch — earlier chunks stay committed and the
    repair path re-fills the rest. Strict: failures raise (the caller
    decides whether to swallow or abort).
    """
    written = 0
    async with session_factory() as session:
        async with session.begin():
            dialect_name = session.get_bind().dialect.name
            # Deterministic row order: two writers persisting the same
            # series must acquire row locks in the same order, or their
            # upserts can deadlock (2026-10-01 incident).
            for candle in sorted(candles, key=lambda c: c.start):
                await session.execute(_upsert_statement(dialect_name, _to_record(candle)))
                written += 1
            await _trim_series(session, product_id, timeframe, lookback)
    return written


def _trim_statement(product_id: str, timeframe: str, lookback: int) -> Any:
    """One range DELETE keeping the newest window of a series.

    The previous ``NOT IN (kept...)`` form locked the trimmed rows in scan
    order, which differs per writer, so two concurrent persists on one series
    deadlocked (~80 asyncpg DeadlockDetected in 12h on prod, 2026-10-01).
    A single ``start < cutoff`` predicate over an ordered subquery takes row
    locks in index order on every writer, so concurrent trims cannot cycle.
    """
    window = history_window_limit(lookback)
    kept = (
        select(StreamCandleHistory.start)
        .where(
            StreamCandleHistory.product_id == product_id,
            StreamCandleHistory.timeframe == timeframe,
        )
        .order_by(desc(StreamCandleHistory.start))
        .limit(window)
        .subquery()
    )
    cutoff = select(func.min(kept.c.start)).scalar_subquery()
    return delete(StreamCandleHistory).where(
        StreamCandleHistory.product_id == product_id,
        StreamCandleHistory.timeframe == timeframe,
        StreamCandleHistory.start < cutoff,
    )


async def _trim_series(session: Any, product_id: str, timeframe: str, lookback: int) -> None:
    await session.execute(_trim_statement(product_id, timeframe, lookback))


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
