"""
Create the system.alert_rules table for configurable risk alerts.

Idempotent (CREATE TABLE IF NOT EXISTS). On dev/SQLite the table comes from the
model via create_all, so this only runs the DDL on Postgres.
"""

from migrations.db_utils import get_migration_connection, is_postgres


def run():
    print("Migration 097: Creating system.alert_rules...")
    conn = get_migration_connection()

    if not is_postgres():
        print("  Non-Postgres — handled by create_all; skipping.")
        conn.close()
        print("Migration 097 complete")
        return

    cursor = conn.cursor()
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS system.alert_rules (
            id SERIAL PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
            account_id INTEGER REFERENCES trading.accounts(id) ON DELETE CASCADE,
            rule_type VARCHAR NOT NULL,
            threshold DOUBLE PRECISION NOT NULL,
            enabled BOOLEAN NOT NULL DEFAULT TRUE,
            cooldown_minutes INTEGER NOT NULL DEFAULT 360,
            notify_email BOOLEAN NOT NULL DEFAULT FALSE,
            last_triggered_at TIMESTAMP,
            created_at TIMESTAMP
        )
        """
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS ix_alert_rules_user_id ON system.alert_rules (user_id)"
    )
    conn.commit()
    cursor.close()
    conn.close()
    print("  Created table system.alert_rules")
    print("Migration 097 complete")


if __name__ == "__main__":
    run()
