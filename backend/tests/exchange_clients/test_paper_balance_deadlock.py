"""PROOF: two paper-trading tasks on one account cannot deadlock.

The defect
----------
``PaperTradingClient`` took BOTH the process-local ``_account_balance_lock``
and the database row lock (``SELECT ... FOR UPDATE``) around the same balance
read-modify-write. The process lock is released at the end of its ``with``
block; the row lock is held by the surrounding TRANSACTION and lives until
that transaction commits. Two tasks in one process can therefore form a cycle
that PostgreSQL's deadlock detector CANNOT see, because one edge of the cycle
is a Python ``threading.Lock``:

    task A (session tx1): get_all_balances()
        -> takes the process lock, releases it
        -> takes FOR UPDATE on tx1  ... HELD until tx1 commits
    task B (session tx2): get_all_balances()
        -> takes the process lock   ... HELD
        -> blocks inside FOR UPDATE, waiting for A's row lock
    task A: place_order()
        -> waits for the process lock B holds   -> DEADLOCK

Both coroutines hang forever holding pool connections. Demo accounts run four
bots each, so this is reachable in production.

Why a blocking test is not enough
----------------------------------
``TestRowLockBlocksSecondSession`` proves B blocks while A holds the row lock.
A blocking test and a deadlock are indistinguishable if you only assert the
block. So this file asserts COMPLETION, under an explicit
``asyncio.wait_for`` deadline: the whole interleaved sequence must finish and
produce the correct arithmetic. On the pre-fix code this raises
``TimeoutError`` (a real hang, caught) instead of hanging the suite.

Determinism: no sleeps. The interleaving is placed with explicit
``asyncio.Event`` rendezvous points -- A parks holding its open transaction
(row lock held) until B has entered its read, which is precisely the ordering
that deadlocks.
"""

import asyncio
import json

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.exchange_clients.paper_trading_client import PaperTradingClient
from app.models import Account, User
from app.utils.timeutil import utcnow

# Short enough that a real deadlock surfaces in seconds, generous enough that
# a healthy pass is never a flake on a loaded CI box.
DEADLINE_SECONDS = 15.0


def _pg_only(async_engine):
    """Skip unless the test DB is a real PostgreSQL (row locks need it)."""
    dialect = async_engine.dialect.name
    if dialect not in ("postgresql", "postgres"):
        pytest.skip(
            "the lock-ordering deadlock needs a real SELECT ... FOR UPDATE; "
            f"the test DB is {dialect!r}, which has no row-level locking at "
            "all and therefore cannot deadlock this way. Run with "
            "TEST_DATABASE_URL=postgresql+asyncpg://... to exercise this path."
        )


async def _make_funded_account(db, *, usd=100.0):
    user = User(
        email="deadlock@example.com",
        hashed_password="x",
        is_active=True,
        created_at=utcnow(),
    )
    db.add(user)
    await db.flush()
    account = Account(
        user_id=user.id,
        name="Deadlock",
        type="cex",
        exchange="coinbase",
        is_active=True,
        is_paper_trading=True,
        paper_balances=json.dumps({"USD": usd, "BTC": 0.0}),
    )
    db.add(account)
    await db.commit()
    return account


class _StubPriceClient:
    """Paper fills need a price; the deadlock is not about the price."""

    async def get_current_price(self, product_id):
        return 0.05


class _ReadInFlightSession:
    """Session proxy that announces when its caller is about to run a SELECT.

    B needs to be INSIDE its balance read -- holding the process-local lock,
    about to block on A's row lock -- before A attempts its write. Signalling
    from B's own task body is not enough: B has not necessarily acquired the
    lock by then, so A could take it first and there would be no cycle at all.
    Signalling here, immediately before the statement executes, makes the
    ordering deterministic: on the pre-fix code B provably holds the process
    lock at the moment A goes for it.

    Everything else is delegated, so the code under test is the production
    path.
    """

    def __init__(self, session, entered_read):
        self._session = session
        self._entered_read = entered_read

    def __getattr__(self, name):
        return getattr(self._session, name)

    async def execute(self, *args, **kwargs):
        self._entered_read.set()
        return await self._session.execute(*args, **kwargs)


async def _backend_pid(session):
    """Server-side PID of the connection behind ``session``."""
    conn = await session.connection()
    raw = await conn.get_raw_connection()
    return raw.driver_connection.get_server_pid()


async def _force_release_locks(dbs, pids):
    """Break a deadlock the test itself created, so the run can end.

    On the pre-fix code the two tasks are genuinely wedged: A spins on the
    process-local lock, B sits in ``SELECT ... FOR UPDATE`` waiting for A's
    row lock. Cancelling them is not enough -- ``ROLLBACK`` on either
    connection can itself queue behind the lock the other holds, so teardown
    would hang and the suite would never report the failure. Terminating the
    two backends server-side releases every lock they hold, unambiguously.

    Deliberately scoped to the PIDs this test opened: nothing else on the
    test database may be touched.
    """
    for pid in pids:
        try:
            await asyncio.wait_for(
                dbs.execute(text("SELECT pg_terminate_backend(:pid)"), {"pid": pid}),
                timeout=5.0,
            )
        except Exception:
            # Cleanup is best-effort: the assertion about the deadlock has
            # already been made, and a failure here must not mask it.
            pass


class TestReadThenWriteFromTwoTasksCompletes:
    """The exact interleaving from the defect report, asserted to COMPLETE."""

    @pytest.mark.asyncio
    async def test_interleaved_read_then_write_from_two_tasks_completes(
        self, async_engine, db_session
    ):
        _pg_only(async_engine)
        account = await _make_funded_account(db_session)
        session_maker = async_sessionmaker(
            async_engine, class_=AsyncSession, expire_on_commit=False
        )

        a_has_read = asyncio.Event()   # A has read, its tx (row lock) still open
        b_has_entered_read = asyncio.Event()
        # B reads (blocking behind A's row lock on the pre-fix code), then
        # waits for A to commit before it writes. Set by A on its way out --
        # so on the pre-fix code, where A can never get out, B waits forever
        # too, and the pair is a genuine deadlock rather than a stalled test.
        release_b = asyncio.Event()
        # Set only on the way OUT of each task body. On a timeout the whole
        # gather is cancelled and every task reads as ``done()``, so completion
        # has to be recorded explicitly to say WHICH task never got out.
        finished = set()

        pids = []

        async def task_a():
            """A: read (holds row lock on tx1) ... then WRITE."""
            async with session_maker() as db_a:
                pids.append(await _backend_pid(db_a))
                client_a = PaperTradingClient(
                    account, session_maker=session_maker, real_client=_StubPriceClient()
                )
                with client_a.use_db_session(db_a):
                    # READ path. Pre-fix: FOR UPDATE on tx_a, held until commit.
                    await client_a.get_all_balances()
                    a_has_read.set()
                    # Let B enter its read and stall behind A's row lock.
                    await b_has_entered_read.wait()
                    # WRITE path. Pre-fix: A waits for the process lock that
                    # B is holding while blocked on A's row lock -> deadlock.
                    await client_a.adjust_balance("USD", 25.0)
                await db_a.commit()
            finished.add("A")
            # Only now may B write: A's row lock is gone with its commit.
            release_b.set()

        async def task_b():
            """B: read (stalls behind A's row lock) ... then WRITE."""
            async with session_maker() as db_b:
                pids.append(await _backend_pid(db_b))
                client_b = PaperTradingClient(
                    account, session_maker=session_maker, real_client=_StubPriceClient()
                )
                announced = _ReadInFlightSession(db_b, b_has_entered_read)
                with client_b.use_db_session(announced):
                    await client_b.get_all_balances()
                    await release_b.wait()
                    await client_b.adjust_balance("USD", 75.0)
                await db_b.commit()
            finished.add("B")

        tasks = [asyncio.create_task(task_a()), asyncio.create_task(task_b())]
        try:
            # The heart of it: COMPLETION under a deadline, not "it blocked".
            # A deadlock shows up here as TimeoutError in seconds.
            await asyncio.wait_for(asyncio.gather(*tasks), timeout=DEADLINE_SECONDS)
        except asyncio.TimeoutError:
            stalled = [name for name in ("A", "B") if name not in finished]
            await _force_release_locks(db_session, pids)
            raise AssertionError(
                "the read-then-write sequence from two tasks on one paper "
                f"account DEADLOCKED: task(s) {stalled or ['A', 'B']} never "
                f"finished within {DEADLINE_SECONDS}s. One task holds the "
                "PostgreSQL row lock while waiting for the process-local lock "
                "the other holds (or vice versa) -- the row lock must not be "
                "taken on read paths, and the process-local lock must not be "
                "taken at all on a row-lock dialect."
            ) from None
        finally:
            release_b.set()
            for t in tasks:
                if not t.done():
                    t.cancel()
            if pids and not all(t.done() for t in tasks):
                # Only on the unhealthy path. On a healthy run both tasks
                # committed and their connections are back in the pool --
                # terminating a pooled backend there would poison whichever
                # session checks it out next.
                await _force_release_locks(db_session, pids)

        fresh = await db_session.get(Account, account.id)
        await db_session.refresh(fresh)
        assert json.loads(fresh.paper_balances)["USD"] == 200.0, (
            "both tasks completed but a balance update was lost: "
            f"{fresh.paper_balances!r}"
        )
