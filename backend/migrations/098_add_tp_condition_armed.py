"""
Migration 098: add tp_condition_armed to positions

When a take-profit crossing signal fires but the position's profit is below
the fee-adjusted floor, the position is 'armed'.  On subsequent cycles the
crossing requirement is dropped and any cycle where the indicator is still on
the correct side of the threshold AND profit has cleared the floor triggers the
sell.  This prevents a near-miss crossing from being permanently lost when the
market continues higher after the initial signal.
"""
from migrations.db_utils import get_migration_connection, is_postgres, safe_add_column


def run():
    print("Migration 098: adding positions.tp_condition_armed...")
    conn = get_migration_connection()

    if safe_add_column(conn, "positions", "tp_condition_armed BOOLEAN DEFAULT FALSE"):
        print("  Added positions.tp_condition_armed")
    else:
        print("  positions.tp_condition_armed already exists, skipping")

    cursor = conn.cursor()
    # Retroactively arm open minimum-TP positions (new-style key OR legacy key)
    if is_postgres():
        cursor.execute("""
            UPDATE positions
               SET tp_condition_armed = TRUE
             WHERE status = 'open'
               AND (tp_condition_armed IS NULL OR tp_condition_armed = FALSE)
               AND (
                 strategy_config_snapshot->>'take_profit_mode' = 'minimum'
                 OR (strategy_config_snapshot->>'take_profit_mode' IS NULL
                     AND strategy_config_snapshot->>'min_profit_for_conditions' IS NOT NULL)
               )
        """)
    else:
        cursor.execute("""
            UPDATE positions
               SET tp_condition_armed = 1
             WHERE status = 'open'
               AND (tp_condition_armed IS NULL OR tp_condition_armed = 0)
               AND (
                 json_extract(strategy_config_snapshot, '$.take_profit_mode') = 'minimum'
                 OR (json_extract(strategy_config_snapshot, '$.take_profit_mode') IS NULL
                     AND json_extract(strategy_config_snapshot, '$.min_profit_for_conditions') IS NOT NULL)
               )
        """)
    armed_count = cursor.rowcount
    conn.commit()
    cursor.close()
    conn.close()
    print(f"  Retroactively armed {armed_count} open minimum-TP position(s)")
    print("Migration 098 complete")


if __name__ == "__main__":
    run()
