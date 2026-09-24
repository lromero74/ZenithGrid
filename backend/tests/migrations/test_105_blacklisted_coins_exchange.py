"""
Tests for backend/migrations/105_blacklisted_coins_exchange.py

Covers (SQLite):
- run(): adds exchange when missing (nullable)
- run(): is idempotent — calling twice does not raise
"""

import importlib.util
import os
import sqlite3
import tempfile
from unittest.mock import patch


_MIGRATIONS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "migrations"))
_MIGRATION_PATH = os.path.join(_MIGRATIONS_DIR, "105_blacklisted_coins_exchange.py")


def _load_migration():
    """Load 105_blacklisted_coins_exchange as a module at runtime.

    Same loader pattern as the sibling migration tests: register the REAL
    backend/migrations/db_utils.py as ``migrations.db_utils`` first, because
    pytest treats tests/migrations/ as the ``migrations`` package.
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

    spec = importlib.util.spec_from_file_location("migration_105", _MIGRATION_PATH)
    if spec is None:
        raise ImportError(f"Migration file not found: {_MIGRATION_PATH}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


migration = _load_migration()


_SCHEMA_SQL = """
    CREATE TABLE IF NOT EXISTS blacklisted_coins (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER,
        symbol VARCHAR(20) NOT NULL,
        reason TEXT
    );
"""


def _make_file_test_db():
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
        return {row[1]: row for row in conn.execute("PRAGMA table_info(blacklisted_coins)")}
    finally:
        conn.close()


class TestBlacklistedCoinsExchangeColumn:
    def test_column_added_when_missing(self):
        db_path = _make_file_test_db()
        try:
            assert "exchange" not in _columns(db_path)
            with patch.object(migration, "is_postgres", return_value=False), patch.object(
                migration, "get_migration_connection", side_effect=lambda: sqlite3.connect(db_path)
            ):
                migration.run()
            cols = _columns(db_path)
            assert "exchange" in cols
            assert cols["exchange"][3] == 0  # nullable (notnull flag == 0)
        finally:
            os.remove(db_path)

    def test_run_is_idempotent(self):
        db_path = _make_file_test_db()
        try:
            with patch.object(migration, "is_postgres", return_value=False), patch.object(
                migration, "get_migration_connection", side_effect=lambda: sqlite3.connect(db_path)
            ):
                migration.run()
                migration.run()
            assert "exchange" in _columns(db_path)
        finally:
            os.remove(db_path)
