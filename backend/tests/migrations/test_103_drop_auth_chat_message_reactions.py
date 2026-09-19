"""
Tests for backend/migrations/103_drop_auth_chat_message_reactions.py

Covers (SQLite):
- run(): no-ops without error when not PostgreSQL
- run(): is idempotent — calling twice does not raise

The PostgreSQL path (dropping the dead auth copy) is verified by
tests/test_domain_schemas.py::TestSchemaAssignments against the database.
"""

import importlib.util
import os
from unittest.mock import patch

import pytest


_MIGRATIONS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "migrations"))
_MIGRATION_PATH = os.path.join(_MIGRATIONS_DIR, "103_drop_auth_chat_message_reactions.py")


def _load_migration():
    """Load 103_drop_auth_chat_message_reactions as a module at runtime.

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

    spec = importlib.util.spec_from_file_location("migration_103", _MIGRATION_PATH)
    if spec is None:
        raise ImportError(f"Migration file not found: {_MIGRATION_PATH}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


migration = _load_migration()


@pytest.fixture(autouse=True)
def _force_sqlite_mode():
    """These tests assert the non-PostgreSQL no-op path. db_utils loads the
    ambient .env at import, which would flip is_postgres() — force it off
    (same pattern as test_077/test_078/test_085)."""
    import sys
    db_utils_mod = sys.modules["migrations.db_utils"]
    with patch.object(migration, "is_postgres", return_value=False), \
         patch.object(db_utils_mod, "is_postgres", return_value=False):
        yield


class TestRun:
    """run() is a safe no-op off PostgreSQL."""

    def test_run_noops_when_not_postgres(self, capsys):
        """Happy path: on SQLite run() does nothing and does not raise."""
        migration.run()
        assert "Not PostgreSQL" in capsys.readouterr().out

    def test_run_is_idempotent(self):
        """Edge case: calling run() twice does not raise."""
        migration.run()
        migration.run()
