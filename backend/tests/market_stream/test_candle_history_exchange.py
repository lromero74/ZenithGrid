"""P1a remainder: exchange-scoped persisted candle history (C-058 verdict).

Tests-first coverage for:
- migration 108 / model / fresh-install / parity/schema.sql agreement (guard);
- exchange scoping on every statement touching the table (D3);
- CANDLE_HISTORY_RESUME kill switch on the resume READ path;
- trim guards at the flusher chunk site + dropped-pair grace sweep (D2);
- resume validation: source-guard rows, holes, stale stores (D4);
- flush pruning of buffered entries whose series left requirements (S2).
"""

import os
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import insert, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, AsyncSession

from app.market_stream.models import ClosedCandle
from app.models import Base
from app.models.trading_activity import StreamCandleHistory

BASE_START = 1783857600  # aligned to every supported timeframe
NOW = datetime(2026, 9, 28, 12, 0, tzinfo=timezone.utc)


def _data_now(newest_start: int) -> datetime:
    """Reference time just past fixture data: fresh for resume, never stale."""
    return datetime.fromtimestamp(newest_start + 300, tz=timezone.utc)


_TEST_PG_URL = os.environ.get("TEST_DATABASE_URL", "")
_NEEDS_PG = pytest.mark.skipif(
    "postgresql" not in _TEST_PG_URL,
    reason="needs TEST_DATABASE_URL pointing at scratch PostgreSQL",
)

EXPECTED_PK = ("exchange", "product_id", "timeframe", "start")


def _candle(
    start: int,
    *,
    product_id: str = "BTC-USD",
    timeframe: str = "FIVE_MINUTE",
    close: str = "100.5",
) -> ClosedCandle:
    close_decimal = Decimal(close)
    return ClosedCandle(
        product_id=product_id,
        timeframe=timeframe,
        start=start,
        open=Decimal("100.1"),
        high=max(Decimal("101.2"), close_decimal),
        low=min(Decimal("99.9"), close_decimal),
        close=close_decimal,
        volume=Decimal("1.25"),
        trade_count=12,
    )


def _load_migration_108():
    """Load migration 108 by path.

    The leading-digit filename is not importable, and backend/tests/migrations
    shadows the backend/migrations package in-suite, so the real package is
    given priority for the load and every trace is unwound afterwards.
    """
    import importlib.util
    import sys
    from pathlib import Path

    backend_dir = str(Path(__file__).resolve().parents[2])
    path = Path(backend_dir) / "migrations" / "108_stream_candle_history_exchange.py"
    shadowed = {
        key: module for key, module in sys.modules.items()
        if key == "migrations" or key.startswith("migrations.")
    }
    for key in shadowed:
        del sys.modules[key]
    if backend_dir in sys.path:
        sys.path.remove(backend_dir)
    sys.path.insert(0, backend_dir)
    before = set(sys.modules)
    try:
        spec = importlib.util.spec_from_file_location("migration_108_exchange", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        for key in set(sys.modules) - before:
            del sys.modules[key]
        sys.modules.update(shadowed)
        if backend_dir in sys.path:
            sys.path.remove(backend_dir)


def _mock_redis():
    from unittest.mock import MagicMock

    redis = MagicMock()
    redis.get = AsyncMock(return_value=None)
    redis.lrange = AsyncMock(return_value=[])
    pipeline = MagicMock()
    pipeline.execute = AsyncMock()
    redis.pipeline.return_value = pipeline
    return redis


def _session_factory(async_engine):
    return async_sessionmaker(async_engine, class_=AsyncSession, expire_on_commit=False)


def _series(starts, **kwargs):
    return [_candle(start, **kwargs) for start in starts]


def _pipeline(requirements, async_engine):
    from app.market_stream.pipeline import StreamCandlePipeline

    pipeline = StreamCandlePipeline(redis=_mock_redis())
    pipeline.configure_requirements(requirements)
    pipeline.configure_history_persistence(_session_factory(async_engine))
    return pipeline


class TestMigratedSchemaAgreement:
    """Guard: migration SQL, model, fresh install, and parity dump agree."""

    def test_model_pk_is_exchange_scoped(self):
        table = StreamCandleHistory.__table__
        assert tuple(col.name for col in table.primary_key.columns) == EXPECTED_PK
        exchange = table.columns["exchange"]
        assert exchange.nullable is False
        assert exchange.server_default is not None and exchange.server_default.arg == "coinbase"

    def test_model_has_no_secondary_indexes(self):
        assert StreamCandleHistory.__table__.indexes == set()

    def test_migration108_swaps_pk_in_place(self):
        migration = _load_migration_108()
        pg_sql = migration.PG_UPGRADE_SQL
        assert "ADD COLUMN" in pg_sql and "exchange" in pg_sql
        assert "CREATE UNIQUE INDEX" in pg_sql
        for column in EXPECTED_PK:
            assert column in pg_sql
        assert "DROP CONSTRAINT" in pg_sql
        assert "ADD CONSTRAINT" in pg_sql and "USING INDEX" in pg_sql
        assert pg_sql.strip().upper().startswith("BEGIN")
        assert pg_sql.strip().upper().endswith("COMMIT;")
        assert migration.needs_upgrade(("product_id", "timeframe", "start")) is True
        assert migration.needs_upgrade(list(EXPECTED_PK)) is False
        assert "exchange" in migration.SQLITE_UPGRADE_STATEMENTS[0]

    def test_fresh_install_schema_matches_model(self):
        from sqlalchemy import create_engine

        engine = create_engine(
            "sqlite:///:memory:",
            execution_options={"schema_translate_map": {
                "auth": None, "trading": None, "reporting": None,
                "social": None, "content": None, "system": None,
            }},
        )
        try:
            Base.metadata.create_all(engine, tables=[StreamCandleHistory.__table__])
            with engine.connect() as connection:
                info = connection.exec_driver_sql("PRAGMA table_info(stream_candle_history)").all()
                pk_cols = tuple(row[1] for row in sorted(info, key=lambda row: row[5]) if row[5] > 0)
                assert pk_cols == EXPECTED_PK
                assert "exchange" in {row[1] for row in info}
                indexes = connection.exec_driver_sql(
                    "SELECT name, sql FROM sqlite_master "
                    "WHERE type = 'index' AND tbl_name = 'stream_candle_history'"
                ).all()
                assert all(row[0].startswith("sqlite_autoindex") for row in indexes), indexes
        finally:
            engine.dispose()

    def test_parity_schema_sql_matches_model(self):
        from pathlib import Path

        schema = Path(__file__).resolve().parents[3] / "parity" / "schema.sql"
        block = re.search(
            r"CREATE TABLE trading\.stream_candle_history \((.*?)\);",
            schema.read_text(),
            re.DOTALL,
        )
        assert block is not None, "parity/schema.sql must define trading.stream_candle_history"
        columns = [
            line.strip().split()[0]
            for line in block.group(1).splitlines()
            if line.strip() and not line.strip().startswith("CONSTRAINT")
        ]
        assert columns == [column.name for column in StreamCandleHistory.__table__.columns]
        text = schema.read_text()
        pk = re.search(
            r"ADD CONSTRAINT stream_candle_history_pkey PRIMARY KEY \((.*?)\)",
            text,
        )
        assert pk is not None
        assert tuple(part.strip() for part in pk.group(1).split(",")) == EXPECTED_PK

    def test_reverse_migration_is_documented_and_guarded(self):
        from pathlib import Path

        reverse = (
            Path(__file__).resolve().parents[2]
            / "migrations"
            / "108_stream_candle_history_exchange.DOWN.sql"
        )
        assert reverse.exists(), "reverse migration script must exist and never be run"
        text = reverse.read_text()
        assert "NEVER RUN" in text
        assert "single exchange" in text
        assert "stream_candle_history_pkey" in text


class TestExchangeCollision:
    """Same product/start on two sources never collide or leak (both backends)."""

    @pytest.mark.asyncio
    async def test_two_exchanges_keep_independent_rows(self, async_engine):
        from app.market_stream.candle_history_store import load_history_windows, persist_one_series

        factory = _session_factory(async_engine)
        lookbacks = {("BTC-USD", "FIVE_MINUTE"): 5}
        await persist_one_series(
            factory, "BTC-USD", "FIVE_MINUTE", _series([BASE_START]), 5, exchange="coinbase"
        )
        await persist_one_series(
            factory, "BTC-USD", "FIVE_MINUTE", [_candle(BASE_START, close="999.0")], 5,
            exchange="kraken",
        )
        coinbase = await load_history_windows(factory, lookbacks, exchange="coinbase")
        kraken = await load_history_windows(factory, lookbacks, exchange="kraken")
        assert [candle.close for candle in coinbase[("BTC-USD", "FIVE_MINUTE")]] == [Decimal("100.5")]
        assert [candle.close for candle in kraken[("BTC-USD", "FIVE_MINUTE")]] == [Decimal("999.0")]

    @pytest.mark.asyncio
    async def test_upsert_on_one_exchange_leaves_the_other(self, async_engine):
        from app.market_stream.candle_history_store import load_history_windows, persist_one_series

        factory = _session_factory(async_engine)
        lookbacks = {("BTC-USD", "FIVE_MINUTE"): 5}
        await persist_one_series(
            factory, "BTC-USD", "FIVE_MINUTE", _series([BASE_START]), 5, exchange="kraken"
        )
        await persist_one_series(
            factory, "BTC-USD", "FIVE_MINUTE", [_candle(BASE_START, close="101.0")], 5,
            exchange="coinbase",
        )
        await persist_one_series(
            factory, "BTC-USD", "FIVE_MINUTE", [_candle(BASE_START, close="102.0")], 5,
            exchange="coinbase",
        )
        kraken = await load_history_windows(factory, lookbacks, exchange="kraken")
        assert [candle.close for candle in kraken[("BTC-USD", "FIVE_MINUTE")]] == [Decimal("100.5")]


@_NEEDS_PG
class TestMigratedSchemaUpsertAndTrimPG:
    """Real upsert AND trim statements against the migrated schema (scratch pg)."""

    @pytest.mark.asyncio
    async def test_upsert_conflict_target_matches_migrated_unique_index(self, async_engine):
        from app.market_stream.candle_history_store import load_history_windows, persist_one_series

        factory = _session_factory(async_engine)
        lookbacks = {("BTC-USD", "FIVE_MINUTE"): 3}
        await persist_one_series(factory, "BTC-USD", "FIVE_MINUTE", _series([BASE_START]), 3)
        await persist_one_series(
            factory, "BTC-USD", "FIVE_MINUTE", [_candle(BASE_START, close="103.0")], 3
        )
        loaded = await load_history_windows(factory, lookbacks)
        assert len(loaded[("BTC-USD", "FIVE_MINUTE")]) == 1
        assert loaded[("BTC-USD", "FIVE_MINUTE")][0].close == Decimal("103.0")

    @pytest.mark.asyncio
    async def test_trim_is_exchange_scoped(self, async_engine):
        from app.market_stream.candle_history_store import load_history_windows, persist_one_series

        factory = _session_factory(async_engine)
        lookbacks = {("BTC-USD", "FIVE_MINUTE"): 2}
        old_starts = [BASE_START + 300 * index for index in range(6)]
        await persist_one_series(
            factory, "BTC-USD", "FIVE_MINUTE", _series(old_starts), 100, exchange="kraken"
        )
        await persist_one_series(
            factory, "BTC-USD", "FIVE_MINUTE", _series(old_starts), 2, exchange="coinbase"
        )
        kraken = await load_history_windows(
            factory, {("BTC-USD", "FIVE_MINUTE"): 100}, exchange="kraken"
        )
        coinbase = await load_history_windows(factory, lookbacks, exchange="coinbase")
        assert [candle.start for candle in kraken[("BTC-USD", "FIVE_MINUTE")]] == old_starts
        assert [candle.start for candle in coinbase[("BTC-USD", "FIVE_MINUTE")]] == old_starts[-3:]


class TestResumeKillSwitch:
    """CANDLE_HISTORY_RESUME gates the resume READ path; writes are separate."""

    @pytest.mark.asyncio
    async def test_off_is_cold_start_with_no_reads(self, async_engine, monkeypatch):
        monkeypatch.setenv("CANDLE_HISTORY_RESUME", "OFF")
        pipeline = _pipeline({("BTC-USD", "FIVE_MINUTE"): 5}, async_engine)
        calls = []

        async def _factory():
            calls.append(1)
            raise AssertionError("no reads when resume is off")

        restored = await pipeline.restore_history_windows(_factory)
        assert restored == {}
        assert calls == []
        assert pipeline.store.get_history("BTC-USD", "FIVE_MINUTE") == ()

    @pytest.mark.asyncio
    async def test_on_reads_validated_windows(self, async_engine, monkeypatch):
        from app.market_stream.candle_history_store import persist_one_series

        monkeypatch.setenv("CANDLE_HISTORY_RESUME", "ON")
        factory = _session_factory(async_engine)
        requirements = {("BTC-USD", "FIVE_MINUTE"): 5}
        candles = _series([BASE_START + 300 * index for index in range(6)])
        await persist_one_series(factory, "BTC-USD", "FIVE_MINUTE", candles, 5)
        pipeline = _pipeline(requirements, async_engine)
        restored = await pipeline.restore_history_windows(factory, now=_data_now(BASE_START + 1500))
        assert restored == {("BTC-USD", "FIVE_MINUTE"): 6}
        assert pipeline.store.get_history("BTC-USD", "FIVE_MINUTE") == tuple(candles)


class TestTrimGuards:
    """D2: no trim on empty/unvalidated requirements; grace sweep for dropped pairs."""

    @pytest.mark.asyncio
    async def test_empty_requirements_delete_nothing(self, async_engine):
        from app.market_stream.candle_history_store import persist_one_series

        factory = _session_factory(async_engine)
        old = _series([BASE_START + 300 * index for index in range(8)])
        await persist_one_series(factory, "BTC-USD", "FIVE_MINUTE", old, 100)
        pipeline = _pipeline({("BTC-USD", "FIVE_MINUTE"): 5}, async_engine)
        pipeline._requirements = {}
        assert await pipeline._persist_one_chunk(factory, "BTC-USD", "FIVE_MINUTE", old, 5) == 0
        async with factory() as session:
            rows = (await session.execute(select(StreamCandleHistory))).scalars().all()
        assert len(rows) == 8

    @pytest.mark.asyncio
    async def test_unknown_series_chunk_writes_nothing(self, async_engine):
        factory = _session_factory(async_engine)
        pipeline = _pipeline({("BTC-USD", "FIVE_MINUTE"): 5}, async_engine)
        assert await pipeline._persist_one_chunk(
            factory, "NOPE-USD", "FIVE_MINUTE", _series([BASE_START]), 5
        ) == 0
        async with factory() as session:
            rows = (await session.execute(select(StreamCandleHistory))).scalars().all()
        assert rows == []

    @pytest.mark.asyncio
    async def test_dropped_pair_survives_grace(self, async_engine):
        from app.market_stream.candle_history_store import persist_one_series, sweep_dropped_series

        factory = _session_factory(async_engine)
        await persist_one_series(
            factory, "BTC-USD", "FIVE_MINUTE", _series([BASE_START, BASE_START + 300]), 5
        )
        result = await sweep_dropped_series(factory, {}, now=NOW)
        assert result["rows_deleted"] == 0
        result = await sweep_dropped_series(
            factory, {("ETH-USD", "FIVE_MINUTE"): 5}, now=NOW
        )
        assert result["rows_deleted"] == 0
        assert result["series_surviving_grace"] == 1

    @pytest.mark.asyncio
    async def test_sweep_deletes_only_past_grace_and_respects_cap(self, async_engine):
        from app.market_stream.candle_history_store import persist_one_series, sweep_dropped_series

        factory = _session_factory(async_engine)
        stale_starts = [BASE_START + 300 * index for index in range(5)]
        await persist_one_series(factory, "BTC-USD", "FIVE_MINUTE", _series(stale_starts), 100)
        old = (NOW - timedelta(days=8)).replace(tzinfo=None)
        async with factory() as session:
            async with session.begin():
                await session.execute(update(StreamCandleHistory).values(updated_at=old))
        first = await sweep_dropped_series(
            factory, {("ETH-USD", "FIVE_MINUTE"): 5}, now=NOW, delete_cap=2
        )
        assert first["rows_deleted"] == 2
        second = await sweep_dropped_series(
            factory, {("ETH-USD", "FIVE_MINUTE"): 5}, now=NOW, delete_cap=100
        )
        assert second["rows_deleted"] == 3
        assert second["series_swept"] == 1


class TestResumeValidation:
    """D4: corrupt rejected, holes stay repair work, stale ignored, unverified unwarm."""

    @pytest.mark.asyncio
    async def test_corrupt_row_rejected_valid_kept(self, async_engine):
        from app.market_stream.candle_history_store import persist_one_series

        factory = _session_factory(async_engine)
        await persist_one_series(
            factory, "BTC-USD", "FIVE_MINUTE", _series([BASE_START, BASE_START + 600]), 5
        )
        async with factory() as session:
            async with session.begin():
                await session.execute(
                    insert(StreamCandleHistory).values(
                        exchange="coinbase",
                        product_id="BTC-USD",
                        timeframe="FIVE_MINUTE",
                        start=BASE_START + 1,
                        open=Decimal("-4.0"),
                        high=Decimal("1.0"),
                        low=Decimal("2.0"),
                        close=Decimal("1.0"),
                        volume=Decimal("1.0"),
                        trade_count=1,
                        is_synthetic=False,
                        synthetic_count=0,
                        synthetic_total=0,
                    )
                )
        pipeline = _pipeline({("BTC-USD", "FIVE_MINUTE"): 5}, async_engine)
        restored = await pipeline.restore_history_windows(factory, now=_data_now(BASE_START + 600))
        assert restored == {("BTC-USD", "FIVE_MINUTE"): 2}
        assert [candle.start for candle in pipeline.store.get_history("BTC-USD", "FIVE_MINUTE")] == [
            BASE_START,
            BASE_START + 600,
        ]

    @pytest.mark.asyncio
    async def test_hole_stays_repair_work_for_exactly_the_hole(self, async_engine):
        from app.market_stream.candle_history_store import persist_one_series

        factory = _session_factory(async_engine)
        stored = [
            candle
            for candle in _series([BASE_START + 300 * index for index in range(6)])
            if candle.start != BASE_START + 600
        ]
        await persist_one_series(factory, "BTC-USD", "FIVE_MINUTE", stored, 5)
        pipeline = _pipeline({("BTC-USD", "FIVE_MINUTE"): 5}, async_engine)
        await pipeline.restore_history_windows(factory, now=_data_now(BASE_START + 1500))
        assert ("BTC-USD", "FIVE_MINUTE") in pipeline.get_warming_requirements()
        held = pipeline.store.get_history("BTC-USD", "FIVE_MINUTE")
        missing = {
            start
            for start in range(held[0].start, held[-1].start + 1, 300)
            if start not in {candle.start for candle in held}
        }
        assert missing == {BASE_START + 600}

    @pytest.mark.asyncio
    async def test_stale_store_treated_as_empty(self, async_engine):
        from app.market_stream.candle_history_store import persist_one_series

        factory = _session_factory(async_engine)
        ancient = datetime(2020, 1, 1, tzinfo=timezone.utc).timestamp()
        ancient_base = int(ancient // 300 * 300)
        await persist_one_series(
            factory, "BTC-USD", "FIVE_MINUTE",
            _series([ancient_base + 300 * index for index in range(6)]), 5,
        )
        pipeline = _pipeline({("BTC-USD", "FIVE_MINUTE"): 5}, async_engine)
        assert await pipeline.restore_history_windows(factory, now=NOW) == {}
        assert pipeline.store.get_history("BTC-USD", "FIVE_MINUTE") == ()

    @pytest.mark.asyncio
    async def test_unverified_series_not_counted_warm(self, async_engine):
        factory = _session_factory(async_engine)
        async with factory() as session:
            async with session.begin():
                await session.execute(
                    insert(StreamCandleHistory).values(
                        exchange="coinbase",
                        product_id="BTC-USD",
                        timeframe="FIVE_MINUTE",
                        start=BASE_START + 7,
                        open=Decimal("1.0"),
                        high=Decimal("1.0"),
                        low=Decimal("1.0"),
                        close=Decimal("1.0"),
                        volume=Decimal("1.0"),
                        trade_count=0,
                        is_synthetic=False,
                        synthetic_count=0,
                        synthetic_total=0,
                    )
                )
        pipeline = _pipeline({("BTC-USD", "FIVE_MINUTE"): 5}, async_engine)
        assert await pipeline.restore_history_windows(factory, now=NOW) == {}
        assert ("BTC-USD", "FIVE_MINUTE") in pipeline.get_warming_requirements()


class TestBufferPrune:
    """S2: flush prunes buffered entries whose series left requirements."""

    @pytest.mark.asyncio
    async def test_flush_prunes_dropped_series_and_counts(self, async_engine):
        from app.market_stream.candle_history_store import load_history_windows

        pipeline = _pipeline(
            {("BTC-USD", "FIVE_MINUTE"): 5, ("ETH-USD", "FIVE_MINUTE"): 5}, async_engine
        )
        assert pipeline.persist_closed_history(_series([BASE_START])) == 1
        assert pipeline.persist_closed_history(_series([BASE_START], product_id="ETH-USD")) == 1
        pipeline._requirements.pop(("ETH-USD", "FIVE_MINUTE"))
        assert await pipeline.flush_history_buffer() == 1
        assert pipeline.history_buffer_pruned == 1
        assert pipeline.history_buffer_depth() == 0
        factory = _session_factory(async_engine)
        loaded = await load_history_windows(factory, {("BTC-USD", "FIVE_MINUTE"): 5})
        assert [candle.start for candle in loaded[("BTC-USD", "FIVE_MINUTE")]] == [BASE_START]

    def test_pruned_counter_is_zero_by_default(self, async_engine):
        pipeline = _pipeline({("BTC-USD", "FIVE_MINUTE"): 5}, async_engine)
        assert pipeline.history_buffer_pruned == 0


class TestWriterSynchronousCommit:
    """C-063 lever 1: the writer transaction sets synchronous_commit off on
    PostgreSQL only (reconstructible data skips per-commit WAL fsync), and
    the setting never leaks past the commit (SET LOCAL scope)."""

    @pytest.mark.asyncio
    async def test_set_local_issued_on_writer_path_only(self, async_engine):
        from sqlalchemy import event, text

        from app.market_stream.candle_history_store import persist_one_series

        statements: list[str] = []

        def _record(conn, cursor, statement, parameters, context, executemany):
            statements.append(statement)

        event.listen(async_engine.sync_engine, "after_cursor_execute", _record)
        try:
            factory = _session_factory(async_engine)
            await persist_one_series(
                factory, "BTC-USD", "FIVE_MINUTE", _series([BASE_START]), 5
            )
        finally:
            event.remove(async_engine.sync_engine, "after_cursor_execute", _record)
        backend = async_engine.sync_engine.url.get_backend_name()
        sets = [s for s in statements if "synchronous_commit" in s]
        if backend == "postgresql":
            assert len(sets) == 1, statements
            first_insert = next(
                index
                for index, stmt in enumerate(statements)
                if stmt.lstrip().upper().startswith("INSERT")
            )
            assert statements.index(sets[0]) < first_insert
            async with async_engine.connect() as conn:
                outside = (await conn.execute(text("SHOW synchronous_commit"))).scalar()
            assert outside != "off"
        else:
            assert sets == []


def _pg_connect_kwargs():
    """psycopg2 kwargs parsed from TEST_DATABASE_URL, or None (skip).

    M1: host/port come from the URL netloc FIRST (?host=/&port= in the query
    string is an explicit override, e.g. unix-socket dirs); the old code read
    query-only and silently pointed DDL at localhost:5432. Destructive DDL is
    refused unless the database name looks like a scratch database
    (test|scratch|review|parity) or P1A_PG_DESTRUCTIVE_OK=1 is set — a helper
    that runs DROP TABLE must never resolve to an app database by default.
    """
    import re
    from urllib.parse import parse_qs, urlparse

    url = urlparse(_TEST_PG_URL)
    if "postgresql" not in (url.scheme or ""):
        return None
    query = parse_qs(url.query)
    try:
        kwargs = {
            "host": query.get("host", [url.hostname or "localhost"])[0],
            "port": int(query.get("port", [url.port or 5432])[0]),
            "dbname": (url.path or "").lstrip("/") or "postgres",
            "user": url.username or "postgres",
            "password": url.password or "",
        }
    except ValueError:
        return None
    if not re.search(r"test|scratch|review|parity", kwargs["dbname"], re.IGNORECASE):
        if os.environ.get("P1A_PG_DESTRUCTIVE_OK") != "1":
            raise RuntimeError(
                f"refusing DDL against non-scratch database {kwargs['dbname']!r}"
                " (set P1A_PG_DESTRUCTIVE_OK=1 to opt in)"
            )
    return kwargs


@_NEEDS_PG
class TestMigration108PopulatedTablePG:
    """Run migration 108 against a populated pre-108 table (scratch pg).

    Creates the OLD shape (PK without exchange), seeds rows, runs the real
    upgrade, and proves rows survive with exchange='coinbase', the new PK
    holds, and a second exchange can coexist on the same product/start.
    """

    OLD_DDL = """CREATE TABLE trading.stream_candle_history (
        product_id TEXT NOT NULL,
        timeframe TEXT NOT NULL,
        start BIGINT NOT NULL,
        open NUMERIC NOT NULL,
        high NUMERIC NOT NULL,
        low NUMERIC NOT NULL,
        close NUMERIC NOT NULL,
        volume NUMERIC NOT NULL,
        trade_count INTEGER NOT NULL DEFAULT 0,
        is_synthetic BOOLEAN NOT NULL DEFAULT FALSE,
        synthetic_count INTEGER NOT NULL DEFAULT 0,
        synthetic_total INTEGER NOT NULL DEFAULT 0,
        updated_at TIMESTAMP,
        PRIMARY KEY (product_id, timeframe, start)
    )"""

    def test_upgrade_preserves_rows_and_enforces_exchange_pk(self):
        import psycopg2

        kwargs = _pg_connect_kwargs()
        assert kwargs is not None
        conn = psycopg2.connect(**kwargs)
        conn.autocommit = True
        try:
            cursor = conn.cursor()
            # Fresh scratch databases have no schemas; the DDL below needs it.
            cursor.execute("CREATE SCHEMA IF NOT EXISTS trading")
            cursor.execute("DROP TABLE IF EXISTS trading.stream_candle_history")
            cursor.execute(self.OLD_DDL)
            cursor.execute(
                "INSERT INTO trading.stream_candle_history"
                " (product_id, timeframe, start, open, high, low, close, volume)"
                " VALUES (%s, %s, %s, 100.1, 101.2, 99.9, %s, 1.25)",
                ("BTC-USD", "FIVE_MINUTE", BASE_START, "100.5"),
            )
            cursor.execute(
                "INSERT INTO trading.stream_candle_history"
                " (product_id, timeframe, start, open, high, low, close, volume)"
                " VALUES (%s, %s, %s, 100.1, 101.2, 99.9, %s, 1.25)",
                ("BTC-USD", "FIVE_MINUTE", BASE_START + 300, "101.5"),
            )
            cursor.execute(
                "INSERT INTO trading.stream_candle_history"
                " (product_id, timeframe, start, open, high, low, close, volume)"
                " VALUES (%s, %s, %s, 100.1, 101.2, 99.9, %s, 1.25)",
                ("ETH-USD", "FIVE_MINUTE", BASE_START, "50.0"),
            )
            cursor.close()

            migration = _load_migration_108()
            migration._run_postgres(conn)

            check = conn.cursor()
            try:
                check.execute(
                    "SELECT kcu.column_name"
                    " FROM information_schema.table_constraints tc"
                    " JOIN information_schema.key_column_usage kcu"
                    " ON tc.constraint_name = kcu.constraint_name"
                    " AND tc.table_schema = kcu.table_schema"
                    " WHERE tc.table_schema = 'trading'"
                    " AND tc.table_name = 'stream_candle_history'"
                    " AND tc.constraint_type = 'PRIMARY KEY'"
                    " ORDER BY kcu.ordinal_position"
                )
                assert [row[0] for row in check.fetchall()] == list(EXPECTED_PK)
                check.execute(
                    "SELECT product_id, timeframe, start, close, exchange"
                    " FROM trading.stream_candle_history ORDER BY product_id, start"
                )
                rows = check.fetchall()
                assert [(row[0], row[1], row[2], str(row[3]), row[4]) for row in rows] == [
                    ("BTC-USD", "FIVE_MINUTE", BASE_START, "100.5", "coinbase"),
                    ("BTC-USD", "FIVE_MINUTE", BASE_START + 300, "101.5", "coinbase"),
                    ("ETH-USD", "FIVE_MINUTE", BASE_START, "50.0", "coinbase"),
                ]
                # Same product/start on a second exchange coexists (the point of 108).
                check.execute(
                    "INSERT INTO trading.stream_candle_history"
                    " (exchange, product_id, timeframe, start,"
                    " open, high, low, close, volume)"
                    " VALUES ('kraken', 'BTC-USD', 'FIVE_MINUTE', %s,"
                    " 100.1, 101.2, 99.9, 999.0, 1.25)",
                    (BASE_START,),
                )
                # Same exchange duplicates still violate the PK.
                with pytest.raises(Exception):
                    check.execute(
                        "INSERT INTO trading.stream_candle_history"
                        " (exchange, product_id, timeframe, start,"
                        " open, high, low, close, volume)"
                        " VALUES ('coinbase', 'BTC-USD', 'FIVE_MINUTE', %s,"
                        " 100.1, 101.2, 99.9, 100.5, 1.25)",
                        (BASE_START,),
                    )
                conn.rollback()
                # Idempotent second run is a no-op.
                migration._run_postgres(conn)
                check.execute("SELECT count(*) FROM trading.stream_candle_history")
                assert check.fetchone()[0] == 4
            finally:
                check.close()
        finally:
            cleanup = conn.cursor()
            cleanup.execute("DROP TABLE IF EXISTS trading.stream_candle_history")
            cleanup.close()
            conn.close()


class TestResumeBounds:
    """B1: resume never materializes unbounded hole sets (boot-DoS guard)."""

    @pytest.mark.asyncio
    async def test_poison_start_zero_row_dropped_fast(self, async_engine):
        import time

        from app.market_stream.candle_history_store import persist_one_series

        factory = _session_factory(async_engine)
        window = [BASE_START + 300 * index for index in range(20)]
        await persist_one_series(factory, "BTC-USD", "FIVE_MINUTE", _series(window), 25)
        await persist_one_series(factory, "BTC-USD", "FIVE_MINUTE", _series([0]), 25)
        pipeline = _pipeline({("BTC-USD", "FIVE_MINUTE"): 25}, async_engine)
        started = time.monotonic()
        restored = await pipeline.restore_history_windows(factory, now=_data_now(window[-1]))
        elapsed = time.monotonic() - started
        assert restored == {("BTC-USD", "FIVE_MINUTE"): 20}
        assert elapsed < 5.0
        held = [candle.start for candle in pipeline.store.get_history("BTC-USD", "FIVE_MINUTE")]
        assert held == window

    @pytest.mark.asyncio
    async def test_future_start_row_rejected(self, async_engine):
        from app.market_stream.candle_history_store import persist_one_series

        factory = _session_factory(async_engine)
        window = [BASE_START + 300 * index for index in range(6)]
        future = BASE_START + 300 * 100000
        await persist_one_series(
            factory, "BTC-USD", "FIVE_MINUTE", _series(window + [future]), 10
        )
        pipeline = _pipeline({("BTC-USD", "FIVE_MINUTE"): 10}, async_engine)
        restored = await pipeline.restore_history_windows(factory, now=_data_now(window[-1]))
        assert restored == {("BTC-USD", "FIVE_MINUTE"): 6}

    @pytest.mark.asyncio
    async def test_load_drops_ancient_and_future_rows(self, async_engine):
        from app.market_stream.candle_history_store import (
            load_history_windows,
            persist_one_series,
        )

        factory = _session_factory(async_engine)
        now = _data_now(BASE_START + 600)
        await persist_one_series(
            factory,
            "BTC-USD",
            "FIVE_MINUTE",
            _series([0, BASE_START, BASE_START + 300, BASE_START + 600, BASE_START + 300 * 100000]),
            10,
        )
        windows = await load_history_windows(
            factory, {("BTC-USD", "FIVE_MINUTE"): 10}, now=now
        )
        assert [candle.start for candle in windows[("BTC-USD", "FIVE_MINUTE")]] == [
            BASE_START,
            BASE_START + 300,
            BASE_START + 600,
        ]

    def test_find_resume_holes_refuses_unbounded_span(self):
        from app.market_stream.candle_history_store import find_resume_holes

        poisoned = _series([0, BASE_START, BASE_START + 300])
        assert find_resume_holes(poisoned, "FIVE_MINUTE", max_span=1461) is None
        assert find_resume_holes(poisoned, "FIVE_MINUTE") is not None


class TestPgConnectHelper:
    """M1: the scratch-PG helper must never point DDL at the wrong server."""

    def _module(self):
        import sys

        return sys.modules[__name__]

    def test_prefers_netloc_host_port(self, monkeypatch):
        monkeypatch.setattr(
            self._module(),
            "_TEST_PG_URL",
            "postgresql+asyncpg://u:p@127.0.0.1:55477/p1a_scratch",
        )
        kwargs = _pg_connect_kwargs()
        assert kwargs["host"] == "127.0.0.1"
        assert kwargs["port"] == 55477

    def test_query_host_port_overrides_netloc(self, monkeypatch):
        monkeypatch.setattr(
            self._module(),
            "_TEST_PG_URL",
            "postgresql+asyncpg://u:p@127.0.0.1:55477/p1a_scratch?host=/tmp&port=55497",
        )
        kwargs = _pg_connect_kwargs()
        assert kwargs["host"] == "/tmp"
        assert kwargs["port"] == 55497

    def test_refuses_non_scratch_database(self, monkeypatch):
        monkeypatch.setattr(
            self._module(),
            "_TEST_PG_URL",
            "postgresql+asyncpg://u:p@localhost:5432/tradingdb",
        )
        with pytest.raises(RuntimeError):
            _pg_connect_kwargs()

    def test_opt_in_env_allows_any_database(self, monkeypatch):
        monkeypatch.setattr(
            self._module(),
            "_TEST_PG_URL",
            "postgresql+asyncpg://u:p@localhost:5432/tradingdb",
        )
        monkeypatch.setenv("P1A_PG_DESTRUCTIVE_OK", "1")
        assert _pg_connect_kwargs()["dbname"] == "tradingdb"


class TestSweepTotalCaps:
    """M2: the sweep is bounded per SWEEP, not just per series."""

    @pytest.mark.asyncio
    async def test_sweep_stops_at_total_caps_and_reports_truncation(self, async_engine):
        from app.market_stream.candle_history_store import persist_one_series, sweep_dropped_series

        factory = _session_factory(async_engine)
        old = (NOW - timedelta(days=8)).replace(tzinfo=None)
        for product in ("AAA-USD", "BBB-USD", "CCC-USD"):
            await persist_one_series(
                factory, product, "FIVE_MINUTE",
                _series([BASE_START + 300 * index for index in range(10)], product_id=product),
                100,
            )
        async with factory() as session:
            async with session.begin():
                await session.execute(update(StreamCandleHistory).values(updated_at=old))
        requirements = {("ETH-USD", "FIVE_MINUTE"): 5}
        first = await sweep_dropped_series(factory, requirements, now=NOW, max_rows=15)
        assert first["rows_deleted"] == 15
        assert first["truncated"] is True
        second = await sweep_dropped_series(factory, requirements, now=NOW, max_rows=1000)
        assert second["rows_deleted"] == 15
        assert second["truncated"] is False

    @pytest.mark.asyncio
    async def test_sweep_respects_series_cap(self, async_engine):
        from app.market_stream.candle_history_store import persist_one_series, sweep_dropped_series

        factory = _session_factory(async_engine)
        old = (NOW - timedelta(days=8)).replace(tzinfo=None)
        for product in ("AAA-USD", "BBB-USD"):
            await persist_one_series(
                factory, product, "FIVE_MINUTE",
                _series([BASE_START + 300 * index for index in range(4)], product_id=product),
                100,
            )
        async with factory() as session:
            async with session.begin():
                await session.execute(update(StreamCandleHistory).values(updated_at=old))
        result = await sweep_dropped_series(
            factory, {("ETH-USD", "FIVE_MINUTE"): 5}, now=NOW, max_series=1
        )
        assert result["series_swept"] == 1
        assert result["truncated"] is True
