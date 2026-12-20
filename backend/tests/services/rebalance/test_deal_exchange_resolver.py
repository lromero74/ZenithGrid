"""Deal-exchange Step 1c: the effective-max counting resolver.

The resolver returns configured max + net borrowed slots (from the ONE
derivation, derive_state over the scoped ledger) for bots that participate
in a deal_exchange_enabled group, and the configured max unchanged in
every other case. Account scoping is proven with a second account's rows
present in the same tables.
"""

from decimal import Decimal

import pytest

from app.models import Account, Bot, BotProduct, User
from app.models.trading import BotRebalancerGroup
from app.models.trading_activity import DealExchangeEvent, DealExchangeLeg
from app.services.rebalance import rebalancer_gates as gates_mod
from app.services.rebalance.deal_exchange_resolver import (
    effective_counting_max,
    load_bot_derived_state,
)
from app.services.rebalance.rebalancer_gates import bot_overweight_allowance_pct
from app.utils.timeutil import utcnow


@pytest.fixture
def _clean_state():
    gates_mod._group_cache.clear()
    yield
    gates_mod._group_cache.clear()


async def _make_user(db, email):
    user = User(email=email, hashed_password="x", is_active=True, is_superuser=True, created_at=utcnow())
    db.add(user)
    await db.flush()
    return user


async def _make_account(db, user, name="A"):
    account = Account(user_id=user.id, name=name, type="cex", exchange="coinbase", is_active=True)
    db.add(account)
    await db.flush()
    return account


async def _make_group(db, account, exchange=True, currency="USD"):
    group = BotRebalancerGroup(
        account_id=account.id, base_currency=currency, max_total_pct=100.0,
        enabled=True, adaptive_enabled=False, deal_exchange_enabled=exchange,
    )
    db.add(group)
    await db.flush()
    return group


async def _make_bot(db, user, account, name, target, max_deals, strategy="macd_dca"):
    bot = Bot(
        user_id=user.id, account_id=account.id, name=name, strategy_type=strategy,
        strategy_config={"max_concurrent_deals": max_deals},
        product_id="ETH-USD", product_ids=["ETH-USD"], is_active=True,
        budget_percentage=target,
        bot_rebalancer_enabled=True, bot_rebalancer_target_pct=target,
    )
    db.add(bot)
    await db.flush()
    db.add(BotProduct(bot_id=bot.id, product_id="ETH-USD"))
    await db.flush()
    await db.refresh(bot)
    return bot


def _seed_borrow(db, account_id, group_id, cycle, borrower, points, legs):
    event = DealExchangeEvent(
        account_id=account_id, group_id=group_id, cycle_key=cycle, kind="borrow",
        borrower_bot_id=borrower, borrower_points=Decimal(str(points)),
    )
    event.legs = [
        DealExchangeLeg(lender_bot_id=lender, slots=slots, points=Decimal(str(pts)),
                        dust_spent=Decimal(str(spent)), dust_created=Decimal(str(created)))
        for lender, slots, pts, spent, created in legs
    ]
    db.add(event)
    return event


def _seed_reversal(db, account_id, group_id, cycle, borrower, points, legs, reverses_id):
    event = DealExchangeEvent(
        account_id=account_id, group_id=group_id, cycle_key=cycle,
        kind="giveback_reversal", borrower_bot_id=borrower,
        borrower_points=Decimal(str(points)), reverses_event_id=reverses_id,
    )
    event.legs = [
        DealExchangeLeg(lender_bot_id=lender, slots=slots, points=Decimal(str(pts)),
                        dust_spent=Decimal(str(spent)), dust_created=Decimal(str(created)))
        for lender, slots, pts, spent, created in legs
    ]
    db.add(event)
    return event


async def _group_with_borrow(db, email="dx-resolver@example.com", exchange=True):
    """A 40%/max10 borrows 1 slot from B 10%/max5 (B surrenders 2 slots = 4.00 pts)."""
    user = await _make_user(db, email)
    account = await _make_account(db, user)
    group = await _make_group(db, account, exchange=exchange)
    a = await _make_bot(db, user, account, "A", 40.0, 10)
    b = await _make_bot(db, user, account, "B", 10.0, 5)
    borrow = _seed_borrow(db, account.id, group.id, "c1:borrow", a.id, "4", [(b.id, 2, "4", "0", "0")])
    await db.flush()
    await db.refresh(borrow)
    await db.commit()
    return account, group, a, b, borrow


@pytest.mark.asyncio
async def test_flag_off_group_returns_configured(db_session, _clean_state):
    account, group, a, b, _borrow = await _group_with_borrow(db_session, exchange=False)
    assert await effective_counting_max(db_session, a, 10) == 10
    assert await load_bot_derived_state(db_session, a) is None


@pytest.mark.asyncio
async def test_participant_with_open_loan_counts_configured_plus_net(db_session, _clean_state):
    account, group, a, b, _borrow = await _group_with_borrow(db_session)
    # Borrower gained 1 slot; lender surrendered 2.
    assert await effective_counting_max(db_session, a, 10) == 11
    assert await effective_counting_max(db_session, b, 5) == 3
    state = await load_bot_derived_state(db_session, a)
    assert state is not None and state.net_borrowed_slots == 1


@pytest.mark.asyncio
async def test_participant_with_all_loans_reversed_returns_configured(db_session, _clean_state):
    account, group, a, b, borrow = await _group_with_borrow(db_session)
    _seed_reversal(
        db_session, account.id, group.id, "c2:reversal", a.id, "4",
        [(b.id, 2, "4", "0", "0")], reverses_id=borrow.id,
    )
    await db_session.commit()
    assert await effective_counting_max(db_session, a, 10) == 10
    assert await effective_counting_max(db_session, b, 5) == 5


@pytest.mark.asyncio
async def test_non_participant_and_excluded_strategies_return_configured(db_session, _clean_state):
    user = await _make_user(db_session, "dx-resolver-np@example.com")
    account = await _make_account(db_session, user)
    group = await _make_group(db_session, account)
    grid = await _make_bot(db_session, user, account, "G", 20.0, 4, strategy="grid")
    bull = await _make_bot(db_session, user, account, "BF", 20.0, 4, strategy="bull_flag")
    lender = await _make_bot(db_session, user, account, "L", 20.0, 4)
    # Even with ledger rows naming them, excluded strategies never count slots.
    _seed_borrow(db_session, account.id, group.id, "c1:grid", grid.id, "5", [(lender.id, 1, "5", "0", "0")])
    _seed_borrow(db_session, account.id, group.id, "c1:bull", bull.id, "5", [(lender.id, 1, "5", "0", "0")])
    await db_session.commit()
    assert await effective_counting_max(db_session, grid, 4) == 4
    assert await effective_counting_max(db_session, bull, 4) == 4
    assert await load_bot_derived_state(db_session, grid) is None


@pytest.mark.asyncio
async def test_second_account_loans_never_counted(db_session, _clean_state):
    account, group, a, b, _borrow = await _group_with_borrow(db_session)
    # A second account (same user) with its own group + ledger rows naming
    # the SAME bot id space: rows are account-scoped, so they must not move
    # account A's counts, and A's rows must not move account B's.
    user2 = await _make_user(db_session, "dx-resolver-two@example.com")
    account2 = await _make_account(db_session, user2, name="B")
    group2 = await _make_group(db_session, account2)
    a2 = await _make_bot(db_session, user2, account2, "A2", 40.0, 10)
    b2 = await _make_bot(db_session, user2, account2, "B2", 10.0, 5)
    _seed_borrow(db_session, account2.id, group2.id, "c1:borrow", a2.id, "4",
                 [(b2.id, 2, "4", "0", "0")])
    _seed_borrow(db_session, account2.id, group2.id, "c2:borrow", a2.id, "4",
                 [(b2.id, 2, "4", "0", "0")])
    await db_session.commit()
    assert await effective_counting_max(db_session, a, 10) == 11
    assert await effective_counting_max(db_session, a2, 10) == 12
    assert await effective_counting_max(db_session, b2, 5) == 1


@pytest.mark.asyncio
async def test_no_group_returns_configured(db_session, _clean_state):
    user = await _make_user(db_session, "dx-resolver-nogroup@example.com")
    account = await _make_account(db_session, user)
    bot = await _make_bot(db_session, user, account, "Solo", 40.0, 7)
    await db_session.commit()
    assert await effective_counting_max(db_session, bot, 7) == 7
    assert await load_bot_derived_state(db_session, bot) is None


class TestGateAllowancePct:
    """B2 allowance: configured % + net borrowed slots x configured slice."""

    def _bot(self, budget=40.0, target=40.0, max_deals=10):
        bot = Bot(
            budget_percentage=budget, bot_rebalancer_target_pct=target,
            strategy_config={"max_concurrent_deals": max_deals},
        )
        return bot

    def test_no_slots_returns_configured(self):
        assert bot_overweight_allowance_pct(self._bot(), 0) == pytest.approx(40.0)

    def test_borrowed_slot_adds_one_slice(self):
        # slice = 40 / 10 = 4 points per slot
        assert bot_overweight_allowance_pct(self._bot(), 1) == pytest.approx(44.0)
        assert bot_overweight_allowance_pct(self._bot(), 2) == pytest.approx(48.0)

    def test_lent_slots_subtract_slices(self):
        assert bot_overweight_allowance_pct(self._bot(), -2) == pytest.approx(32.0)

    def test_falls_back_to_target_when_budget_unset(self):
        assert bot_overweight_allowance_pct(self._bot(budget=0.0, target=25.0, max_deals=5), 1) == pytest.approx(30.0)

    def test_zero_config_never_invents_allowance(self):
        assert bot_overweight_allowance_pct(self._bot(budget=0.0, target=0.0), 3) == pytest.approx(0.0)


@pytest.mark.asyncio
async def test_flagged_group_ledger_failure_fails_closed_lender_and_borrower(
    db_session, _clean_state, monkeypatch, caplog,
):
    """Coordinator decision (GPT fix 2, reversing Step 1c's fail-soft):
    a ledger-read failure for a flagged-group bot returns 0, never the
    configured max (which would resurrect a lender's lent slots)."""
    import logging
    from unittest.mock import AsyncMock

    from app.services.rebalance import deal_exchange_resolver as resolver_mod

    _account, _group, a, b, _borrow = await _group_with_borrow(
        db_session, email="dx-resolver-failclosed@example.com",
    )
    monkeypatch.setattr(
        resolver_mod, "load_exchange_events",
        AsyncMock(side_effect=RuntimeError("ledger boom")),
    )
    with caplog.at_level(logging.ERROR, logger=resolver_mod.logger.name):
        # Lender (configured 5, has lent slots) and borrower (configured 10).
        assert await effective_counting_max(db_session, b, 5) == 0
        assert await effective_counting_max(db_session, a, 10) == 0
    assert any(r.levelno >= logging.ERROR for r in caplog.records)


class TestCachedGroupSurvivesOriginatingSessionClose:
    """Regression (Dec 20, production v5.0.21): the rebalancer-group cache
    held LIVE ORM rows. bot_runner opens a short-lived session per cycle;
    once that session rolled back/closed, the cached BotRebalancerGroup was
    detached and expired, and _load_state's read of ``group.enabled``
    (outside the try, before the exchange-flag check) raised
    DetachedInstanceError every cycle — for flag-OFF groups too. The cache
    must hold immutable scalar snapshots so cross-session reads can never
    detach."""

    async def _fresh_session(self, db_session):
        from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

        factory = async_sessionmaker(
            db_session.bind, class_=AsyncSession, expire_on_commit=False
        )
        return factory()

    @pytest.mark.asyncio
    async def test_flag_off_group_read_after_originating_session_closes(
        self, db_session, _clean_state,
    ):
        from app.services.rebalance.rebalancer_gates import get_bot_rebalancer_group

        account, group, a, _b, _borrow = await _group_with_borrow(
            db_session, email="dx-resolver-detached-off@example.com", exchange=False,
        )
        # Populate the cache from THIS session, as the monitor path does.
        cached = await get_bot_rebalancer_group(db_session, account.id, "USD")
        assert cached is not None and cached.enabled is True
        account_id, group_id, bot_id = account.id, group.id, a.id
        # The originating session goes away (rollback expires its ORM rows;
        # close detaches them) — the per-cycle shape in bot_runner.
        await db_session.rollback()
        await db_session.close()

        session2 = await self._fresh_session(db_session)
        try:
            snap = await get_bot_rebalancer_group(session2, account_id, "USD")
            assert snap is not None
            assert snap.id == group_id
            assert snap.enabled is True
            assert snap.deal_exchange_enabled is False
            bot2 = await session2.get(Bot, bot_id)
            assert await effective_counting_max(session2, bot2, 10) == 10
            assert await load_bot_derived_state(session2, bot2) is None
        finally:
            await session2.close()

    @pytest.mark.asyncio
    async def test_flag_on_group_read_after_originating_session_closes(
        self, db_session, _clean_state,
    ):
        from app.services.rebalance.rebalancer_gates import get_bot_rebalancer_group

        account, group, a, b, _borrow = await _group_with_borrow(
            db_session, email="dx-resolver-detached-on@example.com", exchange=True,
        )
        cached = await get_bot_rebalancer_group(db_session, account.id, "USD")
        assert cached is not None and cached.deal_exchange_enabled is True
        a_id, b_id = a.id, b.id
        await db_session.rollback()
        await db_session.close()

        session2 = await self._fresh_session(db_session)
        try:
            borrower = await session2.get(Bot, a_id)
            lender = await session2.get(Bot, b_id)
            # Borrower gained 1 slot; lender surrendered 2 — resolved from
            # the cached snapshot's group id, no DetachedInstanceError.
            assert await effective_counting_max(session2, borrower, 10) == 11
            assert await effective_counting_max(session2, lender, 5) == 3
            state = await load_bot_derived_state(session2, borrower)
            assert state is not None and state.net_borrowed_slots == 1
        finally:
            await session2.close()


@pytest.mark.asyncio
async def test_flag_off_group_ledger_failure_still_returns_configured(
    db_session, _clean_state, monkeypatch,
):
    """Non-flagged bots never consult the ledger, so a ledger failure
    cannot affect them."""
    from unittest.mock import AsyncMock

    from app.services.rebalance import deal_exchange_resolver as resolver_mod

    _account, _group, a, _b, _borrow = await _group_with_borrow(
        db_session, email="dx-resolver-flagoff-fail@example.com", exchange=False,
    )
    monkeypatch.setattr(
        resolver_mod, "load_exchange_events",
        AsyncMock(side_effect=RuntimeError("ledger boom")),
    )
    assert await effective_counting_max(db_session, a, 10) == 10
