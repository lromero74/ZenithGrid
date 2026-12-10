"""Expenses-goal target_value is DERIVED (recalculated from items), not a user setting.

Regression tests: two linked expenses goals holding values saved at different
recalc times (e.g. one side still on the 1.0 default) must NOT show drift on
target_value, sync must NOT copy the stale value, and balance-goal pairs must
keep syncing target_value normally.
"""

import pytest
from sqlalchemy import select

from app.models import Account, ExpenseItem, ReportGoal, User
from app.reports_routers._shared import (
    GoalCreate,
    GoalSyncRequest,
)
from app.reports_routers.goals_router import (
    create_goal,
    list_goals,
    sync_goal_to_linked,
)
from app.routers.reports_generation_router import ExpenseItemCreate, create_expense_item
from app.services.reports.report_link_service import (
    compare_goal_fields,
    goal_sync_diff,
    goals_in_sync_map,
)


async def _seed_user_accounts(db, email: str):
    user = User(email=email, hashed_password="x", is_active=True, is_superuser=True)
    db.add(user)
    await db.flush()
    live = Account(user_id=user.id, name="Coinbase", type="cex", exchange="coinbase", is_active=True)
    paper = Account(
        user_id=user.id, name="Paper Trading", type="cex", exchange="paper",
        is_paper_trading=True, is_active=True,
    )
    db.add_all([live, paper])
    await db.flush()
    return user, live, paper


async def _linked_expense_goals(db_session, email):
    user, live, paper = await _seed_user_accounts(db_session, email)
    src = await create_goal(
        body=GoalCreate(
            name="Living Expenses", target_type="expenses", target_currency="USD",
            target_value=1.0, expense_period="monthly", time_horizon_months=12,
            account_id=live.id, link_account_ids=[paper.id],
        ),
        db=db_session, current_user=user,
    )
    sib = (await list_goals(account_id=paper.id, db=db_session, current_user=user))[0]
    return user, live, paper, src, sib


async def _goal_items(db_session, goal_id):
    res = await db_session.execute(
        select(ExpenseItem).where(ExpenseItem.goal_id == goal_id).order_by(ExpenseItem.sort_order)
    )
    return list(res.scalars().all())


class TestExpensesDerivedTarget:
    @pytest.mark.asyncio
    async def test_expenses_pair_differing_only_in_target_value_is_in_sync(self, db_session):
        """Stale vs recalculated target_value on an expenses pair is not drift."""
        user, _, _, src, sib = await _linked_expense_goals(db_session, "derived_sync@example.com")
        await create_expense_item(
            goal_id=src["id"],
            body=ExpenseItemCreate(category="Housing", name="Rent", amount=1500.0, frequency="monthly"),
            db=db_session, current_user=user,
        )
        await sync_goal_to_linked(
            goal_id=src["id"], body=GoalSyncRequest(), db=db_session, current_user=user,
        )
        # Simulate a stale recalc time: source re-saved the 1.0 default afterwards.
        source = await db_session.get(ReportGoal, src["id"])
        sibling = await db_session.get(ReportGoal, sib["id"])
        assert sibling.target_value == pytest.approx(1500.0)
        source.target_value = 1.0
        await db_session.flush()
        assert compare_goal_fields(source, sibling) is True
        sync_map = await goals_in_sync_map(db_session, [source, sibling])
        assert sync_map[source.id] is True
        assert sync_map[sibling.id] is True
        diff = goal_sync_diff(
            source, await _goal_items(db_session, source.id),
            sibling, await _goal_items(db_session, sibling.id),
        )
        assert diff["in_sync"] is True
        assert [d for d in diff["field_diffs"] if d["field"] == "target_value"] == []

    @pytest.mark.asyncio
    async def test_sync_does_not_overwrite_derived_target_but_recalcs(self, db_session):
        """Sync from a stale source leaves the sibling's recalculated target intact."""
        user, _, _, src, sib = await _linked_expense_goals(db_session, "derived_nocopy@example.com")
        await create_expense_item(
            goal_id=src["id"],
            body=ExpenseItemCreate(category="Housing", name="Rent", amount=1500.0, frequency="monthly"),
            db=db_session, current_user=user,
        )
        await sync_goal_to_linked(
            goal_id=src["id"], body=GoalSyncRequest(), db=db_session, current_user=user,
        )
        source = await db_session.get(ReportGoal, src["id"])
        sibling = await db_session.get(ReportGoal, sib["id"])
        assert sibling.target_value == pytest.approx(1500.0)
        source.target_value = 1.0
        await db_session.flush()
        await sync_goal_to_linked(
            goal_id=src["id"], body=GoalSyncRequest(), db=db_session, current_user=user,
        )
        sibling = await db_session.get(ReportGoal, sib["id"])
        assert sibling.target_value == pytest.approx(1500.0)

    @pytest.mark.asyncio
    async def test_mixed_pair_target_value_still_compares(self, db_session):
        """A type change itself drifts: mixed expenses/non-expenses pairs compare target_value."""
        user, _, _, src, sib = await _linked_expense_goals(db_session, "derived_mixed@example.com")
        source = await db_session.get(ReportGoal, src["id"])
        sibling = await db_session.get(ReportGoal, sib["id"])
        sibling.target_type = "balance"
        sibling.target_value = 50000.0
        await db_session.flush()
        assert compare_goal_fields(source, sibling) is False
        diff = goal_sync_diff(
            source, await _goal_items(db_session, source.id),
            sibling, await _goal_items(db_session, sibling.id),
        )
        assert diff["in_sync"] is False
        assert {d["field"] for d in diff["field_diffs"]} >= {"target_type", "target_value"}

    @pytest.mark.asyncio
    async def test_balance_pair_target_value_still_drifts_and_syncs(self, db_session):
        """No regression: balance goals keep syncing the user-set target_value."""
        user, live, paper = await _seed_user_accounts(db_session, "derived_balance@example.com")
        src = await create_goal(
            body=GoalCreate(
                name="Nest Egg", target_type="balance", target_currency="USD",
                target_value=50000.0, time_horizon_months=24,
                account_id=live.id, link_account_ids=[paper.id],
            ),
            db=db_session, current_user=user,
        )
        sib = (await list_goals(account_id=paper.id, db=db_session, current_user=user))[0]
        source = await db_session.get(ReportGoal, src["id"])
        sibling = await db_session.get(ReportGoal, sib["id"])
        sibling.target_value = 1.0
        await db_session.flush()
        assert compare_goal_fields(source, sibling) is False
        sync_map = await goals_in_sync_map(db_session, [source, sibling])
        assert sync_map[source.id] is False
        diff = goal_sync_diff(source, [], sibling, [])
        assert diff["in_sync"] is False
        assert [d for d in diff["field_diffs"] if d["field"] == "target_value"] != []
        await sync_goal_to_linked(
            goal_id=src["id"], body=GoalSyncRequest(), db=db_session, current_user=user,
        )
        sibling = await db_session.get(ReportGoal, sib["id"])
        assert sibling.target_value == pytest.approx(50000.0)
