"""Regression tests for the root update.py script."""

import importlib.util
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest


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
    assert "postgresql://zg@127.0.0.1:5432/zenithgrid" in commands[0][0]


def test_postgres_backup_keeps_password_out_of_the_command_line(tmp_path, monkeypatch):
    """The DB password must not appear in the pg_dump command string (it is
    visible in the process table and in failure logs): it travels via
    PGPASSWORD instead."""
    update = load_update_module()
    project = make_project(tmp_path, "postgresql+asyncpg://zg:s3cret-pw@127.0.0.1:5432/zenithgrid")
    commands = []

    def fake_run_command(cmd, **kwargs):
        commands.append((cmd, kwargs))
        return SimpleNamespace(stdout="", stderr="", returncode=0)

    monkeypatch.setattr(update, "run_command", fake_run_command)

    assert update.backup_database(project) is True

    cmd, kwargs = commands[0]
    assert "s3cret-pw" not in cmd
    assert kwargs["env"]["PGPASSWORD"] == "s3cret-pw"


def test_pg_dump_url_and_env_passes_through_passwordless_urls():
    update = load_update_module()
    safe_url, env = update.pg_dump_url_and_env(
        "postgresql://zg@127.0.0.1:5432/zenithgrid", base_env={}
    )
    assert safe_url == "postgresql://zg@127.0.0.1:5432/zenithgrid"
    assert "PGPASSWORD" not in env


def test_pg_dump_url_and_env_decodes_percent_encoded_password():
    """PGPASSWORD must carry the raw password: urlsplit leaves %40/%3A/%2F
    encoded, and pg_dump auth fails when the encoded form is exported."""
    update = load_update_module()
    safe_url, env = update.pg_dump_url_and_env(
        "postgresql://zg:p%40ss%3Aw0rd%2F@127.0.0.1:5432/zenithgrid", base_env={}
    )
    assert env["PGPASSWORD"] == "p@ss:w0rd/"
    assert "p%40ss" not in safe_url
    assert "PGPASSWORD" not in safe_url and "%40" not in safe_url.split("@")[0]


def test_redact_secrets_masks_url_passwords():
    update = load_update_module()
    assert update.redact_secrets(
        "pg_dump -Fc --dbname=postgresql://zg:s3cret-pw@127.0.0.1:5432/zenithgrid"
    ) == "pg_dump -Fc --dbname=postgresql://zg:***@127.0.0.1:5432/zenithgrid"
    assert update.redact_secrets("no credentials here") == "no credentials here"
    assert update.redact_secrets("") == ""
    assert update.redact_secrets(None) is None


def test_run_command_failure_log_redacts_embedded_password(capsys):
    """A failing command containing a DB URL must not print the password."""
    update = load_update_module()
    with pytest.raises(subprocess.CalledProcessError):
        update.run_command(
            "exit 1  # postgresql://zg:s3cret-pw@127.0.0.1:5432/zenithgrid",
            capture_output=True,
        )
    out = capsys.readouterr().out
    assert "s3cret-pw" not in out
    assert "postgresql://zg:***@127.0.0.1:5432/zenithgrid" in out


def test_run_command_quiet_suppresses_the_failure_report(capsys):
    """Guard probes (e.g. "is HEAD on a tag?") fail routinely; quiet=True
    keeps them from printing a scary failure report."""
    update = load_update_module()
    with pytest.raises(subprocess.CalledProcessError):
        update.run_command("exit 1", capture_output=True, quiet=True)
    assert capsys.readouterr().out == ""


def _git_state(monkeypatch, update, *, tag=None, branch="main"):
    """Fake run_command dispatch for the pull-guard git probes."""
    def fake_run_command(cmd, **kwargs):
        if cmd.startswith("git describe --tags --exact-match"):
            if tag is None:
                raise subprocess.CalledProcessError(128, cmd, stderr="no tag")
            return SimpleNamespace(stdout=f"{tag}\n", stderr="", returncode=0)
        if cmd.startswith("git rev-parse --abbrev-ref"):
            return SimpleNamespace(stdout=f"{branch}\n", stderr="", returncode=0)
        raise AssertionError(f"unexpected command in guard test: {cmd}")

    monkeypatch.setattr(update, "run_command", fake_run_command)


def test_pull_guard_refuses_tagged_checkout(tmp_path, monkeypatch):
    update = load_update_module()
    project = make_project(tmp_path)
    _git_state(monkeypatch, update, tag="v3.64.13", branch="HEAD")

    allowed, reason = update.check_pull_allowed(project)
    assert allowed is False
    assert "v3.64.13" in reason


def test_pull_guard_refuses_release_line_branch(tmp_path, monkeypatch):
    update = load_update_module()
    project = make_project(tmp_path)
    _git_state(monkeypatch, update, tag=None, branch="release/v3.x")

    allowed, reason = update.check_pull_allowed(project)
    assert allowed is False
    assert "release/v3.x" in reason


def test_pull_guard_allows_main_branch(tmp_path, monkeypatch):
    update = load_update_module()
    project = make_project(tmp_path)
    _git_state(monkeypatch, update, tag=None, branch="main")

    assert update.check_pull_allowed(project) == (True, "")


def test_git_pull_refuses_without_pulling_on_tagged_checkout(tmp_path, monkeypatch, capsys):
    update = load_update_module()
    project = make_project(tmp_path)
    _git_state(monkeypatch, update, tag="v3.64.13", branch="HEAD")
    # The fake run_command rejects anything but the guard probes, so a
    # pull/fetch attempt would raise AssertionError instead of returning here.
    assert update.git_pull(project, dry_run=True) == (False, False, set(), False, False)
    assert "refused" in capsys.readouterr().out.lower()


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
