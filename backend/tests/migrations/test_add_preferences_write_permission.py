"""Tests for migrations/add_preferences_write_permission.py (SQLite path)."""

import importlib.util
import os
import sqlite3
from contextlib import closing
import sys
from unittest.mock import patch

import pytest

_MIGRATIONS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "migrations"))
_ROOT = os.path.abspath(os.path.join(_MIGRATIONS_DIR, "..", ".."))

_SCHEMA = """
    CREATE TABLE permissions (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE NOT NULL, description TEXT);
    CREATE TABLE roles (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE NOT NULL);
    CREATE TABLE role_permissions (role_id INTEGER, permission_id INTEGER, UNIQUE (role_id, permission_id));
"""
_ROLES = ("super_admin", "admin", "trader", "paper_trader", "viewer")


def _load():
    if "migrations.db_utils" not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            "migrations.db_utils", os.path.join(_MIGRATIONS_DIR, "db_utils.py"))
        mod = importlib.util.module_from_spec(spec)
        sys.modules["migrations.db_utils"] = mod
        spec.loader.exec_module(mod)
    spec = importlib.util.spec_from_file_location(
        "migration_prefs_write", os.path.join(_MIGRATIONS_DIR, "add_preferences_write_permission.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


migration = _load()


@pytest.fixture
def conn():
    """In-memory DB with the roles seeded; always closed (py3.13 warns on unclosed sqlite3 connections)."""
    c = sqlite3.connect(":memory:")
    c.executescript(_SCHEMA)
    c.executemany("INSERT INTO roles (name) VALUES (?)", [(r,) for r in _ROLES])
    c.commit()
    yield c
    c.close()


def _granted(conn):
    rows = conn.execute(
        "SELECT r.name FROM role_permissions rp JOIN roles r ON r.id = rp.role_id "
        "JOIN permissions p ON p.id = rp.permission_id WHERE p.name = 'preferences:write'"
    ).fetchall()
    return {r[0] for r in rows}


class TestPreferencesWriteMigration:
    def test_creates_permission_and_grants_non_viewer_roles(self, conn):
        with patch.object(migration, "is_postgres", return_value=False):
            migration.run(conn)
        assert _granted(conn) == {"trader", "paper_trader", "admin", "super_admin"}
        assert "viewer" not in _granted(conn)

    def test_idempotent_run_twice(self, conn):
        with patch.object(migration, "is_postgres", return_value=False):
            migration.run(conn)
            migration.run(conn)
        assert len(_granted(conn)) == 4
        assert conn.execute("SELECT COUNT(*) FROM permissions WHERE name='preferences:write'").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM role_permissions").fetchone()[0] == 4

    def test_missing_roles_are_skipped(self):
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.executescript(_SCHEMA)
            conn.execute("INSERT INTO roles (name) VALUES ('trader')")
            with patch.object(migration, "is_postgres", return_value=False):
                migration.run(conn)
            assert _granted(conn) == {"trader"}


class TestSeedPaths:
    def test_setup_py_seeds_permission(self):
        with open(os.path.join(_ROOT, "setup.py")) as f:
            assert '"preferences:write"' in f.read()

    def test_perm_enum_value(self):
        from app.auth.dependencies import Perm
        assert Perm.PREFERENCES_WRITE == "preferences:write"
