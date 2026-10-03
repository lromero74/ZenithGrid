"""Paper balance deposits/withdrawals must not lose updates.

Regression tests for the read-modify-write on ``Account.paper_balances`` in
``app/routers/paper_trading_router.py``. The deposit and withdrawal endpoints
loaded the JSON balance, mutated the parsed dict, and wrote the whole blob back
WITHOUT the per-account balance lock that
``app/exchange_clients/paper_trading_client.py`` uses. Two concurrent
withdrawals (or a withdrawal racing a trader balance write) therefore both read
the same starting balance and the second write silently discarded the first --
which can overdraw the paper account.

The invariant under test: the persisted balance always equals the arithmetic
result of every operation that succeeded, and an overdraft is refused rather
than silently applied.

DETERMINISM: the two operations are hand-orchestrated with an explicit
``asyncio.Barrier`` placed between the balance READ and the balance WRITE. Both
calls therefore provably read the same starting value before either writes, so
the lost update is reproduced on every run rather than depending on scheduler
timing. No sleeps.
"""

import asyncio
import json

import pytest
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import Account, User
from app.routers import paper_trading_router
from app.routers.paper_trading_router import (
    deposit_to_paper_account,
    withdraw_from_paper_account,
)
from app.utils.timeutil import utcnow


@pytest.fixture
async def funded_user(db_session):
    """A user whose paper account holds exactly 100 USD."""
    user = User(
        email="paper-concurrency@example.com",
        hashed_password="hashed",
        is_active=True,
        created_at=utcnow(),
    )
    db_session.add(user)
    await db_session.flush()

    account = Account(
        user_id=user.id,
        name="Paper Concurrency",
        type="cex",
        exchange="coinbase",
        is_active=True,
        is_paper_trading=True,
        paper_balances=json.dumps({"USD": 100.0, "BTC": 1.0}),
    )
    db_session.add(account)
    await db_session.commit()
    return user, account


@pytest.fixture
def request_session_maker(async_engine):
    """One DB session per HTTP request, as FastAPI's get_db dependency does.

    Two concurrent endpoints in production never share a session, so the test
    must not share one either -- a shared session would silently serialise the
    very interleaving under test.
    """
    return async_sessionmaker(async_engine, class_=AsyncSession, expire_on_commit=False)


async def _stored_usd(db, account):
    fresh = await db.get(Account, account.id)
    await db.refresh(fresh)
    return json.loads(fresh.paper_balances)["USD"]


class _RendezvousSession:
    """Session proxy that parks each caller right after it reads the account.

    The paper endpoints do read-modify-write on ``Account.paper_balances``: they
    SELECT the account, mutate the parsed JSON, and write the whole blob back.
    Parking immediately after the SELECT means both calls provably hold the SAME
    pre-mutation value before either writes -- which is exactly the lost-update
    window, reproduced deterministically with no sleeps.

    Everything else is delegated to the real session, so the code under test is
    the production code path.
    """

    def __init__(self, session, barrier):
        self._session = session
        self._barrier = barrier
        self._parked = False

    def __getattr__(self, name):
        return getattr(self._session, name)

    async def execute(self, *args, **kwargs):
        result = await self._session.execute(*args, **kwargs)
        if not self._parked:
            self._parked = True
            await self._barrier.wait()
        return result

    async def commit(self):
        return await self._session.commit()

    async def rollback(self):
        return await self._session.rollback()

    async def close(self):
        return await self._session.close()


@pytest.fixture
async def rendezvous_sessions():
    """Track every per-request session the concurrency tests open; close on teardown.

    Without this the sessions are dropped on the floor. On SQLite that is merely
    untidy, but the endpoints now take a real ``SELECT ... FOR UPDATE`` row lock
    inside the request transaction, so a session left open keeps holding that
    lock after the test ends. The next test's session then blocks forever on the
    same Account row -- a deterministic cross-test deadlock on PostgreSQL that
    did not exist while the protection was process-local only.
    """
    created = []
    yield created
    for session in created:
        await session.close()


def _rendezvous(session_maker, barrier, registry):
    session = session_maker()
    registry.append(session)
    return _RendezvousSession(session, barrier)


class TestPaperBalanceConcurrency:
    @pytest.mark.asyncio
    async def test_concurrent_withdrawals_do_not_overdraw(
        self, db_session, funded_user, request_session_maker, rendezvous_sessions
    ):
        """Two concurrent 80 USD withdrawals from 100 USD: one must be refused."""
        user, account = funded_user
        barrier = asyncio.Barrier(2)

        outcomes = await asyncio.gather(
            withdraw_from_paper_account(
                "USD", 80.0, current_user=user,
                db=_rendezvous(request_session_maker, barrier, rendezvous_sessions),
            ),
            withdraw_from_paper_account(
                "USD", 80.0, current_user=user,
                db=_rendezvous(request_session_maker, barrier, rendezvous_sessions),
            ),
            return_exceptions=True,
        )

        succeeded = [o for o in outcomes if isinstance(o, dict) and o.get("success")]
        refused = [o for o in outcomes if isinstance(o, HTTPException)]

        assert len(succeeded) + len(refused) == 2, outcomes
        assert len(succeeded) == 1, (
            f"both withdrawals of 80 USD succeeded against a 100 USD balance: "
            f"{outcomes!r}"
        )
        assert refused and refused[0].status_code == 400
        assert "Insufficient" in refused[0].detail

        # Arithmetic: 100 - 80 = 20. Never negative, never 100 - 160.
        assert await _stored_usd(db_session, account) == 20.0

    @pytest.mark.asyncio
    async def test_concurrent_deposit_and_withdrawal_keep_arithmetic(
        self, db_session, funded_user, request_session_maker, rendezvous_sessions
    ):
        """A deposit and a withdrawal interleaved must both land.

        Without the shared lock the two whole-blob writes overwrite each other
        and one operation's effect is lost.
        """
        user, account = funded_user
        barrier = asyncio.Barrier(2)

        deposit, withdrawal = await asyncio.gather(
            deposit_to_paper_account(
                "USD", 50.0, current_user=user,
                db=_rendezvous(request_session_maker, barrier, rendezvous_sessions),
            ),
            withdraw_from_paper_account(
                "USD", 30.0, current_user=user,
                db=_rendezvous(request_session_maker, barrier, rendezvous_sessions),
            ),
        )

        assert deposit["success"] is True
        assert withdrawal["success"] is True
        # 100 + 50 - 30 = 120
        assert await _stored_usd(db_session, account) == 120.0

    @pytest.mark.asyncio
    async def test_two_concurrent_deposits_both_land(
        self, db_session, funded_user, request_session_maker, rendezvous_sessions
    ):
        """Two concurrent deposits must sum, not overwrite."""
        user, account = funded_user
        barrier = asyncio.Barrier(2)

        results = await asyncio.gather(
            deposit_to_paper_account(
                "USD", 25.0, current_user=user,
                db=_rendezvous(request_session_maker, barrier, rendezvous_sessions),
            ),
            deposit_to_paper_account(
                "USD", 75.0, current_user=user,
                db=_rendezvous(request_session_maker, barrier, rendezvous_sessions),
            ),
        )
        assert all(r["success"] for r in results)
        # 100 + 25 + 75
        assert await _stored_usd(db_session, account) == 200.0

    @pytest.mark.asyncio
    async def test_router_takes_the_shared_paper_balance_write_lock(
        self, db_session, funded_user, monkeypatch
    ):
        """The router must use the SHARED write lock, not a second one.

        The trader's paper client mutates the same column inside
        ``balance_write_lock`` (which applies the dialect split: process-local
        lock on SQLite, nothing on PostgreSQL where the row lock is the
        guard). A router-local lock would leave the two paths racing against
        each other, which is the actual production hazard.
        """
        from app.exchange_clients import paper_balance_locking

        held = []
        real_lock = paper_balance_locking.balance_write_lock

        def _spy(db, account_id):
            held.append(account_id)
            return real_lock(db, account_id)

        monkeypatch.setattr(paper_balance_locking, "balance_write_lock", _spy)
        monkeypatch.setattr(paper_trading_router, "balance_write_lock", _spy)

        user, account = funded_user
        await deposit_to_paper_account("USD", 5.0, current_user=user, db=db_session)

        assert account.id in held, (
            "the deposit endpoint did not take the shared per-account balance lock"
        )
