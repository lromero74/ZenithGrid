"""Tests for backend/migrations/112_blacklist_liquidation_toggle.py (SQLite)."""

import importlib.util
import os
import sqlite3
import sys
import tempfile
from unittest.mock import patch

_MIGRATIONS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "migrations"))
_MIGRATION_PATH = os.path.join(_MIGRATIONS_DIR, "112_blacklist_liquidation_toggle.py")


def _load_migration():
    """Same loader as the sibling migration tests (tests/migrations shadows ``migrations``)."""
    if "migrations.db_utils" not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            "migrations.db_utils", os.path.join(_MIGRATIONS_DIR, "db_utils.py")
        )
        mod = importlib.util.module_from_spec(spec)
        sys.modules["migrations.db_utils"] = mod
        spec.loader.exec_module(mod)
    spec = importlib.util.spec_from_file_location("migration_112", _MIGRATION_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


migration = _load_migration()


def _db():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    conn = sqlite3.connect(path)
    conn.executescript("CREATE TABLE accounts (id INTEGER PRIMARY KEY, name TEXT);"
                       "INSERT INTO accounts (name) VALUES ('a');")
    conn.commit()
    conn.close()
    return path


def _run(path):
    with patch.object(migration, "get_migration_connection", side_effect=lambda: sqlite3.connect(path)), \
            patch("migrations.db_utils.is_postgres", return_value=False):
        migration.run()


def test_adds_column_off_for_existing_rows_and_is_idempotent():
    path = _db()
    try:
        _run(path)
        _run(path)  # second run must not raise
        conn = sqlite3.connect(path)
        try:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(accounts)")}
            assert "auto_liquidate_blacklisted" in cols
            assert conn.execute("SELECT auto_liquidate_blacklisted FROM accounts").fetchone()[0] in (0, False)
        finally:
            conn.close()
    finally:
        os.unlink(path)
