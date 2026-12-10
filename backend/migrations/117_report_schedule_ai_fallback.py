"""Add opt-in ai_provider_fallback flag to report_schedules.

When false (default), an explicitly selected AI provider stays pinned: no
other provider is tried. When true, the selected provider is tried first
(with retries) and the chain falls through to the other providers.
"""

from migrations.db_utils import get_migration_connection, safe_add_column


def run():
    print("Migration 117: Adding ai_provider_fallback to report_schedules...")
    conn = get_migration_connection()
    if safe_add_column(
        conn, "report_schedules", "ai_provider_fallback BOOLEAN DEFAULT FALSE"
    ):
        print("  Added column: ai_provider_fallback")
    else:
        print("  Column already exists: ai_provider_fallback")
    conn.close()
    print("Migration 117 complete")


if __name__ == "__main__":
    run()
