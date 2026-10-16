"""TTL cache on the soft-block blocked set.

60s per-account TTL, monotonic clock, successes only: lookup errors
propagate (gate fails open) and never populate or poison the cache.
set_soft_block_config invalidates immediately.
"""

from datetime import timedelta

import pytest
from sqlalchemy import event

from app.models import Account, Bot, Position, User
from app.services import soft_block_service as svc
from app.services.soft_block_service import (
    clear_soft_block_cache,
    get_soft_blocked_pairs,
    set_soft_block_config,
)
from app.utils.timeutil import utcnow


@pytest.fixture(autouse=True)
def _clear_cache():
    clear_soft_block_cache()
    yield
    clear_soft_block_cache()


@pytest.fixture
async def cache_setup(db_session):
    """One account, one -50 loser pair, soft block configured (n=1)."""
    now = utcnow()
    user = User(email="cache@example.com", hashed_password="x")
    db_session.add(user)
    await db_session.flush()
    account = Account(user_id=user.id, name="Cache", type="cex", is_active=True)
    db_session.add(account)
    await db_session.flush()
    bot = Bot(
        name="Cache Bot", user_id=user.id, account_id=account.id,
        strategy_type="dca", strategy_config={}, product_id="AAA-USD",
        is_active=False,
    )
    db_session.add(bot)
    await db_session.flush()
    db_session.add(Position(
        bot_id=bot.id, account_id=account.id, user_id=user.id,
        product_id="AAA-USD", status="closed",
        opened_at=now - timedelta(days=6),
        closed_at=now - timedelta(days=5),
        profit_usd=-50.0, profit_quote=None,
        initial_quote_balance=100.0, max_quote_allowed=50.0,
        total_quote_spent=100.0, total_base_acquired=1.0,
    ))
    await set_soft_block_config(db_session, account.id, enabled=True, n=1)
    await db_session.flush()
    await db_session.commit()
    return {"account": account}


class _ExecuteCounter:
    def __init__(self):
        self.n = 0

    def __call__(self, conn, cursor, statement, parameters, context, executemany):
        self.n += 1


@pytest.fixture
def execute_counter(async_engine):
    """Real sqlalchemy execute counter (event listener, not a mock)."""
    counter = _ExecuteCounter()
    sync_engine = async_engine.sync_engine
    event.listen(sync_engine, "before_cursor_execute", counter)
    yield counter
    event.remove(sync_engine, "before_cursor_execute", counter)


class _FailingSession:
    async def execute(self, *args, **kwargs):
        raise RuntimeError("db exploded")


@pytest.mark.asyncio
class TestSoftBlockCache:
    async def test_second_call_within_ttl_issues_zero_executes(
        self, db_session, cache_setup, execute_counter,
    ):
        acct = cache_setup["account"]
        first = await get_soft_blocked_pairs(db_session, acct.id)
        assert sorted(first) == ["AAA-USD"]
        assert execute_counter.n > 0
        before = execute_counter.n
        second = await get_soft_blocked_pairs(db_session, acct.id)
        assert second == first
        assert execute_counter.n == before

    async def test_config_change_visible_without_waiting_ttl(
        self, db_session, cache_setup, execute_counter,
    ):
        acct = cache_setup["account"]
        first = await get_soft_blocked_pairs(db_session, acct.id)
        assert sorted(first) == ["AAA-USD"]
        await set_soft_block_config(db_session, acct.id, enabled=True, n=0)
        before = execute_counter.n
        second = await get_soft_blocked_pairs(db_session, acct.id)
        assert second == {}
        assert execute_counter.n > before

    async def test_ttl_expiry_requeries(
        self, db_session, cache_setup, execute_counter, monkeypatch,
    ):
        acct = cache_setup["account"]
        first = await get_soft_blocked_pairs(db_session, acct.id)
        assert sorted(first) == ["AAA-USD"]
        monkeypatch.setattr(svc, "SOFT_BLOCK_CACHE_TTL_SECONDS", 0)
        before = execute_counter.n
        second = await get_soft_blocked_pairs(db_session, acct.id)
        assert second == first
        assert execute_counter.n > before

    async def test_error_does_not_poison_cache(
        self, db_session, cache_setup, execute_counter,
    ):
        acct = cache_setup["account"]
        # Cold cache + failing lookup: the error propagates (gate fails open)
        # and nothing is cached.
        with pytest.raises(RuntimeError):
            await get_soft_blocked_pairs(_FailingSession(), acct.id)
        with pytest.raises(RuntimeError):
            await get_soft_blocked_pairs(_FailingSession(), acct.id)
        before = execute_counter.n
        blocked = await get_soft_blocked_pairs(db_session, acct.id)
        assert sorted(blocked) == ["AAA-USD"]
        assert execute_counter.n > before

    async def test_warm_cache_serves_through_lookup_error(
        self, db_session, cache_setup, execute_counter,
    ):
        acct = cache_setup["account"]
        first = await get_soft_blocked_pairs(db_session, acct.id)
        assert sorted(first) == ["AAA-USD"]
        # Warm hit short-circuits: no DB roundtrip, so a concurrent DB blip
        # cannot surface here; the miss path above is what fails open.
        before = execute_counter.n
        second = await get_soft_blocked_pairs(_FailingSession(), acct.id)
        assert second == first
        assert execute_counter.n == before
