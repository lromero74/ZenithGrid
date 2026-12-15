"""Tests for migration 118_account_transfers_scoped_unique.py.

The transfer-sync dedup scope moved from globally-unique external_id to
UNIQUE (account_id, external_id), so two accounts syncing the same Coinbase
transaction each own their own row.
"""

import importlib.util
import os
import sqlite3
import sys
import tempfile
from unittest.mock import patch

import pytest

# Import the migration module (name starts with a digit, so use importlib)
# ---------------------------------------------------------------------------

_MIGRATIONS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "migrations"))
_MIGRATION_PATH = os.path.join(_MIGRATIONS_DIR, "118_account_transfers_scoped_unique.py")


def _load_migration():
    """Load 118_account_transfers_scoped_unique as a module at runtime.

    Same approach as test_077/test_078: register the real db_utils as
    ``migrations.db_utils`` first so the migration's from-import resolves.
    """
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

    spec = importlib.util.spec_from_file_location("migration_118", _MIGRATION_PATH)
    if spec is None:
        raise ImportError(f"Migration file not found: {_MIGRATION_PATH}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


migration = _load_migration()

# Old-shape table: bare UNIQUE on external_id (pre-118 schema)
_OLD_SCHEMA_SQL = """
    CREATE TABLE account_transfers (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        account_id INTEGER NOT NULL,
        external_id TEXT UNIQUE,
        transfer_type TEXT NOT NULL,
        amount REAL NOT NULL,
        currency TEXT NOT NULL,
        amount_usd REAL,
        occurred_at DATETIME NOT NULL,
        source TEXT DEFAULT 'coinbase_api',
        original_type TEXT,
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP
    );
    CREATE INDEX ix_account_transfers_account_id ON account_transfers(account_id);
"""


def _make_file_test_db(schema_sql=_OLD_SCHEMA_SQL):
    """Create a temp-file SQLite database with the given schema. Caller unlinks."""
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    conn = sqlite3.connect(path)
    conn.executescript(schema_sql)
    conn.commit()
    conn.close()
    return path


def _run_migration(db_path):
    """Run the migration against a file DB in SQLite mode."""
    with patch.object(migration, "get_migration_connection",
                      side_effect=lambda: sqlite3.connect(db_path)), \
         patch.object(migration, "is_postgres", return_value=False):
        migration.run()


def _composite_index_present(db_path):
    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'index' "
            "AND name = 'uq_account_transfers_account_external'"
        ).fetchone()
        return row is not None
    finally:
        conn.close()


class TestScopedUniqueMigration:
    """Tests for the (account_id, external_id) uniqueness migration."""

    def test_cross_account_same_external_id_allowed_after_migrate(self):
        """Happy path: after migrate, two accounts may share one external_id."""
        db_path = _make_file_test_db()
        try:
            conn = sqlite3.connect(db_path)
            conn.execute(
                "INSERT INTO account_transfers (user_id, account_id, external_id,"
                " transfer_type, amount, currency, occurred_at)"
                " VALUES (1, 1, 'shared', 'deposit', 500.0, 'USD', '2024-01-10')"
            )
            conn.commit()
            conn.close()

            _run_migration(db_path)
            assert _composite_index_present(db_path)

            conn = sqlite3.connect(db_path)
            try:
                conn.execute(
                    "INSERT INTO account_transfers (user_id, account_id, external_id,"
                    " transfer_type, amount, currency, occurred_at)"
                    " VALUES (1, 2, 'shared', 'deposit', 999.0, 'USD', '2024-01-10')"
                )
                conn.commit()
                count = conn.execute(
                    "SELECT COUNT(*) FROM account_transfers WHERE external_id = 'shared'"
                ).fetchone()[0]
                assert count == 2
            finally:
                conn.close()
        finally:
            os.unlink(db_path)

    def test_same_account_duplicate_still_rejected(self):
        """Edge case: the composite unique still dedups within one account."""
        db_path = _make_file_test_db()
        try:
            _run_migration(db_path)

            conn = sqlite3.connect(db_path)
            try:
                conn.execute(
                    "INSERT INTO account_transfers (user_id, account_id, external_id,"
                    " transfer_type, amount, currency, occurred_at)"
                    " VALUES (1, 2, 'txn-1', 'deposit', 100.0, 'USD', '2024-01-10')"
                )
                conn.commit()
                with pytest.raises(sqlite3.IntegrityError):
                    conn.execute(
                        "INSERT INTO account_transfers (user_id, account_id, external_id,"
                        " transfer_type, amount, currency, occurred_at)"
                        " VALUES (1, 2, 'txn-1', 'deposit', 100.0, 'USD', '2024-01-10')"
                    )
            finally:
                conn.close()
        finally:
            os.unlink(db_path)

    def test_run_is_idempotent(self):
        """Failure case: a second run is a no-op and keeps all rows."""
        db_path = _make_file_test_db()
        try:
            _run_migration(db_path)
            _run_migration(db_path)  # must not raise
            assert _composite_index_present(db_path)

            conn = sqlite3.connect(db_path)
            try:
                idx = conn.execute(
                    "SELECT sql FROM sqlite_master WHERE name = 'ix_account_transfers_account_id'"
                ).fetchone()
                assert idx is not None  # secondary index survived the rebuild
            finally:
                conn.close()
        finally:
            os.unlink(db_path)

    def test_refuses_pre_existing_per_account_duplicates(self):
        """Failure case: per-account dupes abort loudly instead of half-migrating."""
        no_unique_schema = _OLD_SCHEMA_SQL.replace("external_id TEXT UNIQUE,", "external_id TEXT,")
        db_path = _make_file_test_db(schema_sql=no_unique_schema)
        try:
            conn = sqlite3.connect(db_path)
            for _ in range(2):
                conn.execute(
                    "INSERT INTO account_transfers (user_id, account_id, external_id,"
                    " transfer_type, amount, currency, occurred_at)"
                    " VALUES (1, 7, 'dupe', 'deposit', 1.0, 'USD', '2024-01-10')"
                )
            conn.commit()
            conn.close()

            with pytest.raises(RuntimeError, match="per-account duplicate"):
                _run_migration(db_path)
            assert not _composite_index_present(db_path)
        finally:
            os.unlink(db_path)

    def test_foreign_keys_survive_rebuild_and_still_cascade(self):
        """Edge case: the SQLite rebuild must keep FOREIGN KEY ... ON DELETE
        CASCADE clauses (the app enforces foreign_keys = ON)."""
        fk_schema = (
            "CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT);"
            "CREATE TABLE accounts (id INTEGER PRIMARY KEY AUTOINCREMENT);"
            + _OLD_SCHEMA_SQL.replace(
                "created_at DATETIME DEFAULT CURRENT_TIMESTAMP\n    );",
                "created_at DATETIME DEFAULT CURRENT_TIMESTAMP,\n"
                "        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,\n"
                "        FOREIGN KEY (account_id) REFERENCES accounts(id) ON DELETE CASCADE\n"
                "    );",
            )
        )
        db_path = _make_file_test_db(schema_sql=fk_schema)
        try:
            conn = sqlite3.connect(db_path)
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("INSERT INTO users (id) VALUES (1)")
            conn.execute("INSERT INTO accounts (id) VALUES (1)")
            conn.execute(
                "INSERT INTO account_transfers (user_id, account_id, external_id,"
                " transfer_type, amount, currency, occurred_at)"
                " VALUES (1, 1, 'fk-txn', 'deposit', 10.0, 'USD', '2024-01-10')"
            )
            conn.commit()
            conn.close()

            _run_migration(db_path)

            conn = sqlite3.connect(db_path)
            try:
                conn.execute("PRAGMA foreign_keys = ON")
                sql = conn.execute(
                    "SELECT sql FROM sqlite_master WHERE type = 'table'"
                    " AND name = 'account_transfers'"
                ).fetchone()[0]
                assert "FOREIGN KEY" in sql
                assert "ON DELETE CASCADE" in sql
                conn.execute("DELETE FROM accounts WHERE id = 1")
                conn.commit()
                left = conn.execute(
                    "SELECT COUNT(*) FROM account_transfers"
                ).fetchone()[0]
                assert left == 0
            finally:
                conn.close()
        finally:
            os.unlink(db_path)
