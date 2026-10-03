"""Lock SPLIT on the paper-balance path: which lock, on which dialect.

The defect this file pins: ``PaperTradingClient`` used to take BOTH the
process-local ``_account_balance_lock`` and the database row lock
(``SELECT ... FOR UPDATE``) around the same balance read-modify-write. The two
locks are acquired in a fixed order but released in two different orders, and
the row lock outlives the process lock (it is held by the surrounding
transaction, not by the ``with`` block), so two tasks in one process can form
a cycle that PostgreSQL cannot see:

    A: get_all_balances()  -> process lock (released) + ROW LOCK on tx1 (held)
    B: get_all_balances()  -> process lock (held) ... blocked on A's row lock
    A: place_order()       -> waits for the process lock B holds  -> deadlock

Two independent invariants are pinned here:

1. THE SPLIT. On a row-lock dialect (postgresql/mysql/mariadb) the
   process-local lock is NOT acquired at all -- the row lock already
   serialises same-process writers, because each writer uses its own session.
   On SQLite (no row-level locking) the process-local lock IS acquired.
   Asserted directly: the test holds the real per-account ``threading.Lock``
   and the write path must either sail past it (row-lock dialect) or visibly
   block on it (SQLite). Nothing is inferred from timing of the DB.
2. READS TAKE NO ROW LOCK. ``get_all_balances`` / ``get_accounts`` must emit a
   plain SELECT. A read that FOR UPDATEs serialises the whole account for an
   entire trading transaction, price fetches included.

The end-to-end proof that the split cannot deadlock lives in
``test_paper_balance_deadlock.py`` (PostgreSQL only).
"""

import asyncio
import json

import pytest
from sqlalchemy.dialects import postgresql

from app.exchange_clients.paper_balance_locking import _get_account_lock
from app.exchange_clients.paper_trading_client import PaperTradingClient
from app.models import Account, User
from app.utils.timeutil import utcnow


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _make_funded_account(db, *, usd=100.0):
    user = User(
        email="lock-split@example.com",
        hashed_password="x",
        is_active=True,
        created_at=utcnow(),
    )
    db.add(user)
    await db.flush()
    account = Account(
        user_id=user.id,
        name="Lock Split",
        type="cex",
        exchange="coinbase",
        is_active=True,
        is_paper_trading=True,
        paper_balances=json.dumps({"USD": usd, "BTC": 0.0}),
    )
    db.add(account)
    await db.commit()
    return account


class _DialectOverride:
    """Session proxy that REPORTS a different dialect name to the locking code.

    The point of the split test is which lock is chosen for a given dialect
    name, so the test needs to be able to present a row-lock dialect name
    while running against the default SQLite test DB (which has no row-level
    locking). SQLAlchemy's SQLite compiler drops FOR UPDATE from the emitted
    SQL, so the row-lock statement still executes -- only the DIALECT DECISION
    is under test here, and it is made from the name.
    """

    def __init__(self, session, dialect_name):
        self._session = session
        self.bind = type("_B", (), {"dialect": type("_D", (), {"name": dialect_name})()})()

    def __getattr__(self, name):
        return getattr(self._session, name)


class _CapturingSession:
    """Async session stand-in that records every statement it is handed."""

    def __init__(self, dialect_name, paper_balances='{"USD": 100.0, "BTC": 0.0}'):
        self.bind = type("_B", (), {"dialect": type("_D", (), {"name": dialect_name})()})()
        self.sync_session = None
        self.statements = []
        self._row = Account(id=1, paper_balances=paper_balances)

    async def execute(self, stmt):
        self.statements.append(stmt)
        return self._Result(self._row)

    async def flush(self):
        return None

    class _Result:
        def __init__(self, value):
            self._value = value

        def scalar_one_or_none(self):
            return self._value


def _has_for_update(stmt):
    return "FOR UPDATE" in str(stmt.compile(dialect=postgresql.dialect()))


# ---------------------------------------------------------------------------
# 1. THE SPLIT -- asserted directly, not inferred
# ---------------------------------------------------------------------------


class TestProcessLockIsOnlyTakenOnDialectWithoutRowLocks:
    @pytest.mark.parametrize(
        "dialect", ["postgresql", "postgres", "mysql", "mariadb"]
    )
    @pytest.mark.asyncio
    async def test_row_lock_dialect_does_not_acquire_the_process_lock(
        self, db_session, dialect
    ):
        """Any row-lock dialect: holding the process lock must not block.

        The test holds the REAL per-account ``threading.Lock`` for the whole
        write. If the client tried to take it, the write would block; the
        ``wait_for`` therefore proves the lock was never requested. The split
        is by dialect NAME, so every name in the row-lock set is covered.
        """
        account = await _make_funded_account(db_session)
        client = PaperTradingClient(account, session_maker=None)
        session = _DialectOverride(db_session, dialect)

        held = _get_account_lock(account.id)
        assert held.acquire(blocking=False), "test could not take the process lock"

        try:
            with client.use_db_session(session):
                await asyncio.wait_for(
                    client.adjust_balance("USD", 5.0), timeout=5.0
                )
        finally:
            held.release()

        await db_session.refresh(account)
        assert json.loads(account.paper_balances)["USD"] == 105.0

    @pytest.mark.asyncio
    async def test_sqlite_dialect_does_acquire_the_process_lock(self, db_session):
        """SQLite: with no row-level locking the process lock is the guard.

        Same setup, real dialect. The write MUST visibly block while the
        process lock is held elsewhere, and complete once it is released --
        an in-process mutual exclusion that would otherwise not exist.
        """
        if db_session.bind.dialect.name != "sqlite":
            pytest.skip(
                "this is the SQLite branch of the split; the test DB is "
                f"{db_session.bind.dialect.name!r}. The SQLite branch runs "
                "on the default in-memory SQLite suite."
            )
        account = await _make_funded_account(db_session)
        client = PaperTradingClient(account, session_maker=None)

        held = _get_account_lock(account.id)
        assert held.acquire(blocking=False), "test could not take the process lock"

        try:
            with client.use_db_session(db_session):
                task = asyncio.create_task(client.adjust_balance("USD", 5.0))
                await asyncio.wait([task], timeout=0.5)
                assert not task.done(), (
                    "the write path completed while another holder owned the "
                    "process-local lock -- on SQLite that lock is the ONLY "
                    "guard, so it was not taken"
                )
                held.release()
                await asyncio.wait_for(task, timeout=10)
        finally:
            if held.locked():
                held.release()

        await db_session.refresh(account)
        assert json.loads(account.paper_balances)["USD"] == 105.0

    # ---------------------------------------------------------------------------
    # 2. READ PATHS TAKE NO ROW LOCK
    # ---------------------------------------------------------------------------


class TestReadPathsTakeNoRowLock:
    @pytest.mark.asyncio
    async def test_get_all_balances_emits_no_for_update(self, db_session):
        account = await _make_funded_account(db_session)
        client = PaperTradingClient(account)
        spy = _CapturingSession("postgresql")

        with client.use_db_session(spy):
            balances = await client.get_all_balances()

        assert balances["USD"] == 100.0
        assert spy.statements, "get_all_balances issued no statement at all"
        for stmt in spy.statements:
            assert not _has_for_update(stmt), (
                "a balance READ took SELECT ... FOR UPDATE -- that serialises "
                "the whole account for the enclosing transaction"
            )

    @pytest.mark.asyncio
    async def test_get_accounts_force_fresh_emits_no_for_update(self, db_session):
        account = await _make_funded_account(db_session)
        client = PaperTradingClient(account)
        spy = _CapturingSession("postgresql")

        with client.use_db_session(spy):
            accounts = await client.get_accounts(force_fresh=True)

        assert any(a["currency"] == "USD" for a in accounts)
        assert spy.statements, "get_accounts(force_fresh=True) issued no statement"
        for stmt in spy.statements:
            assert not _has_for_update(stmt), (
                "get_accounts(force_fresh=True) took SELECT ... FOR UPDATE on "
                "a read path"
            )

    @pytest.mark.asyncio
    async def test_write_path_still_takes_the_row_lock(self, db_session):
        """Contrast case: dropping the read lock must not drop the write lock."""
        account = await _make_funded_account(db_session)
        client = PaperTradingClient(account)
        spy = _CapturingSession("postgresql")

        with client.use_db_session(spy):
            await client.adjust_balance("USD", 5.0)

        assert any(_has_for_update(stmt) for stmt in spy.statements), (
            "the balance WRITE path no longer takes SELECT ... FOR UPDATE -- "
            "that is the cross-process guard for Account.paper_balances"
        )


class _RollingSession:  # pragma: no cover - never instantiated
    async def add(self, obj):
        return None

    async def flush(self):
        return None

    async def commit(self):
        return None
