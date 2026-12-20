"""Deal-exchange Step 1c: resolver wiring at the remaining cap sites.

Each test proves the same pair of facts at its site: with a borrowed
slot the bot counts as having one more slot than configured; with no
loans the site behaves exactly as before. Sizing divisors stay on the
configured basis wherever a site has one (trap T2).
"""

from contextlib import asynccontextmanager
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.models import Account, Bot, BotProduct, User
from app.models.trading import BotRebalancerGroup
from app.models.trading_activity import DealExchangeEvent, DealExchangeLeg
from app.services.rebalance import rebalancer_gates as gates_mod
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


async def _make_account(db, user):
    account = Account(user_id=user.id, name="A", type="cex", exchange="coinbase", is_active=True)
    db.add(account)
    await db.flush()
    return account


async def _make_bot(db, user, account, name, target, max_deals, extra_config=None, **kwargs):
    config = {"max_concurrent_deals": max_deals}
    if extra_config:
        config.update(extra_config)
    bot = Bot(
        user_id=user.id, account_id=account.id, name=name, strategy_type="macd_dca",
        strategy_config=config,
        product_id="ETH-USD", product_ids=["ETH-USD"], is_active=True,
        budget_percentage=target,
        bot_rebalancer_enabled=True, bot_rebalancer_target_pct=target,
        **kwargs,
    )
    db.add(bot)
    await db.flush()
    db.add(BotProduct(bot_id=bot.id, product_id="ETH-USD"))
    await db.flush()
    await db.refresh(bot)
    return bot


async def _setup(db, email, with_loan=True):
    user = await _make_user(db, email)
    account = await _make_account(db, user)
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
    return account, group, a, b


# ---------------------------------------------------------------------------
# batch_analyzer: counting max moves, min-per-position divisor does not
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_batch_budget_counts_borrowed_slot_but_divisor_stays_configured(
    db_session, _clean_state,
):
    from app.monitor.batch_analyzer import _calculate_batch_budget

    _account, _group, a, _b = await _setup(db_session, "dx-batch@example.com", with_loan=True)
    monitor = MagicMock()
    monitor.exchange = MagicMock()
    monitor.exchange.calculate_market_budget = AsyncMock(return_value=10000.0)
    monitor.exchange.get_balance = AsyncMock(return_value={"available": "100000.0"})

    info = await _calculate_batch_budget(monitor, db_session, a, [], MagicMock())
    assert info["max_concurrent_deals"] == 6
    assert info["sizing_max_concurrent_deals"] == 5
    # Reserved = 40% x 10000 = 4000; divisor is the SIZING max (5), not 6.
    assert info["min_per_position"] == pytest.approx(800.0)


@pytest.mark.asyncio
async def test_batch_budget_without_loan_unchanged(db_session, _clean_state):
    from app.monitor.batch_analyzer import _calculate_batch_budget

    _account, _group, a, _b = await _setup(db_session, "dx-batch2@example.com", with_loan=False)
    monitor = MagicMock()
    monitor.exchange = MagicMock()
    monitor.exchange.calculate_market_budget = AsyncMock(return_value=10000.0)
    monitor.exchange.get_balance = AsyncMock(return_value={"available": "100000.0"})

    info = await _calculate_batch_budget(monitor, db_session, a, [], MagicMock())
    assert info["max_concurrent_deals"] == 5
    assert info["min_per_position"] == pytest.approx(800.0)


# ---------------------------------------------------------------------------
# bot_runner sequential path: capacity gate counts borrowed slots
# ---------------------------------------------------------------------------

def _position(product_id):
    pos = MagicMock()
    pos.product_id = product_id
    return pos


@pytest.mark.asyncio
async def test_bot_runner_sequential_admits_beyond_configured_with_loan(
    db_session, _clean_state, monkeypatch,
):
    from app.monitor import bot_runner

    _account, _group, a, _b = await _setup(db_session, "dx-runner@example.com", with_loan=True)
    open_positions = [_position("ETH-USD")] * 5  # at configured max of 5

    @asynccontextmanager
    async def _fake_session_maker():
        yield db_session

    monkeypatch.setattr(bot_runner, "async_session_maker", lambda: _fake_session_maker())
    processed = AsyncMock(return_value={"action": "none"})
    monkeypatch.setattr(bot_runner, "_process_bot_pair", processed)

    runner = MagicMock()
    runner._pair_concurrency = 2
    result = await bot_runner._process_pairs_sequentially(
        runner, a, ["ETH-USD", "SOL-USD"], open_positions, True,
    )
    # Borrowed slot: pairs without positions are still processed.
    assert set(result.keys()) == {"ETH-USD", "SOL-USD"}


@pytest.mark.asyncio
async def test_bot_runner_sequential_at_configured_without_loan_filters_pairs(
    db_session, _clean_state, monkeypatch,
):
    from app.monitor import bot_runner

    _account, _group, a, _b = await _setup(db_session, "dx-runner2@example.com", with_loan=False)
    open_positions = [_position("ETH-USD")] * 5

    @asynccontextmanager
    async def _fake_session_maker():
        yield db_session

    monkeypatch.setattr(bot_runner, "async_session_maker", lambda: _fake_session_maker())
    processed = AsyncMock(return_value={"action": "none"})
    monkeypatch.setattr(bot_runner, "_process_bot_pair", processed)

    runner = MagicMock()
    runner._pair_concurrency = 2
    result = await bot_runner._process_pairs_sequentially(
        runner, a, ["ETH-USD", "SOL-USD"], open_positions, True,
    )
    assert set(result.keys()) == {"ETH-USD"}


# ---------------------------------------------------------------------------
# shadow_evaluator: capacity suppression uses the counting max
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_shadow_evaluator_capacity_counts_borrowed_slot(db_session, _clean_state):
    from app.market_stream.shadow_evaluator import ShadowStrategyEvaluator

    _account, _group, a, _b = await _setup(db_session, "dx-shadow@example.com", with_loan=True)
    evaluator = ShadowStrategyEvaluator(
        available_products_loader=AsyncMock(return_value=None),
    )
    work = SimpleNamespace(snapshot=SimpleNamespace(product_id="ETH-USD"))
    reason = await evaluator._current_suppression(db_session, a, None, 5, work)
    assert reason != "bot has no capacity for a new position"


@pytest.mark.asyncio
async def test_shadow_evaluator_capacity_blocks_at_configured_without_loan(
    db_session, _clean_state,
):
    from app.market_stream.shadow_evaluator import ShadowStrategyEvaluator

    _account, _group, a, _b = await _setup(db_session, "dx-shadow2@example.com", with_loan=False)
    evaluator = ShadowStrategyEvaluator(
        available_products_loader=AsyncMock(return_value=None),
    )
    work = SimpleNamespace(snapshot=SimpleNamespace(product_id="ETH-USD"))
    reason = await evaluator._current_suppression(db_session, a, None, 5, work)
    assert reason == "bot has no capacity for a new position"


# ---------------------------------------------------------------------------
# bot_stats_service: counting max gates the verdict, divisor stays configured
# ---------------------------------------------------------------------------

def _stats_bot():
    bot = MagicMock()
    bot.id = 42
    bot.strategy_config = {"max_concurrent_deals": 5}
    bot.get_quote_currency = MagicMock(return_value="USD")
    bot.get_reserved_balance = MagicMock(return_value=4000.0)
    return bot


def _stats_position(spent):
    pos = MagicMock()
    pos.product_id = "ETH-USD"
    pos.total_base_acquired = 0.0
    pos.total_quote_spent = spent
    return pos


def test_bot_stats_counting_max_lets_borrower_still_evaluate_funds():
    from app.services.bot_stats_service import calculate_budget_utilization

    bot = _stats_bot()
    # 5 open (== configured max), nearly all budget deployed: without a
    # counting max the verdict is skipped entirely (insufficient stays
    # False); with counting 6 the check runs and flags insufficient.
    positions = [_stats_position(790.0)] * 5
    prices = {"ETH-USD": None}
    plain = calculate_budget_utilization(bot, positions, prices, {"USD": 10000.0})
    assert plain["insufficient_funds"] is False
    with_slot = calculate_budget_utilization(
        bot, positions, prices, {"USD": 10000.0}, counting_max_deals=6,
    )
    assert with_slot["insufficient_funds"] is True


# ---------------------------------------------------------------------------
# speculative_bucket_service: group slot accounting counts borrowed slots
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_speculative_bucket_counts_borrowed_slot(db_session, _clean_state):
    from app.services.speculative.speculative_bucket_service import get_speculative_bucket_info

    user = await _make_user(db_session, "dx-spec@example.com")
    account = await _make_account(db_session, user)
    account.speculative_allocation_pct = 10.0
    group = BotRebalancerGroup(
        account_id=account.id, base_currency="USD", max_total_pct=100.0,
        enabled=True, adaptive_enabled=False, deal_exchange_enabled=True,
    )
    db_session.add(group)
    await db_session.flush()
    a = await _make_bot(
        db_session, user, account, "SpecA", 40.0, 5,
        extra_config={"is_speculative": "true"},
    )
    b = await _make_bot(db_session, user, account, "B", 10.0, 5)
    event = DealExchangeEvent(
        account_id=account.id, group_id=group.id, cycle_key="c1:borrow",
        kind="borrow", borrower_bot_id=a.id, borrower_points=Decimal("8"),
    )
    event.legs = [DealExchangeLeg(
        lender_bot_id=b.id, slots=4, points=Decimal("8"),
        dust_spent=Decimal("0"), dust_created=Decimal("0"),
    )]
    db_session.add(event)
    await db_session.commit()

    info = await get_speculative_bucket_info(db_session, account.id, 10000.0)
    assert info["max_concurrent_slots"] == 6
