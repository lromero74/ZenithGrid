"""Add nullable link_group_id columns to reporting goals, expense items, and schedules."""

from migrations.db_utils import get_migration_connection, is_postgres, safe_add_column

TABLES = ["report_goals", "expense_items", "report_schedules"]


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
    print("Migration 115: Adding link_group_id columns to reporting tables...")
    conn = get_migration_connection()
    added = 0
    for table in TABLES:
        if safe_add_column(conn, table, "link_group_id VARCHAR(64) NULL"):
            added += 1
        _ensure_index(conn, table)
    conn.close()
    print(f"Migration 115 complete: {added} columns added")


if __name__ == "__main__":
    run()
