"""
Migration 119: bot_products deselection memory.

Adds trading.bot_products.deselected. A junction row with
deselected=true remembers that the pair was removed from the bot's
selected set (user edit or sync heal), so the pair monitor never
resurrects it as a "new" listing. Idempotent: safe_add_column.
"""

from migrations.db_utils import get_migration_connection, is_postgres, safe_add_column


def run():
    conn = get_migration_connection()
    cur = conn.cursor()
    try:
        if is_postgres():
            safe_add_column(
                conn, "trading.bot_products", "deselected BOOLEAN NOT NULL DEFAULT FALSE"
            )
        else:
            safe_add_column(conn, "bot_products", "deselected BOOLEAN NOT NULL DEFAULT 0")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


if __name__ == "__main__":
    run()
