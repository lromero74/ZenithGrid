"""Read-only sync-preview for linked goals and schedules: what would a manual sync change?"""

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.models import Account, ExpenseItem, ReportGoal, ReportScheduleGoal, User
from app.reports_routers._shared import (
    GoalCopyRequest,
    GoalCreate,
    GoalSyncRequest,
    GoalUpdate,
    ScheduleCreate,
    ScheduleSyncRequest,
)
from app.reports_routers.goals_router import (
    copy_goal_to_account,
    create_goal,
    list_goals,
    sync_goal_to_linked,
    update_goal,
)
from app.reports_routers.schedules_router import (
    create_schedule,
    sync_schedule_to_linked,
)
from app.routers.reports_generation_router import ExpenseItemCreate, create_expense_item
from app.services.reports.report_link_service import goal_sync_diff, schedule_sync_diff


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
    """Two linked expenses-type goals (live source + paper sibling), no items yet."""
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


async def _snapshot_goal_state(db_session, goal_ids):
    """Comparable (fields, items) snapshot used to prove preview performs no writes."""
    snap = {}
    for gid in goal_ids:
        goal = await db_session.get(ReportGoal, gid)
        items = await _goal_items(db_session, gid)
        snap[gid] = (
            (goal.name, goal.target_value, goal.time_horizon_months, goal.link_group_id),
            tuple(
                (i.name, i.category, i.amount, i.frequency, i.link_group_id,
                 i.savings_current_balance)
                for i in items
            ),
        )
    return snap


class TestGoalSyncDiffHelper:
    @pytest.mark.asyncio
    async def test_drifted_pair_names_field_and_item_changes(self, db_session):
        user, live, paper, src, sib = await _linked_expense_goals(
            db_session, "gdiff_drift@example.com")
        await create_expense_item(
            goal_id=src["id"],
            body=ExpenseItemCreate(category="Housing", name="Rent", amount=1500.0,
                                   frequency="monthly"),
            db=db_session, current_user=user,
        )
        await update_goal(
            goal_id=src["id"], body=GoalUpdate(name="New Name", target_value=99.0),
            db=db_session, current_user=user,
        )
        source = await db_session.get(ReportGoal, src["id"])
        sibling = await db_session.get(ReportGoal, sib["id"])
        diff = goal_sync_diff(
            source, await _goal_items(db_session, src["id"]),
            sibling, await _goal_items(db_session, sib["id"]),
        )
        assert diff["in_sync"] is False
        # target_value is derived for expenses goals (recalculated from items),
        # so even an explicitly stored 99.0 must not count as drift.
        assert {d["field"] for d in diff["field_diffs"]} >= {"name"}
        assert "target_value" not in {d["field"] for d in diff["field_diffs"]}
        assert [i["name"] for i in diff["added_items"]] == ["Rent"]
        assert diff["removed_items"] == [] and diff["changed_items"] == []

    @pytest.mark.asyncio
    async def test_identical_pair_in_sync_empty(self, db_session):
        _, _, _, src, sib = await _linked_expense_goals(db_session, "gdiff_same@example.com")
        source = await db_session.get(ReportGoal, src["id"])
        sibling = await db_session.get(ReportGoal, sib["id"])
        diff = goal_sync_diff(
            source, await _goal_items(db_session, src["id"]),
            sibling, await _goal_items(db_session, sib["id"]),
        )
        assert diff == {"in_sync": True, "field_diffs": [], "added_items": [],
                        "removed_items": [], "changed_items": [],
                        "sibling_account_id": sibling.account_id,
                        "sibling_account_name": f"Account {sibling.account_id}"}

    @pytest.mark.asyncio
    async def test_changed_and_removed_items(self, db_session):
        user, _, _, src, sib = await _linked_expense_goals(db_session, "gdiff_chg@example.com")
        await create_expense_item(
            goal_id=src["id"],
            body=ExpenseItemCreate(category="Housing", name="Rent", amount=1500.0,
                                   frequency="monthly"),
            db=db_session, current_user=user,
        )
        await sync_goal_to_linked(
            goal_id=src["id"], body=GoalSyncRequest(), db=db_session, current_user=user,
        )
        # Drift the sibling side: change amount, drop nothing, add a local-only item.
        sib_items = await _goal_items(db_session, sib["id"])
        assert len(sib_items) == 1
        sib_items[0].amount = 999.0
        await db_session.flush()
        source = await db_session.get(ReportGoal, src["id"])
        sibling = await db_session.get(ReportGoal, sib["id"])
        diff = goal_sync_diff(
            source, await _goal_items(db_session, src["id"]),
            sibling, await _goal_items(db_session, sib["id"]),
        )
        assert diff["in_sync"] is False
        assert diff["field_diffs"] == []
        assert diff["added_items"] == [] and diff["removed_items"] == []
        assert diff["changed_items"] == [{"name": "Rent", "changed_fields": ["amount"]}]

    @pytest.mark.asyncio
    async def test_scope_definition_hides_items(self, db_session):
        user, _, _, src, sib = await _linked_expense_goals(db_session, "gdiff_scope@example.com")
        await create_expense_item(
            goal_id=src["id"],
            body=ExpenseItemCreate(category="Housing", name="Rent", amount=1500.0,
                                   frequency="monthly"),
            db=db_session, current_user=user,
        )
        await update_goal(
            goal_id=src["id"], body=GoalUpdate(name="Drifted"),
            db=db_session, current_user=user,
        )
        source = await db_session.get(ReportGoal, src["id"])
        sibling = await db_session.get(ReportGoal, sib["id"])
        src_items = await _goal_items(db_session, src["id"])
        sib_items = await _goal_items(db_session, sib["id"])
        defn = goal_sync_diff(source, src_items, sibling, sib_items, scope="definition")
        # name edited directly; the expense recalc also moved target_value on the
        # source, but that derived value must not count as drift.
        assert {"name"} <= {d["field"] for d in defn["field_diffs"]}
        assert "target_value" not in {d["field"] for d in defn["field_diffs"]}
        assert defn["added_items"] == [] and defn["changed_items"] == []
        items = goal_sync_diff(source, src_items, sibling, sib_items, scope="items")
        assert items["field_diffs"] == []
        assert [i["name"] for i in items["added_items"]] == ["Rent"]


class TestGoalSyncPreviewEndpoint:
    @pytest.mark.asyncio
    async def test_preview_names_delta_and_leaves_db_untouched(self, db_session):
        from app.reports_routers.goals_router import goal_sync_preview

        user, _, _, src, sib = await _linked_expense_goals(db_session, "gprev_drift@example.com")
        await create_expense_item(
            goal_id=src["id"],
            body=ExpenseItemCreate(category="Housing", name="Rent", amount=1500.0,
                                   frequency="monthly"),
            db=db_session, current_user=user,
        )
        await update_goal(
            goal_id=src["id"], body=GoalUpdate(name="Drifted"),
            db=db_session, current_user=user,
        )
        before = await _snapshot_goal_state(db_session, [src["id"], sib["id"]])
        preview = await goal_sync_preview(
            goal_id=src["id"], target_goal_id=sib["id"], scope="all",
            db=db_session, current_user=user,
        )
        entry = preview[sib["id"]]
        assert entry["in_sync"] is False
        assert {"name"} <= {d["field"] for d in entry["field_diffs"]}
        assert "target_value" not in {d["field"] for d in entry["field_diffs"]}
        assert [i["name"] for i in entry["added_items"]] == ["Rent"]
        # Read-only: no field, item, balance, or link-group change from previewing.
        assert await _snapshot_goal_state(db_session, [src["id"], sib["id"]]) == before

    @pytest.mark.asyncio
    async def test_preview_identical_reports_in_sync(self, db_session):
        from app.reports_routers.goals_router import goal_sync_preview

        user, _, paper, src, sib = await _linked_expense_goals(db_session, "gprev_same@example.com")
        preview = await goal_sync_preview(
            goal_id=src["id"], target_goal_id=None, scope="all",
            db=db_session, current_user=user,
        )
        assert preview == {sib["id"]: {"in_sync": True, "field_diffs": [],
                                       "added_items": [], "removed_items": [],
                                       "changed_items": [],
                                       "sibling_account_id": paper.id,
                                       "sibling_account_name": "Paper Trading"}}

    @pytest.mark.asyncio
    async def test_preview_unknown_target_404(self, db_session):
        from app.reports_routers.goals_router import goal_sync_preview

        user, _, _, src, _ = await _linked_expense_goals(db_session, "gprev_404@example.com")
        with pytest.raises(HTTPException) as exc:
            await goal_sync_preview(
                goal_id=src["id"], target_goal_id=999999, db=db_session, current_user=user,
            )
        assert exc.value.status_code == 404

    @pytest.mark.asyncio
    async def test_preview_ungrouped_source_400(self, db_session):
        from app.reports_routers.goals_router import goal_sync_preview

        user, live, _ = await _seed_user_accounts(db_session, "gprev_400@example.com")
        solo = await create_goal(
            body=GoalCreate(name="Solo", target_type="balance", target_currency="USD",
                            target_value=10.0, time_horizon_months=12, account_id=live.id),
            db=db_session, current_user=user,
        )
        with pytest.raises(HTTPException) as exc:
            await goal_sync_preview(
                goal_id=solo["id"], target_goal_id=None, scope="all",
                db=db_session, current_user=user)
        assert exc.value.status_code == 400

    @pytest.mark.asyncio
    async def test_preview_default_covers_all_siblings(self, db_session):
        from app.reports_routers.goals_router import goal_sync_preview

        user, live, paper = await _seed_user_accounts(db_session, "gprev_all@example.com")
        dex = Account(user_id=user.id, name="Dex", type="dex", is_active=True)
        db_session.add(dex)
        await db_session.flush()
        src = await create_goal(
            body=GoalCreate(name="G", target_type="balance", target_currency="USD",
                            target_value=10.0, time_horizon_months=12,
                            account_id=live.id),
            db=db_session, current_user=user,
        )
        await copy_goal_to_account(
            goal_id=src["id"],
            body=GoalCopyRequest(target_account_ids=[paper.id, dex.id], link=True,
                                 acknowledge_live_risk=True),
            db=db_session, current_user=user,
        )
        goals = []
        for acct_id in (live.id, paper.id, dex.id):
            goals.extend(
                await list_goals(account_id=acct_id, db=db_session, current_user=user)
            )
        sib_ids = sorted(g["id"] for g in goals if g["id"] != src["id"])
        assert len(sib_ids) == 2
        preview = await goal_sync_preview(
            goal_id=src["id"], target_goal_id=None, scope="all",
            db=db_session, current_user=user,
        )
        assert sorted(preview.keys()) == sib_ids
        assert all(v["in_sync"] for v in preview.values())


class TestGoalSyncScope:
    @pytest.mark.asyncio
    async def test_definition_sync_leaves_items_untouched(self, db_session):
        user, _, _, src, sib = await _linked_expense_goals(db_session, "gscope_def@example.com")
        await create_expense_item(
            goal_id=src["id"],
            body=ExpenseItemCreate(category="Housing", name="Rent", amount=1500.0,
                                   frequency="monthly"),
            db=db_session, current_user=user,
        )
        await update_goal(
            goal_id=src["id"], body=GoalUpdate(name="Drifted"),
            db=db_session, current_user=user,
        )
        result = await sync_goal_to_linked(
            goal_id=src["id"], body=GoalSyncRequest(scope="definition"),
            db=db_session, current_user=user,
        )
        assert result["synced_goal_ids"] == [sib["id"]]
        after = await db_session.get(ReportGoal, sib["id"])
        assert after.name == "Drifted"
        assert await _goal_items(db_session, sib["id"]) == []

    @pytest.mark.asyncio
    async def test_items_sync_leaves_fields_untouched(self, db_session):
        user, _, _, src, sib = await _linked_expense_goals(db_session, "gscope_items@example.com")
        await create_expense_item(
            goal_id=src["id"],
            body=ExpenseItemCreate(category="Housing", name="Rent", amount=1500.0,
                                   frequency="monthly"),
            db=db_session, current_user=user,
        )
        await update_goal(
            goal_id=src["id"], body=GoalUpdate(name="Drifted"),
            db=db_session, current_user=user,
        )
        await sync_goal_to_linked(
            goal_id=src["id"], body=GoalSyncRequest(scope="items"),
            db=db_session, current_user=user,
        )
        after = await db_session.get(ReportGoal, sib["id"])
        assert after.name != "Drifted"
        assert [i.name for i in await _goal_items(db_session, sib["id"])] == ["Rent"]

    @pytest.mark.asyncio
    async def test_default_scope_preserves_whole_config_behavior(self, db_session):
        user, _, _, src, sib = await _linked_expense_goals(db_session, "gscope_all@example.com")
        await create_expense_item(
            goal_id=src["id"],
            body=ExpenseItemCreate(category="Housing", name="Rent", amount=1500.0,
                                   frequency="monthly"),
            db=db_session, current_user=user,
        )
        await update_goal(
            goal_id=src["id"], body=GoalUpdate(name="Drifted"),
            db=db_session, current_user=user,
        )
        await sync_goal_to_linked(
            goal_id=src["id"], body=GoalSyncRequest(), db=db_session, current_user=user,
        )
        after = await db_session.get(ReportGoal, sib["id"])
        assert after.name == "Drifted"
        assert [i.name for i in await _goal_items(db_session, sib["id"])] == ["Rent"]


class TestScheduleSyncPreview:
    @pytest.mark.asyncio
    async def test_schedule_diff_names_field_and_goal_link_changes(self, db_session):
        user, live, paper = await _seed_user_accounts(db_session, "sdiff_drift@example.com")
        goal = await create_goal(
            body=GoalCreate(name="Linked Goal", target_type="balance", target_currency="USD",
                            target_value=5000.0, time_horizon_months=12,
                            account_id=live.id),
            db=db_session, current_user=user,
        )
        sched = await create_schedule(
            body=ScheduleCreate(name="Monthly", schedule_type="monthly", schedule_days=[1],
                                period_window="full_prior", account_id=live.id,
                                recipients=[], goal_ids=[goal["id"]]),
            db=db_session, current_user=user,
        )
        copied = await copy_goal_to_account(
            goal_id=goal["id"],
            body=GoalCopyRequest(target_account_ids=[paper.id], link=True,
                                 schedule_ids=[sched["id"]], link_schedules=True),
            db=db_session, current_user=user,
        )
        live_sched_id = sched["id"]
        paper_sched_id = copied["copied_schedules"][0]["id"]
        # Drift: rename live schedule + link an extra live-only goal to it.
        from app.reports_routers.schedules_router import schedule_sync_preview

        extra = await create_goal(
            body=GoalCreate(name="Extra Goal", target_type="balance", target_currency="USD",
                            target_value=1.0, time_horizon_months=12, account_id=live.id,
                            link_account_ids=[paper.id]),
            db=db_session, current_user=user,
        )
        db_session.add(ReportScheduleGoal(schedule_id=live_sched_id, goal_id=extra["id"]))
        await db_session.flush()
        from app.models import ReportSchedule

        live_sched = await db_session.get(ReportSchedule, live_sched_id)
        live_sched.name = "Monthly Renamed"
        await db_session.flush()

        preview = await schedule_sync_preview(
            schedule_id=live_sched_id, target_schedule_id=paper_sched_id,
            scope="all", db=db_session, current_user=user,
        )
        entry = preview[paper_sched_id]
        assert entry["in_sync"] is False
        assert [d["field"] for d in entry["field_diffs"]] == ["name"]
        assert entry["added_goal_links"] == ["Extra Goal"]
        assert entry["removed_goal_links"] == []

    @pytest.mark.asyncio
    async def test_schedule_preview_identical_unknown_ungrouped(self, db_session):
        from app.models import ReportSchedule
        from app.reports_routers.schedules_router import schedule_sync_preview

        user, live, paper = await _seed_user_accounts(db_session, "sprev_misc@example.com")
        goal = await create_goal(
            body=GoalCreate(name="G", target_type="balance", target_currency="USD",
                            target_value=5.0, time_horizon_months=12,
                            account_id=live.id),
            db=db_session, current_user=user,
        )
        sched = await create_schedule(
            body=ScheduleCreate(name="Weekly", schedule_type="weekly", schedule_days=[0],
                                period_window="full_prior", account_id=live.id, recipients=[],
                                goal_ids=[goal["id"]]),
            db=db_session, current_user=user,
        )
        # Ungrouped source -> 400.
        with pytest.raises(HTTPException) as exc400:
            await schedule_sync_preview(schedule_id=sched["id"], target_schedule_id=None,
                                        scope="all", db=db_session, current_user=user)
        assert exc400.value.status_code == 400

        linked = await copy_goal_to_account(
            goal_id=goal["id"],
            body=GoalCopyRequest(target_account_ids=[paper.id], link=True,
                                 schedule_ids=[sched["id"]], link_schedules=True),
            db=db_session, current_user=user,
        )
        paper_sched_id = linked["copied_schedules"][0]["id"]
        preview = await schedule_sync_preview(
            schedule_id=sched["id"], target_schedule_id=None, scope="all",
            db=db_session, current_user=user)
        assert preview[paper_sched_id]["in_sync"] is True
        assert preview[paper_sched_id]["field_diffs"] == []
        assert preview[paper_sched_id]["added_goal_links"] == []
        with pytest.raises(HTTPException) as exc404:
            await schedule_sync_preview(
                schedule_id=sched["id"], target_schedule_id=999999,
                db=db_session, current_user=user)
        assert exc404.value.status_code == 404
        # Preview assigned no link groups and changed no names.
        reloaded = await db_session.get(ReportSchedule, sched["id"])
        assert reloaded.name == "Weekly"

    @pytest.mark.asyncio
    async def test_schedule_scope_splits_definition_and_links(self, db_session):
        from app.reports_routers.schedules_router import schedule_sync_preview

        user, live, paper = await _seed_user_accounts(db_session, "sscope@example.com")
        goal = await create_goal(
            body=GoalCreate(name="G", target_type="balance", target_currency="USD",
                            target_value=5.0, time_horizon_months=12,
                            account_id=live.id),
            db=db_session, current_user=user,
        )
        sched = await create_schedule(
            body=ScheduleCreate(name="Monthly", schedule_type="monthly", schedule_days=[1],
                                period_window="full_prior", account_id=live.id, recipients=[],
                                goal_ids=[goal["id"]]),
            db=db_session, current_user=user,
        )
        linked = await copy_goal_to_account(
            goal_id=goal["id"],
            body=GoalCopyRequest(target_account_ids=[paper.id], link=True,
                                 schedule_ids=[sched["id"]], link_schedules=True),
            db=db_session, current_user=user,
        )
        paper_sched_id = linked["copied_schedules"][0]["id"]
        from app.models import ReportSchedule

        live_sched = await db_session.get(ReportSchedule, sched["id"])
        live_sched.name = "Renamed"
        extra = await create_goal(
            body=GoalCreate(name="Extra", target_type="balance", target_currency="USD",
                            target_value=1.0, time_horizon_months=12, account_id=live.id,
                            link_account_ids=[paper.id]),
            db=db_session, current_user=user,
        )
        db_session.add(ReportScheduleGoal(schedule_id=sched["id"], goal_id=extra["id"]))
        await db_session.flush()

        defn = await schedule_sync_preview(
            schedule_id=sched["id"], target_schedule_id=None, scope="definition",
            db=db_session, current_user=user)
        assert [d["field"] for d in defn[paper_sched_id]["field_diffs"]] == ["name"]
        assert defn[paper_sched_id]["added_goal_links"] == []

        items = await schedule_sync_preview(
            schedule_id=sched["id"], target_schedule_id=None, scope="items",
            db=db_session, current_user=user)
        assert items[paper_sched_id]["field_diffs"] == []
        assert items[paper_sched_id]["added_goal_links"] == ["Extra"]

        # Sync honors the same split.
        await sync_schedule_to_linked(
            schedule_id=sched["id"], body=ScheduleSyncRequest(scope="definition"),
            db=db_session, current_user=user,
        )
        from app.models import ReportSchedule as RS

        after = await db_session.get(RS, paper_sched_id)
        assert after.name == "Renamed"
        links = (await db_session.execute(
            select(ReportScheduleGoal).where(ReportScheduleGoal.schedule_id == paper_sched_id)
        )).scalars().all()
        assert len(links) == 1  # extra goal link NOT carried by definition-only sync
        await sync_schedule_to_linked(
            schedule_id=sched["id"], body=ScheduleSyncRequest(scope="items"),
            db=db_session, current_user=user,
        )
        links = (await db_session.execute(
            select(ReportScheduleGoal).where(ReportScheduleGoal.schedule_id == paper_sched_id)
        )).scalars().all()
        assert len(links) == 2
        assert (await db_session.get(RS, paper_sched_id)).name == "Renamed"

    @pytest.mark.asyncio
    async def test_schedule_diff_helper_pure(self, db_session):
        user, live, _ = await _seed_user_accounts(db_session, "sdiff_pure@example.com")
        sched = await create_schedule(
            body=ScheduleCreate(name="A", schedule_type="weekly", schedule_days=[0],
                                period_window="full_prior", account_id=live.id, recipients=[]),
            db=db_session, current_user=user,
        )
        from app.models import ReportSchedule

        a = await db_session.get(ReportSchedule, sched["id"])
        diff = schedule_sync_diff(a, a, [("grp1", "Goal One")], [("grp1", "Goal One")])
        assert diff["in_sync"] is True
        diff = schedule_sync_diff(a, a, [("grp1", "Goal One"), ("g2", "Extra")],
                                  [("grp1", "Goal One")])
        assert diff["in_sync"] is False
        assert diff["added_goal_links"] == ["Extra"]
        assert diff["removed_goal_links"] == []


class TestSyncPreviewSiblingIdentity:
    @pytest.mark.asyncio
    async def test_goal_preview_entry_carries_sibling_identity(self, db_session):
        from app.reports_routers.goals_router import goal_sync_preview

        user, _, paper, src, sib = await _linked_expense_goals(db_session, "gprev_sib@example.com")
        preview = await goal_sync_preview(
            goal_id=src["id"], target_goal_id=sib["id"], scope="all",
            db=db_session, current_user=user,
        )
        entry = preview[sib["id"]]
        assert entry["sibling_account_id"] == paper.id
        assert entry["sibling_account_name"] == "Paper Trading"

    @pytest.mark.asyncio
    async def test_goal_diff_without_name_falls_back_to_account_label(self, db_session):
        _, _, _, src, sib = await _linked_expense_goals(db_session, "gdiff_sib@example.com")
        source = await db_session.get(ReportGoal, src["id"])
        sibling = await db_session.get(ReportGoal, sib["id"])
        diff = goal_sync_diff(
            source, await _goal_items(db_session, src["id"]),
            sibling, await _goal_items(db_session, sib["id"]),
        )
        assert diff["sibling_account_id"] == sibling.account_id
        assert diff["sibling_account_name"] == f"Account {sibling.account_id}"

    @pytest.mark.asyncio
    async def test_schedule_preview_entry_carries_sibling_identity(self, db_session):
        from app.reports_routers.schedules_router import schedule_sync_preview

        user, live, paper = await _seed_user_accounts(db_session, "sprev_sib@example.com")
        goal = await create_goal(
            body=GoalCreate(name="G", target_type="balance", target_currency="USD",
                            target_value=5.0, time_horizon_months=12,
                            account_id=live.id),
            db=db_session, current_user=user,
        )
        sched = await create_schedule(
            body=ScheduleCreate(name="Weekly", schedule_type="weekly", schedule_days=[0],
                                period_window="full_prior", account_id=live.id, recipients=[],
                                goal_ids=[goal["id"]]),
            db=db_session, current_user=user,
        )
        linked = await copy_goal_to_account(
            goal_id=goal["id"],
            body=GoalCopyRequest(target_account_ids=[paper.id], link=True,
                                 schedule_ids=[sched["id"]], link_schedules=True),
            db=db_session, current_user=user,
        )
        paper_sched_id = linked["copied_schedules"][0]["id"]
        preview = await schedule_sync_preview(
            schedule_id=sched["id"], target_schedule_id=paper_sched_id, scope="all",
            db=db_session, current_user=user)
        entry = preview[paper_sched_id]
        assert entry["sibling_account_id"] == paper.id
        assert entry["sibling_account_name"] == "Paper Trading"

    @pytest.mark.asyncio
    async def test_schedule_diff_without_name_falls_back_to_account_label(self, db_session):
        from app.models import ReportSchedule

        user, live, _ = await _seed_user_accounts(db_session, "sdiff_sib@example.com")
        sched = await create_schedule(
            body=ScheduleCreate(name="A", schedule_type="weekly", schedule_days=[0],
                                period_window="full_prior", account_id=live.id, recipients=[]),
            db=db_session, current_user=user,
        )
        sched_row = await db_session.get(ReportSchedule, sched["id"])
        diff = schedule_sync_diff(sched_row, sched_row)
        assert diff["sibling_account_id"] == live.id
        assert diff["sibling_account_name"] == f"Account {live.id}"


class TestSyncPreviewSiblingAccess:
    """Preview siblings are read-scoped rows, not group-membership rows."""

    @pytest.mark.asyncio
    async def test_schedule_preview_excludes_sibling_on_inaccessible_account(
        self, db_session
    ):
        from app.models import ReportSchedule
        from app.models.sharing import AccountMembership
        from app.reports_routers.schedules_router import schedule_sync_preview

        owner, live, paper = await _seed_user_accounts(db_session, "sprev_mgr@example.com")
        paper3 = Account(user_id=owner.id, name="Paper3", type="cex", exchange="paper",
                         is_paper_trading=True, is_active=True)
        db_session.add(paper3)
        await db_session.flush()
        goal = await create_goal(
            body=GoalCreate(name="G", target_type="balance", target_currency="USD",
                            target_value=5.0, time_horizon_months=12,
                            account_id=live.id),
            db=db_session, current_user=owner,
        )
        sched = await create_schedule(
            body=ScheduleCreate(name="Weekly", schedule_type="weekly", schedule_days=[0],
                                period_window="full_prior", account_id=live.id, recipients=[],
                                goal_ids=[goal["id"]]),
            db=db_session, current_user=owner,
        )
        await copy_goal_to_account(
            goal_id=goal["id"],
            body=GoalCopyRequest(target_account_ids=[paper.id, paper3.id], link=True,
                                 schedule_ids=[sched["id"]], link_schedules=True),
            db=db_session, current_user=owner,
        )
        # copied_schedules reports only the first target's schedules; the
        # second target's clone is found by group + account.
        src_row = await db_session.get(ReportSchedule, sched["id"])
        sib_res = await db_session.execute(
            select(ReportSchedule.id).where(
                ReportSchedule.link_group_id == src_row.link_group_id,
                ReportSchedule.account_id == paper3.id,
            )
        )
        paper3_sched_id = sib_res.scalar_one()
        hidden_res = await db_session.execute(
            select(ReportSchedule.id).where(
                ReportSchedule.link_group_id == src_row.link_group_id,
                ReportSchedule.account_id == paper.id,
            )
        )
        hidden_sched_id = hidden_res.scalar_one()

        obs = User(email="sprev_mgr2@example.com", hashed_password="x", is_active=True)
        db_session.add(obs)
        await db_session.flush()
        db_session.add_all([
            AccountMembership(
                account_id=live.id, user_id=obs.id, role="observer", expires_at=None,
            ),
            AccountMembership(
                account_id=paper3.id, user_id=obs.id, role="observer", expires_at=None,
            ),
        ])
        await db_session.flush()

        # The observer reads the live source fine and sees the granted
        # Paper3 sibling, but the Paper sibling sits on an account they
        # cannot read: preview must name the former and neither the row
        # nor identifying metadata of the latter.
        preview = await schedule_sync_preview(
            schedule_id=sched["id"], target_schedule_id=None, scope="all",
            db=db_session, current_user=obs,
        )
        assert set(preview) == {paper3_sched_id}
        assert preview[paper3_sched_id]["sibling_account_name"] == "Paper3"
        with pytest.raises(HTTPException) as exc:
            await schedule_sync_preview(
                schedule_id=sched["id"], target_schedule_id=hidden_sched_id,
                db=db_session, current_user=obs,
            )
        assert exc.value.status_code == 404

    @pytest.mark.asyncio
    async def test_goal_preview_excludes_foreign_user_goal_in_mixed_group(
        self, db_session
    ):
        """A legacy mixed-user link group must not leak across users.

        Link-target validation now blocks cross-user groups, but a group
        created before that check (or written directly) shares one
        link_group_id across two owners: preview by one owner must not
        name the other's goal.
        """
        from app.reports_routers.goals_router import goal_sync_preview

        user, live, paper = await _seed_user_accounts(db_session, "gprev_mix@example.com")
        src = await create_goal(
            body=GoalCreate(name="Mine", target_type="balance", target_currency="USD",
                            target_value=5.0, time_horizon_months=12,
                            account_id=live.id, link_account_ids=[paper.id]),
            db=db_session, current_user=user,
        )
        src_row = await db_session.get(ReportGoal, src["id"])

        stranger, stranger_live, _ = await _seed_user_accounts(db_session, "gprev_mix2@example.com")
        foreign = await create_goal(
            body=GoalCreate(name="Theirs", target_type="balance", target_currency="USD",
                            target_value=9.0, time_horizon_months=12,
                            account_id=stranger_live.id),
            db=db_session, current_user=stranger,
        )
        foreign_row = await db_session.get(ReportGoal, foreign["id"])
        # Simulate the legacy mixed group: same link_group_id, other owner.
        foreign_row.link_group_id = src_row.link_group_id
        await db_session.flush()

        preview = await goal_sync_preview(
            goal_id=src["id"], target_goal_id=None, scope="all",
            db=db_session, current_user=user,
        )
        assert foreign["id"] not in preview
        with pytest.raises(HTTPException) as exc:
            await goal_sync_preview(
                goal_id=src["id"], target_goal_id=foreign["id"],
                db=db_session, current_user=user,
            )
        assert exc.value.status_code == 404
