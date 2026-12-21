"""Deal-exchange Step 1c, Part 2 (B2): the overweight-gate remedy.

Scanner gate (scannable_pairs) and bull-flag gate share ONE allowance:
configured % + net borrowed slots x configured slice. A deal that the
configured % alone would block is admitted while borrowed allowance
covers it, blocked again after give-back, and a position opened under
a currently-borrowed slot is exempt from the measurement.
"""

from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.models import Account, Bot, BotProduct, Position, User
from app.models.trading import BotRebalancerGroup
from app.models.trading_activity import DealExchangeEvent, DealExchangeLeg
from app.services.rebalance import rebalancer_gates as gates_mod
from app.utils.timeutil import utcnow


@pytest.fixture
def _clean_state():
    # The account gate cache is process-global and keyed by account_id,
    # which restarts per test module — clear it so another suite's
    # overweight marks cannot leak into these gate decisions.
    from app.services.rebalance import rebalance_monitor as monitor_mod

    gates_mod._group_cache.clear()
    gates_mod._overweight_bots.clear()
    monitor_mod._allocation_cache.clear()
    yield
    gates_mod._group_cache.clear()
    gates_mod._overweight_bots.clear()
    monitor_mod._allocation_cache.clear()


async def _make_user(db, email):
    user = User(email=email, hashed_password="x", is_active=True, is_superuser=True, created_at=utcnow())
    db.add(user)
    await db.flush()
    return user


async def _make_account(db, user):
    account = Account(user_id=user.id, name="A", type="cex", exchange="coinbase", is_active=True)
    db.add(account)
    await db.flush()
    return account


async def _make_bot(db, user, account, name, target, max_deals, budget=None, strategy="macd_dca"):
    bot = Bot(
        user_id=user.id, account_id=account.id, name=name, strategy_type=strategy,
        strategy_config={"max_concurrent_deals": max_deals, "max_concurrent_positions": max_deals},
        product_id="ETH-USD", product_ids=["ETH-USD"], is_active=True,
        budget_percentage=target if budget is None else budget,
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
                        dust_spent=Decimal("0"), dust_created=Decimal("0"))
        for lender, slots, pts in legs
    ]
    db.add(event)
    return event


async def _setup(db, email, with_loan=True):
    """A: 40% / max 5 (slice 8). Group tolerance 1.0. Optional +1 slot loan from B."""
    user = await _make_user(db, email)
    account = await _make_account(db, user)
    group = BotRebalancerGroup(
        account_id=account.id, base_currency="USD", max_total_pct=100.0,
        enabled=True, adaptive_enabled=False, deal_exchange_enabled=True,
        overweight_tolerance_pct=1.0,
    )
    db.add(group)
    await db.flush()
    a = await _make_bot(db, user, account, "A", 40.0, 5)
    b = await _make_bot(db, user, account, "B", 10.0, 5)
    borrow = None
    if with_loan:
        borrow = _seed_borrow(db, account.id, group.id, "c1:borrow", a.id, "8", [(b.id, 4, "8")])
    await db.commit()
    if borrow is not None:
        await db.refresh(borrow)
    return user, account, group, a, b, borrow


def _exchange(aggregate=10000.0):
    exchange = MagicMock()
    exchange.calculate_market_budget = AsyncMock(return_value=aggregate)
    return exchange


# ---------------------------------------------------------------------------
# Scanner gate
# ---------------------------------------------------------------------------

async def _resolve_scannable(db, bot, utilization):
    from app.monitor.multi_bot_monitor import MultiBotMonitor

    monitor = MultiBotMonitor(exchange=_exchange())
    bot._monitor_budget_utilization = utilization
    with patch(
        "app.monitor.scannable_pairs.get_available_trading_products",
        new_callable=AsyncMock, return_value={"ETH-USD", "SOL-USD"},
    ):
        return await monitor._resolve_scannable_pairs(
            db, bot, ["ETH-USD", "SOL-USD"], {"ETH-USD"},
        )


@pytest.mark.asyncio
async def test_scanner_gate_admits_deal_covered_by_borrowed_allowance(db_session, _clean_state):
    _user, _acct, _g, a, _b, _borrow = await _setup(db_session, "dx-gate1@example.com", with_loan=True)
    # Actual 42% > configured 40 + tol 1, but < allowance 48 + tol 1.
    pairs, early = await _resolve_scannable(db_session, a, 105.0)
    assert early is None
    assert "SOL-USD" in pairs
    assert not gates_mod.is_rebalancer_bot_overweight(a.id)


@pytest.mark.asyncio
async def test_scanner_gate_blocks_same_deal_without_loan(db_session, _clean_state):
    _user, _acct, _g, a, _b, _borrow = await _setup(db_session, "dx-gate2@example.com", with_loan=False)
    pairs, _early = await _resolve_scannable(db_session, a, 105.0)
    assert pairs == ["ETH-USD"]
    assert gates_mod.is_rebalancer_bot_overweight(a.id)


@pytest.mark.asyncio
async def test_scanner_gate_blocks_again_after_giveback(db_session, _clean_state):
    _user, account, group, a, _b, borrow = await _setup(db_session, "dx-gate3@example.com", with_loan=True)
    reversal = DealExchangeEvent(
        account_id=account.id, group_id=group.id, cycle_key="c2:reversal",
        kind="giveback_reversal", borrower_bot_id=a.id,
        borrower_points=Decimal("8"), reverses_event_id=borrow.id,
    )
    reversal.legs = [DealExchangeLeg(
        lender_bot_id=_b.id, slots=4, points=Decimal("8"),
        dust_spent=Decimal("0"), dust_created=Decimal("0"),
    )]
    db_session.add(reversal)
    await db_session.commit()
    gates_mod._group_cache.clear()

    pairs, _early = await _resolve_scannable(db_session, a, 105.0)
    assert pairs == ["ETH-USD"]
    assert gates_mod.is_rebalancer_bot_overweight(a.id)


@pytest.mark.asyncio
async def test_scanner_gate_exempts_position_opened_under_borrowed_slot(db_session, _clean_state):
    user, account, _g, a, _b, _borrow = await _setup(db_session, "dx-gate4@example.com", with_loan=True)
    # 6 open positions: the first 5 (configured max) deploy little; the
    # 6th — opened under the borrowed slot — deploys a lot. Total actual
    # is 55% (over even the raised allowance 48 + tol 1), but the exempt
    # measurement (oldest 5 only) is 5%.
    base_time = utcnow()
    for i in range(6):
        db_session.add(Position(
            bot_id=a.id, account_id=account.id, user_id=user.id,
            product_id="ETH-USD", status="open", direction="long",
            total_quote_spent=100.0 if i < 5 else 5000.0,
            opened_at=base_time + timedelta(minutes=i),
        ))
    await db_session.commit()

    pairs, early = await _resolve_scannable(db_session, a, 137.5)
    assert early is None
    assert "SOL-USD" in pairs
    assert not gates_mod.is_rebalancer_bot_overweight(a.id)


# ---------------------------------------------------------------------------
# Bull-flag gate: same allowance basis (was target-only before Step 1c)
# ---------------------------------------------------------------------------

def _bf_position(spent):
    return SimpleNamespace(
        direction="long", total_quote_spent=spent, short_total_sold_quote=0.0,
        created_at=utcnow(), id=1,
    )


@pytest.mark.asyncio
async def test_bull_flag_gate_uses_configured_basis_not_target_only(db_session, _clean_state):
    # budget_percentage 40 (configured basis) vs target 30: actual 35%
    # was blocked by the old target-only comparison (35 > 30 + 1) and is
    # admitted on the shared basis (35 < 40 + 1).
    user = await _make_user(db_session, "dx-gate5@example.com")
    account = await _make_account(db_session, user)
    group = BotRebalancerGroup(
        account_id=account.id, base_currency="USD", max_total_pct=100.0,
        enabled=True, adaptive_enabled=False, deal_exchange_enabled=False,
        overweight_tolerance_pct=1.0,
    )
    db_session.add(group)
    await db_session.flush()
    bot = await _make_bot(
        db_session, user, account, "BF", 30.0, 5, budget=40.0, strategy="bull_flag",
    )
    await db_session.commit()

    from app.monitor.bull_flag_processor import _bull_flag_entry_gates

    monitor = MagicMock()
    monitor.exchange = _exchange()
    # Reserved = 40% x 10000 = 4000; spent 3500 -> util 87.5 -> actual 35%.
    positions = [_bf_position(3500.0)]
    with patch("app.market_stream.ownership.rest_owns_new_entries", return_value=True), patch(
        "app.services.stream_account_service.stream_account_eligible",
        new_callable=AsyncMock, return_value=True,
    ):
        allowed = await _bull_flag_entry_gates(monitor, db_session, bot, positions, 5)
    assert allowed is True


@pytest.mark.asyncio
async def test_bull_flag_gate_still_blocks_genuinely_overweight(db_session, _clean_state):
    user = await _make_user(db_session, "dx-gate6@example.com")
    account = await _make_account(db_session, user)
    group = BotRebalancerGroup(
        account_id=account.id, base_currency="USD", max_total_pct=100.0,
        enabled=True, adaptive_enabled=False, deal_exchange_enabled=False,
        overweight_tolerance_pct=1.0,
    )
    db_session.add(group)
    await db_session.flush()
    bot = await _make_bot(
        db_session, user, account, "BF", 30.0, 5, budget=40.0, strategy="bull_flag",
    )
    await db_session.commit()

    from app.monitor.bull_flag_processor import _bull_flag_entry_gates

    monitor = MagicMock()
    monitor.exchange = _exchange()
    # Spent 5000 -> util 125 -> actual 50% > allowance 40 + tol 1.
    positions = [_bf_position(5000.0)]
    with patch("app.market_stream.ownership.rest_owns_new_entries", return_value=True), patch(
        "app.services.stream_account_service.stream_account_eligible",
        new_callable=AsyncMock, return_value=True,
    ):
        allowed = await _bull_flag_entry_gates(monitor, db_session, bot, positions, 5)
    assert allowed is False
