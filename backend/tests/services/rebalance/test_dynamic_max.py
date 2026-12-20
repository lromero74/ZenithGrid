"""Tests for the dynamic max allocation throttle (group-wide SO-depth stress).

Each rebalancer currency group gains a floor (existing max_total_pct is the
ceiling). Every adaptive pass computes group stress 0..1 from mean
safety-order depth and derives effective_max = floor + (ceiling - floor) *
(1 - stress). Slider targets scale proportionally to fit the effective max
before the lender/borrower move runs; targets themselves are never rewritten.
"""

import pytest

from app.services.rebalance.dynamic_max import (
    DYNAMIC_MAX_SNAP_PCT,
    IDLE_CASH_EPSILON,
    RECOVERY_CALM_PASSES,
    RECOVERY_STRESS_MAX,
    compute_effective_max,
    compute_group_stress,
    deal_so_depth,
    get_dynamic_max_status,
    planned_levels_from_plan,
    reset_dynamic_max_state,
    resolve_dynamic_max,
    scale_targets_to_effective_max,
)

CEILING = 120.0
FLOOR = 80.0


@pytest.fixture
def _clean_dynamic_max_state():
    reset_dynamic_max_state()
    yield
    reset_dynamic_max_state()


def test_stress_endpoints_map_to_ceiling_and_floor():
    assert compute_effective_max(CEILING, FLOOR, 0.0) == pytest.approx(CEILING)
    assert compute_effective_max(FLOOR, FLOOR, 1.0) == pytest.approx(FLOOR)
    assert compute_effective_max(CEILING, FLOOR, 1.0) == pytest.approx(FLOOR)


def test_mid_stress_interpolates_linearly():
    assert compute_effective_max(CEILING, FLOOR, 0.5) == pytest.approx(100.0)
    assert compute_effective_max(CEILING, FLOOR, 0.25) == pytest.approx(110.0)


def test_tightening_applies_on_first_stressed_pass(_clean_dynamic_max_state):
    status = resolve_dynamic_max(1, "USDC", ceiling_pct=CEILING, floor_pct=FLOOR, stress=0.8, idle_cash=0.0)

    assert status.effective_max_pct == pytest.approx(FLOOR + (CEILING - FLOOR) * 0.2)
    assert status.state == "tightening"
    assert status.calm_streak == 0


def test_loosening_needs_calm_streak_and_idle_cash(_clean_dynamic_max_state):
    tight = FLOOR + (CEILING - FLOOR) * 0.1
    resolve_dynamic_max(1, "USDC", ceiling_pct=CEILING, floor_pct=FLOOR, stress=0.9, idle_cash=0.0)

    # Calm without idle cash holds, even once the streak is long enough.
    held = None
    for _ in range(RECOVERY_CALM_PASSES + 1):
        held = resolve_dynamic_max(1, "USDC", ceiling_pct=CEILING, floor_pct=FLOOR, stress=0.1, idle_cash=0.0)
    assert held.effective_max_pct == pytest.approx(tight)
    assert held.state == "holding"
    assert held.calm_streak >= RECOVERY_CALM_PASSES

    # Idle cash without calm holds too (streak resets on stress).
    held = resolve_dynamic_max(
        1, "USDC", ceiling_pct=CEILING, floor_pct=FLOOR, stress=0.9, idle_cash=100.0 * IDLE_CASH_EPSILON
    )
    assert held.effective_max_pct == pytest.approx(tight)
    assert held.state == "holding"
    assert held.calm_streak == 0

    # Both together loosen.
    loosened = None
    for _ in range(RECOVERY_CALM_PASSES):
        loosened = resolve_dynamic_max(
            1, "USDC", ceiling_pct=CEILING, floor_pct=FLOOR, stress=0.1, idle_cash=100.0 * IDLE_CASH_EPSILON
        )
    assert loosened.effective_max_pct == pytest.approx(FLOOR + (CEILING - FLOOR) * 0.9)
    assert loosened.state == "loosening"


def test_cleared_stress_restores_scale_one_and_targets():
    from app.services.rebalance.adaptive_budgets import AdaptiveBotState, compute_adaptive_allocations

    targets = {1: 50.0, 2: 50.0}
    scaled, scale = scale_targets_to_effective_max(targets, compute_effective_max(CEILING, FLOOR, 0.0))

    assert scale == pytest.approx(1.0)
    assert scaled == targets

    idle = [
        AdaptiveBotState(bot_id=1, target_pct=scaled[1], open_deals=2, effective_max=9,
                         required_per_deal_pct=5.0, utilization=0.9),
        AdaptiveBotState(bot_id=2, target_pct=scaled[2], open_deals=2, effective_max=9,
                         required_per_deal_pct=5.0, utilization=0.9),
    ]
    assert compute_adaptive_allocations(idle, CEILING) == {1: 50.0, 2: 50.0}


def test_scale_fails_closed_to_one_on_unknown_inputs():
    targets = {1: 50.0, 2: 50.0}

    for bad in (0.0, -5.0, float("nan"), None):
        scaled, scale = scale_targets_to_effective_max(targets, bad)
        assert scale == pytest.approx(1.0)
        assert scaled == targets

    scaled, scale = scale_targets_to_effective_max({}, CEILING)
    assert scale == pytest.approx(1.0)
    assert scaled == {}


def test_deals_without_plans_excluded_and_empty_is_ceiling():
    assert planned_levels_from_plan(None) is None
    assert planned_levels_from_plan({"locked": False, "max_safety_orders": 4, "targets": []}) is None
    assert planned_levels_from_plan({"locked": True, "max_safety_orders": 0, "targets": []}) is None
    assert planned_levels_from_plan({"locked": True, "max_safety_orders": 4, "targets": []}) == 4
    assert planned_levels_from_plan({"locked": True, "targets": [{}, {}, {}]}) == 3

    assert deal_so_depth(2, None) is None
    assert deal_so_depth(2, 0) is None
    assert deal_so_depth(2, 4) == pytest.approx(0.5)

    assert compute_group_stress([]) == pytest.approx(0.0)
    assert compute_group_stress([None, None]) == pytest.approx(0.0)
    assert compute_group_stress([0.5, None]) == pytest.approx(0.5)

    assert compute_effective_max(CEILING, FLOOR, compute_group_stress([])) == pytest.approx(CEILING)


def test_sub_half_point_moves_snap_to_held(_clean_dynamic_max_state):
    resolve_dynamic_max(1, "USDC", ceiling_pct=CEILING, floor_pct=FLOOR, stress=0.5, idle_cash=0.0)

    held_down = resolve_dynamic_max(1, "USDC", ceiling_pct=CEILING, floor_pct=FLOOR, stress=0.51, idle_cash=0.0)
    assert held_down.effective_max_pct == pytest.approx(100.0)
    assert held_down.state == "holding"

    reset_dynamic_max_state()
    resolve_dynamic_max(1, "USDC", ceiling_pct=CEILING, floor_pct=FLOOR, stress=0.5, idle_cash=0.0)
    held_up = resolve_dynamic_max(1, "USDC", ceiling_pct=CEILING, floor_pct=FLOOR, stress=0.49, idle_cash=0.0)
    assert held_up.effective_max_pct == pytest.approx(100.0)
    assert held_up.state == "holding"

    assert DYNAMIC_MAX_SNAP_PCT == pytest.approx(0.5)
    assert RECOVERY_CALM_PASSES == 3
    assert RECOVERY_STRESS_MAX == pytest.approx(0.2)


def test_restart_resets_streak_and_holds_tight(_clean_dynamic_max_state):
    tight = FLOOR + (CEILING - FLOOR) * 0.1
    resolve_dynamic_max(1, "USDC", ceiling_pct=CEILING, floor_pct=FLOOR, stress=0.9, idle_cash=0.0)

    reset_dynamic_max_state()  # restart: in-memory streak is gone

    status = resolve_dynamic_max(1, "USDC", ceiling_pct=CEILING, floor_pct=FLOOR, stress=0.9, idle_cash=0.0)
    assert status.effective_max_pct == pytest.approx(tight)
    assert status.calm_streak == 0


def test_visibility_defaults_to_ceiling_before_first_pass(_clean_dynamic_max_state):
    status = get_dynamic_max_status(7, "USDC", ceiling_pct=CEILING, floor_pct=FLOOR)

    assert status.effective_max_pct == pytest.approx(CEILING)
    assert status.stress == pytest.approx(0.0)
    assert status.calm_streak == 0
    assert status.state == "holding"


def test_stored_status_served_when_all_five_set():
    from app.services.rebalance.dynamic_max import (
        resolve_visible_dynamic_max_status,
        stored_dynamic_max_status,
    )

    group = SimpleNamespace(
        dm_effective_max_pct=95.5,
        dm_stress=0.25,
        dm_calm_streak=2,
        dm_state="tightening",
        dm_computed_at=utcnow(),
    )
    stored = stored_dynamic_max_status(group)
    assert stored is not None
    assert stored.effective_max_pct == pytest.approx(95.5)
    assert stored.stress == pytest.approx(0.25)
    assert stored.calm_streak == 2
    assert stored.state == "tightening"

    visible = resolve_visible_dynamic_max_status(group, 1, "USDC", ceiling_pct=CEILING, floor_pct=FLOOR)
    assert visible.effective_max_pct == pytest.approx(95.5)
    assert visible.stress == pytest.approx(0.25)
    assert visible.calm_streak == 2
    assert visible.state == "tightening"


def test_null_stored_status_falls_back_to_cold_defaults(_clean_dynamic_max_state):
    from app.services.rebalance.dynamic_max import (
        resolve_visible_dynamic_max_status,
        stored_dynamic_max_status,
    )

    # All NULL = the pass never ran.
    empty = SimpleNamespace(
        dm_effective_max_pct=None,
        dm_stress=None,
        dm_calm_streak=None,
        dm_state=None,
        dm_computed_at=None,
    )
    assert stored_dynamic_max_status(empty) is None
    visible = resolve_visible_dynamic_max_status(empty, 7, "USDC", ceiling_pct=CEILING, floor_pct=FLOOR)
    assert visible.effective_max_pct == pytest.approx(CEILING)
    assert visible.stress == pytest.approx(0.0)
    assert visible.calm_streak == 0
    assert visible.state == "holding"

    # Any single NULL keeps NULL (four of five is still "never computed").
    partial = SimpleNamespace(
        dm_effective_max_pct=95.5,
        dm_stress=0.25,
        dm_calm_streak=2,
        dm_state="tightening",
        dm_computed_at=None,
    )
    assert stored_dynamic_max_status(partial) is None


# ---------------------------------------------------------------------------
# Integration: scaled targets through compute_adaptive_allocations
# ---------------------------------------------------------------------------

from types import SimpleNamespace  # noqa: E402
from unittest.mock import AsyncMock, MagicMock, patch  # noqa: E402

from app.models import Account, Bot, BotProduct, User  # noqa: E402
from app.models.trading import BotRebalancerGroup  # noqa: E402
from app.services.rebalance import rebalancer_gates as gates_mod  # noqa: E402
from app.services.rebalance.adaptive_budgets import reset_adaptive_pass_throttle, run_adaptive_budget_pass  # noqa: E402
from app.utils.timeutil import utcnow  # noqa: E402


@pytest.fixture
def _clean_pass_state():
    gates_mod._group_cache.clear()
    reset_adaptive_pass_throttle()
    reset_dynamic_max_state()
    yield
    gates_mod._group_cache.clear()
    reset_adaptive_pass_throttle()
    reset_dynamic_max_state()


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


async def _make_group(db_session, account, currency="USDC", enforce=False):
    group = BotRebalancerGroup(
        account_id=account.id,
        base_currency=currency,
        max_total_pct=CEILING,
        overweight_tolerance_pct=5.0,
        enabled=True,
        adaptive_enabled=True,
        adaptive_intensity="medium",
        max_floor_pct=FLOOR,
        dynamic_max_enabled=True,
        dynamic_max_suggest_only=(not enforce),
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


def _deep_deal():
    """One open deal at full SO depth: 4 safety levels deployed of 4 planned."""
    return SimpleNamespace(
        direction="long",
        trades=[SimpleNamespace(side="buy", dca_levels=1) for _ in range(5)],
        safety_order_plan={"locked": True, "max_safety_orders": 4, "targets": [{}, {}, {}, {}]},
    )


def _make_exchange(aggregate=10000.0):
    exchange = MagicMock()
    exchange.calculate_market_budget = AsyncMock(return_value=aggregate)
    return exchange


def _patch_position_deps(open_by_bot, util_by_bot):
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
async def test_pass_enforces_effective_max_and_leaves_sliders(db_session, _clean_pass_state, caplog):
    """Full SO depth on every open deal -> stress 1 -> effective == floor (80).

    Targets 50/50 scale to 40/40; the lender/borrower move conserves, so the
    computed group total stays <= 80 while slider targets in the DB are
    untouched. The pass persists nothing to bot rows, so the computed
    allocations are observed in its "(not persisted)" info log: lender 38,
    borrower 42 (38 + 42 = 80 <= floor); both budgets stay at 50.
    """
    import logging

    user = await _make_user(db_session, "dynmax1@example.com")
    account = await _make_account(db_session, user)
    await _make_group(db_session, account, enforce=True)
    lender = await _make_bot(db_session, user, account, "Lender", 50.0)
    borrower = await _make_bot(db_session, user, account, "Borrower", 50.0)
    await db_session.commit()
    lender_id, borrower_id = lender.id, borrower.id

    exchange = _make_exchange()
    p1, p2, p3 = _patch_position_deps(
        {lender.id: [], borrower.id: [_deep_deal() for _ in range(9)]},
        {lender.id: 0.0, borrower.id: 95.0},
    )
    with caplog.at_level(logging.INFO, logger="app.services.rebalance.adaptive_budgets"):
        with p1, p2, p3:
            moved = await run_adaptive_budget_pass(db_session, exchange, account.id, "USDC")

    assert moved == 2
    assert f"{{{lender_id}: 38.0, {borrower_id}: 42.0}}" in caplog.text
    assert "(not persisted)" in caplog.text
    await db_session.refresh(lender)
    await db_session.refresh(borrower)
    assert lender.bot_rebalancer_target_pct == pytest.approx(50.0)
    assert borrower.bot_rebalancer_target_pct == pytest.approx(50.0)
    assert lender.budget_percentage == pytest.approx(50.0)
    assert borrower.budget_percentage == pytest.approx(50.0)


@pytest.mark.asyncio
async def test_suggest_only_computes_but_does_not_enforce(db_session, _clean_pass_state, caplog):
    """Default suggest-only: the same stressed pass computes the adaptive
    share at scale 1.0 (48/52, observed in the "(not persisted)" info log —
    enforcement would have scaled targets first and computed 38/42) while
    the surfaced effective max still shows the floor. Nothing is persisted:
    both budgets stay at their pre-pass 50."""
    import logging

    user = await _make_user(db_session, "dynmax2@example.com")
    account = await _make_account(db_session, user)
    await _make_group(db_session, account, enforce=False)
    lender = await _make_bot(db_session, user, account, "Lender", 50.0)
    borrower = await _make_bot(db_session, user, account, "Borrower", 50.0)
    await db_session.commit()
    lender_id, borrower_id = lender.id, borrower.id

    exchange = _make_exchange()
    p1, p2, p3 = _patch_position_deps(
        {lender.id: [], borrower.id: [_deep_deal() for _ in range(9)]},
        {lender.id: 0.0, borrower.id: 95.0},
    )
    with caplog.at_level(logging.INFO, logger="app.services.rebalance.adaptive_budgets"):
        with p1, p2, p3:
            await run_adaptive_budget_pass(db_session, exchange, account.id, "USDC")

    assert f"{{{lender_id}: 48.0, {borrower_id}: 52.0}}" in caplog.text
    assert "(not persisted)" in caplog.text
    await db_session.refresh(lender)
    await db_session.refresh(borrower)
    assert lender.budget_percentage == pytest.approx(50.0)
    assert borrower.budget_percentage == pytest.approx(50.0)

    status = get_dynamic_max_status(account.id, "USDC", ceiling_pct=CEILING, floor_pct=FLOOR)
    assert status.effective_max_pct == pytest.approx(FLOOR)
    assert status.stress == pytest.approx(1.0)


@pytest.mark.asyncio
async def test_pass_scopes_dynamic_state_to_one_account(db_session, _clean_pass_state):
    """Same user, second account with no stress keeps the ceiling while the
    stressed account tightens."""
    user = await _make_user(db_session, "dynmax3@example.com")
    account1 = await _make_account(db_session, user, name="A1")
    account2 = await _make_account(db_session, user, name="A2")
    await _make_group(db_session, account1, enforce=True)
    await _make_group(db_session, account2, enforce=True)
    lender = await _make_bot(db_session, user, account1, "Lender", 50.0)
    borrower = await _make_bot(db_session, user, account1, "Borrower", 50.0)
    other = await _make_bot(db_session, user, account2, "Other", 50.0)
    await db_session.commit()

    exchange = _make_exchange()
    p1, p2, p3 = _patch_position_deps(
        {lender.id: [], borrower.id: [_deep_deal() for _ in range(9)], other.id: []},
        {lender.id: 0.0, borrower.id: 95.0, other.id: 0.0},
    )
    with p1, p2, p3:
        await run_adaptive_budget_pass(db_session, exchange, account1.id, "USDC")

    await db_session.refresh(other)
    assert other.budget_percentage == pytest.approx(50.0)
    calm = get_dynamic_max_status(account2.id, "USDC", ceiling_pct=CEILING, floor_pct=FLOOR)
    assert calm.effective_max_pct == pytest.approx(CEILING)


@pytest.mark.asyncio
async def test_pass_never_raises_on_unknown_so_data(db_session, _clean_pass_state, caplog):
    """Positions without plans or trades fail closed: pass still runs the
    adaptive move at full scale instead of raising or tightening. The
    computed move (lender 48, borrower 52) is observed in the pass's
    "(not persisted)" info log; both budgets stay at their pre-pass 50."""
    import logging

    user = await _make_user(db_session, "dynmax4@example.com")
    account = await _make_account(db_session, user)
    await _make_group(db_session, account, enforce=True)
    lender = await _make_bot(db_session, user, account, "Lender", 50.0)
    borrower = await _make_bot(db_session, user, account, "Borrower", 50.0)
    await db_session.commit()
    lender_id, borrower_id = lender.id, borrower.id

    weird = SimpleNamespace(direction="long", trades=None, safety_order_plan=None)
    exchange = _make_exchange()
    p1, p2, p3 = _patch_position_deps(
        {lender.id: [], borrower.id: [weird for _ in range(9)]},
        {lender.id: 0.0, borrower.id: 95.0},
    )
    with caplog.at_level(logging.INFO, logger="app.services.rebalance.adaptive_budgets"):
        with p1, p2, p3:
            moved = await run_adaptive_budget_pass(db_session, exchange, account.id, "USDC")

    assert moved == 2
    assert f"{{{lender_id}: 48.0, {borrower_id}: 52.0}}" in caplog.text
    assert "(not persisted)" in caplog.text
    await db_session.refresh(lender)
    await db_session.refresh(borrower)
    assert lender.budget_percentage == pytest.approx(50.0)
    assert borrower.budget_percentage == pytest.approx(50.0)


@pytest.mark.asyncio
async def test_pass_persists_dynamic_max_status_on_group(db_session, _clean_pass_state):
    """The stressed enforcing pass stamps the computed status on the group
    row (same commit as the budget writes); NULL before the first pass."""
    user = await _make_user(db_session, "dynmaxpersist@example.com")
    account = await _make_account(db_session, user)
    group = await _make_group(db_session, account, enforce=True)
    lender = await _make_bot(db_session, user, account, "Lender", 50.0)
    borrower = await _make_bot(db_session, user, account, "Borrower", 50.0)
    await db_session.commit()

    assert group.dm_effective_max_pct is None
    assert group.dm_computed_at is None

    exchange = _make_exchange()
    p1, p2, p3 = _patch_position_deps(
        {lender.id: [], borrower.id: [_deep_deal() for _ in range(9)]},
        {lender.id: 0.0, borrower.id: 95.0},
    )
    with p1, p2, p3:
        await run_adaptive_budget_pass(db_session, exchange, account.id, "USDC")

    await db_session.refresh(group)
    assert group.dm_effective_max_pct == pytest.approx(FLOOR)
    assert group.dm_stress == pytest.approx(1.0)
    assert group.dm_calm_streak == 0
    assert group.dm_state == "tightening"
    assert group.dm_computed_at is not None


@pytest.mark.asyncio
async def test_calm_pass_with_zero_moves_still_persists_dynamic_max_status(db_session, _clean_pass_state):
    """A calm pass rewrites zero budgets but must still commit the stamped
    dm_* status; otherwise the UI freezes on stale stored values during
    long calm stretches (the only commit was gated on rewritten)."""
    user = await _make_user(db_session, "dynmaxcalmpersist@example.com")
    account = await _make_account(db_session, user)
    group = await _make_group(db_session, account, enforce=True)
    lender = await _make_bot(db_session, user, account, "Lender", 50.0)
    borrower = await _make_bot(db_session, user, account, "Borrower", 50.0)
    await db_session.commit()

    assert group.dm_effective_max_pct is None

    exchange = _make_exchange()
    p1, p2, p3 = _patch_position_deps(
        {lender.id: [], borrower.id: []},
        {lender.id: 0.0, borrower.id: 0.0},
    )
    with p1, p2, p3:
        rewritten = await run_adaptive_budget_pass(db_session, exchange, account.id, "USDC")

    assert rewritten == 0
    # Drop in-memory state: only a real commit survives this.
    db_session.expire_all()
    await db_session.refresh(group)
    assert group.dm_effective_max_pct == pytest.approx(CEILING)
    assert group.dm_stress == pytest.approx(0.0)
    assert group.dm_computed_at is not None
