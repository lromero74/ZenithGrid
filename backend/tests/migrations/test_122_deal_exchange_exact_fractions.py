"""
Tests for backend/migrations/122_deal_exchange_exact_fractions.py

Covers (SQLite):
- run(): adds the four *_frac columns when missing
- run(): backfills NULL frac columns with the exact rational of the
  stored Numeric value (value-preserving: 0.333333 -> "333333/1000000",
  never silently "1/3")
- run(): never overwrites a frac column that is already set
- run(): is idempotent — calling twice does not raise
"""

import importlib.util
import os
import sqlite3
import tempfile
from unittest.mock import patch


_MIGRATIONS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "migrations"))
_MIGRATION_PATH = os.path.join(_MIGRATIONS_DIR, "122_deal_exchange_exact_fractions.py")


def _load_migration():
    """Load 122 as a module at runtime (same loader pattern as the
    sibling migration tests: register the REAL db_utils first)."""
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

    spec = importlib.util.spec_from_file_location("migration_122", _MIGRATION_PATH)
    if spec is None:
        raise ImportError(f"Migration file not found: {_MIGRATION_PATH}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


migration = _load_migration()


_SCHEMA_SQL = """
    CREATE TABLE deal_exchange_events (
        id                  INTEGER PRIMARY KEY AUTOINCREMENT,
        account_id          INTEGER NOT NULL,
        group_id            INTEGER NOT NULL,
        cycle_key           VARCHAR(128) NOT NULL,
        kind                VARCHAR(32) NOT NULL,
        borrower_bot_id     INTEGER NOT NULL,
        borrower_points     NUMERIC(12,6) NOT NULL,
        dust_after          NUMERIC(12,6),
        reverses_event_id   INTEGER,
        created_at          TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
    CREATE TABLE deal_exchange_legs (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        event_id        INTEGER NOT NULL,
        lender_bot_id   INTEGER NOT NULL,
        slots           INTEGER NOT NULL,
        points          NUMERIC(12,6) NOT NULL,
        dust_spent      NUMERIC(12,6) NOT NULL DEFAULT 0,
        dust_created    NUMERIC(12,6) NOT NULL DEFAULT 0,
        created_at      TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
    INSERT INTO deal_exchange_events
        (id, account_id, group_id, cycle_key, kind, borrower_bot_id, borrower_points)
        VALUES (1, 1, 1, 'c1', 'borrow', 1, 0.333333);
    INSERT INTO deal_exchange_legs
        (id, event_id, lender_bot_id, slots, points, dust_spent, dust_created)
        VALUES (1, 1, 2, 1, 0.666667, 0, 0.333333);
"""


def _make_file_test_db():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    conn = sqlite3.connect(path)
    conn.executescript(_SCHEMA_SQL)
    conn.commit()
    conn.close()
    return path


def _run(db_path):
    with patch.object(migration, "is_postgres", return_value=False), patch.object(
        migration, "get_migration_connection", side_effect=lambda: sqlite3.connect(db_path)
    ):
        migration.run()


def _query(db_path, sql):
    conn = sqlite3.connect(db_path)
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


class TestExactFractionColumns:
    def test_columns_added_and_backfilled_value_preserving(self):
        db_path = _make_file_test_db()
        try:
            _run(db_path)
            event_cols = {row[1] for row in _query(db_path, "PRAGMA table_info(deal_exchange_events)")}
            leg_cols = {row[1] for row in _query(db_path, "PRAGMA table_info(deal_exchange_legs)")}
            assert "borrower_points_frac" in event_cols
            assert {"points_frac", "dust_spent_frac", "dust_created_frac"} <= leg_cols
            # The backfilled rationals ARE the stored values, exactly:
            # 0.333333 stays 333333/1000000 — history is not rewritten.
            assert _query(db_path, "SELECT borrower_points_frac FROM deal_exchange_events") == [
                ("333333/1000000",)
            ]
            assert _query(
                db_path, "SELECT points_frac, dust_spent_frac, dust_created_frac FROM deal_exchange_legs"
            ) == [("666667/1000000", "0", "333333/1000000")]
        finally:
            os.remove(db_path)

    def test_backfill_never_overwrites_existing_frac(self):
        db_path = _make_file_test_db()
        try:
            _run(db_path)
            conn = sqlite3.connect(db_path)
            conn.execute("UPDATE deal_exchange_events SET borrower_points_frac = '1/3'")
            conn.commit()
            conn.close()
            _run(db_path)
            assert _query(db_path, "SELECT borrower_points_frac FROM deal_exchange_events") == [
                ("1/3",)
            ]
        finally:
            os.remove(db_path)

    def test_run_is_idempotent(self):
        db_path = _make_file_test_db()
        try:
            _run(db_path)
            _run(db_path)
            assert _query(db_path, "SELECT borrower_points_frac FROM deal_exchange_events") == [
                ("333333/1000000",)
            ]
        finally:
            os.remove(db_path)
