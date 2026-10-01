"""
Migration 107: Add dynamic-ceiling columns to trading.bots.

Stores the UNCLAMPED trailing-peak value (soft_ceiling_dynamic_max) and the
restart-proof 24h downward-cooldown timestamp (dynamic_ceiling_recomputed_at).
Nullable — NULL means disabled or not yet computed. Idempotent via safe_add_column.
"""

from migrations.db_utils import get_migration_connection, is_postgres, safe_add_column


def run():
    conn = get_migration_connection()
    try:
        if is_postgres():
            safe_add_column(conn, "trading.bots", "soft_ceiling_dynamic_max INTEGER")
            safe_add_column(conn, "trading.bots", "dynamic_ceiling_recomputed_at TIMESTAMP NULL")
        else:
            safe_add_column(conn, "bots", "soft_ceiling_dynamic_max INTEGER")
            safe_add_column(conn, "bots", "dynamic_ceiling_recomputed_at TIMESTAMP NULL")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    run()
