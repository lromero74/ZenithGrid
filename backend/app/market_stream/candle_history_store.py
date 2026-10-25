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

import logging
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import and_, case, delete, desc, func, select, text, tuple_

from app.market_stream.models import ClosedCandle, is_valid_product_id
from app.models.trading import StreamCandleHistory
from app.utils.candle_utils import TIMEFRAME_MAP

logger = logging.getLogger(__name__)

#: Venue carried on EVERY statement touching stream_candle_history (D3, C-058).
#: Single-venue reality today; the column (migration 108) keeps a second
#: venue's closes from ever colliding with these rows.
DEFAULT_HISTORY_EXCHANGE = "coinbase"

_PK_COLUMNS = ("exchange", "product_id", "timeframe", "start")

#: Dropped pairs keep their stored rows for this long (measured from the
#: table's updated_at column) before the low-frequency sweep removes them.
HISTORY_SWEEP_GRACE_SECONDS = 7 * 24 * 60 * 60

#: Upper bound on rows removed by one sweep call; leftovers wait for the next
#: sweep. Every sweep delete stays a range delete (start < cutoff).
HISTORY_SWEEP_DELETE_CAP = 5000

#: Upper bound on rows removed by one sweep across ALL series (M2): the
#: per-series cap alone lets N dropped series run one big transaction in the
#: flusher. Leftovers wait for the next hourly sweep.
HISTORY_SWEEP_MAX_ROWS = 50000

#: Upper bound on series swept by one sweep call; leftovers wait (M2).
HISTORY_SWEEP_MAX_SERIES = 500

#: Slack beyond a series' validated lookback tolerated before a resume window
#: is treated as stale/cold (B1): stored windows legitimately hold the
#: lookback plus the forming/live-edge candle, never orders of magnitude more.
RESUME_HOLE_SPAN_SLACK = 8

#: Slack beyond twice a series' lookback before a stored start counts as
#: absurdly old at read time (B1): such rows are rejected like any corrupt row.
RESUME_ANCIENT_SLACK_INTERVALS = 8

# Keep CASE depth and bind parameters bounded when resuming many series in a
# single database round trip. Each pair uses five binds plus the exchange bind;
# 190 pairs stay below SQLite's traditional 999-variable limit.
HISTORY_RESUME_BATCH_SIZE = 190

# Multi-row upserts amortize database round trips. SQLite stays below its
# traditional 999-bind limit (13 inserted columns per candle); PostgreSQL statements
# remain bounded at 500 rows.
HISTORY_UPSERT_BATCH_SIZE = {"sqlite": 60, "postgresql": 500}


def history_window_limit(lookback: int) -> int:
    """Newest rows kept per series: the lookback plus the forming candle."""
    if not isinstance(lookback, int) or isinstance(lookback, bool) or lookback <= 0:
        raise ValueError("history lookback must be a positive integer")
    return lookback + 1


def trim_lookback_for(
    requirements: Mapping[tuple[str, str], int],
    product_id: str,
    timeframe: str,
) -> int | None:
    """Validated trim lookback for one pair, or None when trimming is forbidden (D2).

    None on empty/unloaded requirements, on pairs with no known requirement, and
    on unvalidated (non-positive-integer) lookbacks. The flusher chunk site
    writes AND trims nothing in those cases; dropped pairs are decided only by
    the low-frequency sweep, never here.
    """
    if not requirements:
        return None
    lookback = requirements.get((product_id, timeframe))
    try:
        history_window_limit(lookback)
    except (TypeError, ValueError):
        return None
    return lookback


def _decimal(value: Any) -> Decimal:
    return value if isinstance(value, Decimal) else Decimal(str(value))


def _to_record(candle: ClosedCandle, exchange: str = DEFAULT_HISTORY_EXCHANGE) -> StreamCandleHistory:
    if not exchange or not isinstance(exchange, str):
        raise ValueError("candle history exchange must be a non-empty string")
    return StreamCandleHistory(
        exchange=exchange,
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


def _to_candle(row: Mapping[str, Any]) -> ClosedCandle:
    return ClosedCandle(
        product_id=row["product_id"],
        timeframe=row["timeframe"],
        start=row["start"],
        open=_decimal(row["open"]),
        high=_decimal(row["high"]),
        low=_decimal(row["low"]),
        close=_decimal(row["close"]),
        volume=_decimal(row["volume"]),
        trade_count=row["trade_count"],
        _synthetic=bool(row["is_synthetic"]),
        _synthetic_count=row["synthetic_count"] or 0,
        _synthetic_total=row["synthetic_total"] or 0,
    )


def _validate_stored_row(row: Mapping[str, Any], exchange: str) -> ClosedCandle:
    """Source-guard for resume reads: a stored row must satisfy the same contract the live path enforces.

    Anything the live store would reject (unknown venue, bad product, unsupported
    timeframe, misaligned start, inconsistent OHLC, negative volume/counts) raises
    ValueError so the caller can reject the row instead of resuming from it.
    """
    if row["exchange"] != exchange:
        raise ValueError(f"stored candle leaks across exchanges: {row['exchange']!r} != {exchange!r}")
    if not is_valid_product_id(row["product_id"]):
        raise ValueError(f"stored candle has an invalid product id: {row['product_id']!r}")
    if row["timeframe"] not in TIMEFRAME_MAP:
        raise ValueError(f"stored candle has an unsupported timeframe: {row['timeframe']!r}")
    interval = TIMEFRAME_MAP[row["timeframe"]]
    if (
        not isinstance(row["start"], int)
        or isinstance(row["start"], bool)
        or row["start"] < 0
        or row["start"] % interval != 0
    ):
        raise ValueError(f"stored candle start is not aligned to {row['timeframe']}: {row['start']!r}")
    return _to_candle(row)


def find_resume_holes(
    candles: Iterable[ClosedCandle], timeframe: str, *, max_span: int | None = None
) -> frozenset[int] | None:
    """Starts missing inside an otherwise-ordered window; repair backfills exactly these.

    B1: with max_span set, a window spanning more than max_span closes answers
    None (treat as stale/cold) instead of materializing a giant set — one
    corrupt ancient row beside a normal window must never allocate millions of
    ints on the trader startup path. None (default) preserves the unbounded
    legacy behavior for callers that already bounded their input.
    """
    ordered = sorted(candles, key=lambda candle: candle.start)
    if len(ordered) < 2:
        return frozenset()
    interval = TIMEFRAME_MAP[timeframe]
    if max_span is not None:
        span = (ordered[-1].start - ordered[0].start) // interval + 1
        if span > max_span:
            return None
    held = {candle.start for candle in ordered}
    return frozenset(
        start for start in range(ordered[0].start, ordered[-1].start + 1, interval) if start not in held
    )


def is_resume_window_stale(
    candles: Iterable[ClosedCandle],
    lookback: int,
    *,
    now: datetime | None = None,
) -> bool:
    """True when downtime outlasted the retained window: even the newest stored close is older than one full window."""
    ordered = sorted(candles, key=lambda candle: candle.start)
    if not ordered:
        return False
    checked = now or datetime.now(timezone.utc)
    if checked.tzinfo is None or checked.utcoffset() is None:
        raise ValueError("resume staleness requires a timezone-aware now")
    interval = TIMEFRAME_MAP[ordered[-1].timeframe]
    newest_possible = (int(checked.timestamp()) // interval) * interval
    return ordered[-1].start < newest_possible - lookback * interval


def _upsert_statement(dialect_name: str, records: Iterable[StreamCandleHistory]) -> Any:
    """Bounded multi-row upsert, atomic against concurrent close and repair writers.

    The live close writer and the repair backfill can persist the same
    (exchange, product, timeframe, start) concurrently; SELECT-then-INSERT (merge)
    loses that race with a primary-key violation. ON CONFLICT DO UPDATE
    resolves it atomically on both Postgres and sqlite. The conflict target is
    the migrated primary key, so a target that no longer matches a unique index
    fails loudly here instead of silently duplicating rows.
    """
    table = StreamCandleHistory.__table__
    values = [
        {
            column.name: getattr(record, column.name)
            for column in table.columns
            if column.name != "updated_at"
        }
        for record in records
    ]
    if not values:
        raise ValueError("candle upsert batch must not be empty")
    if dialect_name == "sqlite":
        from sqlalchemy.dialects.sqlite import insert as dialect_insert
    else:
        from sqlalchemy.dialects.postgresql import insert as dialect_insert
    insert = dialect_insert(StreamCandleHistory)
    update = {
        key: getattr(insert.excluded, key)
        for key in values[0]
        if key not in _PK_COLUMNS
    }
    update["updated_at"] = func.now()
    return (
        insert.values(values[0] if len(values) == 1 else values)
        .on_conflict_do_update(index_elements=list(_PK_COLUMNS), set_=update)
    )


async def persist_series_batch(
    session_factory: Callable[[], Any],
    series_candles: Mapping[tuple[str, str], Iterable[ClosedCandle]],
    lookbacks: Mapping[tuple[str, str], int],
    exchange: str = DEFAULT_HISTORY_EXCHANGE,
) -> dict[tuple[str, str], int]:
    """Upsert a bounded group of series and trim them in one transaction.

    Input series and their trims are processed in key order. Upsert rows use
    the full primary-key order so concurrent close and repair transactions
    acquire conflicting row locks consistently, even when callers supply
    series in different orders. A failure rolls back the entire batch; the
    caller can retry the idempotent upserts. Empty series still receive their
    validated trim, matching ``persist_one_series`` behavior.
    """
    if not exchange or not isinstance(exchange, str):
        raise ValueError("candle history exchange must be a non-empty string")
    ordered_series = tuple(sorted(series_candles))
    if not ordered_series:
        return {}

    for series in ordered_series:
        if series not in lookbacks:
            raise ValueError(f"candle history lookback is missing for {series!r}")
        history_window_limit(lookbacks[series])

    records: list[StreamCandleHistory] = []
    written_by_series: dict[tuple[str, str], int] = {}
    for series in ordered_series:
        records_by_start: dict[int, StreamCandleHistory] = {}
        written = 0
        for candle in series_candles[series]:
            # Preserve last-input-wins for duplicate starts without an
            # intermediate sort. The global PK sort below handles lock order.
            records_by_start[candle.start] = _to_record(candle, exchange)
            written += 1
        records.extend(records_by_start.values())
        written_by_series[series] = written
    records.sort(key=lambda record: (
        record.exchange, record.product_id, record.timeframe, record.start
    ))

    async with session_factory() as session:
        async with session.begin():
            dialect_name = session.get_bind().dialect.name
            if dialect_name == "postgresql":
                # C-063 lever 1: this data is reconstructible market history
                # (holes become repair work), so per-commit WAL fsync buys
                # nothing. SET LOCAL scopes it to this transaction: no other
                # writer is affected, and it never leaks past the commit.
                await session.execute(text("SET LOCAL synchronous_commit = off"))
            batch_size = HISTORY_UPSERT_BATCH_SIZE.get(dialect_name, 60)
            for offset in range(0, len(records), batch_size):
                await session.execute(
                    _upsert_statement(dialect_name, records[offset:offset + batch_size])
                )
            # Keep trims after all globally ordered upserts and serialize them
            # by (product_id, timeframe). The range trim itself retains its
            # index-ordered lock behavior.
            for product_id, timeframe in ordered_series:
                await _trim_series(
                    session, product_id, timeframe, lookbacks[(product_id, timeframe)], exchange
                )
    return written_by_series


async def persist_one_series(
    session_factory: Callable[[], Any],
    product_id: str,
    timeframe: str,
    candles: Iterable[ClosedCandle],
    lookback: int,
    exchange: str = DEFAULT_HISTORY_EXCHANGE,
) -> int:
    """Upsert one series' closes plus its trim in a single transaction.

    Kept as the compatible single-series entry point; shared transaction
    semantics live in ``persist_series_batch`` for callers that can bound and
    group independent series. Failures remain strict for direct callers.
    """
    series = (product_id, timeframe)
    result = await persist_series_batch(
        session_factory, {series: candles}, {series: lookback}, exchange
    )
    return result[series]


def _trim_statement(
    product_id: str,
    timeframe: str,
    lookback: int,
    exchange: str = DEFAULT_HISTORY_EXCHANGE,
) -> Any:
    """One range DELETE keeping the newest window of a series.

    The previous ``NOT IN (kept...)`` form locked the trimmed rows in scan
    order, which differs per writer, so two concurrent persists on one series
    deadlocked (~80 asyncpg DeadlockDetected in 12h on prod, 2026-10-01).
    A single ``start < cutoff`` predicate over an ordered subquery takes row
    locks in index order on every writer, so concurrent trims cannot cycle.
    Exchange-scoped (D3): one venue's trim never touches another's rows.
    """
    window = history_window_limit(lookback)
    kept = (
        select(StreamCandleHistory.start)
        .where(
            StreamCandleHistory.exchange == exchange,
            StreamCandleHistory.product_id == product_id,
            StreamCandleHistory.timeframe == timeframe,
        )
        .order_by(desc(StreamCandleHistory.start))
        .limit(window)
        .subquery()
    )
    cutoff = select(func.min(kept.c.start)).scalar_subquery()
    return delete(StreamCandleHistory).where(
        StreamCandleHistory.exchange == exchange,
        StreamCandleHistory.product_id == product_id,
        StreamCandleHistory.timeframe == timeframe,
        StreamCandleHistory.start < cutoff,
    )


async def _trim_series(session: Any, product_id: str, timeframe: str, lookback: int, exchange: str) -> None:
    await session.execute(_trim_statement(product_id, timeframe, lookback, exchange))


async def load_history_windows(
    session_factory: Callable[[], Any],
    lookbacks: Mapping[tuple[str, str], int],
    exchange: str = DEFAULT_HISTORY_EXCHANGE,
    *,
    now: datetime | None = None,
) -> dict[tuple[str, str], tuple[ClosedCandle, ...]]:
    """Newest stored window per series, oldest first; missing series map to ().

    Exchange-scoped (D3): only this venue's rows are read. Rows failing the
    source-guard are rejected (counted in the log), never resumed from (D4).
    With now given (B1), rows from the future or absurdly old are rejected the
    same way: stored starts are untrusted input and must never reach the hole
    scan. now must be timezone-aware; None preserves the legacy unscoped read.
    """
    if now is not None and (now.tzinfo is None or now.utcoffset() is None):
        raise ValueError("history resume requires a timezone-aware now")
    now_ts = int(now.timestamp()) if now is not None else None
    windows: dict[tuple[str, str], tuple[ClosedCandle, ...]] = {}
    requirements = list(lookbacks.items())
    limits_by_key = {
        key: history_window_limit(lookback)
        for key, lookback in requirements
    }
    async with session_factory() as session:
        valid_by_key: dict[tuple[str, str], list[ClosedCandle]] = {
            key: [] for key, _ in requirements
        }
        rejected_by_key = {key: 0 for key, _ in requirements}
        for offset in range(0, len(requirements), HISTORY_RESUME_BATCH_SIZE):
            batch = requirements[offset:offset + HISTORY_RESUME_BATCH_SIZE]
            batch_keys = [key for key, _ in batch]
            per_series_limit = case(
                *(
                    (
                        and_(
                            StreamCandleHistory.product_id == product_id,
                            StreamCandleHistory.timeframe == timeframe,
                        ),
                        limits_by_key[(product_id, timeframe)],
                    )
                    for product_id, timeframe in batch_keys
                ),
                else_=0,
            )
            row_number = func.row_number().over(
                partition_by=(
                    StreamCandleHistory.product_id,
                    StreamCandleHistory.timeframe,
                ),
                order_by=desc(StreamCandleHistory.start),
            ).label("resume_row_number")
            ranked_rows = (
                select(
                    *StreamCandleHistory.__table__.c,
                    row_number,
                    per_series_limit.label("resume_window_limit"),
                )
                .where(
                    StreamCandleHistory.exchange == exchange,
                    tuple_(
                        StreamCandleHistory.product_id,
                        StreamCandleHistory.timeframe,
                    ).in_(batch_keys),
                )
                .cte("ranked_history")
            )
            statement = (
                select(ranked_rows)
                .where(ranked_rows.c.resume_row_number <= ranked_rows.c.resume_window_limit)
                .order_by(
                    ranked_rows.c.product_id,
                    ranked_rows.c.timeframe,
                    desc(ranked_rows.c.start),
                )
            )
            result = await session.stream(statement)
            try:
                async for row in result.mappings():
                    key = (row["product_id"], row["timeframe"])
                    lookback = limits_by_key[key]
                    interval = TIMEFRAME_MAP.get(key[1])
                    try:
                        candle = _validate_stored_row(row, exchange)
                        if now_ts is not None and interval is not None:
                            newest_close = (now_ts // interval) * interval
                            if candle.start > newest_close + interval:
                                raise ValueError(
                                    f"stored candle starts in the future: {candle.start!r}"
                                )
                            ancient_floor = (
                                now_ts - (2 * lookback + RESUME_ANCIENT_SLACK_INTERVALS) * interval
                            )
                            if candle.start < ancient_floor:
                                raise ValueError(
                                    f"stored candle is absurdly old: {candle.start!r}"
                                )
                        valid_by_key[key].append(candle)
                    except (TypeError, ValueError):
                        rejected_by_key[key] += 1
            finally:
                await result.close()

        for (product_id, timeframe), lookback in requirements:
            valid = valid_by_key[(product_id, timeframe)]
            rejected = rejected_by_key[(product_id, timeframe)]
            if rejected:
                logger.warning(
                    "candle history resume rejected %d corrupt rows (non-fatal): product=%s timeframe=%s",
                    rejected,
                    product_id,
                    timeframe,
                )
            windows[(product_id, timeframe)] = tuple(reversed(valid))
    return windows


async def sweep_dropped_series(
    session_factory: Callable[[], Any],
    requirements: Mapping[tuple[str, str], int],
    *,
    grace_seconds: int = HISTORY_SWEEP_GRACE_SECONDS,
    delete_cap: int = HISTORY_SWEEP_DELETE_CAP,
    max_rows: int = HISTORY_SWEEP_MAX_ROWS,
    max_series: int = HISTORY_SWEEP_MAX_SERIES,
    now: datetime | None = None,
) -> dict[str, int | bool]:
    """Low-frequency sweep (D2): remove stored rows for series that left requirements and aged past grace.

    Grace is measured from the table's updated_at column per series; a series
    with no measurable timestamp survives (fail closed). With empty requirements
    nothing is knowable — the sweep deletes nothing. Every delete stays a range
    delete (start < cutoff) bounded by delete_cap; leftovers wait for the next
    sweep. M2: the sweep as a whole is bounded too (max_rows across all series,
    max_series series per call) so N dropped series cannot run one giant
    transaction in the flusher; truncation is reported and leftovers wait.
    Counts are logged; failures raise to the (non-fatal) caller.
    """
    result = {
        "series_checked": 0,
        "series_swept": 0,
        "series_surviving_grace": 0,
        "rows_deleted": 0,
        "truncated": False,
    }
    if not requirements:
        return result
    for name, value, minimum in (
        ("delete_cap", delete_cap, 1),
        ("grace_seconds", grace_seconds, 0),
        ("max_rows", max_rows, 1),
        ("max_series", max_series, 1),
    ):
        if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
            raise ValueError(f"sweep {name} must be an integer >= {minimum}")
    checked = now or datetime.now(timezone.utc)
    if checked.tzinfo is None or checked.utcoffset() is None:
        raise ValueError("sweep requires a timezone-aware now")
    cutoff_time = checked - timedelta(seconds=grace_seconds)
    async with session_factory() as session:
        async with session.begin():
            series = (
                (
                    await session.execute(
                        select(
                            StreamCandleHistory.exchange,
                            StreamCandleHistory.product_id,
                            StreamCandleHistory.timeframe,
                            func.max(StreamCandleHistory.updated_at),
                        ).group_by(
                            StreamCandleHistory.exchange,
                            StreamCandleHistory.product_id,
                            StreamCandleHistory.timeframe,
                        )
                    )
                )
                .all()
            )
            for exchange, product_id, timeframe, max_updated in series:
                result["series_checked"] += 1
                if (product_id, timeframe) in requirements:
                    continue
                if result["series_swept"] >= max_series or result["rows_deleted"] >= max_rows:
                    result["truncated"] = True
                    break
                measured = _as_aware_utc(max_updated)
                if measured is None or measured >= cutoff_time:
                    result["series_surviving_grace"] += 1
                    continue
                starts = [
                    row[0]
                    for row in (
                        await session.execute(
                            select(StreamCandleHistory.start)
                            .where(
                                StreamCandleHistory.exchange == exchange,
                                StreamCandleHistory.product_id == product_id,
                                StreamCandleHistory.timeframe == timeframe,
                            )
                            .order_by(StreamCandleHistory.start)
                            .limit(delete_cap + 1)
                        )
                    ).all()
                ]
                if not starts:
                    continue
                victims = starts[:delete_cap] if len(starts) > delete_cap else starts
                victims = victims[: max(0, max_rows - result["rows_deleted"])]
                if not victims:
                    result["truncated"] = True
                    continue
                cutoff = victims[-1] + 1
                deleted = (
                    await session.execute(
                        delete(StreamCandleHistory).where(
                            StreamCandleHistory.exchange == exchange,
                            StreamCandleHistory.product_id == product_id,
                            StreamCandleHistory.timeframe == timeframe,
                            StreamCandleHistory.start < cutoff,
                        )
                    )
                ).rowcount
                result["series_swept"] += 1
                result["rows_deleted"] += deleted or 0
                if len(starts) > delete_cap or (deleted or 0) < len(victims):
                    result["truncated"] = True
    logger.info(
        "candle history sweep: checked=%d swept=%d surviving_grace=%d rows_deleted=%d truncated=%s",
        result["series_checked"],
        result["series_swept"],
        result["series_surviving_grace"],
        result["rows_deleted"],
        result["truncated"],
    )
    return result


def _as_aware_utc(value: Any) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=timezone.utc)
    return value
