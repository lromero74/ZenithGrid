"""The max-concurrent-deals ceiling must hold under concurrent pair tasks.

Regression tests for the race where the per-bot lock guarded ONLY the
``open_positions_count >= max_deals`` CHECK inside
``_run_new_position_preflight``, while the position row is created later, in
``_execute_buy_trade``. Two pair tasks for the same bot could therefore both
observe ``count == max_deals - 1`` and both open a position, landing at
``max_deals + 1``.

The invariant under test: the number of open positions for a bot never exceeds
its max-deals ceiling, however many pair tasks evaluate the bot at once.

DETERMINISM: no sleeps, no timing assumptions, no wall-clock. The two pair
tasks are hand-orchestrated with explicit ``asyncio.Event`` objects so that
task B's ceiling check is guaranteed to run while task A is admitted but has NOT
yet created its position row -- exactly the window the old lock failed to cover.
Task B never waits on task A after signalling, so the same orchestration behaves
identically whether B is admitted (bug) or refused (fix).
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import Account, Bot, Position, User
from app.trading_engine.position_manager import get_open_positions_count
from app.trading_engine.signal_processor import buy_decision
from app.trading_engine.trade_context import TradeContext
from app.utils.timeutil import utcnow

MAX_DEALS = 2


# ---------------------------------------------------------------------------
# Fixtures / factories
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _clear_ceiling_state():
    """Drop per-bot ceiling state so reservations never leak between tests."""
    yield
    for attr in ("_bot_position_locks", "_bot_ceiling_reservations"):
        state = getattr(buy_decision, attr, None)
        if hasattr(state, "clear"):
            state.clear()


@pytest.fixture
async def ceiling_bot(db_session):
    """A bot holding one open position, i.e. sitting at ceiling - 1."""
    user = User(
        email="ceiling-race-owner@example.com",
        hashed_password="x",
        created_at=utcnow(),
    )
    db_session.add(user)
    await db_session.flush()

    account = Account(
        user_id=user.id,
        name="Ceiling Race",
        type="cex",
        exchange="coinbase",
        is_paper_trading=True,
    )
    db_session.add(account)
    await db_session.flush()

    bot = Bot(
        user_id=user.id,
        account_id=account.id,
        name="Ceiling Race Bot",
        strategy_type="indicator_based",
        is_active=True,
        strategy_config={
            "skip_stable_pairs": True,
            "max_concurrent_deals": MAX_DEALS,
        },
        product_ids=["HYPE-USD", "PEPE-USD"],
    )
    db_session.add(bot)
    await db_session.flush()

    # One open position: count == MAX_DEALS - 1, so exactly one more deal fits.
    db_session.add(
        Position(
            bot_id=bot.id,
            account_id=account.id,
            user_id=user.id,
            product_id="SOL-USD",
            status="open",
        )
    )
    await db_session.commit()

    assert await get_open_positions_count(db_session, bot) == MAX_DEALS - 1
    return bot


@pytest.fixture
async def pair_session_maker(async_engine):
    """One DB session per pair task, mirroring bot_runner's pair fan-out.

    Production gives every concurrent pair task its own AsyncSession; sharing
    one session across the two tasks would make SQLAlchemy raise on the second
    concurrent flush and mask the behaviour under test.

    Sessions handed out here are tracked and closed on teardown. A pair task's
    session used to be dropped on the floor once its TradeContext went out of
    scope, leaving its connection checked out of the pool; SQLAlchemy then
    emitted ``SAWarning: GC cleaning up a non-checked-in connection`` when the
    engine was finally disposed (the repo has a ZERO-WARNINGS rule). Closing
    every session explicitly on the test's own loop removes the warning at any
    GC timing. Because this fixture depends on ``async_engine``, teardown order
    guarantees the sessions close BEFORE the engine is disposed.
    """
    maker = async_sessionmaker(async_engine, class_=AsyncSession, expire_on_commit=False)
    opened = []

    def _make():
        session = maker()
        opened.append(session)
        return session

    yield _make

    for session in opened:
        await session.close()


def _strategy():
    strategy = MagicMock()
    strategy.config = {}
    strategy.should_buy = AsyncMock(return_value=(True, 10.0, "test signal"))
    return strategy


def _ctx(db, bot, product_id):
    exchange = MagicMock()
    # Ceiling-mechanics double stands in for a paper exchange (safeguard off).
    exchange.is_paper_trading = MagicMock(return_value=True)
    exchange.get_btc_usd_price = AsyncMock(return_value=100_000.0)
    return TradeContext(
        db=db,
        exchange=exchange,
        trading_client=MagicMock(),
        bot=bot,
        product_id=product_id,
        current_price=1.0,
        strategy=_strategy(),
        entry_authorization=None,
    )


def _stub_guards(monkeypatch):
    """Silence every pre-dispatch guard so the run reaches position creation."""
    monkeypatch.setattr(buy_decision, "_prevalidate_buy_order", AsyncMock(return_value=None))
    monkeypatch.setattr(buy_decision, "_verify_buy_balance_toctou", AsyncMock(return_value=None))
    monkeypatch.setattr(
        buy_decision, "_prevalidate_new_entry_slippage", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(buy_decision, "check_pair_tradable", AsyncMock(return_value=None))
    monkeypatch.setattr(buy_decision, "_record_signal", AsyncMock())


def _fake_position_creation():
    """Replacement for _create_position_for_buy that writes a REAL open row.

    A real Position row keeps the assertion honest: the ceiling is compared
    against the same count query production uses, not against a mock.
    """

    async def _create(ctx, quote_balance, quote_amount, aggregate_value,
                      signal_data, direction):
        position = Position(
            bot_id=ctx.bot.id,
            account_id=ctx.bot.account_id,
            user_id=ctx.bot.user_id,
            product_id=ctx.product_id,
            status="open",
            direction=direction,
            initial_quote_balance=quote_balance,
        )
        ctx.db.add(position)
        await ctx.db.commit()
        return position

    return _create


def _fake_dispatch():
    """Replacement for _dispatch_buy_order: no exchange call, order 'placed'."""

    async def _dispatch(ctx, position, *args, **kwargs):
        return None, position, None

    return _dispatch


SIGNAL = {"signal_type": "buy", "direction": "long"}


async def _decide(ctx):
    return await buy_decision._decide_buy(
        ctx, SIGNAL, None,
        quote_balance=100.0,
        aggregate_value=None,
        open_positions_count=None,
        max_deals=MAX_DEALS,
    )


async def _execute(ctx, reason):
    return await buy_decision._execute_buy_trade(
        ctx, None, 10.0, 100.0, SIGNAL, None, reason,
    )


async def _pair_ctx(session_maker, bot_id, product_id):
    """Open a fresh pair-task session and build its TradeContext."""
    session = session_maker()
    bot = await session.get(Bot, bot_id)
    return _ctx(session, bot, product_id)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestMaxDealsCeilingUnderConcurrency:
    @pytest.mark.asyncio
    async def test_concurrent_pair_tasks_never_exceed_the_ceiling(
        self, db_session, ceiling_bot, pair_session_maker, monkeypatch
    ):
        """Two pair tasks at ceiling-1: exactly ONE may open a position."""
        _stub_guards(monkeypatch)
        monkeypatch.setattr(buy_decision, "_create_position_for_buy", _fake_position_creation())
        monkeypatch.setattr(buy_decision, "_dispatch_buy_order", _fake_dispatch())

        a_admitted = asyncio.Event()   # task A passed the ceiling check
        b_checked = asyncio.Event()    # task B finished its ceiling check
        results = {}

        async def run_a():
            ctx = await _pair_ctx(pair_session_maker, ceiling_bot.id, "HYPE-USD")
            should_buy, _amount, reason = await _decide(ctx)
            results["A"] = (should_buy, reason)
            if should_buy:
                a_admitted.set()
                # Park until B's check is done: A's row does not exist yet, so
                # B reads exactly the pre-A state. This IS the race window.
                await b_checked.wait()
                await _execute(ctx, reason)

        async def run_b():
            await a_admitted.wait()
            ctx = await _pair_ctx(pair_session_maker, ceiling_bot.id, "PEPE-USD")
            should_buy, _amount, reason = await _decide(ctx)
            results["B"] = (should_buy, reason)
            b_checked.set()
            if should_buy:
                await _execute(ctx, reason)

        await asyncio.wait_for(
            asyncio.gather(asyncio.create_task(run_a()), asyncio.create_task(run_b())),
            timeout=10,
        )

        # The invariant first: the ceiling is never exceeded.
        final_count = await get_open_positions_count(db_session, ceiling_bot)
        assert final_count <= MAX_DEALS, (
            f"ceiling breached: {final_count} open positions for a bot capped "
            f"at {MAX_DEALS} (A={results['A']!r}, B={results['B']!r})"
        )

        # And the loser is refused for the RIGHT reason.
        assert results["A"][0] is True, results["A"]
        assert results["B"][0] is False, (
            "the second pair task must be refused at the ceiling -- got "
            f"{results['B']!r}"
        )
        assert "reached" in results["B"][1]
        assert final_count == MAX_DEALS

    @pytest.mark.asyncio
    async def test_ceiling_reservation_is_per_bot(
        self, db_session, ceiling_bot, pair_session_maker, monkeypatch
    ):
        """A different bot must not be blocked by another bot's reservation."""
        _stub_guards(monkeypatch)
        monkeypatch.setattr(buy_decision, "_create_position_for_buy", _fake_position_creation())
        monkeypatch.setattr(buy_decision, "_dispatch_buy_order", _fake_dispatch())

        other = Bot(
            user_id=ceiling_bot.user_id,
            account_id=ceiling_bot.account_id,
            name="Unrelated Bot",
            strategy_type="indicator_based",
            is_active=True,
            strategy_config={
                "skip_stable_pairs": True,
                "max_concurrent_deals": MAX_DEALS,
            },
            product_ids=["HYPE-USD"],
        )
        db_session.add(other)
        await db_session.commit()

        a_admitted = asyncio.Event()
        b_checked = asyncio.Event()
        results = {}

        async def run_a():
            ctx = await _pair_ctx(pair_session_maker, ceiling_bot.id, "HYPE-USD")
            should_buy, _amount, reason = await _decide(ctx)
            results["A"] = should_buy
            if should_buy:
                a_admitted.set()
                await b_checked.wait()
                await _execute(ctx, reason)

        async def run_b():
            await a_admitted.wait()
            ctx = await _pair_ctx(pair_session_maker, other.id, "HYPE-USD")
            should_buy, _amount, reason = await _decide(ctx)
            results["B"] = should_buy
            b_checked.set()
            if should_buy:
                await _execute(ctx, reason)

        await asyncio.wait_for(
            asyncio.gather(asyncio.create_task(run_a()), asyncio.create_task(run_b())),
            timeout=10,
        )

        assert results["A"] is True, results
        assert results["B"] is True, "an unrelated bot must be admitted concurrently"
        assert await get_open_positions_count(db_session, other) == 1
        assert await get_open_positions_count(db_session, ceiling_bot) <= MAX_DEALS

    @pytest.mark.asyncio
    async def test_reservation_is_released_when_the_buy_does_not_happen(
        self, db_session, ceiling_bot, pair_session_maker, monkeypatch
    ):
        """A hold after admission must not leak the deal slot.

        The admitted-but-uncreated position occupies a ceiling slot while the
        buy is in flight. If that slot were never given back, every later cycle
        would see the bot as full and the ceiling would ratchet down for good.
        """
        _stub_guards(monkeypatch)
        monkeypatch.setattr(buy_decision, "_create_position_for_buy", _fake_position_creation())
        monkeypatch.setattr(buy_decision, "_dispatch_buy_order", _fake_dispatch())
        monkeypatch.setattr(
            buy_decision, "check_pair_tradable",
            AsyncMock(return_value="Pair HYPE-USD is limit_only on Coinbase"),
        )

        ctx = await _pair_ctx(pair_session_maker, ceiling_bot.id, "HYPE-USD")
        should_buy, _amount, reason = await _decide(ctx)
        assert should_buy is True, reason
        held = await _execute(ctx, reason)
        assert held["action"] == "hold"

        # The bot is still at ceiling-1 with no new position: exactly one slot
        # is free, so a fresh evaluation must still be admitted.
        follow_up = await _pair_ctx(pair_session_maker, ceiling_bot.id, "PEPE-USD")
        still_admitted, _amount, follow_reason = await _decide(follow_up)
        assert still_admitted is True, (
            f"deal slot leaked after a held buy: {follow_reason}"
        )
        assert await get_open_positions_count(db_session, ceiling_bot) == MAX_DEALS - 1
