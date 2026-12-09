"""Add nullable link_group_id to the bots table for manual cross-account sync."""

from migrations.db_utils import get_migration_connection, is_postgres, safe_add_column


def _ensure_index(conn, table: str) -> None:
    idx_name = f"ix_{table}_link_group_id"
    cursor = conn.cursor()
    try:
        cursor.execute(f"CREATE INDEX IF NOT EXISTS {idx_name} ON {table} (link_group_id)")
        conn.commit()
    except Exception:
        conn.rollback()
        if not is_postgres():
            raise
    finally:
        cursor.close()


def run():
    print("Migration 116: Adding link_group_id column to bots table...")
    conn = get_migration_connection()
    safe_add_column(conn, "bots", "link_group_id VARCHAR(64) NULL")
    _ensure_index(conn, "bots")
    conn.close()
    print("Migration 116 complete")


if __name__ == "__main__":
    run()
