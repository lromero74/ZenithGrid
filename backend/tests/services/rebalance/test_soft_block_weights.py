"""Soft-block v1.1: zero-weight redistribution in the Bot Budget Rebalancer.

Blocked pairs get ZERO weight and their share redistributes pro-rata
across unblocked pairs (no dead capital). N=0/off is an exact no-op.
"""

from datetime import timedelta

import pytest

from app.models import Account, Bot, Position, User
from app.services.rebalance.soft_block_weights import (
    apply_soft_block_redistribution,
    get_effective_rebalancer_weights,
)
from app.services.soft_block_service import clear_soft_block_cache, set_soft_block_config
from app.utils.timeutil import utcnow


@pytest.fixture(autouse=True)
def _clear_cache():
    clear_soft_block_cache()
    yield
    clear_soft_block_cache()


# --- pure redistribution ----------------------------------------------------


def test_weights_sum_to_one():
    out = apply_soft_block_redistribution({1: 0.25, 2: 0.25, 3: 0.5}, {3})
    assert out[3] == 0.0
    assert sum(out.values()) == pytest.approx(1.0)


def test_blocked_excluded_survivors_scaled_pro_rata():
    out = apply_soft_block_redistribution({1: 20.0, 2: 30.0, 3: 50.0}, {3})
    assert out[3] == 0.0
    assert out[1] == pytest.approx(40.0)
    assert out[2] == pytest.approx(60.0)


def test_unblock_restores_exact_prior_weights():
    # Targets are never mutated: unblocking recomputes from stored targets.
    targets = {1: 20.0, 2: 30.0, 3: 50.0}
    assert apply_soft_block_redistribution(targets, {3}) != targets
    assert apply_soft_block_redistribution(targets, set()) == targets


def test_empty_unblocked_is_noop():
    targets = {1: 20.0, 2: 30.0}
    assert apply_soft_block_redistribution(targets, {1, 2}) == targets


def test_single_survivor_takes_full_share():
    out = apply_soft_block_redistribution({1: 20.0, 2: 30.0, 3: 50.0}, {1, 2})
    assert out[3] == 100.0
    assert out[1] == 0.0


def test_unknown_blocked_ids_ignored():
    targets = {1: 50.0, 2: 50.0}
    assert apply_soft_block_redistribution(targets, {999}) == targets


# --- server-side effective weights (SQLite in-memory) -----------------------


async def _make_account(db_session, email, with_loser_pair=None):
    now = utcnow()
    user = User(email=email, hashed_password="x")
    db_session.add(user)
    await db_session.flush()
    account = Account(user_id=user.id, name=email, type="cex", is_active=True)
    db_session.add(account)
    await db_session.flush()
    bots = []
    for name, pair, target in [
        ("Bot A", "AAA-USD", 20.0),
        ("Bot B", "BBB-USD", 30.0),
        ("Bot C", "CCC-USD", 50.0),
    ]:
        bot = Bot(
            name=name, user_id=user.id, account_id=account.id,
            strategy_type="dca", strategy_config={}, product_ids=[pair],
            is_active=True, bot_rebalancer_enabled=True,
            bot_rebalancer_target_pct=target, budget_percentage=target,
        )
        db_session.add(bot)
        await db_session.flush()
        bots.append(bot)
    if with_loser_pair is not None:
        db_session.add(Position(
            bot_id=bots[0].id, account_id=account.id, user_id=user.id,
            product_id=with_loser_pair, status="closed",
            opened_at=now - timedelta(days=6),
            closed_at=now - timedelta(days=5),
            profit_usd=-50.0, profit_quote=None,
            initial_quote_balance=100.0, max_quote_allowed=50.0,
            total_quote_spent=100.0, total_base_acquired=1.0,
        ))
        await db_session.flush()
    await db_session.commit()
    return account, bots


async def test_off_is_exact_noop(db_session):
    account, bots = await _make_account(db_session, "off@example.com", with_loser_pair="AAA-USD")
    await set_soft_block_config(db_session, account.id, enabled=True, n=0)
    await db_session.commit()
    out = await get_effective_rebalancer_weights(db_session, account.id, "USD")
    for bot in bots:
        assert out[bot.id]["effective_pct"] == bot.bot_rebalancer_target_pct
        assert out[bot.id]["soft_blocked"] is False


async def test_blocked_bot_zeroed_survivors_share(db_session):
    account, bots = await _make_account(db_session, "on@example.com", with_loser_pair="AAA-USD")
    await set_soft_block_config(db_session, account.id, enabled=True, n=1)
    await db_session.commit()
    out = await get_effective_rebalancer_weights(db_session, account.id, "USD")
    assert out[bots[0].id]["soft_blocked"] is True
    assert out[bots[0].id]["effective_pct"] == 0.0
    assert out[bots[1].id]["effective_pct"] == pytest.approx(37.5)
    assert out[bots[2].id]["effective_pct"] == pytest.approx(62.5)
    total = sum(v["effective_pct"] for v in out.values())
    assert total == pytest.approx(100.0)


async def test_account_isolation(db_session):
    account_a, bots_a = await _make_account(db_session, "a@example.com", with_loser_pair="AAA-USD")
    account_b, bots_b = await _make_account(db_session, "b@example.com", with_loser_pair="AAA-USD")
    await set_soft_block_config(db_session, account_a.id, enabled=True, n=1)
    await set_soft_block_config(db_session, account_b.id, enabled=True, n=0)
    await db_session.commit()
    out_b = await get_effective_rebalancer_weights(db_session, account_b.id, "USD")
    for bot in bots_b:
        assert out_b[bot.id]["effective_pct"] == bot.bot_rebalancer_target_pct
        assert out_b[bot.id]["soft_blocked"] is False
    out_a = await get_effective_rebalancer_weights(db_session, account_a.id, "USD")
    assert out_a[bots_a[0].id]["effective_pct"] == 0.0
