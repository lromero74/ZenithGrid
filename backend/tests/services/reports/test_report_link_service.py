"""Tests for report_link_service — linked goals, linked expense items, and linked schedules."""

import pytest
from sqlalchemy import select

from app.models import Account, ExpenseItem, User
from app.routers.reports_crud_router import (
    GoalCopyRequest,
    GoalCreate,
    GoalUpdate,
    ScheduleCopyRequest,
    ScheduleCreate,
    copy_goal_to_account,
    copy_schedule_to_account,
    create_goal,
    create_schedule,
    delete_goal,
    delete_schedule,
    link_goal_to_account,
    list_goals,
    list_schedules,
    unlink_goal_endpoint,
    unlink_schedule_endpoint,
    update_goal,
    update_schedule,
)
from app.routers.reports_generation_router import (
    ExpenseItemCreate,
    ExpenseItemUpdate,
    ExpenseReorderRequest,
    create_expense_item,
    delete_expense_item,
    reorder_expense_items,
    update_expense_item,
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
    dex = Account(user_id=user.id, name="MetaMask", type="dex", is_active=True)
    db.add_all([live, paper, dex])
    await db.flush()
    return user, live, paper, dex


class TestLinkedGoalsAndExpenses:
    @pytest.mark.asyncio
    async def test_link_goal_across_accounts_and_sync_edits(self, db_session):
        """Editing a linked goal propagates changes to all sibling goals in the link group."""
        user, live, paper, dex = await _seed_user_accounts(db_session, "link_goal_sync@example.com")

        src_res = await create_goal(
            body=GoalCreate(
                name="Freedom",
                target_type="balance",
                target_currency="USD",
                target_value=50000.0,
                time_horizon_months=24,
                account_id=live.id,
            ),
            db=db_session,
            current_user=user,
        )

        copied = await copy_goal_to_account(
            goal_id=src_res["id"],
            body=GoalCopyRequest(target_account_ids=[paper.id, dex.id], link=True),
            db=db_session,
            current_user=user,
        )

        assert copied["link_group_id"] is not None
        assert len(copied["copied_goals"]) == 2
        assert sorted(copied["linked_account_ids"]) == sorted([live.id, paper.id, dex.id])

        # Edit on Paper Trading -> reflects on Live and DEX
        paper_goal_id = copied["copied_goals"][0]["id"]
        await update_goal(
            goal_id=paper_goal_id,
            body=GoalUpdate(name="Financial Independence", target_value=75000.0, time_horizon_months=36),
            db=db_session,
            current_user=user,
        )

        for acct_id in (live.id, paper.id, dex.id):
            goals = await list_goals(account_id=acct_id, db=db_session, current_user=user)
            assert len(goals) == 1
            assert goals[0]["name"] == "Financial Independence"
            assert goals[0]["target_value"] == pytest.approx(75000.0)
            assert goals[0]["time_horizon_months"] == 36
            assert sorted(goals[0]["linked_account_ids"]) == sorted([live.id, paper.id, dex.id])

    @pytest.mark.asyncio
    async def test_create_goal_with_link_account_ids(self, db_session):
        """Creating a goal with link_account_ids creates linked goals across all selected accounts."""
        user, live, paper, dex = await _seed_user_accounts(db_session, "create_linked@example.com")

        created = await create_goal(
            body=GoalCreate(
                name="Shared Target",
                target_type="profit",
                target_currency="USD",
                target_value=10000.0,
                time_horizon_months=12,
                account_id=live.id,
                link_account_ids=[paper.id, dex.id],
            ),
            db=db_session,
            current_user=user,
        )

        assert created["link_group_id"] is not None
        assert sorted(created["linked_account_ids"]) == sorted([live.id, paper.id, dex.id])
        paper_goals = await list_goals(account_id=paper.id, db=db_session, current_user=user)
        assert len(paper_goals) == 1
        assert paper_goals[0]["link_group_id"] == created["link_group_id"]

    @pytest.mark.asyncio
    async def test_linked_expenses_sync_add_update_reorder_delete(self, db_session):
        """Adding, updating, reordering, and deleting expense items syncs across linked goals."""
        user, live, paper, _ = await _seed_user_accounts(db_session, "link_exp@example.com")

        g = await create_goal(
            body=GoalCreate(
                name="Living Expenses",
                target_type="expenses",
                target_currency="USD",
                target_value=1.0,
                expense_period="monthly",
                time_horizon_months=12,
                account_id=live.id,
                link_account_ids=[paper.id],
            ),
            db=db_session,
            current_user=user,
        )
        paper_goal = (await list_goals(account_id=paper.id, db=db_session, current_user=user))[0]

        item_a = await create_expense_item(
            goal_id=g["id"],
            body=ExpenseItemCreate(category="Housing", name="Rent", amount=1500.0, frequency="monthly"),
            db=db_session,
            current_user=user,
        )
        item_b = await create_expense_item(
            goal_id=g["id"],
            body=ExpenseItemCreate(category="Utilities", name="Power", amount=150.0, frequency="monthly"),
            db=db_session,
            current_user=user,
        )

        paper_items = (await db_session.execute(
            select(ExpenseItem).where(ExpenseItem.goal_id == paper_goal["id"]).order_by(ExpenseItem.sort_order)
        )).scalars().all()
        assert [i.name for i in paper_items] == ["Rent", "Power"]

        # Update on Live -> syncs to Paper
        await update_expense_item(
            goal_id=g["id"],
            item_id=item_a["id"],
            body=ExpenseItemUpdate(amount=1800.0, name="Mortgage"),
            db=db_session,
            current_user=user,
        )
        paper_items = (await db_session.execute(
            select(ExpenseItem).where(ExpenseItem.goal_id == paper_goal["id"]).order_by(ExpenseItem.id)
        )).scalars().all()
        assert paper_items[0].name == "Mortgage"
        assert paper_items[0].amount == pytest.approx(1800.0)

        # Reorder on Live -> syncs sort_order to Paper
        await reorder_expense_items(
            goal_id=g["id"],
            body=ExpenseReorderRequest(item_ids=[item_b["id"], item_a["id"]]),
            db=db_session,
            current_user=user,
        )
        paper_items = (await db_session.execute(
            select(ExpenseItem).where(ExpenseItem.goal_id == paper_goal["id"]).order_by(ExpenseItem.sort_order)
        )).scalars().all()
        assert [i.name for i in paper_items] == ["Power", "Mortgage"]

        # Delete on Paper -> syncs delete to Live and recalculates both target_values
        paper_mortgage = paper_items[1]
        await delete_expense_item(
            goal_id=paper_goal["id"],
            item_id=paper_mortgage.id,
            db=db_session,
            current_user=user,
        )
        live_after = await list_goals(account_id=live.id, db=db_session, current_user=user)
        paper_after = await list_goals(account_id=paper.id, db=db_session, current_user=user)
        assert live_after[0]["expense_item_count"] == 1
        assert live_after[0]["target_value"] == pytest.approx(150.0)
        assert paper_after[0]["target_value"] == pytest.approx(150.0)

    @pytest.mark.asyncio
    async def test_unlink_and_delete_clean_up_singleton_group(self, db_session):
        """Unlinking or deleting one of two linked goals leaves the remaining goal unlinked."""
        user, live, paper, _ = await _seed_user_accounts(db_session, "unlink_goal@example.com")
        g = await create_goal(
            body=GoalCreate(
                name="Linked", target_type="balance", target_currency="USD",
                target_value=5000.0, time_horizon_months=12,
                account_id=live.id, link_account_ids=[paper.id],
            ),
            db=db_session,
            current_user=user,
        )
        paper_goal = (await list_goals(account_id=paper.id, db=db_session, current_user=user))[0]

        res = await unlink_goal_endpoint(goal_id=g["id"], db=db_session, current_user=user)
        assert res["link_group_id"] is None
        assert res["linked_account_ids"] == []

        paper_after = await list_goals(account_id=paper.id, db=db_session, current_user=user)
        assert paper_after[0]["link_group_id"] is None

        # Re-link, then delete one -> sibling remains and singleton link_group_id cleared
        rel = await copy_goal_to_account(
            goal_id=g["id"],
            body=GoalCopyRequest(target_account_ids=[paper.id], link=True),
            db=db_session,
            current_user=user,
        )
        await delete_goal(goal_id=paper_goal["id"], db=db_session, current_user=user)
        await delete_goal(goal_id=rel["id"], db=db_session, current_user=user)
        live_final = await list_goals(account_id=live.id, db=db_session, current_user=user)
        assert live_final[0]["link_group_id"] is None


class TestLinkedSchedules:
    @pytest.mark.asyncio
    async def test_linked_goal_with_copied_vs_linked_schedule(self, db_session):
        """Schedules can be either copied independently or linked even when the goal is linked."""
        from app.routers.reports_crud_router import ScheduleUpdate

        user, live, paper, _ = await _seed_user_accounts(db_session, "link_sched@example.com")
        goal = await create_goal(
            body=GoalCreate(
                name="Freedom", target_type="balance", target_currency="USD",
                target_value=10000.0, time_horizon_months=12, account_id=live.id,
            ),
            db=db_session,
            current_user=user,
        )
        sched = await create_schedule(
            body=ScheduleCreate(
                name="Weekly Summary",
                schedule_type="weekly",
                schedule_days=[0],
                period_window="full_prior",
                account_id=live.id,
                recipients=[],
                goal_ids=[goal["id"]],
            ),
            db=db_session,
            current_user=user,
        )

        # Link goal AND link schedule
        res = await copy_goal_to_account(
            goal_id=goal["id"],
            body=GoalCopyRequest(
                target_account_ids=[paper.id],
                link=True,
                schedule_ids=[sched["id"]],
                link_schedules=True,
            ),
            db=db_session,
            current_user=user,
        )
        assert res["link_group_id"] is not None
        assert len(res["copied_schedules"]) == 1
        paper_sched = res["copied_schedules"][0]
        assert paper_sched["link_group_id"] is not None
        assert sorted(paper_sched["linked_account_ids"]) == sorted([live.id, paper.id])

        # Edit live schedule -> syncs to paper schedule
        await update_schedule(
            schedule_id=sched["id"],
            body=ScheduleUpdate(name="Weekly Synced Summary", is_enabled=False),
            db=db_session,
            current_user=user,
        )
        paper_scheds = await list_schedules(account_id=paper.id, db=db_session, current_user=user)
        assert paper_scheds[0]["name"] == "Weekly Synced Summary"
        assert paper_scheds[0]["is_enabled"] is False

        # Unlink schedule keeps goal linked while unlinking schedule
        unlinked = await unlink_schedule_endpoint(
            schedule_id=sched["id"], db=db_session, current_user=user,
        )
        assert unlinked["link_group_id"] is None
        live_goals = await list_goals(account_id=live.id, db=db_session, current_user=user)
        assert live_goals[0]["link_group_id"] is not None

    @pytest.mark.asyncio
    async def test_copy_schedule_to_account_directly(self, db_session):
        """Schedule copy/link endpoint copies or links an existing schedule and maps linked goals."""
        user, live, paper, _ = await _seed_user_accounts(db_session, "copy_sched_direct@example.com")
        goal = await create_goal(
            body=GoalCreate(
                name="Linked Goal", target_type="balance", target_currency="USD",
                target_value=5000.0, time_horizon_months=12,
                account_id=live.id, link_account_ids=[paper.id],
            ),
            db=db_session,
            current_user=user,
        )
        sched = await create_schedule(
            body=ScheduleCreate(
                name="Monthly", schedule_type="monthly", schedule_days=[1],
                period_window="full_prior", account_id=live.id, recipients=[],
                goal_ids=[goal["id"]],
            ),
            db=db_session,
            current_user=user,
        )

        copied = await copy_schedule_to_account(
            schedule_id=sched["id"],
            body=ScheduleCopyRequest(target_account_ids=[paper.id], link=False),
            db=db_session,
            current_user=user,
        )
        paper_goal = (await list_goals(account_id=paper.id, db=db_session, current_user=user))[0]
        assert copied["account_id"] == paper.id
        assert copied["link_group_id"] is None
        assert copied["goal_ids"] == [paper_goal["id"]]


class TestPerAccountBalanceAndDetach:
    @pytest.mark.asyncio
    async def test_balance_excluded_from_sync_but_copied_on_initial_clone(self, db_session):
        """savings_current_balance is per-account: initial clone copies it once, sync never does."""
        user, live, paper, _ = await _seed_user_accounts(db_session, "per_acct_bal@example.com")
        g = await create_goal(
            body=GoalCreate(
                name="Savings", target_type="expenses", target_currency="USD",
                target_value=1.0, expense_period="monthly", time_horizon_months=12,
                account_id=live.id, link_account_ids=[paper.id],
            ),
            db=db_session,
            current_user=user,
        )
        paper_goal = (await list_goals(account_id=paper.id, db=db_session, current_user=user))[0]

        item = await create_expense_item(
            goal_id=g["id"],
            body=ExpenseItemCreate(
                category="Buffer", name="Emergency Fund", amount=0.0, frequency="monthly",
                item_type="savings_target", savings_target_amount=1200.0,
                savings_target_date="2027-06-01", savings_current_balance=300.0,
            ),
            db=db_session,
            current_user=user,
        )
        assert item["savings_current_balance"] == pytest.approx(300.0)

        # Sibling created by sync keeps its own (default) balance, not the source value.
        paper_items = (await db_session.execute(
            select(ExpenseItem).where(ExpenseItem.goal_id == paper_goal["id"])
        )).scalars().all()
        assert len(paper_items) == 1
        assert (paper_items[0].savings_current_balance or 0.0) == pytest.approx(0.0)

        # Updating definition + balance on live syncs the definition but NOT the balance.
        await update_expense_item(
            goal_id=g["id"],
            item_id=item["id"],
            body=ExpenseItemUpdate(name="Rainy Day Fund", savings_current_balance=500.0),
            db=db_session,
            current_user=user,
        )
        await db_session.refresh(paper_items[0])
        assert paper_items[0].name == "Rainy Day Fund"
        assert (paper_items[0].savings_current_balance or 0.0) == pytest.approx(0.0)

        # Per-account independence: moving the sibling balance does not touch the source.
        await update_expense_item(
            goal_id=paper_goal["id"],
            item_id=paper_items[0].id,
            body=ExpenseItemUpdate(savings_current_balance=75.0),
            db=db_session,
            current_user=user,
        )
        live_items = (await db_session.execute(
            select(ExpenseItem).where(ExpenseItem.goal_id == g["id"])
        )).scalars().all()
        assert live_items[0].savings_current_balance == pytest.approx(500.0)

    @pytest.mark.asyncio
    async def test_delete_goal_detaches_only_and_clears_singleton(self, db_session):
        """Deleting one linked goal never deletes siblings; last one standing is unlinked."""
        user, live, paper, dex = await _seed_user_accounts(db_session, "detach_only@example.com")
        g = await create_goal(
            body=GoalCreate(
                name="Shared", target_type="balance", target_currency="USD",
                target_value=9000.0, time_horizon_months=12,
                account_id=live.id, link_account_ids=[paper.id, dex.id],
            ),
            db=db_session,
            current_user=user,
        )
        paper_goal = (await list_goals(account_id=paper.id, db=db_session, current_user=user))[0]

        await delete_goal(goal_id=g["id"], db=db_session, current_user=user)

        live_after = await list_goals(account_id=live.id, db=db_session, current_user=user)
        paper_after = await list_goals(account_id=paper.id, db=db_session, current_user=user)
        dex_after = await list_goals(account_id=dex.id, db=db_session, current_user=user)
        assert live_after == []
        assert len(paper_after) == 1
        assert len(dex_after) == 1
        assert paper_after[0]["link_group_id"] == dex_after[0]["link_group_id"]
        assert paper_after[0]["link_group_id"] is not None

        # Delete a second: the last sibling standing is unlinked (singleton cleanup).
        await delete_goal(goal_id=paper_goal["id"], db=db_session, current_user=user)
        dex_final = await list_goals(account_id=dex.id, db=db_session, current_user=user)
        assert len(dex_final) == 1
        assert dex_final[0]["link_group_id"] is None
        assert dex_final[0]["linked_account_ids"] == []

    @pytest.mark.asyncio
    async def test_link_to_account_endpoint_and_schedule_delete_detach(self, db_session):
        """link-to-account links in one call; deleting a linked schedule keeps its sibling."""
        user, live, paper, _ = await _seed_user_accounts(db_session, "link_endpoint@example.com")
        goal = await create_goal(
            body=GoalCreate(
                name="Freedom", target_type="balance", target_currency="USD",
                target_value=10000.0, time_horizon_months=12, account_id=live.id,
            ),
            db=db_session,
            current_user=user,
        )
        sched = await create_schedule(
            body=ScheduleCreate(
                name="Weekly Summary", schedule_type="weekly", schedule_days=[0],
                period_window="full_prior", account_id=live.id, recipients=[],
                goal_ids=[goal["id"]],
            ),
            db=db_session,
            current_user=user,
        )

        linked = await link_goal_to_account(
            goal_id=goal["id"], target_account_id=paper.id,
            body=GoalCopyRequest(schedule_ids=[sched["id"]], link_schedules=True),
            db=db_session, current_user=user,
        )
        assert linked["link_group_id"] is not None
        assert linked["account_id"] == paper.id
        assert len(linked["copied_schedules"]) == 1
        assert linked["copied_schedules"][0]["link_group_id"] is not None

        paper_scheds = await list_schedules(account_id=paper.id, db=db_session, current_user=user)
        await delete_schedule(schedule_id=paper_scheds[0]["id"], db=db_session, current_user=user)
        live_scheds = await list_schedules(account_id=live.id, db=db_session, current_user=user)
        assert len(live_scheds) == 1
        # Sibling schedule detached: singleton cleanup clears its group.
        assert live_scheds[0]["link_group_id"] is None
