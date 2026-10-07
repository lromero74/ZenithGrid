"""Characterization pins for the paper-account row-lock helper.

These tests were written BEFORE the DB row-lock machinery was moved out of
``paper_trading_client.py`` into ``paper_balance_locking.py``. They pin the
observable contract of ``lock_account_row`` / ``_dialect_supports_row_lock``
exactly as it behaved at the time of the move, so the move can be proved
behaviour-identical rather than merely "tests still pass".

What is pinned:

1. On a row-lock dialect (postgresql/mysql/mariadb) the emitted statement
   carries ``FOR UPDATE``.
2. On sqlite the statement carries NO ``FOR UPDATE`` (SQLite has no row-level
   locking; the process-local lock is the fallback).
3. ``populate_existing=True`` is applied on EVERY dialect -- it is what
   refreshes the identity-map copy and prevents the lost update.
4. The dialect probe resolves the dialect by ATTRIBUTE access (``db.bind``)
   and degrades to ``False`` for a mock/odd bind rather than trusting a Mock.
"""

import pytest
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy import select

from app.exchange_clients import paper_trading_client
from app.exchange_clients.paper_balance_locking import (
    _ROW_LOCK_DIALECTS,
    _dialect_supports_row_lock,
    lock_account_row,
)
from app.models import Account, User
from app.utils.timeutil import utcnow


# ---------------------------------------------------------------------------
# Fakes: a session whose dialect we choose, capturing the emitted statement
# ---------------------------------------------------------------------------


class _FakeBind:
    def __init__(self, dialect_name):
        self.dialect = type("_D", (), {"name": dialect_name})()


class _CapturingSession:
    """Minimal async session stand-in: records the statement it is handed."""

    def __init__(self, dialect_name):
        self.bind = _FakeBind(dialect_name)
        self.sync_session = None
        self.statements = []
        self._result = object()

    async def execute(self, stmt):
        self.statements.append(stmt)
        return self._Result(self._result)

    class _Result:
        def __init__(self, value):
            self._value = value

        def scalar_one_or_none(self):
            return self._value


def _has_for_update(stmt):
    """True when the statement emits FOR UPDATE on the postgresql compiler."""
    return "FOR UPDATE" in str(stmt.compile(dialect=postgresql.dialect()))


def _populate_existing(stmt):
    return stmt._execution_options.get("populate_existing")


# ---------------------------------------------------------------------------
# Dialect probe
# ---------------------------------------------------------------------------


class TestDialectProbe:
    @pytest.mark.parametrize("dialect", ["postgresql", "postgres", "mysql", "mariadb"])
    def test_row_lock_dialect_is_detected(self, dialect):
        assert _dialect_supports_row_lock(_CapturingSession(dialect)) is True

    def test_sqlite_has_no_row_lock(self):
        assert _dialect_supports_row_lock(_CapturingSession("sqlite")) is False

    def test_sqlite_is_deliberately_excluded_from_the_dialect_set(self):
        """If sqlite were ever added, the fallback story above would be a lie."""
        assert "sqlite" not in _ROW_LOCK_DIALECTS

    def test_odd_bind_degrades_to_no_row_lock(self):
        """A Mock bind must not be trusted as a dialect name."""

        class _MockBind:
            dialect = object()  # .name is not a str

        class _OddSession:
            bind = _MockBind()
            sync_session = None

        assert _dialect_supports_row_lock(_OddSession()) is False

    def test_probe_uses_attribute_access_not_get_bind(self):
        """db.bind must be read as an attribute.

        Calling ``get_bind()`` on an AsyncMock builds a coroutine nobody
        awaits, which emits RuntimeWarning -- the repo has a ZERO-WARNINGS
        rule.
        """
        session = _CapturingSession("postgresql")
        assert not hasattr(type(session), "get_bind")
        assert _dialect_supports_row_lock(session) is True


# ---------------------------------------------------------------------------
# Statement shape: FOR UPDATE only on row-lock dialects
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestLockAccountRowStatement:
    async def test_applies_for_update_on_row_lock_dialect(self):
        db = _CapturingSession("postgresql")
        await lock_account_row(db, 7)
        (stmt,) = db.statements
        assert _has_for_update(stmt) is True

    async def test_no_for_update_on_sqlite(self):
        db = _CapturingSession("sqlite")
        await lock_account_row(db, 7)
        (stmt,) = db.statements
        assert _has_for_update(stmt) is False

    async def test_populate_existing_applied_on_row_lock_dialect(self):
        db = _CapturingSession("postgresql")
        await lock_account_row(db, 7)
        (stmt,) = db.statements
        assert _populate_existing(stmt) is True

    async def test_populate_existing_applied_on_sqlite_too(self):
        db = _CapturingSession("sqlite")
        await lock_account_row(db, 7)
        (stmt,) = db.statements
        assert _populate_existing(stmt) is True

    async def test_selects_the_account_row_by_id(self):
        db = _CapturingSession("postgresql")
        await lock_account_row(db, 4242)
        (stmt,) = db.statements
        compiled = stmt.compile(dialect=postgresql.dialect())
        assert "accounts" in str(compiled).lower()
        assert "4242" in str(compiled.params) + str(compiled)

    async def test_returns_the_scalar_row(self):
        db = _CapturingSession("postgresql")
        result = await lock_account_row(db, 1)
        assert result is db._result

    async def test_sqlite_statement_compiles_for_sqlite(self):
        db = _CapturingSession("sqlite")
        await lock_account_row(db, 7)
        (stmt,) = db.statements
        # Must not raise, and must still be a plain SELECT.
        text = str(stmt.compile(dialect=sqlite.dialect()))
        assert "FOR UPDATE" not in text
        assert "SELECT" in text.upper()


# ---------------------------------------------------------------------------
# Against the real test DB (SQLite by default): the degraded path still works
# ---------------------------------------------------------------------------


class TestAgainstRealSession:
    @pytest.mark.asyncio
    async def test_round_trip_on_the_test_db(self, async_engine, db_session):
        if async_engine.dialect.name in ("postgresql", "postgres"):
            pytest.skip("covered by the PostgreSQL row-lock tests")

        user = User(
            email="locking-characterization@example.com",
            hashed_password="x",
            is_active=True,
            created_at=utcnow(),
        )
        db_session.add(user)
        await db_session.flush()
        account = Account(
            user_id=user.id,
            name="Locking Characterization",
            type="cex",
            exchange="coinbase",
            is_active=True,
            is_paper_trading=True,
            paper_balances='{"USD": 10.0}',
        )
        db_session.add(account)
        await db_session.commit()

        session_maker = async_sessionmaker(
            async_engine, class_=AsyncSession, expire_on_commit=False
        )
        async with session_maker() as db:
            assert _dialect_supports_row_lock(db) is False
            locked = await lock_account_row(db, account.id)
            assert locked is not None and locked.id == account.id
            await db.rollback()

    @pytest.mark.asyncio
    async def test_populate_existing_refreshes_a_stale_identity_map_entry(
        self, async_engine, db_session
    ):
        """The stale-instance hazard populate_existing exists to prevent.

        SELECT the row into the session, let another writer change it, then
        lock_account_row: without populate_existing the caller would get the
        SAME stale instance back. This test proves it does not.
        """
        if async_engine.dialect.name in ("postgresql", "postgres"):
            pytest.skip("SQLite identity-map behaviour is what is being pinned")

        user = User(
            email="locking-stale@example.com",
            hashed_password="x",
            is_active=True,
            created_at=utcnow(),
        )
        db_session.add(user)
        await db_session.flush()
        account = Account(
            user_id=user.id,
            name="Locking Stale",
            type="cex",
            exchange="coinbase",
            is_active=True,
            is_paper_trading=True,
            paper_balances='{"USD": 10.0}',
        )
        db_session.add(account)
        await db_session.commit()

        session_maker = async_sessionmaker(
            async_engine, class_=AsyncSession, expire_on_commit=False
        )
        async with session_maker() as stale_session:
            stale = (await stale_session.execute(
                select(Account).where(Account.id == account.id)
            )).scalar_one_or_none()
            assert stale.paper_balances == '{"USD": 10.0}'

            # Another session writes a new value.
            async with session_maker() as writer:
                other = await lock_account_row(writer, account.id)
                other.paper_balances = '{"USD": 99.0}'
                await writer.commit()

            refreshed = await lock_account_row(stale_session, account.id)
            assert refreshed is not None
            assert json_usd(refreshed.paper_balances) == 99.0, (
                "populate_existing did not refresh the identity-map copy -- "
                "the stale-instance lost update is back"
            )
            await stale_session.rollback()


def json_usd(raw):
    import json

    return json.loads(raw)["USD"]


# ---------------------------------------------------------------------------
# The call sites must keep going through the shared helper
# ---------------------------------------------------------------------------


# The re-export shim is deliberately GONE (CLAUDE.md "Do the Right Thing":
# no re-export shims). paper_trading_client imports only what it calls, and
# every consumer -- the paper-trading router and the tests -- imports the
# locking helpers from paper_balance_locking directly. A shim would mean two
# names for one lock, which is exactly the indirection that hid the deadlock.


def test_paper_trading_client_has_no_re_export_shim():
    """paper_trading_client must expose ONLY the locking helpers it calls.

    The names it does call (``lock_account_row``, ``read_account_row``,
    ``balance_write_lock``) are legitimately present. The ones it does NOT
    call used to be re-exported under ``# noqa: F401`` purely so consumers
    could keep importing them from here; that shim is gone, so a consumer
    that still reaches through it is now an error rather than a silent
    second name for the same lock.
    """
    for name in (
        "_account_balance_lock",
        "_account_balance_locks",
        "_get_account_lock",
        "_ROW_LOCK_DIALECTS",
        "_dialect_supports_row_lock",
    ):
        assert not hasattr(paper_trading_client, name), (
            f"paper_trading_client re-exports {name!r}, which it never calls; "
            "consumers must import the locking helpers from "
            "paper_balance_locking directly"
        )


def test_router_and_client_import_from_the_locking_module():
    """Both production call paths resolve to the SAME lock objects."""
    from app.exchange_clients import paper_trading_client as client_mod
    from app.routers import paper_trading_router

    assert client_mod.lock_account_row is lock_account_row
    assert paper_trading_router.lock_account_row is lock_account_row
    assert paper_trading_router.balance_write_lock is (
        client_mod.balance_write_lock
    )
