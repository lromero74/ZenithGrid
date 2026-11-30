"""Add nullable over/under drift thresholds to accounts (NULL = use rebalance_drift_threshold_pct)."""

from migrations.db_utils import get_migration_connection, safe_add_column

COLUMNS = [
    "rebalance_drift_over_pct FLOAT NULL",
    "rebalance_drift_under_pct FLOAT NULL",
]


def run():
    print("Migration 114: Adding over/under drift threshold columns to accounts...")
    conn = get_migration_connection()
    added = 0
    for col_def in COLUMNS:
        if safe_add_column(conn, "accounts", col_def):
            print(f"  Added column: {col_def.split()[0]}")
            added += 1
    conn.close()
    print(f"Migration 114 complete: {added} columns added")


if __name__ == "__main__":
    run()
