"""
Migration 105: Exchange scope for blacklisted_coins.

Adds exchange (nullable VARCHAR) to trading.blacklisted_coins
(SQLite: blacklisted_coins). NULL = applies to every exchange, which
preserves current behavior for all existing rows (human bans and legacy
machine rows). The delist classifier stamps exchange='coinbase' on rows it
touches, converting them to scoped rows on its next run.
Idempotent via safe_add_column.
"""

from migrations.db_utils import get_migration_connection, is_postgres, safe_add_column


def run():
    conn = get_migration_connection()
    try:
        if is_postgres():
            safe_add_column(conn, "trading.blacklisted_coins", "exchange VARCHAR(20)")
        else:
            safe_add_column(conn, "blacklisted_coins", "exchange VARCHAR(20)")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    run()
