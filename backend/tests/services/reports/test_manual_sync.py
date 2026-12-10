"""Tests for manual-only goal/schedule sync: scoping, ack, whole-config, and isolation."""

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.models import Account, ReportGoal, ReportSchedule, User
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
    link_goal_to_account,
    list_goals,
    sync_goal_to_linked,
    update_goal,
)
from app.reports_routers.schedules_router import (
    copy_schedule_to_account,
    create_schedule,
    list_schedules,
    sync_schedule_to_linked,
    update_schedule,
)
from app.reports_routers._shared import ScheduleUpdate


async def _seed(db, email: str):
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


async def _other_user(db, email: str):
    user = User(email=email, hashed_password="x", is_active=True, is_superuser=True)
    db.add(user)
    await db.flush()
    acct = Account(user_id=user.id, name="Other Acct", type="cex", exchange="coinbase", is_active=True)
    db.add(acct)
    await db.flush()
    return user, acct


class TestGoalSyncScoping:
    @pytest.mark.asyncio
    async def test_sync_subset_leaves_other_sibling_drifted(self, db_session):
        user, live, paper, dex = await _seed(db_session, "scope_subset@example.com")
        src = await create_goal(
            body=GoalCreate(
                name="Subset", target_type="balance", target_currency="USD",
                target_value=1000.0, time_horizon_months=12, account_id=live.id,
            ),
            db=db_session, current_user=user,
        )
        copied = await copy_goal_to_account(
            goal_id=src["id"],
            body=GoalCopyRequest(
                target_account_ids=[paper.id, dex.id], link=True, acknowledge_live_risk=True,
            ),
            db=db_session, current_user=user,
        )
        paper_id, dex_id = (copied["copied_goals"][0]["id"], copied["copied_goals"][1]["id"])

        await update_goal(
            goal_id=src["id"], body=GoalUpdate(name="Subset v2"),
            db=db_session, current_user=user,
        )
        synced = await sync_goal_to_linked(
            goal_id=src["id"],
            body=GoalSyncRequest(target_goal_ids=[paper_id], acknowledge_live_risk=True),
            db=db_session, current_user=user,
        )
        assert synced["synced_goal_ids"] == [paper_id]
        # Paper matches the source again, but the group still drifts (dex is stale),
        # so both siblings keep the drift flag until dex is synced too.
        assert (await list_goals(account_id=paper.id, db=db_session, current_user=user))[0][
            "name"
        ] == "Subset v2"
        assert (await list_goals(account_id=paper.id, db=db_session, current_user=user))[0]["in_sync"] is False
        assert (await list_goals(account_id=dex.id, db=db_session, current_user=user))[0]["in_sync"] is False

        await sync_goal_to_linked(
            goal_id=src["id"],
            body=GoalSyncRequest(target_goal_ids=[dex_id], acknowledge_live_risk=True),
            db=db_session, current_user=user,
        )
        for acct_id in (live.id, paper.id, dex.id):
            assert (await list_goals(account_id=acct_id, db=db_session, current_user=user))[0][
                "in_sync"
            ] is True

    @pytest.mark.asyncio
    async def test_sync_unknown_target_404(self, db_session):
        user, live, paper, _ = await _seed(db_session, "scope_unknown@example.com")
        src = await create_goal(
            body=GoalCreate(
                name="Scope", target_type="balance", target_currency="USD",
                target_value=1000.0, time_horizon_months=12, account_id=live.id,
            ),
            db=db_session, current_user=user,
        )
        await link_goal_to_account(
            goal_id=src["id"], target_account_id=paper.id, db=db_session, current_user=user,
        )
        with pytest.raises(HTTPException) as exc_info:
            await sync_goal_to_linked(
                goal_id=src["id"], body=GoalSyncRequest(target_goal_ids=[999999]),
                db=db_session, current_user=user,
            )
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_sync_unlinked_goal_400(self, db_session):
        user, live, _, _ = await _seed(db_session, "scope_unlinked@example.com")
        src = await create_goal(
            body=GoalCreate(
                name="Solo", target_type="balance", target_currency="USD",
                target_value=1000.0, time_horizon_months=12, account_id=live.id,
            ),
            db=db_session, current_user=user,
        )
        with pytest.raises(HTTPException) as exc_info:
            await sync_goal_to_linked(
                goal_id=src["id"], body=GoalSyncRequest(acknowledge_live_risk=True),
                db=db_session, current_user=user,
            )
        assert exc_info.value.status_code == 400


class TestScheduleSyncAckAndWholeConfig:
    async def _linked_pair(self, db_session, email):
        user, live, paper, dex = await _seed(db_session, email)
        goal = await create_goal(
            body=GoalCreate(
                name="G", target_type="balance", target_currency="USD",
                target_value=1000.0, time_horizon_months=12, account_id=live.id,
            ),
            db=db_session, current_user=user,
        )
        sched = await create_schedule(
            body=ScheduleCreate(
                name="Weekly", schedule_type="weekly", schedule_days=[0],
                period_window="full_prior", account_id=live.id, recipients=[],
                goal_ids=[goal["id"]],
            ),
            db=db_session, current_user=user,
        )
        return user, live, paper, dex, goal, sched

    @pytest.mark.asyncio
    async def test_schedule_sync_toward_live_requires_ack(self, db_session):
        user, live, paper, dex, goal, sched = await self._linked_pair(
            db_session, "sched_ack@example.com",
        )
        # The schedule's goal must be linked too, or the sibling can never match
        # (whole-config sync maps goals by link group — no equivalent, no match).
        await link_goal_to_account(
            goal_id=goal["id"], target_account_id=dex.id,
            body=GoalCopyRequest(acknowledge_live_risk=True),
            db=db_session, current_user=user,
        )
        res = await copy_schedule_to_account(
            schedule_id=sched["id"],
            body=ScheduleCopyRequest(target_account_ids=[dex.id], link=True, acknowledge_live_risk=True),
            db=db_session, current_user=user,
        )
        assert res["link_group_id"] is not None

        await update_schedule(
            schedule_id=sched["id"], body=ScheduleUpdate(name="Weekly v2", is_enabled=False),
            db=db_session, current_user=user,
        )
        with pytest.raises(HTTPException) as exc_info:
            await sync_schedule_to_linked(
                schedule_id=sched["id"], body=ScheduleSyncRequest(),
                db=db_session, current_user=user,
            )
        assert exc_info.value.status_code == 400

        synced = await sync_schedule_to_linked(
            schedule_id=sched["id"], body=ScheduleSyncRequest(acknowledge_live_risk=True),
            db=db_session, current_user=user,
        )
        assert synced["in_sync"] is True
        dex_scheds = await list_schedules(account_id=dex.id, db=db_session, current_user=user)
        assert dex_scheds[0]["name"] == "Weekly v2"
        assert dex_scheds[0]["is_enabled"] is False

    @pytest.mark.asyncio
    async def test_copy_schedule_to_live_requires_ack(self, db_session):
        user, live, paper, dex = await _seed(db_session, "sched_copy_ack@example.com")
        sched = await create_schedule(
            body=ScheduleCreate(
                name="Monthly", schedule_type="monthly", schedule_days=[1],
                period_window="full_prior", account_id=live.id, recipients=[],
            ),
            db=db_session, current_user=user,
        )
        with pytest.raises(HTTPException) as exc_info:
            await copy_schedule_to_account(
                schedule_id=sched["id"],
                body=ScheduleCopyRequest(target_account_ids=[dex.id], link=True),
                db=db_session, current_user=user,
            )
        assert exc_info.value.status_code == 400

    @pytest.mark.asyncio
    async def test_schedule_sync_reconciles_goal_links(self, db_session):
        user, live, paper, _, goal, sched = await self._linked_pair(
            db_session, "sched_links@example.com",
        )
        await link_goal_to_account(
            goal_id=goal["id"], target_account_id=paper.id, db=db_session, current_user=user,
        )
        paper_clone = await copy_schedule_to_account(
            schedule_id=sched["id"],
            body=ScheduleCopyRequest(target_account_ids=[paper.id], link=True),
            db=db_session, current_user=user,
        )
        assert paper_clone["link_group_id"] is not None
        paper_goal_id = (
            await list_goals(account_id=paper.id, db=db_session, current_user=user)
        )[0]["id"]

        # Link a second goal and attach it: the next sync adds its twin on the sibling.
        goal_b = await create_goal(
            body=GoalCreate(
                name="G2", target_type="balance", target_currency="USD",
                target_value=2000.0, time_horizon_months=12, account_id=live.id,
            ),
            db=db_session, current_user=user,
        )
        paper_goal_b = await copy_goal_to_account(
            goal_id=goal_b["id"],
            body=GoalCopyRequest(target_account_ids=[paper.id], link=True),
            db=db_session, current_user=user,
        )
        await update_schedule(
            schedule_id=sched["id"], body=ScheduleUpdate(goal_ids=[goal["id"], goal_b["id"]]),
            db=db_session, current_user=user,
        )
        await sync_schedule_to_linked(
            schedule_id=sched["id"], body=ScheduleSyncRequest(),
            db=db_session, current_user=user,
        )
        paper_sched = (await list_schedules(account_id=paper.id, db=db_session, current_user=user))[0]
        assert sorted(paper_sched["goal_ids"]) == sorted([paper_goal_id, paper_goal_b["id"]])

        # Remove G2 from the source schedule: sync prunes it on the sibling too.
        await update_schedule(
            schedule_id=sched["id"], body=ScheduleUpdate(goal_ids=[goal["id"]]),
            db=db_session, current_user=user,
        )
        await sync_schedule_to_linked(
            schedule_id=sched["id"], body=ScheduleSyncRequest(),
            db=db_session, current_user=user,
        )
        paper_sched = (await list_schedules(account_id=paper.id, db=db_session, current_user=user))[0]
        assert paper_sched["goal_ids"] == [paper_goal_id]

    @pytest.mark.asyncio
    async def test_schedule_sync_preserves_run_state(self, db_session):
        from app.utils.timeutil import utcnow

        user, live, paper, _, _, sched = await self._linked_pair(
            db_session, "sched_runstate@example.com",
        )
        await copy_schedule_to_account(
            schedule_id=sched["id"],
            body=ScheduleCopyRequest(target_account_ids=[paper.id], link=True),
            db=db_session, current_user=user,
        )
        stale = utcnow()
        sib = (await db_session.execute(
            select(ReportSchedule).where(
                ReportSchedule.account_id == paper.id,
                ReportSchedule.link_group_id.isnot(None),
            )
        )).scalars().all()
        assert len(sib) == 1
        sib[0].last_run_at = stale
        sib[0].next_run_at = stale
        await db_session.flush()

        await update_schedule(
            schedule_id=sched["id"], body=ScheduleUpdate(name="Weekly Renamed"),
            db=db_session, current_user=user,
        )
        await sync_schedule_to_linked(
            schedule_id=sched["id"], body=ScheduleSyncRequest(),
            db=db_session, current_user=user,
        )
        await db_session.refresh(sib[0])
        assert sib[0].name == "Weekly Renamed"
        # Run state is never copied: last_run_at untouched, next_run_at recomputed.
        assert sib[0].last_run_at == stale
        assert sib[0].next_run_at != stale


class TestManualSyncIsolation:
    @pytest.mark.asyncio
    async def test_other_user_blocked_from_goal_and_schedule_sync(self, db_session):
        user, live, paper, _ = await _seed(db_session, "iso_owner@example.com")
        other, other_acct = await _other_user(db_session, "iso_other@example.com")
        goal = await create_goal(
            body=GoalCreate(
                name="Private", target_type="balance", target_currency="USD",
                target_value=1000.0, time_horizon_months=12, account_id=live.id,
            ),
            db=db_session, current_user=user,
        )
        sched = await create_schedule(
            body=ScheduleCreate(
                name="Private Sched", schedule_type="weekly", schedule_days=[0],
                period_window="full_prior", account_id=live.id, recipients=[],
                goal_ids=[goal["id"]],
            ),
            db=db_session, current_user=user,
        )
        await link_goal_to_account(
            goal_id=goal["id"], target_account_id=paper.id, db=db_session, current_user=user,
        )

        with pytest.raises(HTTPException) as exc_goal:
            await sync_goal_to_linked(
                goal_id=goal["id"], body=GoalSyncRequest(acknowledge_live_risk=True),
                db=db_session, current_user=other,
            )
        assert exc_goal.value.status_code == 404
        # Schedules answer 403 (not 404) for a fully unrelated user — a
        # pre-existing get_writable_schedule asymmetry (existence is revealed,
        # no content leaks). Either way the sync is refused.
        with pytest.raises(HTTPException) as exc_sched:
            await sync_schedule_to_linked(
                schedule_id=sched["id"], body=ScheduleSyncRequest(acknowledge_live_risk=True),
                db=db_session, current_user=other,
            )
        assert exc_sched.value.status_code == 403

        # The other user's own goals are untouched by the owner's sync.
        other_goal = await create_goal(
            body=GoalCreate(
                name="Private", target_type="balance", target_currency="USD",
                target_value=1000.0, time_horizon_months=12, account_id=other_acct.id,
            ),
            db=db_session, current_user=other,
        )
        await update_goal(
            goal_id=goal["id"], body=GoalUpdate(name="Private v2"),
            db=db_session, current_user=user,
        )
        await sync_goal_to_linked(
            goal_id=goal["id"], body=GoalSyncRequest(acknowledge_live_risk=True),
            db=db_session, current_user=user,
        )
        assert (await db_session.get(ReportGoal, other_goal["id"])).name == "Private"
        assert (await list_goals(account_id=other_acct.id, db=db_session, current_user=other))[0][
            "in_sync"
        ] is True
