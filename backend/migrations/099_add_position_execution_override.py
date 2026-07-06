"""
Migration 099: per-deal execution override + post-only order tracking

Adds:
- positions.execution_override (VARCHAR(32), NULL): per-deal execution mode
  override. NULL = use the frozen strategy_config_snapshot's execution types.
  "market" or "post_only_limit" overrides all legs of that one deal. Set via the
  per-deal toggle (POST /api/positions/{id}/execution-mode).
- pending_orders.is_post_only (BOOLEAN, default FALSE): marks orders placed in
  post_only_limit mode so the limit-order monitor reprices them at the new touch
  (passive chase) instead of falling back to the bid/taker.
- pending_orders.reprice_count (INTEGER, default 0): caps the passive chase at
  post_only_max_reprices before the order is left resting (never crosses).

All additive + nullable/defaulted — existing deals keep current (market)
behavior until explicitly toggled. Idempotent.
"""
from migrations.db_utils import get_migration_connection, safe_add_column


def run():
    print("Migration 099: per-deal execution override + post-only tracking...")
    conn = get_migration_connection()

    if safe_add_column(conn, "positions", "execution_override VARCHAR(32) DEFAULT NULL"):
        print("  Added positions.execution_override")
    else:
        print("  positions.execution_override already exists, skipping")

    if safe_add_column(conn, "pending_orders", "is_post_only BOOLEAN DEFAULT FALSE"):
        print("  Added pending_orders.is_post_only")
    else:
        print("  pending_orders.is_post_only already exists, skipping")

    if safe_add_column(conn, "pending_orders", "reprice_count INTEGER DEFAULT 0"):
        print("  Added pending_orders.reprice_count")
    else:
        print("  pending_orders.reprice_count already exists, skipping")

    conn.commit()
    print("Migration 099 complete.")


if __name__ == "__main__":
    run()
