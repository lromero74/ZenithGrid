"""
Migration 104: Adaptive bot-budget rebalancer toggle.

Adds adaptive_enabled to trading.bot_rebalancer_groups (SQLite: bot_rebalancer_groups).
Idempotent via safe_add_column. Default FALSE preserves current behavior.
"""

from migrations.db_utils import get_migration_connection, is_postgres, safe_add_column


def run():
    conn = get_migration_connection()
    try:
        if is_postgres():
            safe_add_column(conn, "trading.bot_rebalancer_groups", "adaptive_enabled BOOLEAN NOT NULL DEFAULT FALSE")
        else:
            safe_add_column(conn, "bot_rebalancer_groups", "adaptive_enabled BOOLEAN NOT NULL DEFAULT 0")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    run()
