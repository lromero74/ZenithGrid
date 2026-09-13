"""
Add source-engine and candle timing metadata to indicator_logs.

These fields let the UI distinguish log insert time from the candle close and
show end-to-end evaluation latency for stream and REST evaluations.
"""

from migrations.db_utils import get_migration_connection, safe_add_column


def run():
    print("Migration 102: Adding indicator log timing fields...")
    conn = get_migration_connection()
    try:
        safe_add_column(conn, "indicator_logs", "evaluation_engine VARCHAR")
        safe_add_column(conn, "indicator_logs", "candle_start TIMESTAMP")
        safe_add_column(conn, "indicator_logs", "candle_close TIMESTAMP")
        safe_add_column(conn, "indicator_logs", "evaluation_latency_ms DOUBLE PRECISION")
    finally:
        conn.close()
    print("Migration 102 complete")


if __name__ == "__main__":
    run()
