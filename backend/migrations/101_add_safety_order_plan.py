"""
Migration 101: lock ATR safety-order targets on the position.

Adds positions.safety_order_plan (JSON/JSONB, NULL). Written once at base-order
fill when Volatility Multiplier > 0; never updated while the deal is open.
Existing deals stay NULL and keep static price_deviation spacing.

Idempotent.
"""
from migrations.db_utils import get_migration_connection, is_postgres, safe_add_column


def run():
    print("Migration 101: positions.safety_order_plan...")
    conn = get_migration_connection()
    try:
        column_def = "safety_order_plan JSONB DEFAULT NULL" if is_postgres() else "safety_order_plan TEXT DEFAULT NULL"
        if safe_add_column(conn, "positions", column_def):
            print("  Added positions.safety_order_plan")
        else:
            print("  positions.safety_order_plan already exists, skipping")
        conn.commit()
        print("Migration 101 complete.")
    finally:
        conn.close()


if __name__ == "__main__":
    run()
