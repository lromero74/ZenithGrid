"""Migration ledger helpers (system.schema_migrations)."""
import importlib.util
import sqlite3
from pathlib import Path


def _load_db_utils():
    path = Path(__file__).resolve().parents[1] / "migrations" / "db_utils.py"
    spec = importlib.util.spec_from_file_location("zg_db_utils", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def test_ledger_record_and_has_sqlite(tmp_path, monkeypatch):
    du = _load_db_utils()
    db = tmp_path / "t.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db}")
    monkeypatch.setattr(du, "is_postgres", lambda: False)
    monkeypatch.setattr(du, "get_migration_connection", lambda: sqlite3.connect(str(db)))

    conn = du.get_migration_connection()
    du.ensure_schema_migrations_table(conn)
    assert du.migration_ledger_has(conn, "001_x.py") is False
    du.migration_ledger_record(conn, "001_x.py")
    assert du.migration_ledger_has(conn, "001_x.py") is True
    du.migration_ledger_record(conn, "001_x.py")
    assert du.migration_ledger_has(conn, "001_x.py") is True
    conn.close()
