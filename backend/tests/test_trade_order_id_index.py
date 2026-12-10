"""Regression tests for the stable trade replay lookup index."""

import shutil
import sqlite3
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import update

from app.models.trading_activity import Trade


_BACKEND_DIR = Path(__file__).resolve().parents[1]
_MIGRATION_PATH = _BACKEND_DIR / "migrations" / "113_trades_order_id_position_index.py"


class TestTradeOrderIdIndex:
    def test_postgres_migration_uses_unqualified_index_name(self, monkeypatch):
        """Postgres schema-qualifies the table, but forbids schema-qualified index names."""
        monkeypatch.syspath_prepend(str(_BACKEND_DIR))
        spec = importlib.util.spec_from_file_location("migration_113", _MIGRATION_PATH)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)

        statements = []
        cursor = SimpleNamespace(
            execute=statements.append,
            close=lambda: None,
        )
        connection = SimpleNamespace(
            cursor=lambda: cursor,
            commit=lambda: None,
            rollback=lambda: None,
            close=lambda: None,
        )
        monkeypatch.setattr(migration, "get_migration_connection", lambda: connection)
        monkeypatch.setattr(migration, "is_postgres", lambda: True)

        migration.run()

        assert statements == [
            "CREATE INDEX IF NOT EXISTS ix_trades_order_id_position_id "
            "ON trading.trades (order_id, position_id)"
        ]

    def test_trade_model_indexes_order_id_before_position_id_for_replay_lookup(self):
        indexes = {
            index.name: tuple(column.name for column in index.columns)
            for index in Trade.__table__.indexes
        }

        assert indexes.get("ix_trades_order_id_position_id") == ("order_id", "position_id")

    def test_runner_discovers_and_applies_trade_index_migration_idempotently(self, tmp_path, monkeypatch):
        """The production migration selector and subprocess runner must install this index."""
        selected = update.select_migration_files(_BACKEND_DIR / "migrations")
        assert _MIGRATION_PATH in selected

        project_root = tmp_path
        backend_dir = project_root / "backend"
        migrations_dir = backend_dir / "migrations"
        venv_bin = backend_dir / "venv" / "bin"
        migrations_dir.mkdir(parents=True)
        venv_bin.mkdir(parents=True)
        for filename in ("_runner.py", "__init__.py", "db_utils.py", _MIGRATION_PATH.name):
            shutil.copy2(_BACKEND_DIR / "migrations" / filename, migrations_dir / filename)
        runner_python = venv_bin / "python"
        runner_python.write_text(
            f'#!/bin/sh\nexec "{_BACKEND_DIR / "venv" / "bin" / "python3"}" "$@"\n',
            encoding="utf-8",
        )
        runner_python.chmod(0o755)

        database_path = backend_dir / "trading.db"
        with sqlite3.connect(database_path) as connection:
            connection.execute("CREATE TABLE trades (id INTEGER PRIMARY KEY, order_id TEXT, position_id INTEGER)")

        monkeypatch.setattr(
            update,
            "validate_database_target",
            lambda _project: SimpleNamespace(backend="sqlite", url=f"sqlite:///{database_path}"),
        )
        monkeypatch.setattr(update, "_open_migration_ledger", lambda *_args: (None, None, None, None))

        assert update.run_migrations(project_root) is True
        assert update.run_migrations(project_root) is True

        with sqlite3.connect(database_path) as connection:
            indexes = {
                row[1]: tuple(
                    column[2]
                    for column in connection.execute(f"PRAGMA index_info({row[1]})").fetchall()
                )
                for row in connection.execute("PRAGMA index_list(trades)").fetchall()
            }
        assert indexes["ix_trades_order_id_position_id"] == ("order_id", "position_id")
