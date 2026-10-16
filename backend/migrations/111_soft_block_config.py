"""
Migration 111: soft_block_config — per-account soft-block-losers switch.

Creates trading.soft_block_config (SQLite: soft_block_config) with one row
per account (account_id PRIMARY KEY): enabled flag + bottom-N count.
Idempotent via CREATE TABLE IF NOT EXISTS.
"""

from migrations.db_utils import get_migration_connection, is_postgres


def run():
    print("Migration 111: Creating soft_block_config table...")
    conn = get_migration_connection()
    cur = conn.cursor()

    try:
        if is_postgres():
            _run_postgres(cur)
        else:
            _run_sqlite(cur)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()

    print("Migration 111 complete")


def _run_postgres(cur):
    cur.execute("""
        CREATE TABLE IF NOT EXISTS trading.soft_block_config (
            account_id          INTEGER PRIMARY KEY
                REFERENCES trading.accounts(id) ON DELETE CASCADE,
            enabled             BOOLEAN NOT NULL DEFAULT FALSE,
            n                   INTEGER NOT NULL DEFAULT 0,
            updated_at          TIMESTAMP NOT NULL DEFAULT NOW()
        )
    """)

    # Grant privileges to app role (pattern from migration 080)
    app_role = "zenithgrid_app"
    cur.execute(
        f"GRANT SELECT, INSERT, UPDATE, DELETE "
        f"ON trading.soft_block_config TO {app_role}"
    )


def _run_sqlite(cur):
    """SQLite — flat namespace."""
    cur.execute("""
        CREATE TABLE IF NOT EXISTS soft_block_config (
            account_id          INTEGER PRIMARY KEY,
            enabled             BOOLEAN NOT NULL DEFAULT 0,
            n                   INTEGER NOT NULL DEFAULT 0,
            updated_at          TIMESTAMP
        )
    """)


if __name__ == "__main__":
    run()
