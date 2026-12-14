"""Tests for report_link_service — linked goals, linked expense items, and linked schedules."""

from datetime import timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import Account, ExpenseItem, ReportGoal, ReportSchedule, User
from app.reports_routers._shared import (
    GoalCopyRequest,
    GoalCreate,
    GoalSyncRequest,
    GoalUpdate,
    ScheduleCopyRequest,
    ScheduleCreate,
    ScheduleSyncRequest,
)
from app.reports_routers.goals_router import (
    copy_goal_to_account,
    create_goal,
    delete_goal,
    link_goal_to_account,
    list_goals,
    sync_goal_to_linked,
    unlink_goal_endpoint,
    update_goal,
)
from app.reports_routers.schedules_router import (
    copy_schedule_to_account,
    create_schedule,
    delete_schedule,
    list_schedules,
    sync_schedule_to_linked,
    unlink_schedule_endpoint,
    update_schedule,
)
from app.services.reports.report_link_service import unlink_goal, unlink_schedule
from app.utils.timeutil import utcnow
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
    async def test_goal_edit_does_not_propagate_until_manual_sync(self, db_session):
        """Manual-only sync: editing a linked goal leaves siblings untouched until sync-to-linked."""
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

        # Dex is a live (non-paper) target: linking requires the risk acknowledgement.
        with pytest.raises(HTTPException) as exc_info:
            await copy_goal_to_account(
                goal_id=src_res["id"],
                body=GoalCopyRequest(target_account_ids=[paper.id, dex.id], link=True),
                db=db_session,
                current_user=user,
            )
        assert exc_info.value.status_code == 400

        copied = await copy_goal_to_account(
            goal_id=src_res["id"],
            body=GoalCopyRequest(
                target_account_ids=[paper.id, dex.id], link=True,
                acknowledge_live_risk=True,
            ),
            db=db_session,
            current_user=user,
        )

        assert copied["link_group_id"] is not None
        assert len(copied["copied_goals"]) == 2
        assert sorted(copied["linked_account_ids"]) == sorted([live.id, paper.id, dex.id])
        assert copied["in_sync"] is True

        # Edit on Paper Trading -> Live and DEX stay as they were, drift flagged.
        paper_goal_id = copied["copied_goals"][0]["id"]
        await update_goal(
            goal_id=paper_goal_id,
            body=GoalUpdate(name="Financial Independence", target_value=75000.0, time_horizon_months=36),
            db=db_session,
            current_user=user,
        )

        for acct_id in (live.id, dex.id):
            goals = await list_goals(account_id=acct_id, db=db_session, current_user=user)
            assert len(goals) == 1
            assert goals[0]["name"] == "Freedom"
            assert goals[0]["target_value"] == pytest.approx(50000.0)
            assert goals[0]["time_horizon_months"] == 24
            assert goals[0]["in_sync"] is False

        edited = (await list_goals(account_id=paper.id, db=db_session, current_user=user))[0]
        assert edited["name"] == "Financial Independence"
        assert edited["in_sync"] is False

        # Manual sync toward live accounts without ack is refused...
        with pytest.raises(HTTPException) as exc_sync:
            await sync_goal_to_linked(
                goal_id=paper_goal_id,
                body=GoalSyncRequest(),
                db=db_session,
                current_user=user,
            )
        assert exc_sync.value.status_code == 400

        # ...with ack the edit reaches every sibling.
        synced = await sync_goal_to_linked(
            goal_id=paper_goal_id,
            body=GoalSyncRequest(acknowledge_live_risk=True),
            db=db_session,
            current_user=user,
        )
        assert sorted(synced["synced_goal_ids"]) == sorted(
            [g["id"] for g in copied["copied_goals"] if g["id"] != paper_goal_id]
            + [src_res["id"]]
        )
        assert synced["in_sync"] is True

        for acct_id in (live.id, paper.id, dex.id):
            goals = await list_goals(account_id=acct_id, db=db_session, current_user=user)
            assert len(goals) == 1
            assert goals[0]["name"] == "Financial Independence"
            assert goals[0]["target_value"] == pytest.approx(75000.0)
            assert goals[0]["time_horizon_months"] == 36
            assert sorted(goals[0]["linked_account_ids"]) == sorted([live.id, paper.id, dex.id])
            assert goals[0]["in_sync"] is True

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
                acknowledge_live_risk=True,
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
    async def test_expense_changes_sync_only_through_manual_goal_sync(self, db_session):
        """Manual-only sync: add/update/reorder/delete stay local until sync-to-linked runs."""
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

        async def _paper_items(order="sort"):
            col = ExpenseItem.sort_order if order == "sort" else ExpenseItem.id
            return (await db_session.execute(
                select(ExpenseItem).where(ExpenseItem.goal_id == paper_goal["id"]).order_by(col)
            )).scalars().all()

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

        # Nothing propagates automatically; the sibling drifts.
        assert await _paper_items() == []
        assert (await list_goals(account_id=paper.id, db=db_session, current_user=user))[0]["in_sync"] is False

        # Manual sync carries the whole item set across (paper is paper: no ack needed).
        await sync_goal_to_linked(
            goal_id=g["id"], body=GoalSyncRequest(), db=db_session, current_user=user,
        )
        assert [i.name for i in await _paper_items()] == ["Rent", "Power"]
        assert (await list_goals(account_id=paper.id, db=db_session, current_user=user))[0]["in_sync"] is True

        # Update on Live stays local until the next manual sync.
        await update_expense_item(
            goal_id=g["id"],
            item_id=item_a["id"],
            body=ExpenseItemUpdate(amount=1800.0, name="Mortgage"),
            db=db_session,
            current_user=user,
        )
        assert (await _paper_items(order="id"))[0].name == "Rent"
        await sync_goal_to_linked(
            goal_id=g["id"], body=GoalSyncRequest(), db=db_session, current_user=user,
        )
        paper_items = await _paper_items(order="id")
        assert paper_items[0].name == "Mortgage"
        assert paper_items[0].amount == pytest.approx(1800.0)

        # Reorder on Live stays local until the next manual sync.
        await reorder_expense_items(
            goal_id=g["id"],
            body=ExpenseReorderRequest(item_ids=[item_b["id"], item_a["id"]]),
            db=db_session,
            current_user=user,
        )
        assert [i.name for i in await _paper_items()] == ["Mortgage", "Power"]
        await sync_goal_to_linked(
            goal_id=g["id"], body=GoalSyncRequest(), db=db_session, current_user=user,
        )
        assert [i.name for i in await _paper_items()] == ["Power", "Mortgage"]

        # Delete on Live stays local until the next manual sync, then the
        # sibling drops the item too and both target_values recalculate.
        live_items = (await db_session.execute(
            select(ExpenseItem).where(ExpenseItem.goal_id == g["id"]).order_by(ExpenseItem.sort_order)
        )).scalars().all()
        live_mortgage = [i for i in live_items if i.name == "Mortgage"][0]
        await delete_expense_item(
            goal_id=g["id"],
            item_id=live_mortgage.id,
            db=db_session,
            current_user=user,
        )
        assert len(await _paper_items()) == 2
        await sync_goal_to_linked(
            goal_id=g["id"], body=GoalSyncRequest(), db=db_session, current_user=user,
        )
        live_after = await list_goals(account_id=live.id, db=db_session, current_user=user)
        paper_after = await list_goals(account_id=paper.id, db=db_session, current_user=user)
        assert live_after[0]["expense_item_count"] == 1
        assert live_after[0]["target_value"] == pytest.approx(150.0)
        assert paper_after[0]["target_value"] == pytest.approx(150.0)
        assert paper_after[0]["in_sync"] is True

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


async def _raw_goal(db, user_id: int, name: str, group: str | None) -> ReportGoal:
    now = utcnow()
    goal = ReportGoal(
        user_id=user_id, name=name, target_type="expenses", target_currency="USD", target_value=10.0,
        time_horizon_months=12, start_date=now, target_date=now + timedelta(days=365),
        expense_period="monthly", link_group_id=group,
    )
    db.add(goal)
    await db.flush()
    db.add(ExpenseItem(
        goal_id=goal.id, user_id=user_id, category="Housing", name=f"Rent {name}", amount=5.0,
        frequency="monthly", link_group_id=group,
    ))
    await db.flush()
    return goal


async def _raw_schedule(db, user_id: int, name: str, group: str | None) -> ReportSchedule:
    schedule = ReportSchedule(user_id=user_id, name=name, periodicity="daily", link_group_id=group)
    db.add(schedule)
    await db.flush()
    return schedule


async def _item_groups(db, goal_id: int) -> list:
    res = await db.execute(select(ExpenseItem.link_group_id).where(ExpenseItem.goal_id == goal_id))
    return list(res.scalars().all())


class TestUnlinkOwnerScoping:
    """The singleton cleanup after an unlink counts and writes only the source row's owner's rows.

    Linked twins on an account the caller manages belong to the account owner, so a group can span
    owners. Another owner's row must never be detached by someone else's unlink, and must not stop
    the caller's own lone survivor from being detached.
    """

    @pytest.mark.asyncio
    async def test_goal_other_owners_lone_survivor_is_not_detached(self, db_session):
        mine, *_ = await _seed_user_accounts(db_session, "scope_goal_a@example.com")
        theirs, *_ = await _seed_user_accounts(db_session, "scope_goal_b@example.com")
        source = await _raw_goal(db_session, mine.id, "Mine", "g-xpair")
        other = await _raw_goal(db_session, theirs.id, "Theirs", "g-xpair")

        await unlink_goal(db_session, source)

        await db_session.refresh(source)
        await db_session.refresh(other)
        assert source.link_group_id is None
        assert await _item_groups(db_session, source.id) == [None]
        assert other.link_group_id == "g-xpair"
        assert await _item_groups(db_session, other.id) == ["g-xpair"]

    @pytest.mark.asyncio
    async def test_goal_other_owners_rows_do_not_count_as_siblings(self, db_session):
        mine, *_ = await _seed_user_accounts(db_session, "scope_goal_c@example.com")
        theirs, *_ = await _seed_user_accounts(db_session, "scope_goal_d@example.com")
        source = await _raw_goal(db_session, mine.id, "Mine 1", "g-xtrio")
        survivor = await _raw_goal(db_session, mine.id, "Mine 2", "g-xtrio")
        other = await _raw_goal(db_session, theirs.id, "Theirs", "g-xtrio")

        await unlink_goal(db_session, source)

        for goal in (source, survivor, other):
            await db_session.refresh(goal)
        assert survivor.link_group_id is None
        assert await _item_groups(db_session, survivor.id) == [None]
        assert other.link_group_id == "g-xtrio"
        assert await _item_groups(db_session, other.id) == ["g-xtrio"]

    @pytest.mark.asyncio
    async def test_schedule_other_owners_lone_survivor_is_not_detached(self, db_session):
        mine, *_ = await _seed_user_accounts(db_session, "scope_sched_a@example.com")
        theirs, *_ = await _seed_user_accounts(db_session, "scope_sched_b@example.com")
        source = await _raw_schedule(db_session, mine.id, "Mine", "s-xpair")
        other = await _raw_schedule(db_session, theirs.id, "Theirs", "s-xpair")

        await unlink_schedule(db_session, source)

        await db_session.refresh(source)
        await db_session.refresh(other)
        assert source.link_group_id is None
        assert other.link_group_id == "s-xpair"

    @pytest.mark.asyncio
    async def test_schedule_other_owners_rows_do_not_count_as_siblings(self, db_session):
        mine, *_ = await _seed_user_accounts(db_session, "scope_sched_c@example.com")
        theirs, *_ = await _seed_user_accounts(db_session, "scope_sched_d@example.com")
        source = await _raw_schedule(db_session, mine.id, "Mine 1", "s-xtrio")
        survivor = await _raw_schedule(db_session, mine.id, "Mine 2", "s-xtrio")
        other = await _raw_schedule(db_session, theirs.id, "Theirs", "s-xtrio")

        await unlink_schedule(db_session, source)

        for schedule in (source, survivor, other):
            await db_session.refresh(schedule)
        assert survivor.link_group_id is None
        assert other.link_group_id == "s-xtrio"


class TestLinkedSchedules:
    @pytest.mark.asyncio
    async def test_linked_goal_with_copied_vs_linked_schedule(self, db_session):
        """Schedules can be either copied independently or linked even when the goal is linked."""
        from app.reports_routers._shared import ScheduleUpdate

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

        # Edit live schedule -> paper schedule unchanged until manual sync
        await update_schedule(
            schedule_id=sched["id"],
            body=ScheduleUpdate(name="Weekly Synced Summary", is_enabled=False),
            db=db_session,
            current_user=user,
        )
        paper_scheds = await list_schedules(account_id=paper.id, db=db_session, current_user=user)
        assert paper_scheds[0]["name"] == "Weekly Summary"
        assert paper_scheds[0]["is_enabled"] is True
        assert paper_scheds[0]["in_sync"] is False

        # Manual sync pushes the edit across (paper target: no ack needed).
        synced = await sync_schedule_to_linked(
            schedule_id=sched["id"],
            body=ScheduleSyncRequest(),
            db=db_session,
            current_user=user,
        )
        assert synced["synced_schedule_ids"] == [paper_scheds[0]["id"]]
        assert synced["in_sync"] is True
        paper_scheds = await list_schedules(account_id=paper.id, db=db_session, current_user=user)
        assert paper_scheds[0]["name"] == "Weekly Synced Summary"
        assert paper_scheds[0]["is_enabled"] is False
        assert paper_scheds[0]["in_sync"] is True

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
                account_id=live.id,
            ),
            db=db_session,
            current_user=user,
        )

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

        # Initial link-clone copies the balance once...
        linked = await link_goal_to_account(
            goal_id=g["id"], target_account_id=paper.id,
            db=db_session, current_user=user,
        )
        assert linked["link_group_id"] is not None
        paper_goal = (await list_goals(account_id=paper.id, db=db_session, current_user=user))[0]
        paper_items = (await db_session.execute(
            select(ExpenseItem).where(ExpenseItem.goal_id == paper_goal["id"])
        )).scalars().all()
        assert len(paper_items) == 1
        assert paper_items[0].savings_current_balance == pytest.approx(300.0)

        # Updating definition + balance on live stays local; the next manual
        # sync carries the definition but NOT the balance (sibling keeps 300).
        await update_expense_item(
            goal_id=g["id"],
            item_id=item["id"],
            body=ExpenseItemUpdate(name="Rainy Day Fund", savings_current_balance=500.0),
            db=db_session,
            current_user=user,
        )
        await db_session.refresh(paper_items[0])
        assert paper_items[0].name == "Emergency Fund"
        await sync_goal_to_linked(
            goal_id=g["id"], body=GoalSyncRequest(), db=db_session, current_user=user,
        )
        await db_session.refresh(paper_items[0])
        assert paper_items[0].name == "Rainy Day Fund"
        assert paper_items[0].savings_current_balance == pytest.approx(300.0)

        # Per-account independence: moving the sibling balance does not touch
        # the source, and a later sync still leaves it alone.
        await update_expense_item(
            goal_id=paper_goal["id"],
            item_id=paper_items[0].id,
            body=ExpenseItemUpdate(savings_current_balance=75.0),
            db=db_session,
            current_user=user,
        )
        await sync_goal_to_linked(
            goal_id=g["id"], body=GoalSyncRequest(), db=db_session, current_user=user,
        )
        await db_session.refresh(paper_items[0])
        assert paper_items[0].savings_current_balance == pytest.approx(75.0)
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
                acknowledge_live_risk=True,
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


@pytest.fixture
async def prod_session(async_engine):
    """A session configured like production (database.py: autoflush=False), unlike ``db_session``."""
    factory = async_sessionmaker(
        async_engine, class_=AsyncSession, expire_on_commit=False, autoflush=False,
    )
    async with factory() as session:
        yield session
        await session.rollback()


async def _linked_goal(db, user, account, group, name, items, target_type="expenses", target_value=1.0):
    now = utcnow()
    goal = ReportGoal(
        user_id=user.id, account_id=account.id, name=name, target_type=target_type,
        target_currency="USD", target_value=target_value, time_horizon_months=12, start_date=now,
        target_date=now + timedelta(days=365), expense_period="monthly", link_group_id=group,
    )
    db.add(goal)
    await db.flush()
    for item_name, amount, item_group in items:
        db.add(ExpenseItem(
            goal_id=goal.id, user_id=user.id, category="Housing", name=item_name, amount=amount,
            frequency="monthly", link_group_id=item_group, is_active=True,
        ))
    await db.flush()
    return goal


async def _stored_target(db, goal_id):
    return (await db.execute(select(ReportGoal.target_value).where(ReportGoal.id == goal_id))).scalar_one()


class TestGoalSyncDerivedTarget:
    """sync_linked_goal_items derives the sibling's target_value from the sibling's FINAL items.

    The production session runs autoflush=False, so the recalculation has to flush the item writes
    first; it used to read the database as it was before them (created items missed, deleted
    items still counted). It must also leave a non-expenses sibling's own target alone.
    """

    @pytest.mark.asyncio
    async def test_target_reflects_created_and_deleted_items(self, prod_session):
        db = prod_session
        user, live, paper, _ = await _seed_user_accounts(db, "derived_target@example.com")
        source = await _linked_goal(
            db, user, live, "grp", "Source", [("Rent", 100.0, "rent"), ("Power", 50.0, "power")],
        )
        sibling = await _linked_goal(
            db, user, paper, "grp", "Sibling", [("Rent", 70.0, "rent"), ("Gone", 500.0, "gone")],
        )
        await db.commit()

        await sync_goal_to_linked(goal_id=source.id, body=GoalSyncRequest(), db=db, current_user=user)

        names = (await db.execute(
            select(ExpenseItem.name).where(ExpenseItem.goal_id == sibling.id).order_by(ExpenseItem.name)
        )).scalars().all()
        assert names == ["Power", "Rent"]
        # Rent 100 + Power 50 (not 600: Gone still counted, Power missed).
        assert await _stored_target(db, sibling.id) == pytest.approx(150.0)

    @pytest.mark.asyncio
    async def test_items_scope_leaves_a_balance_siblings_target_alone(self, prod_session):
        db = prod_session
        user, live, paper, _ = await _seed_user_accounts(db, "balance_sibling@example.com")
        source = await _linked_goal(db, user, live, "grp", "Source", [("Rent", 100.0, "rent")])
        sibling = await _linked_goal(
            db, user, paper, "grp", "Balance sibling", [], target_type="balance", target_value=5000.0,
        )
        await db.commit()

        await sync_goal_to_linked(
            goal_id=source.id, body=GoalSyncRequest(scope="items"), db=db, current_user=user,
        )

        items = (await db.execute(select(ExpenseItem.name).where(ExpenseItem.goal_id == sibling.id))).scalars().all()
        assert items == ["Rent"]
        assert await _stored_target(db, sibling.id) == 5000.0
