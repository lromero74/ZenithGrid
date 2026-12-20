"""Tests for migration 120_snapshot_append_only_vintages.py.

Snapshots become append-only: the (account_id, snapshot_date) unique
constraint goes away (PostgreSQL) and a plain composite index replaces
it. SQLite is a documented no-op (fresh installs get the new shape
from create_all); the PostgreSQL path is exercised here with a fake
connection that records the issued SQL.
"""

import importlib.util
import os
import sys
from unittest.mock import patch

_MIGRATIONS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "migrations"))
_MIGRATION_PATH = os.path.join(_MIGRATIONS_DIR, "120_snapshot_append_only_vintages.py")


def _load_migration():
    """Load 120 as a module at runtime (same loader pattern as the
    sibling migration tests: register the REAL db_utils first)."""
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

    spec = importlib.util.spec_from_file_location("migration_120", _MIGRATION_PATH)
    if spec is None:
        raise ImportError(f"Migration file not found: {_MIGRATION_PATH}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


migration = _load_migration()


class _FakeCursor:
    def __init__(self, conn):
        self._conn = conn
        self._rows = []

    def execute(self, sql, params=None):
        self._conn.executed.append(sql)
        if "to_regclass" in sql:
            self._rows = [("reporting.account_value_snapshots",)]
        elif "information_schema" in sql:
            # First lookup finds the constraint; after the DROP the
            # verification lookup must find none.
            if any("DROP CONSTRAINT" in s for s in self._conn.executed):
                self._rows = []
            else:
                self._rows = [("uq_account_snapshot_date",)]
        else:
            self._rows = []

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)

    def close(self):
        pass


class _FakeConn:
    def __init__(self):
        self.executed = []
        self.committed = False
        self.closed = False

    def cursor(self):
        return _FakeCursor(self)

    def commit(self):
        self.committed = True

    def rollback(self):
        pass

    def close(self):
        self.closed = True


class TestSnapshotAppendOnlyMigration:
    """Tests for the append-only snapshot vintages migration."""

    def test_sqlite_run_is_a_noop(self):
        """Happy path: SQLite mode returns without touching any DB."""
        with patch.object(migration, "is_postgres", return_value=False):
            assert migration.run() is None

    def test_postgres_drops_unique_and_creates_index(self):
        """Happy path: PG run drops the (account, date) unique constraint
        and creates the plain composite index, then commits."""
        conn = _FakeConn()
        with patch.object(migration, "is_postgres", return_value=True), \
             patch.object(migration, "get_migration_connection", return_value=conn):
            migration.run()
        drops = [s for s in conn.executed if "DROP CONSTRAINT" in s]
        assert drops == [
            'ALTER TABLE reporting.account_value_snapshots '
            'DROP CONSTRAINT IF EXISTS "uq_account_snapshot_date"'
        ]
        creates = [s for s in conn.executed if "CREATE INDEX" in s]
        assert len(creates) == 1
        assert "ix_account_snapshot_account_date" in creates[0]
        assert conn.committed and conn.closed

    def test_postgres_run_is_idempotent_when_no_unique_remains(self):
        """Edge case: with no unique constraint left, the run only
        re-asserts the index (CREATE INDEX IF NOT EXISTS)."""
        conn = _FakeConn()
        conn.executed.append('ALTER TABLE x DROP CONSTRAINT IF EXISTS "y"')
        with patch.object(migration, "is_postgres", return_value=True), \
             patch.object(migration, "get_migration_connection", return_value=conn):
            migration.run()
        drops = [s for s in conn.executed if "DROP CONSTRAINT" in s and "account_value" in s]
        assert drops == []
        assert any("CREATE INDEX IF NOT EXISTS" in s for s in conn.executed)

    def test_model_declares_no_unique_and_has_composite_index(self):
        """The model (create_all shape for fresh installs) must match:
        no unique constraint on (account_id, snapshot_date), and the
        plain composite index present."""
        from app.models.reporting import AccountValueSnapshot

        table = AccountValueSnapshot.__table__
        uniques = {
            tuple(col.name for col in c.columns)
            for c in table.constraints
            if c.__class__.__name__ == "UniqueConstraint"
        }
        assert ("account_id", "snapshot_date") not in uniques
        index_names = {ix.name for ix in table.indexes}
        assert "ix_account_snapshot_account_date" in index_names
