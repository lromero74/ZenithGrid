"""Tests for the pure adaptive-budget engine (no DB, no exchange).

The engine recomputes every pass from the slider targets, so reversibility is
structural: when contention disappears the outputs equal the targets again.
"""

import pytest

from app.services.rebalance.adaptive_budgets import (
    ADAPTIVE_SNAP_PCT,
    AdaptiveBotState,
    compute_adaptive_allocations,
)


def _bot(bot_id, target, open_deals, effective_max, per_deal=5.0, util=0.0):
    return AdaptiveBotState(
        bot_id=bot_id,
        target_pct=target,
        open_deals=open_deals,
        effective_max=effective_max,
        required_per_deal_pct=per_deal,
        utilization=util,
    )


def test_all_below_capacity_is_a_no_op():
    bots = [_bot(1, 50.0, 2, 9), _bot(2, 50.0, 0, 9)]

    assert compute_adaptive_allocations(bots, 200.0) == {1: 50.0, 2: 50.0}


def test_full_borrower_takes_one_deal_from_idle_lender():
    # Lender: target 50, empty, one deal costs 5 -> lends only the 5 asked for.
    # Borrower: target 50, full at 9/9, one more deal costs 5 -> gains 5.
    bots = [_bot(1, 50.0, 0, 9, per_deal=5.0, util=0.0), _bot(2, 50.0, 9, 9, per_deal=5.0, util=1.0)]

    result = compute_adaptive_allocations(bots, 200.0)

    assert result[1] == pytest.approx(45.0)
    assert result[2] == pytest.approx(55.0)
    assert sum(result.values()) == pytest.approx(100.0)


def test_lender_keeps_deployed_plus_one_deal_floor():
    # Lender has 2/9 deals using ~20 of its 50 (util 0.4 of target).
    # Spare = 50 * 0.6 - 5 = 25; borrower needs 5 -> lender keeps 45.
    bots = [_bot(1, 50.0, 2, 9, per_deal=5.0, util=0.4), _bot(2, 50.0, 9, 9, per_deal=5.0, util=1.0)]

    result = compute_adaptive_allocations(bots, 200.0)

    assert result[1] == pytest.approx(45.0)
    assert result[2] == pytest.approx(55.0)


def test_borrower_gain_capped_by_available_spare():
    # Borrower needs 30 but the lender only has 10 spare: gets all 10.
    bots = [_bot(1, 50.0, 8, 9, per_deal=5.0, util=0.7), _bot(2, 50.0, 9, 9, per_deal=30.0, util=1.0)]

    result = compute_adaptive_allocations(bots, 200.0)

    assert result[1] == pytest.approx(40.0)
    assert result[2] == pytest.approx(60.0)


def test_multiple_borrowers_split_spare_pro_rata():
    # Spare 40 total; needs 10 and 30 -> gains split 10 / 30.
    bots = [
        _bot(1, 50.0, 0, 9, per_deal=5.0, util=0.0),
        _bot(2, 50.0, 9, 9, per_deal=10.0, util=1.0),
        _bot(3, 50.0, 9, 9, per_deal=30.0, util=1.0),
    ]

    result = compute_adaptive_allocations(bots, 200.0)

    assert result[1] == pytest.approx(10.0)
    assert result[2] == pytest.approx(60.0)
    assert result[3] == pytest.approx(80.0)
    assert sum(result.values()) == pytest.approx(150.0)


def test_recovery_returns_everyone_to_target():
    # Borrower cooled off (8/9) and lender is busy again: no contention,
    # so outputs equal targets even though the previous pass had moved money.
    bots = [_bot(1, 50.0, 8, 9, per_deal=5.0, util=0.9), _bot(2, 50.0, 8, 9, per_deal=5.0, util=0.9)]

    assert compute_adaptive_allocations(bots, 200.0) == {1: 50.0, 2: 50.0}


def test_unknown_utilization_cannot_lend_but_can_borrow():
    lender = _bot(1, 50.0, 0, 9, per_deal=5.0, util=None)
    borrower = _bot(2, 50.0, 9, 9, per_deal=5.0, util=1.0)

    assert compute_adaptive_allocations([lender, borrower], 200.0) == {1: 50.0, 2: 50.0}


def test_bot_without_known_deal_cost_sits_out():
    lender = _bot(1, 50.0, 0, 9, per_deal=0.0, util=0.0)
    borrower = _bot(2, 50.0, 9, 9, per_deal=5.0, util=1.0)

    assert compute_adaptive_allocations([lender, borrower], 200.0) == {1: 50.0, 2: 50.0}


def test_floor_never_exceeds_target():
    # A bot whose single deal costs more than its whole target cannot lend.
    bots = [_bot(1, 5.0, 0, 9, per_deal=30.0, util=0.0), _bot(2, 50.0, 9, 9, per_deal=5.0, util=1.0)]

    assert compute_adaptive_allocations(bots, 200.0) == {1: 5.0, 2: 50.0}


def test_intensity_light_keeps_two_deal_reserve():
    # per_deal=10, lender util 0.7: medium floor 10 -> spare 5, moves money;
    # light floor 20 -> spare max(0, 15-20) = 0, everything stands.
    bots = [_bot(1, 50.0, 0, 9, per_deal=10.0, util=0.7), _bot(2, 50.0, 9, 9, per_deal=10.0, util=1.0)]

    assert compute_adaptive_allocations(bots, 200.0, "light") == {1: 50.0, 2: 50.0}

    moved = compute_adaptive_allocations(bots, 200.0, "medium")
    assert moved[1] == pytest.approx(45.0)
    assert moved[2] == pytest.approx(55.0)


def test_intensity_heavy_borrower_asks_two_deals():
    # Heavy borrowers ask 2 x per_deal; lender spare 45 covers the 10 ask.
    bots = [_bot(1, 50.0, 0, 9, per_deal=5.0, util=0.0), _bot(2, 50.0, 9, 9, per_deal=5.0, util=1.0)]

    result = compute_adaptive_allocations(bots, 200.0, "heavy")

    assert result[1] == pytest.approx(40.0)
    assert result[2] == pytest.approx(60.0)
    assert sum(result.values()) == pytest.approx(100.0)


def test_intensity_medium_is_the_default_and_unknown_falls_back():
    bots = [_bot(1, 50.0, 0, 9, per_deal=5.0, util=0.0), _bot(2, 50.0, 9, 9, per_deal=5.0, util=1.0)]

    assert compute_adaptive_allocations(bots, 200.0) == compute_adaptive_allocations(
        bots, 200.0, "medium"
    )
    assert compute_adaptive_allocations(bots, 200.0, "turbo") == compute_adaptive_allocations(
        bots, 200.0, "medium"
    )


def test_normalize_adaptive_intensity():
    from app.services.rebalance.adaptive_budgets import normalize_adaptive_intensity

    assert normalize_adaptive_intensity("heavy") == "heavy"
    assert normalize_adaptive_intensity(" Light ") == "light"
    assert normalize_adaptive_intensity("MEDIUM") == "medium"
    assert normalize_adaptive_intensity("turbo") == "medium"
    assert normalize_adaptive_intensity(None) == "medium"


def test_dust_adjustments_snap_back_to_target():
    # 0.04pp of movement is noise: leave the slider value alone.
    bots = [_bot(1, 50.0, 0, 9, per_deal=5.0, util=0.8992), _bot(2, 50.0, 9, 9, per_deal=5.0, util=1.0)]

    result = compute_adaptive_allocations(bots, 200.0)

    assert result[1] == pytest.approx(50.0)
    assert result[2] == pytest.approx(50.0)
    assert ADAPTIVE_SNAP_PCT == pytest.approx(0.05)


# ---------------------------------------------------------------------------
# Applier pass (DB-backed, cross-account isolation)
# ---------------------------------------------------------------------------

from unittest.mock import AsyncMock, MagicMock, patch  # noqa: E402

from app.models import Account, Bot, BotProduct, User  # noqa: E402
from app.models.trading import BotRebalancerGroup  # noqa: E402
from app.services.rebalance import adaptive_budgets as adaptive_mod  # noqa: E402
from app.services.rebalance import rebalancer_gates as gates_mod  # noqa: E402
from app.services.rebalance.adaptive_budgets import (  # noqa: E402
    maybe_run_adaptive_pass,
    reset_adaptive_pass_throttle,
    run_adaptive_budget_pass,
)
from app.utils.timeutil import utcnow  # noqa: E402


@pytest.fixture
def _clean_adaptive_state():
    gates_mod._group_cache.clear()
    reset_adaptive_pass_throttle()
    yield
    gates_mod._group_cache.clear()
    reset_adaptive_pass_throttle()


async def _make_user(db_session, email):
    user = User(email=email, hashed_password="x", is_active=True, is_superuser=True, created_at=utcnow())
    db_session.add(user)
    await db_session.flush()
    return user


async def _make_account(db_session, user, name="A"):
    account = Account(user_id=user.id, name=name, type="cex", exchange="coinbase", is_active=True)
    db_session.add(account)
    await db_session.flush()
    return account


async def _make_group(db_session, account, currency="USDC", adaptive=True, intensity="medium"):
    group = BotRebalancerGroup(
        account_id=account.id,
        base_currency=currency,
        max_total_pct=200.0,
        overweight_tolerance_pct=5.0,
        enabled=True,
        adaptive_enabled=adaptive,
        adaptive_intensity=intensity,
    )
    db_session.add(group)
    await db_session.flush()
    return group


async def _make_bot(db_session, user, account, name, target, budget=None):
    bot = Bot(
        user_id=user.id,
        account_id=account.id,
        name=name,
        strategy_type="macd_dca",
        strategy_config={"max_concurrent_deals": 9, "max_safety_orders": 2},
        product_id="ETH-USDC",
        product_ids=["ETH-USDC"],
        is_active=True,
        budget_percentage=target if budget is None else budget,
        bot_rebalancer_enabled=True,
        bot_rebalancer_target_pct=target,
    )
    db_session.add(bot)
    await db_session.flush()
    db_session.add(BotProduct(bot_id=bot.id, product_id="ETH-USDC"))
    await db_session.flush()
    await db_session.refresh(bot)
    return bot


def _make_exchange(aggregate=10000.0):
    exchange = MagicMock()
    exchange.calculate_market_budget = AsyncMock(return_value=aggregate)
    return exchange


def _patch_position_deps(open_by_bot, util_by_bot):
    """Patch per-bot positions, utilization (percent), and product minimums."""
    return (
        patch(
            "app.trading_engine.position_manager.get_active_positions",
            side_effect=lambda db, bot: open_by_bot.get(bot.id, []),
        ),
        patch(
            "app.trading_engine.position_quote.compute_budget_utilization",
            side_effect=lambda exchange, bot, positions: util_by_bot.get(bot.id, 0.0),
        ),
        patch(
            "app.services.order_validation.get_product_minimums",
            new=AsyncMock(return_value={"quote_min_size": "100.0"}),
        ),
    )


@pytest.mark.asyncio
async def test_pass_moves_idle_share_to_full_bot(db_session, _clean_adaptive_state):
    """Lender 50/target idle + borrower 50/target full at 9/9.

    One deal = 100 quote_min * 2.0 multiplier = 200 = 2% of 10000
    aggregate -> computed allocations lender 48, borrower 52 (moved count 2),
    but the pass persists nothing: both live budgets stay at 50.
    """
    user = await _make_user(db_session, "adaptive1@example.com")
    account = await _make_account(db_session, user)
    await _make_group(db_session, account)
    lender = await _make_bot(db_session, user, account, "Lender", 50.0)
    borrower = await _make_bot(db_session, user, account, "Borrower", 50.0)
    await db_session.commit()

    exchange = _make_exchange()
    p1, p2, p3 = _patch_position_deps(
        {lender.id: [], borrower.id: [object()] * 9},
        {lender.id: 0.0, borrower.id: 95.0},
    )
    with p1, p2, p3:
        moved = await run_adaptive_budget_pass(db_session, exchange, account.id, "USDC")

    assert moved == 2
    await db_session.refresh(lender)
    await db_session.refresh(borrower)
    assert lender.budget_percentage == pytest.approx(50.0)
    assert borrower.budget_percentage == pytest.approx(50.0)


@pytest.mark.asyncio
async def test_adaptive_pass_leaves_bot_config_byte_identical(db_session, _clean_adaptive_state):
    """Regression: a pass that WOULD move allocations writes no bot config.

    Borrower at cap + lender with spare, with live budgets deliberately set
    away from the targets so any write would be visible. After the pass,
    every participant's budget_percentage, bot_rebalancer_target_pct and
    strategy_config are exactly (==) their pre-pass values.
    """
    import copy

    user = await _make_user(db_session, "adaptive-invariant@example.com")
    account = await _make_account(db_session, user)
    await _make_group(db_session, account)
    lender = await _make_bot(db_session, user, account, "Lender", 50.0, budget=37.5)
    borrower = await _make_bot(db_session, user, account, "Borrower", 50.0, budget=62.5)
    await db_session.commit()

    before = {
        bot.id: (bot.budget_percentage, bot.bot_rebalancer_target_pct, copy.deepcopy(bot.strategy_config))
        for bot in (lender, borrower)
    }

    exchange = _make_exchange()
    p1, p2, p3 = _patch_position_deps(
        {lender.id: [], borrower.id: [object()] * 9},
        {lender.id: 0.0, borrower.id: 95.0},
    )
    with p1, p2, p3:
        moved = await run_adaptive_budget_pass(db_session, exchange, account.id, "USDC")

    assert moved == 2  # the pass really did compute moved allocations
    for bot in (lender, borrower):
        await db_session.refresh(bot)
        budget, target, config = before[bot.id]
        assert bot.budget_percentage == budget
        assert bot.bot_rebalancer_target_pct == target
        assert bot.strategy_config == config


@pytest.mark.asyncio
async def test_pass_applies_group_intensity(db_session, _clean_adaptive_state):
    """A heavy group computes a two-deal move: lender 50 -> 46, borrower 50 -> 54.

    One deal = 100 quote_min * 2.0 multiplier = 200 = 2% of 10000 aggregate.
    The computed move is reported (count 2) but never persisted.
    """
    user = await _make_user(db_session, "adaptive-heavy@example.com")
    account = await _make_account(db_session, user)
    await _make_group(db_session, account, intensity="heavy")
    lender = await _make_bot(db_session, user, account, "Lender", 50.0)
    borrower = await _make_bot(db_session, user, account, "Borrower", 50.0)
    await db_session.commit()

    exchange = _make_exchange()
    p1, p2, p3 = _patch_position_deps(
        {lender.id: [], borrower.id: [object()] * 9},
        {lender.id: 0.0, borrower.id: 95.0},
    )
    with p1, p2, p3:
        moved = await run_adaptive_budget_pass(db_session, exchange, account.id, "USDC")

    assert moved == 2
    await db_session.refresh(lender)
    await db_session.refresh(borrower)
    assert lender.budget_percentage == pytest.approx(50.0)
    assert borrower.budget_percentage == pytest.approx(50.0)


@pytest.mark.asyncio
async def test_pass_leaves_second_account_untouched(db_session, _clean_adaptive_state):
    """Same user, second account: its bots are never read or written."""
    user = await _make_user(db_session, "adaptive2@example.com")
    account1 = await _make_account(db_session, user, name="A1")
    account2 = await _make_account(db_session, user, name="A2")
    await _make_group(db_session, account1)
    await _make_group(db_session, account2)
    lender = await _make_bot(db_session, user, account1, "Lender", 50.0)
    borrower = await _make_bot(db_session, user, account1, "Borrower", 50.0)
    other = await _make_bot(db_session, user, account2, "Other", 50.0)
    await db_session.commit()

    exchange = _make_exchange()
    p1, p2, p3 = _patch_position_deps(
        {lender.id: [], borrower.id: [object()] * 9, other.id: [object()] * 9},
        {lender.id: 0.0, borrower.id: 95.0, other.id: 95.0},
    )
    with p1, p2, p3:
        moved = await run_adaptive_budget_pass(db_session, exchange, account1.id, "USDC")

    assert moved == 2
    await db_session.refresh(other)
    assert other.budget_percentage == pytest.approx(50.0)


@pytest.mark.asyncio
async def test_pass_is_off_by_default(db_session, _clean_adaptive_state):
    user = await _make_user(db_session, "adaptive3@example.com")
    account = await _make_account(db_session, user)
    await _make_group(db_session, account, adaptive=False)
    lender = await _make_bot(db_session, user, account, "Lender", 50.0)
    borrower = await _make_bot(db_session, user, account, "Borrower", 50.0)
    await db_session.commit()

    exchange = _make_exchange()
    p1, p2, p3 = _patch_position_deps(
        {lender.id: [], borrower.id: [object()] * 9},
        {lender.id: 0.0, borrower.id: 95.0},
    )
    with p1, p2, p3:
        moved = await run_adaptive_budget_pass(db_session, exchange, account.id, "USDC")

    assert moved == 0
    await db_session.refresh(borrower)
    assert borrower.budget_percentage == pytest.approx(50.0)


def test_adaptive_pass_due_first_pass_on_young_monotonic_clock(_clean_adaptive_state):
    """No recorded pass is due even when monotonic() < the interval.

    Regression: the throttle defaulted a missing key to 0.0, so on a host
    booted less than ADAPTIVE_PASS_MIN_INTERVAL_SECONDS ago (fresh CI
    runners) the first pass read as "just ran" and never fired.
    """
    from app.services.rebalance.adaptive_budgets import adaptive_pass_due

    assert adaptive_pass_due(7, "USDC", now=10.0) is True
    assert adaptive_pass_due(7, "USDC", now=10.0) is False
    assert adaptive_pass_due(7, "USDC", now=10.0 + 301.0) is True


@pytest.mark.asyncio
async def test_maybe_run_is_throttled_and_never_raises(db_session, _clean_adaptive_state):
    user = await _make_user(db_session, "adaptive4@example.com")
    account = await _make_account(db_session, user)
    await _make_group(db_session, account)
    bot = await _make_bot(db_session, user, account, "Lender", 50.0)
    await db_session.commit()
    runner = MagicMock()
    runner.exchange = _make_exchange()

    with patch.object(adaptive_mod, "run_adaptive_budget_pass", new=AsyncMock(return_value=1)) as run_mock:
        await maybe_run_adaptive_pass(runner, db_session, bot)
        await maybe_run_adaptive_pass(runner, db_session, bot)
        assert run_mock.await_count == 1

    with patch.object(
        adaptive_mod, "run_adaptive_budget_pass", new=AsyncMock(side_effect=RuntimeError("boom"))
    ):
        reset_adaptive_pass_throttle()
        await maybe_run_adaptive_pass(runner, db_session, bot)  # must not raise

    stopped = await _make_bot(db_session, user, account, "Stopped", 50.0)
    stopped.is_active = False
    with patch.object(adaptive_mod, "run_adaptive_budget_pass", new=AsyncMock()) as run_mock:
        reset_adaptive_pass_throttle()
        await maybe_run_adaptive_pass(runner, db_session, stopped)
        assert run_mock.await_count == 0


# ---------------------------------------------------------------------------
# Wave-level runner (monitor-loop trigger; needs no member bot cycle)
# ---------------------------------------------------------------------------
#
# A group whose member bots are starved (slow waves, long scans) must still
# adapt. The monitor loop calls run_due_adaptive_passes once per iteration so
# every due adaptive group gets a pass even when none of its bots cycled.


@pytest.mark.asyncio
async def test_due_runner_adapts_every_due_group_without_bot_cycle(db_session, _clean_adaptive_state):
    """Two adaptive groups on different accounts both compute moves, no bot cycle.

    One deal = 100 quote_min * 2.0 multiplier = 200 = 2% of 10000
    aggregate -> computed lenders 48, borrowers 52; live budgets stay 50.
    """
    from app.services.rebalance.adaptive_budgets import run_due_adaptive_passes

    user = await _make_user(db_session, "adaptive-due1@example.com")
    account_a = await _make_account(db_session, user, name="A")
    account_b = await _make_account(db_session, user, name="B")
    await _make_group(db_session, account_a)
    await _make_group(db_session, account_b)
    lender_a = await _make_bot(db_session, user, account_a, "LenderA", 50.0)
    borrower_a = await _make_bot(db_session, user, account_a, "BorrowerA", 50.0)
    lender_b = await _make_bot(db_session, user, account_b, "LenderB", 50.0)
    borrower_b = await _make_bot(db_session, user, account_b, "BorrowerB", 50.0)
    await db_session.commit()

    calls = []

    async def factory(account_id):
        calls.append(account_id)
        return _make_exchange()

    p1, p2, p3 = _patch_position_deps(
        {
            lender_a.id: [], borrower_a.id: [object()] * 9,
            lender_b.id: [], borrower_b.id: [object()] * 9,
        },
        {
            lender_a.id: 0.0, borrower_a.id: 95.0,
            lender_b.id: 0.0, borrower_b.id: 95.0,
        },
    )
    with p1, p2, p3:
        groups_moved = await run_due_adaptive_passes(db_session, factory)

    assert groups_moved == 2
    assert sorted(calls) == [account_a.id, account_b.id]
    for bot in (lender_a, borrower_a, lender_b, borrower_b):
        await db_session.refresh(bot)
        assert bot.budget_percentage == pytest.approx(50.0)


@pytest.mark.asyncio
async def test_due_runner_skips_opted_out_groups(db_session, _clean_adaptive_state):
    """Disabled or non-adaptive groups never get an exchange built."""
    from app.services.rebalance.adaptive_budgets import run_due_adaptive_passes

    user = await _make_user(db_session, "adaptive-due2@example.com")
    manual_account = await _make_account(db_session, user, name="Manual")
    off_account = await _make_account(db_session, user, name="Off")
    manual_group = await _make_group(db_session, manual_account, adaptive=True)
    manual_group.enabled = False
    await _make_group(db_session, off_account, adaptive=False)
    await db_session.commit()

    async def factory(account_id):
        raise AssertionError("exchange must not be built for opted-out groups")

    assert await run_due_adaptive_passes(db_session, factory) == 0


@pytest.mark.asyncio
async def test_due_runner_throttles_repeat_scans(db_session, _clean_adaptive_state):
    """A second immediate scan runs no passes and builds no exchanges."""
    from app.services.rebalance.adaptive_budgets import run_due_adaptive_passes

    user = await _make_user(db_session, "adaptive-due3@example.com")
    account = await _make_account(db_session, user)
    await _make_group(db_session, account)
    lender = await _make_bot(db_session, user, account, "Lender", 50.0)
    borrower = await _make_bot(db_session, user, account, "Borrower", 50.0)
    await db_session.commit()

    calls = []

    async def factory(account_id):
        calls.append(account_id)
        return _make_exchange()

    p1, p2, p3 = _patch_position_deps(
        {lender.id: [], borrower.id: [object()] * 9},
        {lender.id: 0.0, borrower.id: 95.0},
    )
    with p1, p2, p3:
        assert await run_due_adaptive_passes(db_session, factory) == 1
        assert await run_due_adaptive_passes(db_session, factory) == 0
    assert calls == [account.id]


@pytest.mark.asyncio
async def test_pass_resets_session_after_perbot_query_death(db_session, _clean_adaptive_state):
    """One bot's query dying mid-pass must reset the shared session before
    the next bot (prod: the first death cascaded 'invalid transaction' onto
    every sibling and the whole pass no-op'd). The dead bot is skipped and
    the siblings still compute a move (persisted nowhere)."""
    from sqlalchemy import event

    from app.services.rebalance.adaptive_budgets import run_adaptive_budget_pass

    user = await _make_user(db_session, "adaptive-due7@example.com")
    account = await _make_account(db_session, user)
    await _make_group(db_session, account)
    doomed = await _make_bot(db_session, user, account, "Doomed", 50.0)
    lender = await _make_bot(db_session, user, account, "Lender", 50.0)
    borrower = await _make_bot(db_session, user, account, "Borrower", 50.0)
    await db_session.commit()

    # Capture plain ids now: the pass's recovery rollback expires every ORM
    # instance in the session, so holding ORM refs across the call and then
    # reading attributes off them would raise MissingGreenlet — in the test
    # and in any real caller.
    doomed_id, lender_id, borrower_id = doomed.id, lender.id, borrower.id

    async def flaky_positions(db, bot):
        if bot.id == doomed_id:
            raise RuntimeError("underlying connection is closed")
        return {lender_id: [], borrower_id: [object()] * 9}[bot.id]

    # Observe rollbacks via the session event hook: patching
    # AsyncSession.rollback itself breaks its greenlet plumbing
    # (MissingGreenlet on later IO).
    rollback_calls = []
    event.listen(
        db_session.sync_session,
        "after_rollback",
        lambda *args: rollback_calls.append(1),
    )

    exchange = _make_exchange()
    p2, p3 = _patch_position_deps(
        {lender_id: [], borrower_id: [object()] * 9},
        {lender_id: 0.0, borrower_id: 95.0},
    )[1:]
    with (
        patch(
            "app.trading_engine.position_manager.get_active_positions",
            side_effect=flaky_positions,
        ),
        p2,
        p3,
    ):
        moved = await run_adaptive_budget_pass(db_session, exchange, account.id, "USDC")

    assert rollback_calls, "a dead per-bot query must reset the shared session"
    assert moved == 2
    await db_session.refresh(lender)
    await db_session.refresh(borrower)
    assert lender.budget_percentage == pytest.approx(50.0)
    assert borrower.budget_percentage == pytest.approx(50.0)


@pytest.mark.asyncio
async def test_due_runner_never_raises_on_missing_exchange(db_session, _clean_adaptive_state):
    """An account with no exchange client is skipped; budgets untouched."""
    from app.services.rebalance.adaptive_budgets import run_due_adaptive_passes

    user = await _make_user(db_session, "adaptive-due4@example.com")
    account = await _make_account(db_session, user)
    await _make_group(db_session, account)
    lender = await _make_bot(db_session, user, account, "Lender", 50.0)
    borrower = await _make_bot(db_session, user, account, "Borrower", 50.0)
    await db_session.commit()

    async def factory(account_id):
        return None

    p1, p2, p3 = _patch_position_deps(
        {lender.id: [], borrower.id: [object()] * 9},
        {lender.id: 0.0, borrower.id: 95.0},
    )
    with p1, p2, p3:
        assert await run_due_adaptive_passes(db_session, factory) == 0

    await db_session.refresh(borrower)
    assert borrower.budget_percentage == pytest.approx(50.0)


# ---------------------------------------------------------------------------
# Deal cost / capacity parity with the soft ceiling (one formula, rule 13)
# ---------------------------------------------------------------------------


def _patch_minimums_by_pid(mins_by_pid):
    async def fake(exchange, pid):
        return {"quote_min_size": str(mins_by_pid[pid])}

    return patch("app.services.order_validation.get_product_minimums", new=fake)


async def _make_soft_ceiling_bot(db_session, user, account, name, target, budget, stored_max, pids):
    bot = await _make_bot(db_session, user, account, name, target, budget=budget)
    bot.strategy_config = {
        "max_concurrent_deals": 30, "max_safety_orders": 2, "enable_soft_ceiling": True,
    }
    bot.product_id = pids[0]
    bot.product_ids = pids
    bot.soft_ceiling_effective_max = stored_max
    await db_session.flush()
    return bot


@pytest.mark.asyncio
async def test_pass_prices_a_deal_like_the_soft_ceiling(db_session, _clean_adaptive_state, caplog):
    """The soft ceiling prices one deal off the first pair per quote currency
    (ETH-USDC: 100 -> 200 with the 2.0 multiplier = 2% of 10000). The adaptive
    pass must use that same cost, not the priciest minimum across every pair
    (prod: one $5 pair among 399 inflated the deal 5x and over-moved budget).

    The pass persists nothing, so the computed allocations are observed in
    its info log: lender 48, borrower 52 (a 5x-priced deal would compute
    lender 40, borrower 60 instead).
    """
    import logging

    user = await _make_user(db_session, "adaptive-cost@example.com")
    account = await _make_account(db_session, user)
    await _make_group(db_session, account)
    pids = ["ETH-USDC", "API3-USDC"]
    lender = await _make_bot(db_session, user, account, "Lender", 50.0)
    borrower = await _make_bot(db_session, user, account, "Borrower", 50.0)
    for bot in (lender, borrower):
        bot.product_ids = pids
    await db_session.commit()
    lender_id, borrower_id = lender.id, borrower.id

    p1, p2, _ = _patch_position_deps(
        {lender_id: [], borrower_id: [object()] * 9},
        {lender_id: 0.0, borrower_id: 95.0},
    )
    with caplog.at_level(logging.INFO, logger="app.services.rebalance.adaptive_budgets"):
        with p1, p2, _patch_minimums_by_pid({"ETH-USDC": 100.0, "API3-USDC": 500.0}):
            moved = await run_adaptive_budget_pass(db_session, _make_exchange(), account.id, "USDC")

    assert moved == 2
    assert f"{{{lender_id}: 48.0, {borrower_id}: 52.0}}" in caplog.text
    await db_session.refresh(lender)
    await db_session.refresh(borrower)
    assert borrower.budget_percentage == pytest.approx(50.0)
    assert lender.budget_percentage == pytest.approx(50.0)


@pytest.mark.asyncio
async def test_bumped_soft_ceiling_borrower_keeps_its_loan(db_session, _clean_adaptive_state):
    """Capacity is measured at the target budget. A borrower already bumped to
    52% has a live soft ceiling of 26, but holding 25 deals it is still full at
    target (50% / 2% = 25) — it must keep the loan instead of flapping back to
    target every other pass."""
    user = await _make_user(db_session, "adaptive-flap@example.com")
    account = await _make_account(db_session, user)
    await _make_group(db_session, account)
    lender = await _make_soft_ceiling_bot(db_session, user, account, "Lender", 50.0, 48.0, 24, ["ETH-USDC"])
    borrower = await _make_soft_ceiling_bot(
        db_session, user, account, "Borrower", 50.0, 52.0, 26, ["ETH-USDC"],
    )
    await db_session.commit()
    lender_id, borrower_id = lender.id, borrower.id

    p1, p2, p3 = _patch_position_deps(
        {lender_id: [], borrower_id: [object()] * 25},
        {lender_id: 0.0, borrower_id: 90.0},
    )
    with p1, p2, p3:
        moved = await run_adaptive_budget_pass(db_session, _make_exchange(), account.id, "USDC")

    # Computed allocations equal the live values (lender 48, borrower 52),
    # so the computed-moved count is 0 and the live values stand untouched.
    assert moved == 0
    await db_session.refresh(lender)
    await db_session.refresh(borrower)
    assert borrower.budget_percentage == pytest.approx(52.0)
    assert lender.budget_percentage == pytest.approx(48.0)


@pytest.mark.asyncio
async def test_pass_feeds_target_based_utilization(db_session, _clean_adaptive_state):
    """compute_budget_utilization reports % of the LIVE budget; the engine
    contract is a fraction of the TARGET budget. A lender lent down to 40%
    live that is 50% utilized there is 40% utilized against its 50% target."""
    user = await _make_user(db_session, "adaptive-util@example.com")
    account = await _make_account(db_session, user)
    await _make_group(db_session, account)
    lender = await _make_bot(db_session, user, account, "Lender", 50.0, budget=40.0)
    borrower = await _make_bot(db_session, user, account, "Borrower", 50.0, budget=60.0)
    await db_session.commit()
    lender_id, borrower_id = lender.id, borrower.id

    seen = {}
    real = adaptive_mod.compute_adaptive_allocations

    def spy(states, max_total_pct, intensity="medium"):
        seen.update({s.bot_id: s.utilization for s in states})
        return real(states, max_total_pct, intensity)

    p1, p2, p3 = _patch_position_deps(
        {lender_id: [], borrower_id: [object()] * 9},
        {lender_id: 50.0, borrower_id: 95.0},
    )
    with p1, p2, p3, patch.object(adaptive_mod, "compute_adaptive_allocations", side_effect=spy):
        await run_adaptive_budget_pass(db_session, _make_exchange(), account.id, "USDC")

    assert seen[lender_id] == pytest.approx(0.40)
    assert seen[borrower_id] == pytest.approx(0.95 * 60.0 / 50.0)


@pytest.mark.asyncio
async def test_soft_ceiling_uses_the_shared_deal_cost(_clean_adaptive_state):
    """Parity: calculate_soft_ceiling and the adaptive pass share one deal-cost
    and one clamp implementation (floor(budget / cost), clamped to 1..max)."""
    from types import SimpleNamespace

    from app.trading_engine.signal_processor._shared import calculate_soft_ceiling
    from app.trading_engine.soft_ceiling_config import largest_quote_minimum, soft_ceiling_max

    config = {"max_concurrent_deals": 30, "max_safety_orders": 2, "enable_soft_ceiling": True}
    bot = SimpleNamespace(
        strategy_config=config, product_ids=["ETH-USDC", "API3-USDC"], product_id="ETH-USDC",
        get_reserved_balance=lambda aggregate: aggregate * 0.5,
    )
    ctx = SimpleNamespace(bot=bot, strategy=SimpleNamespace(config=config), exchange=MagicMock())
    with _patch_minimums_by_pid({"ETH-USDC": 100.0, "API3-USDC": 500.0}):
        ceiling = await calculate_soft_ceiling(ctx, 10000.0)
        min_quote = await largest_quote_minimum(ctx.exchange, bot.product_ids)

    assert min_quote == pytest.approx(100.0)
    assert ceiling == soft_ceiling_max(5000.0, min_quote * 2.0, 30) == 25
    assert soft_ceiling_max(0.0, 200.0, 30) == 1
    assert soft_ceiling_max(1e9, 200.0, 30) == 30


@pytest.mark.asyncio
async def test_borrower_at_dynamic_cap_borrows_despite_soft_headroom(db_session, _clean_adaptive_state):
    """Dynamic decay is min()'d into the borrower capacity.

    Soft ceiling at target allows 25 deals but the stored UNCLAMPED dynamic
    value clamps to 3; holding 3 deals the borrower is full and must borrow.
    Without the min() it would sit below capacity and the pass would no-op.
    """
    user = await _make_user(db_session, "adaptive-dyncap@example.com")
    account = await _make_account(db_session, user)
    await _make_group(db_session, account)
    lender = await _make_soft_ceiling_bot(db_session, user, account, "Lender", 50.0, 50.0, 24, ["ETH-USDC"])
    borrower = await _make_soft_ceiling_bot(db_session, user, account, "Borrower", 50.0, 50.0, 26, ["ETH-USDC"])
    for bot in (lender, borrower):
        bot.strategy_config = {**bot.strategy_config, "dynamic_soft_ceiling": True}
        bot.soft_ceiling_dynamic_max = 3 if bot.name == "Borrower" else 25
    await db_session.commit()
    lender_id, borrower_id = lender.id, borrower.id

    p1, p2, p3 = _patch_position_deps(
        {lender_id: [], borrower_id: [object()] * 3},
        {lender_id: 0.0, borrower_id: 95.0},
    )
    with p1, p2, p3:
        moved = await run_adaptive_budget_pass(db_session, _make_exchange(), account.id, "USDC")

    assert moved == 2
    await db_session.refresh(lender)
    await db_session.refresh(borrower)
    assert borrower.budget_percentage == pytest.approx(50.0)
    assert lender.budget_percentage == pytest.approx(50.0)
