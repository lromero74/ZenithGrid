"""
Migration 120: account_value_snapshots becomes append-only (snapshot vintages).

Phase 0 of the trade-hold build: captures used to UPDATE the day's
AccountValueSnapshot row in place, destroying the morning vintage (the S7
Friday-again defect). Captures now always INSERT, and readers resolve a date
to its latest-created row. The schema change that makes that possible:

  * DROP the unique constraint on (account_id, snapshot_date)
    (model name: uq_account_snapshot_date) — whatever its live name is.
  * ADD a plain (non-unique) index on (account_id, snapshot_date) so
    latest-vintage lookups stay indexed: ix_account_snapshot_account_date.

PostgreSQL (production, table reporting.account_value_snapshots): drop the
unique constraint found via information_schema on exactly those columns,
then CREATE INDEX IF NOT EXISTS.

SQLite (dev): no-op. SQLite cannot drop a table constraint in place, and
fresh SQLite installs build the new shape from the SQLAlchemy models via
create_all (the model no longer declares the unique constraint). Existing
dev databases keep the old constraint until recreated — acceptable for the
dev default; production is PostgreSQL.

Idempotent: re-runs are no-ops once no unique constraint on
(account_id, snapshot_date) remains and the index exists.

NEVER RUN HERE: this file is deployed through update.py's ledger.
"""

from migrations.db_utils import get_migration_connection, is_postgres

TABLE_PG = "reporting.account_value_snapshots"
INDEX_NAME = "ix_account_snapshot_account_date"

_PG_UNIQUE_ON_COLUMNS = """
    SELECT tc.constraint_name
    FROM information_schema.table_constraints tc
    JOIN information_schema.key_column_usage kcu
      ON tc.constraint_name = kcu.constraint_name
     AND tc.table_schema = kcu.table_schema
    WHERE tc.table_schema = 'reporting'
      AND tc.table_name = 'account_value_snapshots'
      AND tc.constraint_type = 'UNIQUE'
    GROUP BY tc.constraint_name
    HAVING array_agg(kcu.column_name::text ORDER BY kcu.ordinal_position) = %s::text[]
"""


def _pg_unique_on_snapshot_date(conn):
    cursor = conn.cursor()
    try:
        cursor.execute(_PG_UNIQUE_ON_COLUMNS, (["account_id", "snapshot_date"],))
        return [row[0] for row in cursor.fetchall()]
    finally:
        cursor.close()


def _run_postgres(conn) -> None:
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT to_regclass(%s)", (TABLE_PG,))
        if cursor.fetchone()[0] is None:
            print(f"Skipping: {TABLE_PG} does not exist (fresh installs use create_all)")
            return
    finally:
        cursor.close()

    cursor = conn.cursor()
    try:
        for name in _pg_unique_on_snapshot_date(conn):
            cursor.execute(f'ALTER TABLE {TABLE_PG} DROP CONSTRAINT IF EXISTS "{name}"')
            print(f"Dropped unique constraint on (account_id, snapshot_date): {name}")
        cursor.execute(
            f"CREATE INDEX IF NOT EXISTS {INDEX_NAME} "
            f"ON {TABLE_PG} (account_id, snapshot_date)"
        )
    finally:
        cursor.close()
    conn.commit()

    if _pg_unique_on_snapshot_date(conn):
        raise RuntimeError("migration 120 did not drop the (account_id, snapshot_date) unique constraint")
    print(f"Applied: {TABLE_PG} is append-only; index {INDEX_NAME} present")


def run():
    if not is_postgres():
        print(
            "Migration 120: SQLite detected — no-op "
            "(fresh installs get the append-only shape from create_all)."
        )
        return
    conn = get_migration_connection()
    try:
        _run_postgres(conn)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    run()
