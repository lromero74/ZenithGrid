"""
Tests for backend/migrations/110_rebalancer_dynamic_max_status.py

Covers (SQLite):
- run(): adds dm_effective_max_pct / dm_stress / dm_calm_streak /
  dm_state / dm_computed_at when missing, leaving existing rows NULL
  (NULL on all five means the pass never computed a status)
- run(): is idempotent — calling twice does not raise
"""

import importlib.util
import os
import sqlite3
import tempfile
from unittest.mock import patch


_MIGRATIONS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "migrations"))
_MIGRATION_PATH = os.path.join(_MIGRATIONS_DIR, "110_rebalancer_dynamic_max_status.py")


def _load_migration():
    """Load 110_rebalancer_dynamic_max_status as a module at runtime.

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

    spec = importlib.util.spec_from_file_location("migration_110", _MIGRATION_PATH)
    if spec is None:
        raise ImportError(f"Migration file not found: {_MIGRATION_PATH}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


migration = _load_migration()


_SCHEMA_SQL = """
    CREATE TABLE IF NOT EXISTS bot_rebalancer_groups (
        id                          INTEGER PRIMARY KEY AUTOINCREMENT,
        account_id                  INTEGER NOT NULL,
        base_currency               VARCHAR(20) NOT NULL,
        max_total_pct               FLOAT NOT NULL DEFAULT 100.0,
        overweight_tolerance_pct    FLOAT NOT NULL DEFAULT 5.0,
        enabled                     BOOLEAN NOT NULL DEFAULT 1,
        adaptive_enabled            BOOLEAN NOT NULL DEFAULT 0,
        adaptive_intensity          VARCHAR(10) NOT NULL DEFAULT 'medium',
        max_floor_pct               FLOAT NULL,
        dynamic_max_enabled         BOOLEAN NOT NULL DEFAULT 0,
        dynamic_max_suggest_only    BOOLEAN NOT NULL DEFAULT 1,
        created_at                  TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
        UNIQUE (account_id, base_currency)
    );
    INSERT INTO bot_rebalancer_groups (account_id, base_currency, max_total_pct)
    VALUES (1, 'USDC', 120.0);
"""

_DM_COLUMNS = {
    "dm_effective_max_pct",
    "dm_stress",
    "dm_calm_streak",
    "dm_state",
    "dm_computed_at",
}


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
        return {row[1] for row in conn.execute("PRAGMA table_info(bot_rebalancer_groups)")}
    finally:
        conn.close()


def _run(path):
    with patch.object(migration, "is_postgres", return_value=False), patch.object(
        migration, "get_migration_connection", side_effect=lambda: sqlite3.connect(path)
    ):
        migration.run()


class TestDynamicMaxStatusColumns:
    def test_columns_added_and_existing_rows_stay_null(self):
        db_path = _make_file_test_db()
        try:
            assert not (_DM_COLUMNS <= _columns(db_path))
            _run(db_path)
            assert _DM_COLUMNS <= _columns(db_path)
            conn = sqlite3.connect(db_path)
            try:
                row = conn.execute(
                    "SELECT dm_effective_max_pct, dm_stress, dm_calm_streak, dm_state, dm_computed_at "
                    "FROM bot_rebalancer_groups WHERE account_id = 1"
                ).fetchone()
            finally:
                conn.close()
            assert row == (None, None, None, None, None)
        finally:
            os.remove(db_path)

    def test_run_is_idempotent(self):
        db_path = _make_file_test_db()
        try:
            _run(db_path)
            _run(db_path)
            assert _DM_COLUMNS <= _columns(db_path)
        finally:
            os.remove(db_path)


class _FakeCursor:
    def __init__(self, statements):
        self._statements = statements

    def execute(self, sql, params=None):
        self._statements.append(sql)

    def close(self):
        pass


class _FakePostgresConnection:
    """psycopg2-shaped: cursor() works, .execute does NOT exist.

    Regression guard for the v3.62.0 prod failure, where run() called
    conn.execute() (a sqlite3-ism) and died on psycopg2 with
    AttributeError.
    """

    def __init__(self):
        self.statements = []
        self.committed = False
        self.rolled_back = False

    def cursor(self):
        return _FakeCursor(self.statements)

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled_back = True

    def close(self):
        pass


class TestPostgresDbapiShape:
    def test_run_uses_cursor_not_connection_execute(self):
        conn = _FakePostgresConnection()
        with patch.object(migration, "is_postgres", return_value=True), patch.object(
            migration, "get_migration_connection", return_value=conn
        ), patch.object(migration, "safe_add_column", return_value=False):
            migration.run()
        assert conn.committed
        assert not hasattr(conn, "execute")
