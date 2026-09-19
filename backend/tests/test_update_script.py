"""Regression tests for the root update.py script."""

import importlib.util
import subprocess
from pathlib import Path
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parents[2]
UPDATE_PATH = ROOT / "update.py"


def load_update_module():
    spec = importlib.util.spec_from_file_location("update_script_under_test", UPDATE_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def make_project(tmp_path, database_url="sqlite+aiosqlite:///./trading.db"):
    project = tmp_path / "project"
    backend = project / "backend"
    migrations = backend / "migrations"
    venv_bin = backend / "venv" / "bin"
    migrations.mkdir(parents=True)
    venv_bin.mkdir(parents=True)
    (venv_bin / "python").write_text("#!/bin/sh\n", encoding="utf-8")
    (backend / ".env").write_text(f"DATABASE_URL={database_url}\n", encoding="utf-8")
    return project


def stub_migration_ledger(update, monkeypatch):
    """Force the no-ledger fallback path (run every compatible migration).

    These tests cover run_migrations' selection/ordering semantics, not the
    ledger. Letting _open_migration_ledger run is also a pollution hazard:
    when migrations.db_utils is already in sys.modules (imported from the REAL
    backend by an earlier test), it wins over the fake project's stub, its
    sqlite path is anchored to the real backend dir, and the fake migrations
    get recorded in the dev trading.db — failing the next full-suite run.
    """
    monkeypatch.setattr(
        update, "_open_migration_ledger", lambda *a, **kw: (None, None, None, None)
    )


def test_sqlite_backup_fails_when_configured_database_is_missing(tmp_path):
    update = load_update_module()
    project = make_project(tmp_path)

    assert update.backup_database(project) is False


def test_sqlite_backup_uses_configured_relative_database_path(tmp_path):
    update = load_update_module()
    project = make_project(tmp_path, "sqlite+aiosqlite:///./custom.db")
    db_path = project / "backend" / "custom.db"
    db_path.write_text("sqlite bytes", encoding="utf-8")

    assert update.backup_database(project) is True

    backups = list((project / "backend" / "backups").glob("custom.db.bak.update_*"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == "sqlite bytes"


def test_postgres_backup_uses_pg_dump_not_sqlite_file(tmp_path, monkeypatch):
    update = load_update_module()
    project = make_project(tmp_path, "postgresql+asyncpg://zg:secret@127.0.0.1:5432/zenithgrid")
    commands = []

    def fake_run_command(cmd, **kwargs):
        commands.append((cmd, kwargs))
        return SimpleNamespace(stdout="", stderr="", returncode=0)

    monkeypatch.setattr(update, "run_command", fake_run_command)

    assert update.backup_database(project) is True

    assert len(commands) == 1
    assert "pg_dump" in commands[0][0]
    assert "postgresql://zg:secret@127.0.0.1:5432/zenithgrid" in commands[0][0]


def test_run_migrations_runs_every_compatible_migration_file(tmp_path, monkeypatch):
    """Migrations are idempotent (see CLAUDE.md), so every update runs the full
    compatible set rather than trying to infer which ones "changed" from a git
    diff — that inference is only as good as the diff it's based on, and any
    gap in it permanently strands an install behind (a real one was found this
    way: migration 098 silently never ran on an existing dev database)."""
    update = load_update_module()
    stub_migration_ledger(update, monkeypatch)
    project = make_project(tmp_path)
    (project / "backend" / "trading.db").write_text("db", encoding="utf-8")
    (project / "backend" / "migrations" / "001_old.py").write_text("print('old')\n", encoding="utf-8")
    (project / "backend" / "migrations" / "002_new.py").write_text("print('new')\n", encoding="utf-8")
    (project / "backend" / "migrations" / "db_utils.py").write_text("# helper\n", encoding="utf-8")
    commands = []

    def fake_run_command(cmd, **kwargs):
        commands.append(cmd)
        return SimpleNamespace(stdout="Migration completed", stderr="", returncode=0)

    monkeypatch.setattr(update, "run_command", fake_run_command)

    assert update.run_migrations(project) is True

    venv_python = project / 'backend' / 'venv' / 'bin' / 'python'
    assert commands == [
        f"{venv_python} migrations/_runner.py migrations/001_old.py",
        f"{venv_python} migrations/_runner.py migrations/002_new.py",
    ]


def test_run_migrations_skips_sqlite_only_migrations_for_postgres(tmp_path, monkeypatch):
    update = load_update_module()
    stub_migration_ledger(update, monkeypatch)
    project = make_project(tmp_path, "postgresql+asyncpg://zg:secret@127.0.0.1:5432/zenithgrid")
    migrations_dir = project / "backend" / "migrations"
    (migrations_dir / "001_sqlite_only.py").write_text("import sqlite3\n", encoding="utf-8")
    (migrations_dir / "002_dual.py").write_text(
        "from migrations.db_utils import get_migration_connection\n",
        encoding="utf-8",
    )
    commands = []

    def fake_run_command(cmd, **kwargs):
        commands.append(cmd)
        return SimpleNamespace(stdout="Migration completed", stderr="", returncode=0)

    monkeypatch.setattr(update, "run_command", fake_run_command)

    assert update.run_migrations(project) is True

    venv_python = project / 'backend' / 'venv' / 'bin' / 'python'
    assert commands == [f"{venv_python} migrations/_runner.py migrations/002_dual.py"]


def test_run_migrations_returns_false_when_any_migration_fails(tmp_path, monkeypatch):
    update = load_update_module()
    stub_migration_ledger(update, monkeypatch)
    project = make_project(tmp_path)
    (project / "backend" / "trading.db").write_text("db", encoding="utf-8")
    (project / "backend" / "migrations" / "001_new.py").write_text("raise SystemExit(1)\n", encoding="utf-8")

    def fake_run_command(cmd, **kwargs):
        raise subprocess.CalledProcessError(1, cmd, stderr="boom")

    monkeypatch.setattr(update, "run_command", fake_run_command)

    assert update.run_migrations(project) is False
