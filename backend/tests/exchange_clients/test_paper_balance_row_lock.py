"""The paper-balance read-modify-write must be atomic ACROSS PROCESSES.

``Account.paper_balances`` is mutated as a whole JSON blob: read the row,
mutate the parsed dict, write the blob back. Two writers that read the same
starting value make the second write silently discard the first.

Production runs the two writers in two OS processes -- ``PROCESS_ROLE=web``
serves the deposit/withdraw routes and ``PROCESS_ROLE=trader`` fills paper
orders through ``PaperTradingClient``. A ``threading.Lock`` cannot span two
processes, so the only thing that actually serialises them is a real database
row lock (``SELECT ... FOR UPDATE``) taken inside the same transaction that
later commits the mutated blob.

Tests here:

* ``TestRowLockBlocksSecondSession`` (PostgreSQL only) — two independent
  sessions, exactly as FastAPI's per-request ``get_db`` produces. The second
  ``FOR UPDATE`` must BLOCK until the first commits, and the final persisted
  balance must equal the arithmetic result with no lost update. On SQLite
  ``SELECT ... FOR UPDATE`` does not exist, so this test SKIPS with a reason
  rather than pretending to prove a row lock.
* ``TestSqliteInProcessLockFallback`` — runs on the default in-memory SQLite
  test DB. Proves the degraded path still holds the read-modify-write
  invariant in-process, and that the row-lock helper degrades without raising.
"""

import asyncio
import json

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.exchange_clients import paper_balance_locking
from app.exchange_clients.paper_balance_locking import (
    _account_balance_lock,
    _dialect_supports_row_lock,
    lock_account_row,
)
from app.exchange_clients.paper_trading_client import PaperTradingClient
from app.models import Account, User
from app.utils.timeutil import utcnow


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _make_funded_account(db, *, usd=100.0):
    user = User(
        email="row-lock@example.com",
        hashed_password="x",
        is_active=True,
        created_at=utcnow(),
    )
    db.add(user)
    await db.flush()
    account = Account(
        user_id=user.id,
        name="Row Lock",
        type="cex",
        exchange="coinbase",
        is_active=True,
        is_paper_trading=True,
        paper_balances=json.dumps({"USD": usd, "BTC": 0.0}),
    )
    db.add(account)
    await db.commit()
    return account


def _stored_usd(raw):
    return json.loads(raw)["USD"]


def _pg_only(async_engine):
    """Skip unless the test DB is a real PostgreSQL (row locks need it)."""
    dialect = async_engine.dialect.name
    if dialect not in ("postgresql", "postgres"):
        pytest.skip(
            "SELECT ... FOR UPDATE requires PostgreSQL; the test DB is "
            f"{dialect!r}. SQLite serialises writers with a database-wide lock, "
            "so it cannot demonstrate a row lock at all. Run with "
            "TEST_DATABASE_URL=postgresql+asyncpg://... to exercise this path."
        )


@pytest.fixture
def two_session_maker(async_engine):
    """One DB session per writer, as FastAPI's per-request get_db gives you."""
    return async_sessionmaker(async_engine, class_=AsyncSession, expire_on_commit=False)


# ---------------------------------------------------------------------------
# The production read-modify-write, expressed once
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# PostgreSQL: the row lock must actually block
# ---------------------------------------------------------------------------


class TestRowLockBlocksSecondSession:
    @pytest.mark.asyncio
    async def test_second_session_blocks_until_first_commits(
        self, async_engine, db_session, two_session_maker
    ):
        """Session B's FOR UPDATE must not return while session A holds it."""
        _pg_only(async_engine)
        account = await _make_funded_account(db_session)

        a_holds_lock = asyncio.Event()
        release_a = asyncio.Event()
        b_finished = asyncio.Event()

        async def writer_a():
            async with two_session_maker() as db_a:
                await lock_account_row(db_a, account.id)
                a_holds_lock.set()
                await release_a.wait()
                await db_a.rollback()

        async def writer_b():
            async with two_session_maker() as db_b:
                await lock_account_row(db_b, account.id)
                b_finished.set()

        task_a = asyncio.create_task(writer_a())
        task_b = asyncio.create_task(writer_b())
        try:
            await asyncio.wait_for(a_holds_lock.wait(), timeout=10)

            # Give B every chance to run. It must NOT complete: the row is
            # locked by A's open transaction. (No sleep-based correctness
            # claim -- this asserts the lock HELD, then proves release below.)
            await asyncio.wait([task_b], timeout=1.0)
            assert not task_b.done(), (
                "the second session acquired SELECT ... FOR UPDATE on a row "
                "locked by an open transaction in another session -- there is "
                "no cross-session row lock"
            )
            assert not b_finished.is_set()

            release_a.set()
            await asyncio.wait_for(asyncio.gather(task_a, task_b), timeout=10)
        finally:
            release_a.set()
            for t in (task_a, task_b):
                if not t.done():
                    t.cancel()

        assert b_finished.is_set(), "B never got the row lock after A released it"

    @pytest.mark.asyncio
    async def test_no_lost_update_between_two_sessions(
        self, async_engine, db_session, two_session_maker
    ):
        """25 + 75 into a 100 USD account must persist 200, cross-session.

        Writer A locks the row, reads it, and parks with its transaction still
        open. Writer B then attempts the same lock-and-write on its OWN session
        and must be blocked -- which is precisely the cross-process case the
        process-local threading.Lock cannot cover. When A commits, B unblocks,
        re-reads A's committed value, and applies its delta on top: 100 + 25 +
        75 = 200, with no lost update.
        """
        _pg_only(async_engine)
        account = await _make_funded_account(db_session)

        a_has_read = asyncio.Event()
        release_a = asyncio.Event()

        async def writer_a():
            async with two_session_maker() as db_a:
                account_a = await lock_account_row(db_a, account.id)
                balances = json.loads(account_a.paper_balances)
                a_has_read.set()
                # Park with the transaction (and therefore the row lock) open.
                await release_a.wait()
                balances["USD"] = balances["USD"] + 25.0
                account_a.paper_balances = json.dumps(balances)
                await db_a.commit()
                return balances["USD"]

        async def writer_b():
            async with two_session_maker() as db_b:
                account_b = await lock_account_row(db_b, account.id)
                balances = json.loads(account_b.paper_balances)
                balances["USD"] = balances["USD"] + 75.0
                account_b.paper_balances = json.dumps(balances)
                await db_b.commit()
                return balances["USD"]

        task_a = asyncio.create_task(writer_a())
        task_b = None
        try:
            await asyncio.wait_for(a_has_read.wait(), timeout=10)
            task_b = asyncio.create_task(writer_b())
            # B must be blocked on A's row lock, not silently completing.
            await asyncio.wait([task_b], timeout=1.0)
            assert not task_b.done(), (
                "writer B completed its lock+read+write while writer A still "
                "held the row lock -- the read-modify-write is not atomic "
                "across sessions"
            )
            release_a.set()
            assert await asyncio.wait_for(task_a, timeout=10) == 125.0
            assert await asyncio.wait_for(task_b, timeout=10) == 200.0
        finally:
            release_a.set()
            for task in (task_a, task_b):
                if task is not None and not task.done():
                    task.cancel()

        fresh = await db_session.get(Account, account.id)
        await db_session.refresh(fresh)
        assert _stored_usd(fresh.paper_balances) == 200.0, (
            "lost update: the persisted balance is not the arithmetic result "
            f"of both deposits (got {_stored_usd(fresh.paper_balances)!r})"
        )


# ---------------------------------------------------------------------------
# SQLite fallback: still correct in-process, and the helper degrades
# ---------------------------------------------------------------------------


class TestSqliteInProcessLockFallback:
    @pytest.mark.asyncio
    async def test_concurrent_client_adjust_balance_keeps_arithmetic(
        self, async_engine, db_session
    ):
        """Two clients adjusting the same paper account must not lose a write.

        On SQLite there is no ``FOR UPDATE``, so the in-process lock is the
        only guard available; this proves that degraded path still holds the
        invariant (and is the reason the process-local lock is kept).
        """
        if async_engine.dialect.name == "postgresql":
            pytest.skip("SQLite fallback behaviour; covered by the row-lock tests on PostgreSQL")
        account = await _make_funded_account(db_session)
        session_maker = async_sessionmaker(
            async_engine, class_=AsyncSession, expire_on_commit=False
        )

        clients = [
            PaperTradingClient(account, session_maker=session_maker)
            for _ in range(2)
        ]

        async def adjust(client, amount):
            async with _account_balance_lock(account.id):
                await client._reload_balances()
                client.balances["USD"] = client.balances.get("USD", 0.0) + amount
                await client._save_balances()

        await asyncio.gather(adjust(clients[0], 25.0), adjust(clients[1], 75.0))

        fresh = await db_session.get(Account, account.id)
        await db_session.refresh(fresh)
        assert _stored_usd(fresh.paper_balances) == 200.0

    @pytest.mark.asyncio
    async def test_lock_account_row_degrades_without_raising_on_sqlite(
        self, async_engine, db_session
    ):
        """The row-lock helper must be a no-op-safe SELECT on SQLite."""
        if async_engine.dialect.name == "postgresql":
            pytest.skip("fallback path is the SQLite behaviour")
        account = await _make_funded_account(db_session)

        session_maker = async_sessionmaker(
            async_engine, class_=AsyncSession, expire_on_commit=False
        )
        async with session_maker() as db:
            assert _dialect_supports_row_lock(db) is False
            locked = await lock_account_row(db, account.id)
            assert locked is not None
            assert locked.id == account.id
            await db.rollback()

    @pytest.mark.asyncio
    async def test_router_reload_takes_the_row_lock(
        self, async_engine, db_session, monkeypatch
    ):
        """The router's reload must issue a row-lock SELECT, not a plain one.

        Runs on SQLite: it asserts the shared helper is what both paths use,
        so the router cannot silently regress to an unlocked SELECT.
        """
        from app.routers import paper_trading_router

        user = User(
            email="row-lock-router@example.com",
            hashed_password="x",
            is_active=True,
            created_at=utcnow(),
        )
        db_session.add(user)
        await db_session.flush()
        account = Account(
            user_id=user.id,
            name="Row Lock Router",
            type="cex",
            exchange="coinbase",
            is_active=True,
            is_paper_trading=True,
            paper_balances=json.dumps({"USD": 100.0}),
        )
        db_session.add(account)
        await db_session.commit()

        # Patch at the REAL module: paper_trading_client no longer re-exports
        # these names, and the router imports them from paper_balance_locking,
        # so that is the single place a spy can reach both call paths.
        called = []
        real_lock = paper_balance_locking.lock_account_row

        async def spy(db, account_id):
            called.append(account_id)
            return await real_lock(db, account_id)

        monkeypatch.setattr(paper_balance_locking, "lock_account_row", spy)
        # The router imports the helper by name, so its own module attribute
        # has to be spied too for the router path to reach the spy. Both names
        # exist for real now -- no raising=False needed.
        monkeypatch.setattr(
            paper_trading_router, "lock_account_row", spy
        )

        await paper_trading_router.deposit_to_paper_account(
            "USD", 5.0, current_user=user, db=db_session
        )
        assert account.id in called, (
            "the deposit path did not take the shared row-lock helper"
        )
