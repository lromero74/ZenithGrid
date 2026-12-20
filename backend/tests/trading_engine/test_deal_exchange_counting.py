"""Deal-exchange Step 1c: counting vs sizing at the deal-open funnel.

The funnel's calculate_soft_ceiling returns the COUNTING max (configured
+ net borrowed slots) for admission, while ctx.sizing_max_deals — the
only number a split divisor may read — stays on the pre-exchange basis
(trap T2). The buy-decision preflight admits deal #configured+1 for a
borrower and refuses it without the loan.
"""

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.models import Account, Bot, BotProduct, User
from app.models.trading import BotRebalancerGroup
from app.models.trading_activity import DealExchangeEvent, DealExchangeLeg
from app.services.rebalance import rebalancer_gates as gates_mod
from app.trading_engine.signal_processor import _shared as shared
from app.trading_engine.signal_processor import buy_decision
from app.trading_engine.signal_processor._shared import _calculate_budget, calculate_soft_ceiling
from app.trading_engine.trade_context import TradeContext
from app.utils.timeutil import utcnow

CONFIG = {
    "max_concurrent_deals": 5,
    "max_safety_orders": 0,
    "safety_order_percentage": 0.0,
    "deal_cooldown_seconds": 0,
    "enable_soft_ceiling": True,
}


@pytest.fixture
def _clean_state():
    gates_mod._group_cache.clear()
    shared._soft_ceiling_committed.clear()
    yield
    gates_mod._group_cache.clear()
    shared._soft_ceiling_committed.clear()


@pytest.fixture
def _stub_minimum(monkeypatch):
    monkeypatch.setattr(shared, "largest_quote_minimum", AsyncMock(return_value=10.0))

    async def _no_decay(db, bot, effective_max, user_max):
        return effective_max

    monkeypatch.setattr(shared, "apply_dynamic_ceiling", _no_decay)


async def _make_bot(db, user, account, name, target, max_deals, config=None):
    bot = Bot(
        user_id=user.id, account_id=account.id, name=name, strategy_type="macd_dca",
        strategy_config=config if config is not None else {
            "max_concurrent_deals": max_deals, "max_safety_orders": 0,
            "safety_order_percentage": 0.0, "deal_cooldown_seconds": 0,
            "enable_soft_ceiling": True,
        },
        product_id="ETH-USD", product_ids=["ETH-USD"], is_active=True,
        budget_percentage=target, split_budget_across_pairs=True,
        bot_rebalancer_enabled=True, bot_rebalancer_target_pct=target,
    )
    db.add(bot)
    await db.flush()
    db.add(BotProduct(bot_id=bot.id, product_id="ETH-USD"))
    await db.flush()
    await db.refresh(bot)
    return bot


async def _setup(db, with_loan=True, email="dx-funnel@example.com"):
    user = User(email=email, hashed_password="x", is_active=True,
                is_superuser=True, created_at=utcnow())
    db.add(user)
    await db.flush()
    account = Account(user_id=user.id, name="A", type="cex", exchange="coinbase", is_active=True)
    db.add(account)
    await db.flush()
    group = BotRebalancerGroup(
        account_id=account.id, base_currency="USD", max_total_pct=100.0,
        enabled=True, adaptive_enabled=False, deal_exchange_enabled=True,
    )
    db.add(group)
    await db.flush()
    a = await _make_bot(db, user, account, "A", 40.0, 5)
    b = await _make_bot(db, user, account, "B", 10.0, 5)
    if with_loan:
        event = DealExchangeEvent(
            account_id=account.id, group_id=group.id, cycle_key="c1:borrow",
            kind="borrow", borrower_bot_id=a.id, borrower_points=Decimal("8"),
        )
        event.legs = [DealExchangeLeg(
            lender_bot_id=b.id, slots=4, points=Decimal("8"),
            dust_spent=Decimal("0"), dust_created=Decimal("0"),
        )]
        db.add(event)
    await db.commit()
    return a, b


def _ctx(db, bot):
    exchange = MagicMock()
    exchange.is_paper_trading = MagicMock(return_value=True)
    exchange.calculate_market_budget = AsyncMock(return_value=10000.0)
    return TradeContext(
        db=db, exchange=exchange, trading_client=MagicMock(), bot=bot,
        product_id="ETH-USD", current_price=3000.0,
        strategy=SimpleNamespace(config=dict(bot.strategy_config)),
    )


@pytest.mark.asyncio
async def test_soft_ceiling_counting_includes_borrowed_slot_sizing_unchanged(
    db_session, _clean_state, _stub_minimum,
):
    a, _b = await _setup(db_session, with_loan=True)
    ctx = _ctx(db_session, a)
    counting = await calculate_soft_ceiling(ctx, 10000.0)
    assert counting == 6
    assert ctx.sizing_max_deals == 5


@pytest.mark.asyncio
async def test_soft_ceiling_without_loan_matches_pre_exchange_behavior(
    db_session, _clean_state, _stub_minimum,
):
    a, _b = await _setup(db_session, with_loan=False)
    ctx = _ctx(db_session, a)
    counting = await calculate_soft_ceiling(ctx, 10000.0)
    assert counting == 5
    assert ctx.sizing_max_deals == 5


@pytest.mark.asyncio
async def test_soft_ceiling_off_path_counts_borrowed_slot(
    db_session, _clean_state, _stub_minimum,
):
    a, _b = await _setup(db_session, with_loan=True)
    a.strategy_config = {**a.strategy_config, "enable_soft_ceiling": False}
    a.enable_soft_ceiling = False
    ctx = _ctx(db_session, a)
    counting = await calculate_soft_ceiling(ctx, 10000.0)
    assert counting == 6
    assert ctx.sizing_max_deals == 5


@pytest.mark.asyncio
async def test_split_divisor_identical_with_and_without_borrowed_slots(
    db_session, _clean_state, _stub_minimum,
):
    """T2 guard: SPLIT per-position budget must not move when a slot is borrowed."""
    a, _b = await _setup(db_session, with_loan=True)
    ctx = _ctx(db_session, a)
    await calculate_soft_ceiling(ctx, 10000.0)
    quote_with_loan, _ = await _calculate_budget(
        ctx, None, "USD", 10000.0, effective_max_deals=ctx.sizing_max_deals,
    )
    # Reserved = 40% of 10000 = 4000; SPLIT over the SIZING max 5 -> 800.
    assert quote_with_loan == pytest.approx(800.0)

    a2, _b2 = await _setup(db_session, with_loan=False, email="dx-funnel2@example.com")
    ctx2 = _ctx(db_session, a2)
    await calculate_soft_ceiling(ctx2, 10000.0)
    quote_no_loan, _ = await _calculate_budget(
        ctx2, None, "USD", 10000.0, effective_max_deals=ctx2.sizing_max_deals,
    )
    assert quote_no_loan == pytest.approx(quote_with_loan)


@pytest.mark.asyncio
async def test_buy_decision_preflight_admits_borrowed_slot_deal(
    db_session, _clean_state, _stub_minimum, monkeypatch,
):
    a, _b = await _setup(db_session, with_loan=True)
    monkeypatch.setattr(
        buy_decision, "get_open_positions_count", AsyncMock(return_value=5),
    )
    monkeypatch.setattr(
        "app.utils.entry_gates.evaluate_entry_volume_gate",
        AsyncMock(return_value=(False, "", {})),
    )
    monkeypatch.setattr(
        buy_decision, "_run_post_admission_checks",
        AsyncMock(return_value=(False, "", 5)),
    )
    ctx = _ctx(db_session, a)
    blocked, reason, _count = await buy_decision._run_new_position_preflight(
        ctx, 10000.0, 5, max_deals=None,
    )
    assert blocked is False, reason
    # The persisted display/sizing column keeps the pre-exchange basis.
    assert a.soft_ceiling_effective_max == 5


@pytest.mark.asyncio
async def test_buy_decision_preflight_blocks_at_configured_without_loan(
    db_session, _clean_state, _stub_minimum, monkeypatch,
):
    a, _b = await _setup(db_session, with_loan=False)
    monkeypatch.setattr(
        buy_decision, "get_open_positions_count", AsyncMock(return_value=5),
    )
    monkeypatch.setattr(
        "app.utils.entry_gates.evaluate_entry_volume_gate",
        AsyncMock(return_value=(False, "", {})),
    )
    ctx = _ctx(db_session, a)
    blocked, reason, _count = await buy_decision._run_new_position_preflight(
        ctx, 10000.0, 5, max_deals=None,
    )
    assert blocked is True
    assert "reached (5/5)" in reason


async def _setup_fully_lent(db, email="dx-fully-lent@example.com"):
    """Borrower A (50%/max5, slice 10) borrows lender B's ONLY slot.

    B: target 10 / max 1 -> slice 10; one leg of 1 slot / 10 points makes
    B's net -1, so B's counting max is max(0, 1 - 1) = 0 while its sizing
    basis stays the configured 1.
    """
    user = User(email=email, hashed_password="x", is_active=True,
                is_superuser=True, created_at=utcnow())
    db.add(user)
    await db.flush()
    account = Account(user_id=user.id, name="A", type="cex", exchange="coinbase", is_active=True)
    db.add(account)
    await db.flush()
    group = BotRebalancerGroup(
        account_id=account.id, base_currency="USD", max_total_pct=100.0,
        enabled=True, adaptive_enabled=False, deal_exchange_enabled=True,
    )
    db.add(group)
    await db.flush()
    a = await _make_bot(db, user, account, "A", 50.0, 5)
    b = await _make_bot(db, user, account, "B", 10.0, 1)
    event = DealExchangeEvent(
        account_id=account.id, group_id=group.id, cycle_key="c1:borrow",
        kind="borrow", borrower_bot_id=a.id, borrower_points=Decimal("10"),
    )
    event.legs = [DealExchangeLeg(
        lender_bot_id=b.id, slots=1, points=Decimal("10"),
        dust_spent=Decimal("0"), dust_created=Decimal("0"),
    )]
    db.add(event)
    await db.commit()
    return a, b


@pytest.mark.asyncio
async def test_soft_ceiling_fully_lent_bot_counting_zero_sizing_unchanged(
    db_session, _clean_state, _stub_minimum,
):
    _a, b = await _setup_fully_lent(db_session)
    ctx = _ctx(db_session, b)
    counting = await calculate_soft_ceiling(ctx, 10000.0)
    assert counting == 0
    # Sizing invariant (T2): the exchange contributes nothing to sizing.
    assert ctx.sizing_max_deals == 1


@pytest.mark.asyncio
async def test_soft_ceiling_fully_lent_dynamic_cap_cannot_raise_zero(
    db_session, _clean_state, _stub_minimum,
):
    _a, b = await _setup_fully_lent(db_session, email="dx-fully-lent-dyn@example.com")
    b.strategy_config = {**b.strategy_config, "dynamic_soft_ceiling": True}
    b.soft_ceiling_dynamic_max = 5
    ctx = _ctx(db_session, b)
    counting = await calculate_soft_ceiling(ctx, 10000.0)
    assert counting == 0
    assert ctx.sizing_max_deals == 1


@pytest.mark.asyncio
async def test_soft_ceiling_fully_lent_gated_anchor_cannot_raise_zero(
    db_session, _clean_state, _stub_minimum,
):
    _a, b = await _setup_fully_lent(db_session, email="dx-fully-lent-gated@example.com")
    gates_mod.mark_gated(b.id)
    shared._soft_ceiling_committed[b.id] = 2
    try:
        ctx = _ctx(db_session, b)
        counting = await calculate_soft_ceiling(ctx, 10000.0)
    finally:
        gates_mod.clear_gated(b.id)
    assert counting == 0
    assert ctx.sizing_max_deals == 1


@pytest.mark.asyncio
async def test_buy_decision_preflight_blocks_fully_lent_bot_zero_of_zero(
    db_session, _clean_state, _stub_minimum, monkeypatch,
):
    _a, b = await _setup_fully_lent(db_session, email="dx-fully-lent-admit@example.com")
    monkeypatch.setattr(
        buy_decision, "get_open_positions_count", AsyncMock(return_value=0),
    )
    monkeypatch.setattr(
        "app.utils.entry_gates.evaluate_entry_volume_gate",
        AsyncMock(return_value=(False, "", {})),
    )
    ctx = _ctx(db_session, b)
    blocked, reason, _count = await buy_decision._run_new_position_preflight(
        ctx, 10000.0, 0, max_deals=None,
    )
    assert blocked is True
    assert "(0/0)" in reason
    # Persisted sizing/display column stays on the pre-exchange basis.
    assert b.soft_ceiling_effective_max == 1
