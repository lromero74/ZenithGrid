"""
Migration 109: Dynamic max allocation throttle per rebalancer group.

Adds max_floor_pct, dynamic_max_enabled, dynamic_max_suggest_only to
trading.bot_rebalancer_groups (SQLite: bot_rebalancer_groups).
Idempotent via safe_add_column. Existing rows are backfilled to today's
behavior: floor = ceiling (max_total_pct), disabled, suggest-only on.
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
            safe_add_column(conn, table, "max_floor_pct FLOAT NULL")
            safe_add_column(conn, table, "dynamic_max_enabled BOOLEAN NOT NULL DEFAULT FALSE")
            safe_add_column(conn, table, "dynamic_max_suggest_only BOOLEAN NOT NULL DEFAULT TRUE")
            cur.execute(f"UPDATE {table} SET max_floor_pct = max_total_pct WHERE max_floor_pct IS NULL")
        else:
            table = "bot_rebalancer_groups"
            safe_add_column(conn, table, "max_floor_pct FLOAT NULL")
            safe_add_column(conn, table, "dynamic_max_enabled BOOLEAN NOT NULL DEFAULT 0")
            safe_add_column(conn, table, "dynamic_max_suggest_only BOOLEAN NOT NULL DEFAULT 1")
            cur.execute(f"UPDATE {table} SET max_floor_pct = max_total_pct WHERE max_floor_pct IS NULL")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


if __name__ == "__main__":
    run()
