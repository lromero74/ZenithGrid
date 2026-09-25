"""
Migration 106: Adaptive intensity per rebalancer group.

Adds adaptive_intensity to trading.bot_rebalancer_groups (SQLite: bot_rebalancer_groups).
Idempotent via safe_add_column. Default 'medium' preserves current behavior.
"""

from migrations.db_utils import get_migration_connection, is_postgres, safe_add_column

_COLUMN_DDL = "adaptive_intensity VARCHAR(10) NOT NULL DEFAULT 'medium'"


def run():
    conn = get_migration_connection()
    try:
        table = "trading.bot_rebalancer_groups" if is_postgres() else "bot_rebalancer_groups"
        safe_add_column(conn, table, _COLUMN_DDL)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    run()
