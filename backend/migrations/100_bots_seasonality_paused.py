"""Add seasonality_paused flag so mode flips can re-enable only auto-paused bots."""

from migrations.db_utils import get_migration_connection, is_postgres, safe_add_column


def run():
    conn = get_migration_connection()
    try:
        prefix = "trading." if is_postgres() else ""
        if is_postgres():
            added = safe_add_column(
                conn,
                f"{prefix}bots",
                "seasonality_paused BOOLEAN NOT NULL DEFAULT FALSE",
            )
        else:
            added = safe_add_column(
                conn,
                f"{prefix}bots",
                "seasonality_paused BOOLEAN NOT NULL DEFAULT 0",
            )
        if not added:
            print("Already applied: seasonality_paused")
    finally:
        conn.close()


if __name__ == "__main__":
    run()
