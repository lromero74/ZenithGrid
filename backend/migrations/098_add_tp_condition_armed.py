"""
Migration 098: add tp_condition_armed to positions

When a take-profit crossing signal fires but the position's profit is below
the fee-adjusted floor, the position is 'armed'.  On subsequent cycles the
crossing requirement is dropped and any cycle where the indicator is still on
the correct side of the threshold AND profit has cleared the floor triggers the
sell.  This prevents a near-miss crossing from being permanently lost when the
market continues higher after the initial signal.
"""
import logging

logger = logging.getLogger(__name__)


def migrate(conn):
    db_path = getattr(conn, 'database', None)
    if db_path:
        # SQLite path
        cursor = conn.cursor()
        cursor.execute("PRAGMA table_info(positions)")
        cols = {row[1] for row in cursor.fetchall()}
        if 'tp_condition_armed' not in cols:
            cursor.execute(
                "ALTER TABLE positions ADD COLUMN tp_condition_armed BOOLEAN DEFAULT FALSE"
            )
            conn.commit()
            logger.info("Migration 098: added positions.tp_condition_armed (SQLite)")
        else:
            logger.info("Migration 098: positions.tp_condition_armed already exists (SQLite), skipping")

        # Retroactively arm open minimum-TP positions (new-style key OR legacy key)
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
        logger.info("Migration 098: retroactively armed %d open minimum-TP position(s) (SQLite)", armed_count)
    else:
        # PostgreSQL path
        cursor = conn.cursor()
        cursor.execute("""
            ALTER TABLE trading.positions
            ADD COLUMN IF NOT EXISTS tp_condition_armed BOOLEAN DEFAULT FALSE
        """)
        conn.commit()
        logger.info("Migration 098: added trading.positions.tp_condition_armed (PostgreSQL)")

        # Retroactively arm open minimum-TP positions (new-style key OR legacy key)
        cursor.execute("""
            UPDATE trading.positions
               SET tp_condition_armed = TRUE
             WHERE status = 'open'
               AND (tp_condition_armed IS NULL OR tp_condition_armed = FALSE)
               AND (
                 strategy_config_snapshot->>'take_profit_mode' = 'minimum'
                 OR (strategy_config_snapshot->>'take_profit_mode' IS NULL
                     AND strategy_config_snapshot->>'min_profit_for_conditions' IS NOT NULL)
               )
        """)
        armed_count = cursor.rowcount
        conn.commit()
        logger.info(
            "Migration 098: retroactively armed %d open minimum-TP position(s) (PostgreSQL)", armed_count
        )
