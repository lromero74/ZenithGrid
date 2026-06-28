"""
Add (bot_id, product_id, timestamp) compound indexes to the decision-log tables.

The unified decision-logs endpoint filters both ai_bot_logs and indicator_logs by
bot_id + product_id + timestamp. product_id had no index, so high-volume bots
scanned all of their rows. Idempotent (CREATE INDEX IF NOT EXISTS).
"""

from migrations.db_utils import get_migration_connection, is_postgres


def run():
    print("Migration 096: Adding decision-log compound indexes...")
    conn = get_migration_connection()

    if not is_postgres():
        # Dev/SQLite: indexes come from the model via create_all; nothing to do.
        print("  Non-Postgres — handled by create_all; skipping.")
        conn.close()
        print("Migration 096 complete")
        return

    cursor = conn.cursor()
    indexes = [
        ("ix_ai_bot_logs_bot_product_ts", "system.ai_bot_logs"),
        ("ix_indicator_logs_bot_product_ts", "system.indicator_logs"),
    ]
    for name, table in indexes:
        cursor.execute(
            f'CREATE INDEX IF NOT EXISTS {name} ON {table} (bot_id, product_id, "timestamp")'
        )
        print(f"  Ensured index {name} on {table}")
    conn.commit()
    cursor.close()
    conn.close()
    print("Migration 096 complete")


if __name__ == "__main__":
    run()
