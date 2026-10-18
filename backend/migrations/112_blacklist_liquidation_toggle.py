"""
Migration 112: Per-account toggle to auto-liquidate blacklisted-coin positions.

Adds accounts.auto_liquidate_blacklisted BOOLEAN DEFAULT FALSE (account-level,
not exchange-level: the blacklist verdict covers any coin). Idempotent via
safe_add_column; existing accounts stay OFF.
"""

from migrations.db_utils import get_migration_connection, safe_add_column


def run():
    conn = get_migration_connection()
    try:
        safe_add_column(conn, "accounts", "auto_liquidate_blacklisted BOOLEAN NOT NULL DEFAULT FALSE")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    run()
    print("Migration 112 complete: accounts.auto_liquidate_blacklisted added.")
