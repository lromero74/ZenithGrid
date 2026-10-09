"""
Migration 110: Persisted dynamic-max pass status per rebalancer group.

Adds dm_effective_max_pct, dm_stress, dm_calm_streak, dm_state,
dm_computed_at to trading.bot_rebalancer_groups (SQLite:
bot_rebalancer_groups). Idempotent via safe_add_column. All NULLABLE with
no backfill: NULL on all five means the pass never computed a status, and
web GETs fall back to cold defaults in that case.
"""

from migrations.db_utils import get_migration_connection, is_postgres, safe_add_column


def run():
    # DBAPI shape: psycopg2 connections have no .execute (sqlite3-ism that
    # broke the v3.62.0 prod run); all statements go through a cursor, the
    # same pattern as migration 070.
    conn = get_migration_connection()
    cur = conn.cursor()
    try:
        if is_postgres():
            table = "trading.bot_rebalancer_groups"
        else:
            table = "bot_rebalancer_groups"
        safe_add_column(conn, table, "dm_effective_max_pct FLOAT NULL")
        safe_add_column(conn, table, "dm_stress FLOAT NULL")
        safe_add_column(conn, table, "dm_calm_streak INTEGER NULL")
        safe_add_column(conn, table, "dm_state VARCHAR(10) NULL")
        safe_add_column(conn, table, "dm_computed_at TIMESTAMP NULL")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


if __name__ == "__main__":
    run()
