"""
Regression test for backend/migrations/_runner.py.

2026-09-19: update.py's migration runner invoked a migration script by
running it directly (`python migrations/foo.py`). That works for legacy
scripts with `if __name__ == "__main__": run()`, but current-style migrations
(see db_utils.py's docstring) define only an `async def run_migration(db)`
with no `__main__` block — running them directly defines names and exits
silently, doing nothing. update.py then treated that empty stdout as
"already applied" and recorded it as successfully applied in the ledger,
permanently masking that the migration never ran. A real ALTER TABLE
(add_telegram_webhook_secret.py) never reached production because of exactly
this, on the very first deploy that used it.

This test runs _runner.py exactly the way update.py's subprocess call does —
real subprocess, real SQLite file, no mocking — against a migration written
in the async `run_migration(db)` style, and asserts the schema change
actually happened.
"""
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = ROOT / "backend"
RUNNER = BACKEND_DIR / "migrations" / "_runner.py"

ASYNC_STYLE_MIGRATION = '''
from sqlalchemy import text

MIGRATION_NAME = "test_add_widget_color"


async def run_migration(db):
    try:
        await db.execute(text("ALTER TABLE widgets ADD COLUMN color VARCHAR"))
    except Exception as e:
        if "duplicate" not in str(e).lower() and "already exists" not in str(e).lower():
            raise
'''


def _make_widgets_db(db_path: Path) -> None:
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("CREATE TABLE widgets (id INTEGER PRIMARY KEY)")
        conn.commit()
    finally:
        conn.close()


def _columns(db_path: Path, table: str) -> set[str]:
    conn = sqlite3.connect(db_path)
    try:
        cursor = conn.execute(f"PRAGMA table_info({table})")
        return {row[1] for row in cursor.fetchall()}
    finally:
        conn.close()


def _run_migration_via_runner(tmp_path: Path, db_path: Path) -> subprocess.CompletedProcess:
    migration_path = tmp_path / "test_add_widget_color.py"
    migration_path.write_text(ASYNC_STYLE_MIGRATION, encoding="utf-8")

    env = {
        **os.environ,
        "DATABASE_URL": f"sqlite+aiosqlite:///{db_path}",
        "PYTHONPATH": str(BACKEND_DIR),
    }
    return subprocess.run(
        [sys.executable, str(RUNNER), str(migration_path)],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_runner_actually_executes_async_run_migration(tmp_path):
    """Happy path: an async-style migration's ALTER TABLE really runs."""
    db_path = tmp_path / "widgets.db"
    _make_widgets_db(db_path)
    assert "color" not in _columns(db_path, "widgets")

    result = _run_migration_via_runner(tmp_path, db_path)

    assert result.returncode == 0, result.stderr
    assert "color" in _columns(db_path, "widgets")


def test_runner_is_idempotent_on_second_run(tmp_path):
    """Edge: running twice must not fail (matches the try/except-duplicate
    pattern every async-style migration uses)."""
    db_path = tmp_path / "widgets.db"
    _make_widgets_db(db_path)

    first = _run_migration_via_runner(tmp_path, db_path)
    assert first.returncode == 0, first.stderr

    second = _run_migration_via_runner(tmp_path, db_path)
    assert second.returncode == 0, second.stderr
    assert "color" in _columns(db_path, "widgets")


def test_runner_propagates_failure_for_a_genuine_error(tmp_path):
    """Failure: a migration that raises a real (non-duplicate) error must
    make the runner exit non-zero, so update.py's CalledProcessError path
    catches it instead of silently recording ledger success."""
    migration_path = tmp_path / "test_broken_migration.py"
    migration_path.write_text(
        "async def run_migration(db):\n"
        "    raise RuntimeError('boom')\n",
        encoding="utf-8",
    )
    db_path = tmp_path / "widgets.db"
    _make_widgets_db(db_path)

    env = {
        **os.environ,
        "DATABASE_URL": f"sqlite+aiosqlite:///{db_path}",
        "PYTHONPATH": str(BACKEND_DIR),
    }
    result = subprocess.run(
        [sys.executable, str(RUNNER), str(migration_path)],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert result.returncode != 0
    assert "boom" in result.stderr
