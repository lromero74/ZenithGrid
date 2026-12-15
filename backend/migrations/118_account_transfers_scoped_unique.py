"""
Migration 118: scope account_transfers dedup to one row per account.

The sync service deduplicates Coinbase transactions by external_id. The old
schema enforced external_id as globally UNIQUE, so when two accounts synced
overlapping Coinbase transactions (re-added account, same key on two
accounts, shared key across users) the second account's sync matched the
other account's row and rewrote it in place — while the syncing account got
no row at all. The sync lookup is now scoped by account_id, so the unique
scope must match: UNIQUE (account_id, external_id).

Postgres (production): drop the old single-column unique constraint on
external_id (whatever its auto-name is) and add the composite constraint.
SQLite (dev databases): rebuild the table, since SQLite cannot drop a
constraint in place; fresh installs build the new shape from the SQLAlchemy
models via create_all and skip this migration.

Idempotent: re-runs are no-ops once the composite constraint exists.
Aborts loudly (no partial write) if per-account duplicates already exist —
the old code made those impossible, so any hit is a data issue to inspect.

NEVER RUN HERE: this file is deployed through update.py's ledger.
"""

from migrations.db_utils import get_migration_connection, is_postgres

TABLE_PG = "reporting.account_transfers"
TABLE_SQLITE = "account_transfers"
NEW_CONSTRAINT = "uq_account_transfers_account_external"

_PG_UNIQUE_ON_COLUMNS = """
    SELECT tc.constraint_name
    FROM information_schema.table_constraints tc
    JOIN information_schema.key_column_usage kcu
      ON tc.constraint_name = kcu.constraint_name
     AND tc.table_schema = kcu.table_schema
    WHERE tc.table_schema = 'reporting'
      AND tc.table_name = 'account_transfers'
      AND tc.constraint_type = 'UNIQUE'
    GROUP BY tc.constraint_name
    HAVING array_agg(kcu.column_name::text ORDER BY kcu.ordinal_position) = %s::text[]
"""

_PG_DUPE_CHECK = """
    SELECT account_id, external_id, COUNT(*)
    FROM reporting.account_transfers
    WHERE external_id IS NOT NULL
    GROUP BY account_id, external_id
    HAVING COUNT(*) > 1
    LIMIT 5
"""

_SQLITE_DUPE_CHECK = """
    SELECT account_id, external_id, COUNT(*)
    FROM account_transfers
    WHERE external_id IS NOT NULL
    GROUP BY account_id, external_id
    HAVING COUNT(*) > 1
    LIMIT 5
"""


def _pg_unique_on(conn, columns):
    cursor = conn.cursor()
    try:
        cursor.execute(_PG_UNIQUE_ON_COLUMNS, (list(columns),))
        return [row[0] for row in cursor.fetchall()]
    finally:
        cursor.close()


def _run_postgres(conn) -> None:
    cursor = conn.cursor()
    try:
        cursor.execute(
            "SELECT to_regclass(%s)", (TABLE_PG,),
        )
        if cursor.fetchone()[0] is None:
            print(f"Skipping: {TABLE_PG} does not exist (fresh installs use create_all)")
            return
    finally:
        cursor.close()

    if _pg_unique_on(conn, ["account_id", "external_id"]):
        print(f"Already applied: composite unique {NEW_CONSTRAINT} exists")
        return

    cursor = conn.cursor()
    try:
        cursor.execute(_PG_DUPE_CHECK)
        dupes = cursor.fetchall()
    finally:
        cursor.close()
    if dupes:
        raise RuntimeError(
            "migration 118 refused: per-account duplicate external_ids exist: "
            + ", ".join(f"account={a} external_id={e} x{n}" for a, e, n in dupes)
        )

    cursor = conn.cursor()
    try:
        for name in _pg_unique_on(conn, ["external_id"]):
            cursor.execute(f'ALTER TABLE {TABLE_PG} DROP CONSTRAINT IF EXISTS "{name}"')
            print(f"Dropped old single-column unique constraint: {name}")
        cursor.execute(
            f"ALTER TABLE {TABLE_PG} ADD CONSTRAINT {NEW_CONSTRAINT} "
            "UNIQUE (account_id, external_id)"
        )
    finally:
        cursor.close()
    conn.commit()
    if not _pg_unique_on(conn, ["account_id", "external_id"]):
        raise RuntimeError("migration 118 did not create the composite unique constraint")
    print(f"Applied: {TABLE_PG} is now UNIQUE (account_id, external_id)")


def _sqlite_table_sql(conn):
    cursor = conn.cursor()
    try:
        cursor.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = %s"
            % ("'" + TABLE_SQLITE + "'",),
        )
        row = cursor.fetchone()
    finally:
        cursor.close()
    return row[0] if row else None


def _sqlite_indexes(conn):
    cursor = conn.cursor()
    try:
        cursor.execute(
            "SELECT name, sql FROM sqlite_master "
            "WHERE type = 'index' AND tbl_name = '" + TABLE_SQLITE + "' "
            "AND sql IS NOT NULL"
        )
        return cursor.fetchall()
    finally:
        cursor.close()


def _sqlite_fk_clauses(conn):
    """Table-level FOREIGN KEY clauses of the current table, to re-emit on rebuild.

    PRAGMA table_info (used to rebuild the column list) does not report
    foreign keys, so without this the rebuild would silently drop the
    ON DELETE CASCADE clauses the app relies on (PRAGMA foreign_keys = ON
    in app/database.py). Grouped by FK id so multi-column keys stay ordered.
    """
    cursor = conn.cursor()
    try:
        cursor.execute(f"PRAGMA foreign_key_list({TABLE_SQLITE})")
        rows = cursor.fetchall()  # id, seq, table, from, to, on_update, on_delete, match
    finally:
        cursor.close()
    by_id = {}
    for _id, seq, table, fro, to, on_update, on_delete, _match in rows:
        by_id.setdefault(_id, []).append((seq, table, fro, to, on_update, on_delete))
    clauses = []
    for _id in sorted(by_id):
        parts = sorted(by_id[_id])
        table = parts[0][1]
        cols = ", ".join('"%s"' % p[2] for p in parts)
        ref_cols = ", ".join('"%s"' % (p[3] or p[2]) for p in parts)
        clause = 'FOREIGN KEY (%s) REFERENCES "%s" (%s)' % (cols, table, ref_cols)
        if parts[0][5] and parts[0][5].upper() != "NO ACTION":
            clause += " ON DELETE %s" % parts[0][5]
        if parts[0][4] and parts[0][4].upper() != "NO ACTION":
            clause += " ON UPDATE %s" % parts[0][4]
        clauses.append(clause)
    return clauses


def _run_sqlite(conn) -> None:
    if _sqlite_table_sql(conn) is None:
        print(f"Skipping: {TABLE_SQLITE} does not exist (fresh installs use create_all)")
        return
    cursor = conn.cursor()
    try:
        cursor.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = '"
            + NEW_CONSTRAINT + "'"
        )
        if cursor.fetchone():
            print(f"Already applied: unique index {NEW_CONSTRAINT} exists")
            return
        cursor.execute(_SQLITE_DUPE_CHECK)
        dupes = cursor.fetchall()
    finally:
        cursor.close()
    if dupes:
        raise RuntimeError(
            "migration 118 refused: per-account duplicate external_ids exist: "
            + ", ".join(f"account={a} external_id={e} x{n}" for a, e, n in dupes)
        )

    cursor = conn.cursor()
    try:
        cursor.execute(f"PRAGMA table_info({TABLE_SQLITE})")
        info = cursor.fetchall()  # cid, name, type, notnull, dflt_value, pk
    finally:
        cursor.close()
    if not info:
        raise RuntimeError("migration 118: PRAGMA table_info returned no columns")

    old_sql = _sqlite_table_sql(conn) or ""
    col_defs = []
    col_names = []
    for _cid, name, ctype, notnull, dflt, pk in info:
        col_names.append('"%s"' % name)
        if pk and ctype.upper() == "INTEGER":
            auto = " AUTOINCREMENT" if "AUTOINCREMENT" in old_sql.upper() else ""
            col_defs.append('"%s" INTEGER PRIMARY KEY%s' % (name, auto))
            continue
        parts = ['"%s"' % name, ctype or "TEXT"]
        if notnull:
            parts.append("NOT NULL")
        if dflt is not None:
            parts.append("DEFAULT %s" % dflt)
        col_defs.append(" ".join(parts))
    # Rebuilding from PRAGMA drops the old inline UNIQUE on external_id
    # (PRAGMA does not report uniqueness); the composite takes its place.
    # Re-emit foreign keys too — PRAGMA table_info omits them (see
    # _sqlite_fk_clauses), and the app enforces them (foreign_keys = ON).
    col_defs.extend(_sqlite_fk_clauses(conn))
    col_defs.append("UNIQUE (account_id, external_id)")

    indexes = _sqlite_indexes(conn)
    new_table = TABLE_SQLITE + "_mig118_new"
    cols = ", ".join(col_names)
    cursor = conn.cursor()
    try:
        cursor.execute(f"CREATE TABLE {new_table} (\n    " + ",\n    ".join(col_defs) + "\n)")
        cursor.execute(f"INSERT INTO {new_table} ({cols}) SELECT {cols} FROM {TABLE_SQLITE}")
        cursor.execute(f"DROP TABLE {TABLE_SQLITE}")
        cursor.execute(f"ALTER TABLE {new_table} RENAME TO {TABLE_SQLITE}")
        for _name, sql in indexes:
            cursor.execute(sql)
        cursor.execute(
            f"CREATE UNIQUE INDEX IF NOT EXISTS {NEW_CONSTRAINT} "
            f"ON {TABLE_SQLITE} (account_id, external_id)"
        )
    finally:
        cursor.close()
    conn.commit()
    print(f"Applied (SQLite rebuild): {TABLE_SQLITE} is now UNIQUE (account_id, external_id)")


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
