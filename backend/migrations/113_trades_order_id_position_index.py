"""Ensure the composite index used by stable trade replay lookup exists."""

from migrations.db_utils import get_migration_connection, is_postgres


def run():
    connection = get_migration_connection()
    cursor = connection.cursor()
    try:
        if is_postgres():
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS ix_trades_order_id_position_id "
                "ON trading.trades (order_id, position_id)"
            )
        else:
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS ix_trades_order_id_position_id "
                "ON trades (order_id, position_id)"
            )
        connection.commit()
        print("Index creation ensured: ix_trades_order_id_position_id")
    except Exception:
        connection.rollback()
        raise
    finally:
        cursor.close()
        connection.close()


if __name__ == "__main__":
    run()
