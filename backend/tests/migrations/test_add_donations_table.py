"""
Tests for backend/migrations/add_donations_table.py

This migration is the canonical dialect-unsafe migration: it creates the
`donations` table with `id SERIAL PRIMARY KEY` (PostgreSQL-only syntax, a
syntax error on SQLite) and seeds `donation_goal_monthly` with
`ON CONFLICT (key) DO NOTHING`. Both statements were wrapped in a broad
`except Exception` that only re-raised when the message contained
"already exists", so on SQLite the syntax error was swallowed and the
migration still logged "Created donations table" / "Seeded ..." while
having created nothing.

These tests run the real `run_migration(db)` coroutine against an in-memory
SQLite database (via aiosqlite, the same driver the app uses) and assert the
table, its indexes and the seed row actually exist afterwards.

Covers:
- run_migration(): creates the donations table with the expected columns
- run_migration(): creates the donations indexes
- run_migration(): seeds the donation_goal_monthly setting exactly once
- run_migration(): is idempotent (a second run is a no-op, not a failure)
- run_migration(): propagates a genuine failure instead of swallowing it
"""

import importlib.util
import os
import sys

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

_MIGRATIONS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "migrations"))
_MIGRATION_PATH = os.path.join(_MIGRATIONS_DIR, "add_donations_table.py")


def _load_migration():
    """Load add_donations_table.py as a module at runtime."""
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

    spec = importlib.util.spec_from_file_location("add_donations_table", _MIGRATION_PATH)
    if spec is None:
        raise ImportError(f"Migration file not found: {_MIGRATION_PATH}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


migration = _load_migration()


# The `settings` table the seed INSERT targets, matching
# backend/app/models/system.py::Setting (key is UNIQUE).
_SETTINGS_SQL = """
CREATE TABLE settings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key VARCHAR UNIQUE,
    value VARCHAR,
    value_type VARCHAR,
    description TEXT
)
"""


async def _fresh_session(bootstrap_sql=_SETTINGS_SQL):
    """In-memory SQLite session with the minimal pre-existing schema."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    session = AsyncSession(engine)
    if bootstrap_sql:
        for statement in [s.strip() for s in bootstrap_sql.split(";") if s.strip()]:
            await session.execute(text(statement))
        await session.commit()
    return engine, session


async def _table_names(session):
    result = await session.execute(
        text("SELECT name FROM sqlite_master WHERE type='table'")
    )
    return {row[0] for row in result.fetchall()}


async def _index_names(session):
    result = await session.execute(
        text("SELECT name FROM sqlite_master WHERE type='index'")
    )
    return {row[0] for row in result.fetchall()}


async def _columns(session, table):
    result = await session.execute(text(f"PRAGMA table_info({table})"))
    return {row[1] for row in result.fetchall()}


class TestDonationsTable:
    async def test_creates_donations_table_with_expected_columns(self):
        engine, session = await _fresh_session()
        try:
            await migration.run_migration(session)

            tables = await _table_names(session)
            assert "donations" in tables, (
                f"donations table was not created on SQLite (tables: {tables})"
            )

            cols = await _columns(session, "donations")
            expected = {
                "id", "user_id", "amount", "currency", "payment_method",
                "tx_reference", "donor_name", "notes", "status",
                "confirmed_by", "donation_date", "created_at", "updated_at",
            }
            assert expected.issubset(cols), f"missing cols: {expected - cols}"
        finally:
            await session.close()
            await engine.dispose()

    async def test_id_column_is_autoincrementing_on_sqlite(self):
        """`SERIAL` must degrade to INTEGER PRIMARY KEY AUTOINCREMENT."""
        engine, session = await _fresh_session()
        try:
            await migration.run_migration(session)

            result = await session.execute(
                text("SELECT sql FROM sqlite_master WHERE type='table' AND name='donations'")
            )
            create_sql = result.fetchone()[0]
            assert "SERIAL" not in create_sql
            assert "INTEGER PRIMARY KEY AUTOINCREMENT" in create_sql
        finally:
            await session.close()
            await engine.dispose()

    async def test_creates_donations_indexes(self):
        engine, session = await _fresh_session()
        try:
            await migration.run_migration(session)

            indexes = await _index_names(session)
            for name in (
                "ix_donations_user_id",
                "ix_donations_status",
                "ix_donations_donation_date",
            ):
                assert name in indexes, f"missing index {name}"
        finally:
            await session.close()
            await engine.dispose()

    async def test_seeds_donation_goal_monthly_setting(self):
        engine, session = await _fresh_session()
        try:
            await migration.run_migration(session)

            result = await session.execute(
                text("SELECT value, value_type FROM settings WHERE key = 'donation_goal_monthly'")
            )
            row = result.fetchone()
            assert row is not None, "donation_goal_monthly setting was not seeded"
            assert row[0] == "100"
            assert row[1] == "float"
        finally:
            await session.close()
            await engine.dispose()

    async def test_is_idempotent(self):
        engine, session = await _fresh_session()
        try:
            await migration.run_migration(session)
            await migration.run_migration(session)  # must not raise

            result = await session.execute(
                text("SELECT COUNT(*) FROM settings WHERE key = 'donation_goal_monthly'")
            )
            assert result.fetchone()[0] == 1
        finally:
            await session.close()
            await engine.dispose()

    async def test_propagates_genuine_seed_failure(self, caplog):
        """A seed that really fails must raise, not be swallowed as
        "already exists or error"."""
        # `settings` exists but has no `key` column, so the seed INSERT fails.
        engine, session = await _fresh_session(
            "CREATE TABLE settings (id INTEGER PRIMARY KEY AUTOINCREMENT, unrelated TEXT)"
        )
        try:
            with pytest.raises(Exception):
                await migration.run_migration(session)
        finally:
            await session.close()
            await engine.dispose()

    async def test_propagates_genuine_ddl_failure(self, monkeypatch):
        """The CREATE must not be wrapped in a swallow-all.

        Before the fix, a non-"already exists" DDL error was re-raised but a
        *syntax* error was silently swallowed and still logged as
        "Created donations table". Making the first execute() raise proves the
        failure reaches the caller instead of being reported as success.
        """
        engine, session = await _fresh_session()
        try:
            calls = {"n": 0}
            real_execute = session.execute

            async def failing_execute(*args, **kwargs):
                calls["n"] += 1
                if calls["n"] == 1:
                    raise RuntimeError("boom")
                return await real_execute(*args, **kwargs)

            monkeypatch.setattr(session, "execute", failing_execute)
            with pytest.raises(RuntimeError, match="boom"):
                await migration.run_migration(session)
        finally:
            await session.close()
            await engine.dispose()

    async def test_uses_the_sqlite_ddl_when_not_is_postgres(self, monkeypatch):
        monkeypatch.setattr(migration, "is_postgres", lambda: False, raising=False)
        engine, session = await _fresh_session()
        try:
            await migration.run_migration(session)
            result = await session.execute(
                text("SELECT sql FROM sqlite_master WHERE type='table' AND name='donations'")
            )
            assert result.fetchone()[0].startswith("CREATE TABLE donations")
            # And the PK actually auto-assigns ids.
            await session.execute(
                text("INSERT INTO donations (amount, payment_method) VALUES (1.0, 'card')")
            )
            await session.commit()
            result = await session.execute(text("SELECT id FROM donations"))
            assert result.fetchone()[0] is not None
        finally:
            await session.close()
            await engine.dispose()
