"""Tests for migration 117_report_schedule_ai_fallback.py.

The opt-in ai_provider_fallback flag must be added to report_schedules,
and re-running the migration must be a no-op.
"""

import importlib.util
import os
import sqlite3
import tempfile
from unittest.mock import patch

import pytest

# Import the migration module (name starts with a digit, so use importlib)
# ---------------------------------------------------------------------------

_MIGRATIONS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "migrations"))
_MIGRATION_PATH = os.path.join(_MIGRATIONS_DIR, "117_report_schedule_ai_fallback.py")


def _load_migration():
    """Load 117_report_schedule_ai_fallback as a module at runtime.

    Mirrors the loader in test_078_add_rebalance_usdt.py: the real
    ``backend/migrations/db_utils.py`` is registered as ``migrations.db_utils``
    so the migration's import finds it.
    """
    import sys

    real_db_utils_path = os.path.join(_MIGRATIONS_DIR, "db_utils.py")
    if "migrations.db_utils" not in sys.modules:
        db_spec = importlib.util.spec_from_file_location(
            "migrations.db_utils", real_db_utils_path
        )
        if db_spec is None:
            raise ImportError(f"db_utils not found at: {real_db_utils_path}")
        db_mod = importlib.util.module_from_spec(db_spec)
        sys.modules["migrations.db_utils"] = db_mod
        db_spec.loader.exec_module(db_mod)

    spec = importlib.util.spec_from_file_location("migration_117", _MIGRATION_PATH)
    if spec is None:
        raise ImportError(f"Migration file not found: {_MIGRATION_PATH}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


migration = _load_migration()


@pytest.fixture(autouse=True)
def _force_sqlite_mode():
    """Every test here uses real SQLite connections."""
    import sys
    db_utils_mod = sys.modules["migrations.db_utils"]
    with patch.object(db_utils_mod, "is_postgres", return_value=False):
        yield


# ---------------------------------------------------------------------------
# In-memory SQLite DB with report_schedules table (minimal real shape)
# ---------------------------------------------------------------------------

_SCHEMA_SQL = """
    CREATE TABLE IF NOT EXISTS report_schedules (
        id            INTEGER PRIMARY KEY,
        user_id       INTEGER NOT NULL,
        name          TEXT    NOT NULL,
        periodicity   TEXT    NOT NULL,
        ai_provider   TEXT,
        generate_ai_summary BOOLEAN DEFAULT 1
    );
"""


def _make_file_test_db():
    """Create a temp-file SQLite database with the report_schedules table."""
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    conn = sqlite3.connect(path)
    conn.executescript(_SCHEMA_SQL)
    conn.commit()
    conn.close()
    return path


def _columns(path):
    conn = sqlite3.connect(path)
    try:
        cursor = conn.cursor()
        cursor.execute("PRAGMA table_info(report_schedules)")
        return {row[1]: row for row in cursor.fetchall()}
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# TestAddAiProviderFallback
# ---------------------------------------------------------------------------


class TestAddAiProviderFallback:
    """Tests for the ai_provider_fallback migration."""

    def test_column_added_when_missing(self):
        """test_migration_applies_cleanly_on_fresh_db."""
        db_path = _make_file_test_db()
        try:
            with patch.object(migration, "get_migration_connection",
                              side_effect=lambda: sqlite3.connect(db_path)):
                migration.run()

            columns = _columns(db_path)
            assert "ai_provider_fallback" in columns
        finally:
            os.unlink(db_path)

    def test_run_is_idempotent(self):
        """test_migration_rerun_is_noop."""
        db_path = _make_file_test_db()
        try:
            with patch.object(migration, "get_migration_connection",
                              side_effect=lambda: sqlite3.connect(db_path)):
                migration.run()
                migration.run()  # must not raise

            assert "ai_provider_fallback" in _columns(db_path)
        finally:
            os.unlink(db_path)

    def test_skips_pre_existing_column(self):
        """test_migration_skips_pre_existing_column."""
        db_path = _make_file_test_db()
        try:
            conn = sqlite3.connect(db_path)
            try:
                conn.execute("ALTER TABLE report_schedules ADD COLUMN ai_provider_fallback BOOLEAN DEFAULT FALSE")
                conn.commit()
            finally:
                conn.close()

            with patch.object(migration, "get_migration_connection",
                              side_effect=lambda: sqlite3.connect(db_path)), \
                 patch.object(migration, "safe_add_column",
                              wraps=migration.safe_add_column) as spy:
                migration.run()

            assert spy.call_count == 1
            assert "ai_provider_fallback" in _columns(db_path)
        finally:
            os.unlink(db_path)
