"""
Migration 108: scope trading.stream_candle_history to one row per exchange (C-058).

ALTERs the table IN PLACE (no table-switch flag): adds a NOT NULL
``exchange`` column defaulting to 'coinbase' (metadata-only on PG>=11, so no
rewrite), then swaps the primary key from (product_id, timeframe, start) to
(exchange, product_id, timeframe, start) by building the unique index FIRST
and adopting it with ADD CONSTRAINT ... USING INDEX. The DROP of the old PK
and the ADD of the new one happen in ONE transaction, so readers never see a
table without a primary key. Secondary indexes are dropped: the only index
left is the PK. Idempotent: the current PK columns are checked first and a
second run is a no-op. SQLite branch rebuilds the table for dev databases
(SQLite cannot swap a PK in place); fresh installs build the new shape from
the SQLAlchemy models via create_all and skip this migration.

NEVER RUN HERE: this file is deployed through update.py's ledger. The reverse
lives in 108_stream_candle_history_exchange.DOWN.sql (documented, never run,
valid only while a single exchange exists).
"""

from migrations.db_utils import get_migration_connection, is_postgres, safe_add_column

TABLE_PG = "trading.stream_candle_history"
TABLE_SQLITE = "stream_candle_history"

OLD_PK = ("product_id", "timeframe", "start")
NEW_PK = ("exchange", "product_id", "timeframe", "start")

OLD_PK_CONSTRAINT = "stream_candle_history_pkey"
NEW_INDEX = "stream_candle_history_exchange_pkey"

PG_UPGRADE_SQL = """BEGIN;
ALTER TABLE trading.stream_candle_history ADD COLUMN IF NOT EXISTS exchange text NOT NULL DEFAULT 'coinbase';
CREATE UNIQUE INDEX IF NOT EXISTS stream_candle_history_exchange_pkey
    ON trading.stream_candle_history (exchange, product_id, timeframe, start);
ALTER TABLE trading.stream_candle_history DROP CONSTRAINT IF EXISTS stream_candle_history_pkey;
ALTER TABLE trading.stream_candle_history
    ADD CONSTRAINT stream_candle_history_pkey PRIMARY KEY USING INDEX stream_candle_history_exchange_pkey;
DROP INDEX IF EXISTS trading.ix_stream_candle_history_series_start;
DROP INDEX IF EXISTS trading.ix_stream_candle_history_updated_at;
DROP INDEX IF EXISTS trading.ix_trading_stream_candle_history_updated_at;  -- legacy schema-prefixed auto-name (C-083)
COMMIT;"""

SQLITE_UPGRADE_STATEMENTS = [
    "ALTER TABLE stream_candle_history ADD COLUMN exchange TEXT NOT NULL DEFAULT 'coinbase'",
]

_SQLITE_REBUILD_DDL = """CREATE TABLE stream_candle_history_new (
    exchange TEXT NOT NULL DEFAULT 'coinbase',
    product_id TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    start INTEGER NOT NULL,
    open NUMERIC NOT NULL,
    high NUMERIC NOT NULL,
    low NUMERIC NOT NULL,
    close NUMERIC NOT NULL,
    volume NUMERIC NOT NULL,
    trade_count INTEGER NOT NULL DEFAULT 0,
    is_synthetic INTEGER NOT NULL DEFAULT 0,
    synthetic_count INTEGER NOT NULL DEFAULT 0,
    synthetic_total INTEGER NOT NULL DEFAULT 0,
    updated_at TIMESTAMP,
    PRIMARY KEY (exchange, product_id, timeframe, start)
)"""

_SQLITE_COPY_COLUMNS = (
    "exchange, product_id, timeframe, start, open, high, low, close, volume,"
    " trade_count, is_synthetic, synthetic_count, synthetic_total, updated_at"
)


def needs_upgrade(pk_columns) -> bool:
    """True unless the primary key already covers (exchange, product_id, timeframe, start)."""
    return tuple(pk_columns) != NEW_PK


def _pg_pk_name_and_columns(conn):
    cursor = conn.cursor()
    try:
        cursor.execute(
            "SELECT tc.constraint_name, kcu.column_name"
            " FROM information_schema.table_constraints tc"
            " JOIN information_schema.key_column_usage kcu"
            " ON tc.constraint_name = kcu.constraint_name"
            " AND tc.table_schema = kcu.table_schema"
            " WHERE tc.table_schema = 'trading'"
            " AND tc.table_name = 'stream_candle_history'"
            " AND tc.constraint_type = 'PRIMARY KEY'"
            " ORDER BY kcu.ordinal_position"
        )
        rows = cursor.fetchall()
    finally:
        cursor.close()
    if not rows:
        return None, []
    return rows[0][0], [row[1] for row in rows]


def _sqlite_pk_columns(conn):
    cursor = conn.cursor()
    try:
        cursor.execute(f"PRAGMA table_info({TABLE_SQLITE})")
        info = cursor.fetchall()
    finally:
        cursor.close()
    if not info:
        return None
    return [row[1] for row in sorted(info, key=lambda row: row[5]) if row[5] > 0]


def _run_postgres(conn) -> None:
    _, pk_columns = _pg_pk_name_and_columns(conn)
    if not pk_columns:
        print("Skipping: trading.stream_candle_history does not exist (fresh installs use create_all)")
        return
    if not needs_upgrade(pk_columns):
        print(f"Already applied: PK is already {', '.join(NEW_PK)}")
        return
    cursor = conn.cursor()
    try:
        cursor.execute(PG_UPGRADE_SQL)
    finally:
        cursor.close()
    conn.commit()
    _, swapped = _pg_pk_name_and_columns(conn)
    if needs_upgrade(swapped):
        raise RuntimeError(f"migration 108 did not swap the PK (still {swapped})")
    print(f"Applied: PK is now ({', '.join(NEW_PK)})")


def _run_sqlite(conn) -> None:
    pk_columns = _sqlite_pk_columns(conn)
    if pk_columns is None:
        print("Skipping: stream_candle_history does not exist (fresh installs use create_all)")
        return
    safe_add_column(conn, TABLE_SQLITE, "exchange TEXT NOT NULL DEFAULT 'coinbase'")
    if not needs_upgrade(_sqlite_pk_columns(conn)):
        print(f"Already applied: PK is already {', '.join(NEW_PK)}")
        return
    cursor = conn.cursor()
    try:
        cursor.execute(_SQLITE_REBUILD_DDL)
        cursor.execute(
            f"INSERT INTO stream_candle_history_new ({_SQLITE_COPY_COLUMNS})"
            f" SELECT {_SQLITE_COPY_COLUMNS} FROM {TABLE_SQLITE}"
        )
        cursor.execute(f"DROP TABLE {TABLE_SQLITE}")
        cursor.execute(f"ALTER TABLE stream_candle_history_new RENAME TO {TABLE_SQLITE}")
    finally:
        cursor.close()
    conn.commit()
    if needs_upgrade(_sqlite_pk_columns(conn)):
        raise RuntimeError("migration 108 did not swap the PK on SQLite")
    print(f"Applied (SQLite rebuild): PK is now ({', '.join(NEW_PK)})")


def run():
    conn = get_migration_connection()
    try:
        if is_postgres():
            _run_postgres(conn)
        else:
            _run_sqlite(conn)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    run()
