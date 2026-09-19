"""
Drop the dead auth.chat_message_reactions leftover (2026-09).

Phase 2.1 (migration 068) moved chat tables to the social schema, but the
pre-move auth.chat_message_reactions copy was never dropped, so the table
exists in both schemas. The ORM declares schema='social' and both copies are
empty and unreferenced — but auth precedes social in search_path, so any
unqualified raw SQL would resolve to the dead copy. This migration drops the
auth copy; the social copy is untouched.
"""

from migrations.db_utils import get_migration_connection, is_postgres


def _table_exists(conn, schema, table):
    """Check whether a table exists in a given schema (PostgreSQL only)."""
    cursor = conn.cursor()
    try:
        cursor.execute(
            "SELECT 1 FROM information_schema.tables "
            "WHERE table_schema = %s AND table_name = %s",
            (schema, table),
        )
        return cursor.fetchone() is not None
    finally:
        cursor.close()


def run():
    print("Migration 103: Dropping dead auth.chat_message_reactions leftover...")
    if not is_postgres():
        print("  Not PostgreSQL — nothing to do")
        return
    conn = get_migration_connection()
    try:
        if not _table_exists(conn, "auth", "chat_message_reactions"):
            print("  auth.chat_message_reactions already gone — skipping")
            return
        cursor = conn.cursor()
        try:
            cursor.execute("DROP TABLE auth.chat_message_reactions")
            conn.commit()
            print("  Dropped auth.chat_message_reactions")
        finally:
            cursor.close()
    finally:
        conn.close()
    print("Migration 103 complete")


if __name__ == "__main__":
    run()
