"""
Tests for Goal Snapshot Service

Tests cover:
- Happy path: capturing snapshots for active balance/profit goals
- Edge case: no active goals returns 0
- Edge case: income goals are skipped
- Failure case: goal with zero target value
- Trend data: returns correct structure with ideal values
- Expense goal snapshots: capture, backfill, and trend data
"""

import pytest
from app.utils.timeutil import utcnow
from datetime import timedelta
from unittest.mock import MagicMock

from sqlalchemy import select

from app.models import (
    Account,
    AccountValueSnapshot,
    ExpenseItem,
    GoalProgressSnapshot,
    Position,
    ReportGoal,
    User,
)
from app.services.goal_snapshot_service import (
    _backfill_expense_goal_snapshots,
    _get_expense_snapshot_values,
    backfill_goal_snapshots,
    capture_goal_snapshots,
    clip_trend_data,
    get_goal_trend_data,
    _get_current_value_for_goal,
    _get_target_for_goal,
)


class TestClipTrendExpenseNoDogleg:
    """The clipped main chart's synthetic horizon endpoint must stay on the same
    0->100% coverage scale as the snapshot points — otherwise the ideal line
    doglegs up to the dollar-expense total at the chart edge."""

    def test_expense_horizon_endpoint_matches_coverage_scale(self):
        trend = {
            "goal": {"start_date": "2026-06-08", "target_date": "2028-12-31",
                     "target_type": "expenses"},
            "ideal_start_value": 0.0, "ideal_end_value": 100.0,
            "data_points": [
                {"date": "2026-06-29", "current_value": 0.52, "ideal_value": 2.24,
                 "progress_pct": 0.52, "on_track": True},
                {"date": "2026-06-30", "current_value": 0.49, "ideal_value": 2.35,
                 "progress_pct": 0.49, "on_track": True},
            ],
        }
        clipped = clip_trend_data(trend, "2026-07-01")
        endpoint = clipped["data_points"][-1]
        assert endpoint["current_value"] is None  # ideal-only horizon point
        # ~2.4% (continuation of the pace line), NOT the ~31 a $1,265 end-value gives.
        assert endpoint["ideal_value"] < 5.0


# ---- Unit tests for helper functions ----

class TestGetCurrentValueForGoal:
    """Tests for _get_current_value_for_goal helper."""

    def test_balance_goal_usd(self):
        goal = MagicMock(target_type="balance", target_currency="USD")
        result = _get_current_value_for_goal(goal, 50000.0, 1.5, 5000.0, 0.1)
        assert result == 50000.0

    def test_balance_goal_btc(self):
        goal = MagicMock(target_type="balance", target_currency="BTC")
        result = _get_current_value_for_goal(goal, 50000.0, 1.5, 5000.0, 0.1)
        assert result == 1.5

    def test_profit_goal_usd(self):
        goal = MagicMock(target_type="profit", target_currency="USD")
        result = _get_current_value_for_goal(goal, 50000.0, 1.5, 5000.0, 0.1)
        assert result == 5000.0

    def test_profit_goal_btc(self):
        goal = MagicMock(target_type="profit", target_currency="BTC")
        result = _get_current_value_for_goal(goal, 50000.0, 1.5, 5000.0, 0.1)
        assert result == 0.1

    def test_both_goal_uses_balance(self):
        goal = MagicMock(target_type="both", target_currency="USD")
        result = _get_current_value_for_goal(goal, 50000.0, 1.5, 5000.0, 0.1)
        assert result == 50000.0


class TestGetTargetForGoal:
    """Tests for _get_target_for_goal helper."""

    def test_balance_goal(self):
        goal = MagicMock(target_type="balance", target_value=100000.0)
        assert _get_target_for_goal(goal) == 100000.0

    def test_profit_goal(self):
        goal = MagicMock(target_type="profit", target_value=10000.0)
        assert _get_target_for_goal(goal) == 10000.0

    def test_both_goal_uses_balance_value(self):
        goal = MagicMock(
            target_type="both",
            target_value=50000.0,
            target_balance_value=75000.0,
        )
        assert _get_target_for_goal(goal) == 75000.0

    def test_both_goal_fallback_to_target_value(self):
        goal = MagicMock(
            target_type="both",
            target_value=50000.0,
            target_balance_value=None,
        )
        assert _get_target_for_goal(goal) == 50000.0


# ---- Integration tests using db_session ----

class TestCaptureGoalSnapshots:
    """Tests for capture_goal_snapshots."""

    @pytest.mark.asyncio
    async def test_no_active_goals_returns_zero(self, db_session):
        """No active goals should return 0 snapshots."""
        user = User(
            email="test_snap1@example.com",
            hashed_password="hashed",
            display_name="Test User",
        )
        db_session.add(user)
        await db_session.flush()

        count = await capture_goal_snapshots(
            db_session, user.id, 50000.0, 1.5
        )
        assert count == 0

    @pytest.mark.asyncio
    async def test_income_goals_skipped(self, db_session):
        """Income goals should not generate snapshots."""
        user = User(
            email="test_snap2@example.com",
            hashed_password="hashed",
            display_name="Test User",
        )
        db_session.add(user)
        await db_session.flush()

        goal = ReportGoal(
            user_id=user.id,
            name="Monthly Income",
            target_type="income",
            target_currency="USD",
            target_value=1000.0,
            income_period="monthly",
            time_horizon_months=12,
            start_date=utcnow() - timedelta(days=30),
            target_date=utcnow() + timedelta(days=335),
        )
        db_session.add(goal)
        await db_session.flush()

        count = await capture_goal_snapshots(
            db_session, user.id, 50000.0, 1.5
        )
        assert count == 0

    @pytest.mark.asyncio
    async def test_balance_goal_creates_snapshot(self, db_session):
        """Active account-scoped balance goal should create a snapshot."""
        user = User(
            email="test_snap3@example.com",
            hashed_password="hashed",
            display_name="Test User",
        )
        db_session.add(user)
        await db_session.flush()

        acct = Account(
            user_id=user.id, name="Scoped Acct", type="cex",
            exchange="coinbase", is_active=True, is_paper_trading=False,
        )
        db_session.add(acct)
        await db_session.flush()

        goal = ReportGoal(
            user_id=user.id,
            account_id=acct.id,
            name="Reach 100K",
            target_type="balance",
            target_currency="USD",
            target_value=100000.0,
            time_horizon_months=12,
            start_date=utcnow() - timedelta(days=30),
            target_date=utcnow() + timedelta(days=335),
        )
        db_session.add(goal)
        await db_session.flush()

        count = await capture_goal_snapshots(
            db_session, user.id, 50000.0, 1.5
        )
        assert count == 1

    @pytest.mark.asyncio
    async def test_zero_target_value_handles_gracefully(self, db_session):
        """Goal with zero target should not crash (progress_pct = 0)."""
        user = User(
            email="test_snap4@example.com",
            hashed_password="hashed",
            display_name="Test User",
        )
        db_session.add(user)
        await db_session.flush()

        acct = Account(
            user_id=user.id, name="Zero Target Acct", type="cex",
            exchange="coinbase", is_active=True, is_paper_trading=False,
        )
        db_session.add(acct)
        await db_session.flush()

        goal = ReportGoal(
            user_id=user.id,
            account_id=acct.id,
            name="Zero Target",
            target_type="balance",
            target_currency="USD",
            target_value=0.0,  # Edge case
            time_horizon_months=6,
            start_date=utcnow() - timedelta(days=30),
            target_date=utcnow() + timedelta(days=150),
        )
        db_session.add(goal)
        await db_session.flush()

        # Should not crash even with zero target
        count = await capture_goal_snapshots(
            db_session, user.id, 50000.0, 1.5
        )
        assert count == 1


class TestGetGoalTrendData:
    """Tests for get_goal_trend_data."""

    @pytest.mark.asyncio
    async def test_empty_snapshots_returns_empty(self, db_session):
        """Goal with no snapshots returns empty data_points."""
        user = User(
            email="test_trend1@example.com",
            hashed_password="hashed",
            display_name="Test User",
        )
        db_session.add(user)
        await db_session.flush()

        goal = ReportGoal(
            user_id=user.id,
            name="Test Goal",
            target_type="balance",
            target_currency="USD",
            target_value=100000.0,
            time_horizon_months=12,
            start_date=utcnow() - timedelta(days=30),
            target_date=utcnow() + timedelta(days=335),
        )
        db_session.add(goal)
        await db_session.flush()

        result = await get_goal_trend_data(db_session, goal)
        assert result["data_points"] == []
        assert result["goal"]["id"] == goal.id

    @pytest.mark.asyncio
    async def test_trend_data_includes_ideal_values(self, db_session):
        """Trend data should include computed ideal values."""
        user = User(
            email="test_trend2@example.com",
            hashed_password="hashed",
            display_name="Test User",
        )
        db_session.add(user)
        await db_session.flush()

        start = utcnow() - timedelta(days=60)
        target_date = start + timedelta(days=365)

        goal = ReportGoal(
            user_id=user.id,
            name="Balance Goal",
            target_type="balance",
            target_currency="USD",
            target_value=100000.0,
            time_horizon_months=12,
            start_date=start,
            target_date=target_date,
        )
        db_session.add(goal)
        await db_session.flush()

        # Add some snapshots
        for i in range(5):
            snap_date = start + timedelta(days=i * 10)
            snap = GoalProgressSnapshot(
                goal_id=goal.id,
                user_id=user.id,
                snapshot_date=snap_date,
                current_value=40000.0 + i * 2000,
                target_value=100000.0,
                progress_pct=40.0 + i * 2,
                on_track=True,
            )
            db_session.add(snap)
        await db_session.flush()

        result = await get_goal_trend_data(db_session, goal)
        # 5 real snapshots + 1 target endpoint
        assert len(result["data_points"]) == 6
        assert result["goal"]["target_value"] == 100000.0
        first_point = result["data_points"][0]
        assert "ideal_value" in first_point
        assert "current_value" in first_point
        assert "date" in first_point
        # Last point is the projected target endpoint
        last_point = result["data_points"][-1]
        assert last_point["current_value"] is None
        assert last_point["ideal_value"] == 100000.0

    @pytest.mark.asyncio
    async def test_profit_goal_ideal_starts_at_zero(self, db_session):
        """Profit goals should have ideal_start_value of 0."""
        user = User(
            email="test_trend3@example.com",
            hashed_password="hashed",
            display_name="Test User",
        )
        db_session.add(user)
        await db_session.flush()

        goal = ReportGoal(
            user_id=user.id,
            name="Profit Goal",
            target_type="profit",
            target_currency="USD",
            target_value=10000.0,
            time_horizon_months=6,
            start_date=utcnow() - timedelta(days=30),
            target_date=utcnow() + timedelta(days=150),
        )
        db_session.add(goal)
        await db_session.flush()

        result = await get_goal_trend_data(db_session, goal)
        assert result["ideal_start_value"] == 0.0


# ---- Expense goal snapshot tests ----

async def _create_expense_goal_fixtures(db_session):
    """Helper to create user, expense goal, and expense items."""
    user = User(
        email="test_expense_snap@example.com",
        hashed_password="hashed",
        display_name="Test User",
    )
    db_session.add(user)
    await db_session.flush()

    start = utcnow() - timedelta(days=30)
    target_date = start + timedelta(days=365)

    goal = ReportGoal(
        user_id=user.id,
        name="Cover Expenses",
        target_type="expenses",
        target_currency="USD",
        target_value=0,  # Not used for expenses
        expense_period="monthly",
        tax_withholding_pct=10,
        time_horizon_months=12,
        start_date=start,
        target_date=target_date,
    )
    db_session.add(goal)
    await db_session.flush()

    # Add expense items: $500 rent + $100 utilities = $600/month total
    rent = ExpenseItem(
        goal_id=goal.id,
        user_id=user.id,
        category="Housing",
        name="Rent",
        amount=500.0,
        frequency="monthly",
        is_active=True,
        sort_order=0,
    )
    utils = ExpenseItem(
        goal_id=goal.id,
        user_id=user.id,
        category="Utilities",
        name="Electric",
        amount=100.0,
        frequency="monthly",
        is_active=True,
        sort_order=1,
    )
    db_session.add_all([rent, utils])
    await db_session.flush()

    return user, goal


class TestGetExpenseSnapshotValues:
    """Tests for _get_expense_snapshot_values helper."""

    @pytest.mark.asyncio
    async def test_happy_path_computes_coverage(self, db_session):
        """Should compute income_after_tax and total_expenses from positions."""
        user, goal = await _create_expense_goal_fixtures(db_session)

        # Add closed positions totaling $900 profit over 30 days
        # daily_income = $30, projected_monthly = $900
        # income_after_tax = $900 * 0.9 = $810
        pos = Position(
            user_id=user.id,
            product_id="BTC-USD",
            status="closed",
            profit_usd=900.0,
            closed_at=utcnow() - timedelta(days=5),
        )
        db_session.add(pos)
        await db_session.flush()

        income_at, total_exp = await _get_expense_snapshot_values(
            db_session, goal,
        )

        assert total_exp == 600.0  # $500 + $100
        assert income_at == pytest.approx(810.0, abs=5.0)

    @pytest.mark.asyncio
    async def test_no_positions_returns_zero_income(self, db_session):
        """No closed positions should yield zero income_after_tax."""
        user, goal = await _create_expense_goal_fixtures(db_session)

        income_at, total_exp = await _get_expense_snapshot_values(
            db_session, goal,
        )

        assert total_exp == 600.0
        assert income_at == 0.0

    @pytest.mark.asyncio
    async def test_no_expense_items_returns_zero_total(self, db_session):
        """Goal with no expense items should return total_expenses=0."""
        user = User(
            email="test_noitems@example.com",
            hashed_password="hashed",
            display_name="Test User",
        )
        db_session.add(user)
        await db_session.flush()

        goal = ReportGoal(
            user_id=user.id,
            name="Empty Expenses",
            target_type="expenses",
            target_currency="USD",
            target_value=0,
            expense_period="monthly",
            tax_withholding_pct=0,
            time_horizon_months=12,
            start_date=utcnow() - timedelta(days=30),
            target_date=utcnow() + timedelta(days=335),
        )
        db_session.add(goal)
        await db_session.flush()

        income_at, total_exp = await _get_expense_snapshot_values(
            db_session, goal,
        )
        assert total_exp == 0.0


class TestCaptureExpenseGoalSnapshots:
    """Tests for expense goals in capture_goal_snapshots."""

    @pytest.mark.asyncio
    async def test_expense_goal_creates_snapshot(self, db_session):
        """Expense goals should now create snapshots."""
        user, goal = await _create_expense_goal_fixtures(db_session)

        count = await capture_goal_snapshots(
            db_session, user.id, 50000.0, 1.5,
        )
        assert count == 1


class TestBackfillExpenseGoalSnapshots:
    """Tests for _backfill_expense_goal_snapshots."""

    @pytest.mark.asyncio
    async def test_happy_path_creates_snapshots(self, db_session):
        """Should create one snapshot per day from start to today."""
        user, goal = await _create_expense_goal_fixtures(db_session)

        # Add a closed position
        pos = Position(
            user_id=user.id,
            product_id="BTC-USD",
            status="closed",
            profit_usd=600.0,
            closed_at=goal.start_date + timedelta(days=5),
        )
        db_session.add(pos)
        await db_session.flush()

        count = await _backfill_expense_goal_snapshots(db_session, goal)

        # Should create ~30 snapshots (one per day)
        assert count >= 28
        assert count <= 32

    @pytest.mark.asyncio
    async def test_skips_existing_snapshots(self, db_session):
        """Should not duplicate existing snapshots."""
        user, goal = await _create_expense_goal_fixtures(db_session)

        # Create an existing snapshot
        snap_date = goal.start_date.replace(
            hour=0, minute=0, second=0, microsecond=0,
        )
        snap = GoalProgressSnapshot(
            goal_id=goal.id,
            user_id=user.id,
            snapshot_date=snap_date,
            current_value=0.0,
            target_value=600.0,
            progress_pct=0.0,
            on_track=False,
        )
        db_session.add(snap)
        await db_session.flush()

        count = await _backfill_expense_goal_snapshots(db_session, goal)

        # Should skip the existing date
        expected_days = (
            utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
            - snap_date
        ).days
        assert count == expected_days  # one less than total days

    @pytest.mark.asyncio
    async def test_no_expense_items_returns_zero(self, db_session):
        """No expense items should skip backfill."""
        user = User(
            email="test_backfill_empty@example.com",
            hashed_password="hashed",
            display_name="Test User",
        )
        db_session.add(user)
        await db_session.flush()

        goal = ReportGoal(
            user_id=user.id,
            name="No Items",
            target_type="expenses",
            target_currency="USD",
            target_value=0,
            expense_period="monthly",
            tax_withholding_pct=0,
            time_horizon_months=12,
            start_date=utcnow() - timedelta(days=10),
            target_date=utcnow() + timedelta(days=355),
        )
        db_session.add(goal)
        await db_session.flush()

        count = await _backfill_expense_goal_snapshots(db_session, goal)
        assert count == 0

    @pytest.mark.asyncio
    async def test_future_start_date_returns_zero(self, db_session):
        """Goal starting in the future should return zero snapshots."""
        user, _ = await _create_expense_goal_fixtures(db_session)

        future_goal = ReportGoal(
            user_id=user.id,
            name="Future Goal",
            target_type="expenses",
            target_currency="USD",
            target_value=0,
            expense_period="monthly",
            tax_withholding_pct=0,
            time_horizon_months=12,
            start_date=utcnow() + timedelta(days=30),
            target_date=utcnow() + timedelta(days=395),
        )
        db_session.add(future_goal)
        await db_session.flush()

        # Need to add expense items to the new goal
        item = ExpenseItem(
            goal_id=future_goal.id,
            user_id=user.id,
            category="Test",
            name="Test Item",
            amount=100.0,
            frequency="monthly",
            is_active=True,
            sort_order=0,
        )
        db_session.add(item)
        await db_session.flush()

        count = await _backfill_expense_goal_snapshots(
            db_session, future_goal,
        )
        assert count == 0


class TestExpenseGoalTrendData:
    """Tests for expense goals in get_goal_trend_data."""

    @pytest.mark.asyncio
    async def test_expense_goal_ideal_starts_at_zero(self, db_session):
        """Expense goals should have ideal_start_value of 0."""
        user = User(
            email="test_exp_trend@example.com",
            hashed_password="hashed",
            display_name="Test User",
        )
        db_session.add(user)
        await db_session.flush()

        goal = ReportGoal(
            user_id=user.id,
            name="Expense Goal",
            target_type="expenses",
            target_currency="USD",
            target_value=600.0,
            expense_period="monthly",
            tax_withholding_pct=10,
            time_horizon_months=6,
            start_date=utcnow() - timedelta(days=30),
            target_date=utcnow() + timedelta(days=150),
        )
        db_session.add(goal)
        await db_session.flush()

        result = await get_goal_trend_data(db_session, goal)
        assert result["ideal_start_value"] == 0.0

    @pytest.mark.asyncio
    async def test_expense_trend_with_snapshots(self, db_session):
        """Expense goals should return proper trend data from snapshots."""
        user = User(
            email="test_exp_trend2@example.com",
            hashed_password="hashed",
            display_name="Test User",
        )
        db_session.add(user)
        await db_session.flush()

        start = utcnow() - timedelta(days=60)
        target_date = start + timedelta(days=365)

        goal = ReportGoal(
            user_id=user.id,
            name="Expense Trend",
            target_type="expenses",
            target_currency="USD",
            target_value=600.0,
            expense_period="monthly",
            tax_withholding_pct=10,
            time_horizon_months=12,
            start_date=start,
            target_date=target_date,
        )
        db_session.add(goal)
        await db_session.flush()

        # Add snapshots
        for i in range(5):
            snap_date = start + timedelta(days=i * 10)
            snap = GoalProgressSnapshot(
                goal_id=goal.id,
                user_id=user.id,
                snapshot_date=snap_date,
                current_value=100.0 + i * 50,
                target_value=600.0,
                progress_pct=min((100.0 + i * 50) / 600 * 100, 100),
                on_track=True,
            )
            db_session.add(snap)
        await db_session.flush()

        result = await get_goal_trend_data(db_session, goal)
        # 5 real snapshots + 1 target endpoint
        assert len(result["data_points"]) == 6
        assert result["ideal_start_value"] == 0.0
        # Expense goals are on a 0->100% coverage scale, not the dollar expense total.
        assert result["ideal_end_value"] == 100.0
        # Expense goals plot COVERAGE % vs a 0->100% pace line (not dollars vs a
        # placeholder dollar target). First point ideal is near 0 (small fraction).
        first = result["data_points"][0]
        assert first["ideal_value"] < 20.0
        # Actual line is coverage %, matching the snapshot progress_pct.
        assert first["current_value"] == pytest.approx(first["progress_pct"], abs=0.01)
        # Last point is the target endpoint: 100% coverage, not the $ target_value.
        last = result["data_points"][-1]
        assert last["current_value"] is None
        assert last["ideal_value"] == 100.0


# ---- Account-level filtering tests ----

async def _create_multi_account_fixtures(db_session):
    """Helper to create user with live + paper accounts and expense goal on live."""
    user = User(
        email="test_multi_acct@example.com",
        hashed_password="hashed",
        display_name="Test Multi Account",
    )
    db_session.add(user)
    await db_session.flush()

    live_account = Account(
        user_id=user.id,
        name="Live Account",
        type="cex",
        exchange="coinbase",
        is_active=True,
        is_paper_trading=False,
    )
    paper_account = Account(
        user_id=user.id,
        name="Paper Account",
        type="cex",
        exchange="coinbase",
        is_active=True,
        is_paper_trading=True,
    )
    db_session.add_all([live_account, paper_account])
    await db_session.flush()

    start = utcnow() - timedelta(days=10)
    target_date = start + timedelta(days=365)

    goal = ReportGoal(
        user_id=user.id,
        account_id=live_account.id,
        name="Cover Expenses (Live)",
        target_type="expenses",
        target_currency="USD",
        target_value=0,
        expense_period="monthly",
        tax_withholding_pct=10,
        time_horizon_months=12,
        start_date=start,
        target_date=target_date,
    )
    db_session.add(goal)
    await db_session.flush()

    rent = ExpenseItem(
        goal_id=goal.id,
        user_id=user.id,
        category="Housing",
        name="Rent",
        amount=500.0,
        frequency="monthly",
        is_active=True,
        sort_order=0,
    )
    db_session.add(rent)
    await db_session.flush()

    return user, live_account, paper_account, goal


class TestExpenseSnapshotAccountFiltering:
    """Tests that expense snapshots only count positions from the goal's account."""

    @pytest.mark.asyncio
    async def test_expense_snapshot_excludes_paper_account_profits(self, db_session):
        """Expense snapshot should only include profits from the goal's account_id,
        not paper trading profits from other accounts."""
        user, live_acct, paper_acct, goal = await _create_multi_account_fixtures(
            db_session,
        )

        # Live account: small profit ($10)
        live_pos = Position(
            user_id=user.id,
            account_id=live_acct.id,
            product_id="BTC-USD",
            status="closed",
            profit_usd=10.0,
            closed_at=utcnow() - timedelta(days=2),
        )
        # Paper account: huge profit ($5000) — should be EXCLUDED
        paper_pos = Position(
            user_id=user.id,
            account_id=paper_acct.id,
            product_id="BTC-USD",
            status="closed",
            profit_usd=5000.0,
            closed_at=utcnow() - timedelta(days=2),
        )
        db_session.add_all([live_pos, paper_pos])
        await db_session.flush()

        income_at, total_exp = await _get_expense_snapshot_values(
            db_session, goal,
        )

        # income_after_tax should reflect only live account profit ($10)
        # NOT the combined $5010
        # daily_income = $10 / 10 days = $1/day
        # projected_monthly = $1 * 30 = $30
        # income_after_tax = $30 * 0.9 = $27
        assert income_at < 100.0, (
            f"income_after_tax={income_at} is too high — "
            "paper account profits are leaking into expense snapshot"
        )

    @pytest.mark.asyncio
    async def test_expense_snapshot_no_account_id_uses_all(self, db_session):
        """Expense goal with no account_id should use all accounts (backwards compat)."""
        user = User(
            email="test_no_acct_filter@example.com",
            hashed_password="hashed",
            display_name="Test User",
        )
        db_session.add(user)
        await db_session.flush()

        acct = Account(
            user_id=user.id,
            name="Acct1",
            type="cex",
            exchange="coinbase",
            is_active=True,
            is_paper_trading=False,
        )
        db_session.add(acct)
        await db_session.flush()

        start = utcnow() - timedelta(days=10)
        goal = ReportGoal(
            user_id=user.id,
            account_id=None,  # No account filter
            name="All Accounts",
            target_type="expenses",
            target_currency="USD",
            target_value=0,
            expense_period="monthly",
            tax_withholding_pct=0,
            time_horizon_months=12,
            start_date=start,
            target_date=start + timedelta(days=365),
        )
        db_session.add(goal)
        await db_session.flush()

        item = ExpenseItem(
            goal_id=goal.id,
            user_id=user.id,
            category="Test",
            name="Test",
            amount=100.0,
            frequency="monthly",
            is_active=True,
            sort_order=0,
        )
        db_session.add(item)

        pos = Position(
            user_id=user.id,
            account_id=acct.id,
            product_id="BTC-USD",
            status="closed",
            profit_usd=300.0,
            closed_at=utcnow() - timedelta(days=2),
        )
        db_session.add(pos)
        await db_session.flush()

        income_at, total_exp = await _get_expense_snapshot_values(
            db_session, goal,
        )
        # Should include the position profit (no account filter)
        assert income_at > 0.0


class TestBackfillExpenseAccountFiltering:
    """Tests that expense backfill only counts positions from the goal's account."""

    @pytest.mark.asyncio
    async def test_backfill_excludes_paper_account_profits(self, db_session):
        """Backfill should only use profits from the goal's account_id."""
        user, live_acct, paper_acct, goal = await _create_multi_account_fixtures(
            db_session,
        )

        # Live account: $10 profit
        live_pos = Position(
            user_id=user.id,
            account_id=live_acct.id,
            product_id="BTC-USD",
            status="closed",
            profit_usd=10.0,
            closed_at=goal.start_date + timedelta(days=3),
        )
        # Paper account: $5000 profit — should be EXCLUDED
        paper_pos = Position(
            user_id=user.id,
            account_id=paper_acct.id,
            product_id="BTC-USD",
            status="closed",
            profit_usd=5000.0,
            closed_at=goal.start_date + timedelta(days=3),
        )
        db_session.add_all([live_pos, paper_pos])
        await db_session.flush()

        count = await _backfill_expense_goal_snapshots(db_session, goal)
        assert count >= 1

        # Verify snapshot values are based on live-only profit
        result = await db_session.execute(
            select(GoalProgressSnapshot).where(
                GoalProgressSnapshot.goal_id == goal.id,
            ).order_by(GoalProgressSnapshot.snapshot_date.desc()).limit(1)
        )
        latest = result.scalar_one()
        # income_after_tax should be tiny (based on $10 profit)
        # NOT huge (based on $5010 combined)
        assert latest.current_value < 200.0, (
            f"current_value={latest.current_value} is too high — "
            "paper account profits are leaking into backfill"
        )


class TestCaptureSnapshotAccountFiltering:
    """Tests that capture_goal_snapshots filters profit queries by account_id."""

    @pytest.mark.asyncio
    async def test_profit_goal_excludes_other_accounts(self, db_session):
        """Profit goal with account_id should only count that account's positions."""
        user = User(
            email="test_profit_acct@example.com",
            hashed_password="hashed",
            display_name="Test User",
        )
        db_session.add(user)
        await db_session.flush()

        live_acct = Account(
            user_id=user.id,
            name="Live",
            type="cex",
            exchange="coinbase",
            is_active=True,
            is_paper_trading=False,
        )
        paper_acct = Account(
            user_id=user.id,
            name="Paper",
            type="cex",
            exchange="coinbase",
            is_active=True,
            is_paper_trading=True,
        )
        db_session.add_all([live_acct, paper_acct])
        await db_session.flush()

        goal = ReportGoal(
            user_id=user.id,
            account_id=live_acct.id,
            name="Profit Goal (Live Only)",
            target_type="profit",
            target_currency="USD",
            target_value=10000.0,
            time_horizon_months=12,
            start_date=utcnow() - timedelta(days=30),
            target_date=utcnow() + timedelta(days=335),
        )
        db_session.add(goal)
        await db_session.flush()

        # Live account: $50 profit
        live_pos = Position(
            user_id=user.id,
            account_id=live_acct.id,
            product_id="BTC-USD",
            status="closed",
            profit_usd=50.0,
            closed_at=utcnow() - timedelta(days=5),
        )
        # Paper account: $9000 profit — should be EXCLUDED
        paper_pos = Position(
            user_id=user.id,
            account_id=paper_acct.id,
            product_id="BTC-USD",
            status="closed",
            profit_usd=9000.0,
            closed_at=utcnow() - timedelta(days=5),
        )
        db_session.add_all([live_pos, paper_pos])
        await db_session.flush()

        count = await capture_goal_snapshots(
            db_session, user.id, 50000.0, 1.5,
        )
        assert count == 1

        # Verify snapshot uses only live account profit
        result = await db_session.execute(
            select(GoalProgressSnapshot).where(
                GoalProgressSnapshot.goal_id == goal.id,
            )
        )
        snap = result.scalar_one()
        # $50 / $10000 = 0.5% — NOT ($50+$9000)/$10000 = 90.5%
        assert snap.current_value == pytest.approx(50.0, abs=1.0)
        assert snap.progress_pct < 5.0, (
            f"progress_pct={snap.progress_pct} is too high — "
            "paper account profits are leaking into profit goal snapshot"
        )


class TestPaperAccountGoalSnapshots:
    """Tests that paper trading account goals get proper snapshot values."""

    @pytest.mark.asyncio
    async def test_balance_goal_on_paper_account_uses_paper_values(self, db_session):
        """Balance goal linked to a paper account should use that account's snapshot values."""
        user = User(
            email="test_paper_goal@example.com",
            hashed_password="hashed",
            display_name="Demo User",
        )
        db_session.add(user)
        await db_session.flush()

        paper_acct = Account(
            user_id=user.id,
            name="Paper Account",
            type="cex",
            exchange="coinbase",
            is_active=True,
            is_paper_trading=True,
        )
        db_session.add(paper_acct)
        await db_session.flush()

        # Create a balance goal linked to the paper account
        goal = ReportGoal(
            user_id=user.id,
            account_id=paper_acct.id,
            name="Grow Paper to $2000",
            target_type="balance",
            target_currency="USD",
            target_value=2000.0,
            time_horizon_months=6,
            start_date=utcnow() - timedelta(days=30),
            target_date=utcnow() + timedelta(days=150),
        )
        db_session.add(goal)
        await db_session.flush()

        # Create a snapshot for the paper account with $1000 value
        snapshot_date = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
        snap = AccountValueSnapshot(
            account_id=paper_acct.id,
            user_id=user.id,
            snapshot_date=snapshot_date,
            total_value_usd=1000.0,
            total_value_btc=0.012,
        )
        db_session.add(snap)
        await db_session.flush()

        count = await capture_goal_snapshots(db_session, user.id)
        assert count == 1

        result = await db_session.execute(
            select(GoalProgressSnapshot).where(
                GoalProgressSnapshot.goal_id == goal.id,
            )
        )
        goal_snap = result.scalar_one()
        # Should use paper account's $1000, not $0
        assert goal_snap.current_value == pytest.approx(1000.0, abs=1.0)
        assert goal_snap.progress_pct == pytest.approx(50.0, abs=1.0)

    @pytest.mark.asyncio
    async def test_paper_only_user_global_goal_includes_paper_values(self, db_session):
        """UPDATED (H1): an account-less goal must NOT receive pooled values.

        This test previously asserted the defect: a global (account-less)
        goal was assigned the summed value of the user's paper account.
        Per the product call, "unknown" beats a wrong blended number, so
        no snapshot is written for an account-less balance goal at all.
        """
        user = User(
            email="test_paper_global@example.com",
            hashed_password="hashed",
            display_name="Paper Only User",
        )
        db_session.add(user)
        await db_session.flush()

        paper_acct = Account(
            user_id=user.id,
            name="Demo Account",
            type="cex",
            exchange="coinbase",
            is_active=True,
            is_paper_trading=True,
        )
        db_session.add(paper_acct)
        await db_session.flush()

        # Global goal (no account_id)
        goal = ReportGoal(
            user_id=user.id,
            account_id=None,
            name="Reach $5000 total",
            target_type="balance",
            target_currency="USD",
            target_value=5000.0,
            time_horizon_months=12,
            start_date=utcnow() - timedelta(days=30),
            target_date=utcnow() + timedelta(days=335),
        )
        db_session.add(goal)
        await db_session.flush()

        # Paper account snapshot
        snapshot_date = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
        snap = AccountValueSnapshot(
            account_id=paper_acct.id,
            user_id=user.id,
            snapshot_date=snapshot_date,
            total_value_usd=2500.0,
            total_value_btc=0.03,
        )
        db_session.add(snap)
        await db_session.flush()

        count = await capture_goal_snapshots(db_session, user.id)
        # No pooled assignment: the account-less goal gets no snapshot.
        assert count == 0

        result = await db_session.execute(
            select(GoalProgressSnapshot).where(
                GoalProgressSnapshot.goal_id == goal.id,
            )
        )
        assert result.scalars().all() == []

    @pytest.mark.asyncio
    async def test_profit_goal_on_paper_account_uses_paper_profits(self, db_session):
        """Profit goal on paper account should count paper account closed positions."""
        user = User(
            email="test_paper_profit@example.com",
            hashed_password="hashed",
            display_name="Demo Profit User",
        )
        db_session.add(user)
        await db_session.flush()

        paper_acct = Account(
            user_id=user.id,
            name="Paper Account",
            type="cex",
            exchange="coinbase",
            is_active=True,
            is_paper_trading=True,
        )
        db_session.add(paper_acct)
        await db_session.flush()

        goal = ReportGoal(
            user_id=user.id,
            account_id=paper_acct.id,
            name="Paper Profit Goal",
            target_type="profit",
            target_currency="USD",
            target_value=500.0,
            time_horizon_months=6,
            start_date=utcnow() - timedelta(days=30),
            target_date=utcnow() + timedelta(days=150),
        )
        db_session.add(goal)
        await db_session.flush()

        # Paper account closed position with $150 profit
        pos = Position(
            user_id=user.id,
            account_id=paper_acct.id,
            product_id="BTC-USD",
            status="closed",
            profit_usd=150.0,
            closed_at=utcnow() - timedelta(days=5),
        )
        db_session.add(pos)
        await db_session.flush()

        snapshot_date = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
        snap = AccountValueSnapshot(
            account_id=paper_acct.id,
            user_id=user.id,
            snapshot_date=snapshot_date,
            total_value_usd=1150.0,
            total_value_btc=0.014,
        )
        db_session.add(snap)
        await db_session.flush()

        count = await capture_goal_snapshots(db_session, user.id)
        assert count == 1

        result = await db_session.execute(
            select(GoalProgressSnapshot).where(
                GoalProgressSnapshot.goal_id == goal.id,
            )
        )
        goal_snap = result.scalar_one()
        assert goal_snap.current_value == pytest.approx(150.0, abs=1.0)

    @pytest.mark.asyncio
    async def test_backfill_includes_paper_account_when_goal_linked(self, db_session):
        """Backfill should include paper account snapshots when goal is linked to paper account."""
        user = User(
            email="test_paper_backfill@example.com",
            hashed_password="hashed",
            display_name="Backfill User",
        )
        db_session.add(user)
        await db_session.flush()

        paper_acct = Account(
            user_id=user.id,
            name="Paper Account",
            type="cex",
            exchange="coinbase",
            is_active=True,
            is_paper_trading=True,
        )
        db_session.add(paper_acct)
        await db_session.flush()

        start = utcnow() - timedelta(days=10)
        goal = ReportGoal(
            user_id=user.id,
            account_id=paper_acct.id,
            name="Backfill Paper Goal",
            target_type="balance",
            target_currency="USD",
            target_value=2000.0,
            time_horizon_months=6,
            start_date=start,
            target_date=start + timedelta(days=180),
        )
        db_session.add(goal)
        await db_session.flush()

        # Create snapshots for the paper account for the last 5 days
        for i in range(5):
            snap_date = (start + timedelta(days=i)).replace(hour=0, minute=0, second=0, microsecond=0)
            snap = AccountValueSnapshot(
                account_id=paper_acct.id,
                user_id=user.id,
                snapshot_date=snap_date,
                total_value_usd=1000.0 + (i * 50),
                total_value_btc=0.01 + (i * 0.001),
            )
            db_session.add(snap)
        await db_session.flush()

        count = await backfill_goal_snapshots(db_session, goal)
        # Should have created snapshots (previously would have been 0 due to paper exclusion)
        assert count > 0

        result = await db_session.execute(
            select(GoalProgressSnapshot).where(
                GoalProgressSnapshot.goal_id == goal.id,
            ).order_by(GoalProgressSnapshot.snapshot_date)
        )
        snapshots = result.scalars().all()
        # Should have multiple snapshots with non-zero values
        assert len(snapshots) >= 5
        assert all(s.current_value > 0 for s in snapshots)


class TestAccountlessGoalNoPooling:
    """H1 regression: account-less goals never receive blended cross-account
    totals (real + paper pooled by user_id). "Unknown" (no snapshot) beats
    a wrong blended number."""

    async def _setup(self, db_session, target_type):
        user = User(
            email=f"test_no_pool_{target_type}@example.com",
            hashed_password="hashed",
            display_name="No Pool User",
        )
        db_session.add(user)
        await db_session.flush()
        accts = []
        for name, val, profit in (("Live", 1000.0, 50.0), ("Paper", 9000.0, 9000.0)):
            acct = Account(
                user_id=user.id, name=name, type="cex", exchange="coinbase",
                is_active=True, is_paper_trading=(name == "Paper"),
            )
            db_session.add(acct)
            await db_session.flush()
            accts.append(acct)
            snap_date = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
            db_session.add(AccountValueSnapshot(
                account_id=acct.id, user_id=user.id, snapshot_date=snap_date,
                total_value_usd=val, total_value_btc=0.01,
            ))
            db_session.add(Position(
                user_id=user.id, account_id=acct.id, product_id="BTC-USD",
                status="closed", profit_usd=profit,
                closed_at=utcnow() - timedelta(days=2),
            ))
        goal = ReportGoal(
            user_id=user.id, account_id=None, name=f"Global {target_type}",
            target_type=target_type, target_currency="USD", target_value=10000.0,
            time_horizon_months=12,
            start_date=utcnow() - timedelta(days=30),
            target_date=utcnow() + timedelta(days=335),
        )
        db_session.add(goal)
        await db_session.flush()
        return user, goal

    @pytest.mark.asyncio
    async def test_accountless_balance_goal_gets_no_snapshot(self, db_session):
        user, goal = await self._setup(db_session, "balance")
        count = await capture_goal_snapshots(db_session, user.id)
        assert count == 0
        rows = await db_session.execute(
            select(GoalProgressSnapshot).where(GoalProgressSnapshot.goal_id == goal.id)
        )
        assert rows.scalars().all() == []

    @pytest.mark.asyncio
    async def test_accountless_profit_goal_gets_no_snapshot(self, db_session):
        user, goal = await self._setup(db_session, "profit")
        count = await capture_goal_snapshots(db_session, user.id)
        assert count == 0
        rows = await db_session.execute(
            select(GoalProgressSnapshot).where(GoalProgressSnapshot.goal_id == goal.id)
        )
        assert rows.scalars().all() == []

    @pytest.mark.asyncio
    async def test_accountless_backfill_creates_no_snapshots(self, db_session):
        user, goal = await self._setup(db_session, "balance")
        count = await backfill_goal_snapshots(db_session, goal)
        assert count == 0
