"""
Tests for backend/app/routers/reports_crud_router.py and services/report_access.py

Covers:
- Helpers: _resolve_report_user_id, get_accessible_goal, get_writable_goal,
  _get_accessible_report, _resolve_write_user_id, get_writable_schedule
- Goals CRUD: list_goals, update_goal, delete_goal (create_goal hit by a known
  AttributeError bug — see known-issue test)
- Schedules CRUD: list_schedules, create_schedule, update_schedule, delete_schedule
- Reports: list_reports, get_report, delete_report, bulk_delete_reports,
  download_report_pdf
- Serializers: _goal_to_dict, _schedule_to_dict, report_to_dict,
  _normalize_recipient_for_api, _parse_json_list

Multi-user isolation is tested by creating two users and asserting that
user A cannot read, update, or delete user B's goals/schedules/reports.
"""

import inspect
from app.utils.timeutil import utcnow
import json
from datetime import timedelta

import pytest
from dateutil.relativedelta import relativedelta
from fastapi import HTTPException

from app.auth.dependencies import Perm
from app.models import (
    Account,
    AccountMembership,
    AIProviderCredential,
    ExpenseItem,
    Report,
    ReportGoal,
    ReportSchedule,
    ReportScheduleGoal,
    User,
)
from app.reports_routers._shared import (
    BulkDeleteRequest,
    GoalCopyRequest,
    GoalCreate,
    GoalUpdate,
    ScheduleCreate,
    _get_accessible_report,
    _goal_to_dict,
    _normalize_recipient_for_api,
    _parse_json_list,
    _resolve_report_user_id,
    _resolve_write_user_id,
    _schedule_to_dict,
)
from app.reports_routers.history_router import (
    bulk_delete_reports,
    delete_report,
    download_report_pdf,
    get_report,
    list_reports,
)
from app.reports_routers.goals_router import (
    copy_goal_to_account,
    create_goal,
    delete_goal,
    get_report_ai_providers,
    list_goals,
    update_goal,
)
from app.reports_routers.schedules_router import (
    delete_schedule,
    list_schedules,
)
from app.services.reports.report_access import (
    get_accessible_goal,
    get_writable_goal,
    get_writable_schedule,
    report_to_dict,
)


# ---------------------------------------------------------------------------
# Helpers / factories
# ---------------------------------------------------------------------------


async def _make_user(db, email, superuser=True):
    u = User(email=email, hashed_password="x", is_active=True, is_superuser=superuser)
    db.add(u)
    await db.flush()
    return u


async def _make_account(db, user_id, name="Acct"):
    a = Account(user_id=user_id, name=name, type="cex", exchange="coinbase", is_active=True)
    db.add(a)
    await db.flush()
    return a


async def _make_goal(
    db, user_id, account_id=None, target_type="balance", target_currency="USD",
    target_value=1000.0, time_horizon_months=12, name="My Goal",
):
    start = utcnow()
    g = ReportGoal(
        user_id=user_id,
        account_id=account_id,
        name=name,
        target_type=target_type,
        target_currency=target_currency,
        target_value=target_value,
        time_horizon_months=time_horizon_months,
        start_date=start,
        target_date=start + timedelta(days=30 * time_horizon_months),
    )
    db.add(g)
    await db.flush()
    return g


async def _make_schedule(
    db, user_id, account_id=None, name="Weekly",
    schedule_type="weekly", periodicity="Weekly",
):
    s = ReportSchedule(
        user_id=user_id,
        account_id=account_id,
        name=name,
        periodicity=periodicity,
        schedule_type=schedule_type,
        period_window="full_prior",
    )
    db.add(s)
    await db.flush()
    return s


async def _make_report(
    db, user_id, schedule_id=None, account_id=None,
    html_content=None, pdf_content=None, ai_summary=None,
):
    now = utcnow()
    r = Report(
        user_id=user_id,
        account_id=account_id,
        schedule_id=schedule_id,
        period_start=now - timedelta(days=7),
        period_end=now,
        periodicity="Weekly",
        html_content=html_content,
        pdf_content=pdf_content,
        ai_summary=ai_summary,
        delivery_status="manual",
    )
    db.add(r)
    await db.flush()
    return r


# ---------------------------------------------------------------------------
# Tests: serializer helpers (no DB needed)
# ---------------------------------------------------------------------------


class TestSerializerHelpers:
    """Pure functions — test without a DB session."""

    def test_normalize_recipient_from_object(self):
        d = _normalize_recipient_for_api({"email": "a@b.com", "color_scheme": "clean"})
        assert d == {"email": "a@b.com", "color_scheme": "clean"}

    def test_normalize_recipient_default_color(self):
        """Edge: legacy objects without color_scheme default to dark."""
        d = _normalize_recipient_for_api({"email": "a@b.com"})
        assert d == {"email": "a@b.com", "color_scheme": "dark"}

    def test_normalize_recipient_from_string(self):
        """Edge: oldest legacy — plain email string."""
        d = _normalize_recipient_for_api("legacy@b.com")
        assert d == {"email": "legacy@b.com", "color_scheme": "dark"}

    def test_parse_json_list_valid(self):
        assert _parse_json_list('[1, 2, 3]') == [1, 2, 3]

    def test_parse_json_list_none(self):
        assert _parse_json_list(None) is None
        assert _parse_json_list("") is None

    def test_parse_json_list_invalid_returns_none(self):
        """Failure: malformed JSON yields None, not an exception."""
        assert _parse_json_list("not-json-at-all") is None


class TestGoalToDict:
    """Tests for _goal_to_dict serializer."""

    @pytest.mark.asyncio
    async def test_serializes_balance_goal(self, db_session):
        user = await _make_user(db_session, "g@example.com")
        goal = await _make_goal(db_session, user.id, name="My Balance Goal")
        d = _goal_to_dict(goal)
        assert d["id"] == goal.id
        assert d["name"] == "My Balance Goal"
        assert d["target_type"] == "balance"
        assert d["expense_item_count"] == 0
        assert d["savings_target_count"] == 0


class TestScheduleToDict:
    """Tests for _schedule_to_dict."""

    @pytest.mark.asyncio
    async def test_serializes_basic_schedule(self, db_session):
        from sqlalchemy.orm import selectinload
        from sqlalchemy import select as sa_select

        user = await _make_user(db_session, "s@example.com")
        schedule = await _make_schedule(db_session, user.id)
        # Refresh with goal_links eager-loaded
        res = await db_session.execute(
            sa_select(ReportSchedule)
            .where(ReportSchedule.id == schedule.id)
            .options(selectinload(ReportSchedule.goal_links))
        )
        schedule = res.scalar_one()

        d = _schedule_to_dict(schedule)
        assert d["id"] == schedule.id
        assert d["schedule_type"] == "weekly"
        assert d["goal_ids"] == []
        assert d["period_window"] == "full_prior"
        assert d["generate_ai_summary"] is True
        assert d["recipients"] == []


class TestReportToDict:
    """Tests for report_to_dict."""

    @pytest.mark.asyncio
    async def test_serializes_report_without_html_by_default(self, db_session):
        user = await _make_user(db_session, "rpt@example.com")
        report = await _make_report(db_session, user.id, html_content="<html></html>")

        d = report_to_dict(report)
        assert d["id"] == report.id
        assert "html_content" not in d  # excluded unless include_html=True
        assert d["has_pdf"] is False

    @pytest.mark.asyncio
    async def test_include_html_returns_content(self, db_session):
        user = await _make_user(db_session, "rpt2@example.com")
        report = await _make_report(db_session, user.id, html_content="<b>body</b>")
        d = report_to_dict(report, include_html=True)
        assert d["html_content"] == "<b>body</b>"

    @pytest.mark.asyncio
    async def test_ai_summary_parsed_when_tiered_json(self, db_session):
        """Edge: AI summary stored as JSON dict (tiered) → returned as dict."""
        user = await _make_user(db_session, "rpt3@example.com")
        tiered = json.dumps({"simple": "easy", "comfortable": "med", "technical": "deep"})
        report = await _make_report(db_session, user.id, ai_summary=tiered)
        d = report_to_dict(report)
        assert isinstance(d["ai_summary"], dict)
        assert d["ai_summary"]["simple"] == "easy"

    @pytest.mark.asyncio
    async def test_ai_summary_kept_as_string_when_plain_text(self, db_session):
        """Edge: plain text summary stays as a string."""
        user = await _make_user(db_session, "rpt4@example.com")
        report = await _make_report(db_session, user.id, ai_summary="Plain text.")
        d = report_to_dict(report)
        assert d["ai_summary"] == "Plain text."

    @pytest.mark.asyncio
    async def test_has_pdf_true_when_pdf_bytes_present(self, db_session):
        user = await _make_user(db_session, "rpt5@example.com")
        report = await _make_report(db_session, user.id, pdf_content=b"%PDF-1.4...")
        d = report_to_dict(report)
        assert d["has_pdf"] is True


# ---------------------------------------------------------------------------
# Tests: access helpers
# ---------------------------------------------------------------------------


class TestResolveReportUserId:
    """_resolve_report_user_id routes queries to the account OWNER."""

    @pytest.mark.asyncio
    async def test_returns_current_user_when_no_account(self, db_session):
        user = await _make_user(db_session, "solo@example.com")
        uid = await _resolve_report_user_id(db_session, user.id, None)
        assert uid == user.id

    @pytest.mark.asyncio
    async def test_returns_owner_for_own_account(self, db_session):
        user = await _make_user(db_session, "own@example.com")
        acct = await _make_account(db_session, user.id)
        uid = await _resolve_report_user_id(db_session, user.id, acct.id)
        assert uid == user.id

    @pytest.mark.asyncio
    async def test_raises_404_for_inaccessible_account(self, db_session):
        """Failure: account does not exist / no membership → 404."""
        u1 = await _make_user(db_session, "u1@example.com")
        u2 = await _make_user(db_session, "u2@example.com")
        acct = await _make_account(db_session, u2.id)  # owned by u2

        with pytest.raises(HTTPException) as exc:
            await _resolve_report_user_id(db_session, u1.id, acct.id)
        assert exc.value.status_code == 404


class TestGetAccessibleGoal:
    """get_accessible_goal enforces multi-user isolation."""

    @pytest.mark.asyncio
    async def test_owner_can_read_own_goal(self, db_session):
        user = await _make_user(db_session, "own@example.com")
        goal = await _make_goal(db_session, user.id)
        result = await get_accessible_goal(db_session, goal.id, user.id)
        assert result.id == goal.id

    @pytest.mark.asyncio
    async def test_other_user_cannot_read_goal(self, db_session):
        """Failure: different user → 404."""
        u1 = await _make_user(db_session, "uu1@example.com")
        u2 = await _make_user(db_session, "uu2@example.com")
        goal = await _make_goal(db_session, u1.id)

        with pytest.raises(HTTPException) as exc:
            await get_accessible_goal(db_session, goal.id, u2.id)
        assert exc.value.status_code == 404

    @pytest.mark.asyncio
    async def test_nonexistent_goal_raises_404(self, db_session):
        user = await _make_user(db_session, "nope@example.com")
        with pytest.raises(HTTPException) as exc:
            await get_accessible_goal(db_session, 99999, user.id)
        assert exc.value.status_code == 404


class TestGetWritableGoal:
    """get_writable_goal — owner can write; non-owner with no manager role → 403."""

    @pytest.mark.asyncio
    async def test_owner_can_write(self, db_session):
        user = await _make_user(db_session, "w@example.com")
        goal = await _make_goal(db_session, user.id)
        result = await get_writable_goal(db_session, goal.id, user)
        assert result.id == goal.id

    @pytest.mark.asyncio
    async def test_non_owner_gets_404(self, db_session):
        """Non-owner sees 404 (not readable at all)."""
        u1 = await _make_user(db_session, "w1@example.com")
        u2 = await _make_user(db_session, "w2@example.com")
        goal = await _make_goal(db_session, u1.id)
        with pytest.raises(HTTPException) as exc:
            await get_writable_goal(db_session, goal.id, u2)
        assert exc.value.status_code == 404


class TestGetAccessibleReport:
    @pytest.mark.asyncio
    async def test_owner_can_read_own_report(self, db_session):
        user = await _make_user(db_session, "rr@example.com")
        report = await _make_report(db_session, user.id)
        result = await _get_accessible_report(db_session, report.id, user.id)
        assert result.id == report.id

    @pytest.mark.asyncio
    async def test_other_user_blocked_404(self, db_session):
        u1 = await _make_user(db_session, "r1@example.com")
        u2 = await _make_user(db_session, "r2@example.com")
        report = await _make_report(db_session, u1.id)
        with pytest.raises(HTTPException) as exc:
            await _get_accessible_report(db_session, report.id, u2.id)
        assert exc.value.status_code == 404


class TestResolveWriteUserId:
    @pytest.mark.asyncio
    async def test_returns_current_user_when_no_account(self, db_session):
        user = await _make_user(db_session, "rw@example.com")
        uid = await _resolve_write_user_id(db_session, user, None)
        assert uid == user.id

    @pytest.mark.asyncio
    async def test_returns_owner_for_own_account(self, db_session):
        user = await _make_user(db_session, "rw2@example.com")
        acct = await _make_account(db_session, user.id)
        uid = await _resolve_write_user_id(db_session, user, acct.id)
        assert uid == user.id

    @pytest.mark.asyncio
    async def test_raises_403_for_non_manager_other_account(self, db_session):
        """Failure: user is not owner/manager → 403."""
        u1 = await _make_user(db_session, "rw3@example.com")
        u2 = await _make_user(db_session, "rw4@example.com")
        acct = await _make_account(db_session, u2.id)
        with pytest.raises(HTTPException) as exc:
            await _resolve_write_user_id(db_session, u1, acct.id)
        assert exc.value.status_code == 403


class TestGetWritableSchedule:
    @pytest.mark.asyncio
    async def test_owner_can_write_schedule(self, db_session):
        user = await _make_user(db_session, "ws@example.com")
        schedule = await _make_schedule(db_session, user.id)
        sched, uid = await get_writable_schedule(db_session, schedule.id, user)
        assert sched.id == schedule.id
        assert uid == user.id

    @pytest.mark.asyncio
    async def test_nonexistent_schedule_404(self, db_session):
        user = await _make_user(db_session, "ws2@example.com")
        with pytest.raises(HTTPException) as exc:
            await get_writable_schedule(db_session, 99999, user)
        assert exc.value.status_code == 404

    @pytest.mark.asyncio
    async def test_other_user_schedule_403(self, db_session):
        u1 = await _make_user(db_session, "ws3@example.com")
        u2 = await _make_user(db_session, "ws4@example.com")
        schedule = await _make_schedule(db_session, u1.id)
        with pytest.raises(HTTPException) as exc:
            await get_writable_schedule(db_session, schedule.id, u2)
        assert exc.value.status_code == 403


# ---------------------------------------------------------------------------
# Tests: Goals CRUD (list, update, delete)
# ---------------------------------------------------------------------------


class TestListGoals:
    @pytest.mark.asyncio
    async def test_returns_only_current_user_goals(self, db_session):
        """Multi-user isolation: user A cannot see user B's goals."""
        u1 = await _make_user(db_session, "lg1@example.com")
        u2 = await _make_user(db_session, "lg2@example.com")
        await _make_goal(db_session, u1.id, name="A's goal")
        await _make_goal(db_session, u2.id, name="B's goal")

        result = await list_goals(account_id=None, db=db_session, current_user=u1)
        names = [g["name"] for g in result]
        assert names == ["A's goal"]

    @pytest.mark.asyncio
    async def test_empty_when_no_goals(self, db_session):
        user = await _make_user(db_session, "empty@example.com")
        result = await list_goals(account_id=None, db=db_session, current_user=user)
        assert result == []

    @pytest.mark.asyncio
    async def test_filters_by_account_id(self, db_session):
        """Edge: account_id filter restricts goals to that account only."""
        user = await _make_user(db_session, "acctf@example.com")
        a1 = await _make_account(db_session, user.id, name="A1")
        a2 = await _make_account(db_session, user.id, name="A2")
        await _make_goal(db_session, user.id, account_id=a1.id, name="Goal on A1")
        await _make_goal(db_session, user.id, account_id=a2.id, name="Goal on A2")

        result = await list_goals(account_id=a1.id, db=db_session, current_user=user)
        assert len(result) == 1
        assert result[0]["name"] == "Goal on A1"


class TestUpdateGoal:
    @pytest.mark.asyncio
    async def test_updates_name(self, db_session):
        user = await _make_user(db_session, "upd@example.com")
        goal = await _make_goal(db_session, user.id, name="Old")

        body = GoalUpdate(name="New")
        result = await update_goal(
            goal_id=goal.id, body=body, db=db_session, current_user=user,
        )
        assert result["name"] == "New"

    @pytest.mark.asyncio
    async def test_rejects_past_target_date(self, db_session):
        """Failure: target_date in the past returns 400."""
        user = await _make_user(db_session, "updp@example.com")
        goal = await _make_goal(db_session, user.id)
        past_date = utcnow() - timedelta(days=10)

        body = GoalUpdate(target_date=past_date)
        with pytest.raises(HTTPException) as exc:
            await update_goal(
                goal_id=goal.id, body=body, db=db_session, current_user=user,
            )
        assert exc.value.status_code == 400
        assert "must be in the future" in exc.value.detail

    @pytest.mark.asyncio
    async def test_resets_start_date_and_preserves_custom_target_date(self, db_session):
        """Happy path: existing goals can restart tracking without deleting the goal."""
        user = await _make_user(db_session, "updstart@example.com")
        goal = await _make_goal(db_session, user.id, time_horizon_months=12)
        original_target = goal.target_date
        reset_start = utcnow() - timedelta(days=3)

        body = GoalUpdate(start_date=reset_start)
        result = await update_goal(
            goal_id=goal.id, body=body, db=db_session, current_user=user,
        )

        assert result["start_date"].startswith(reset_start.date().isoformat())
        assert result["target_date"] == original_target.isoformat()

    @pytest.mark.asyncio
    async def test_resets_start_date_and_recomputes_deadline_when_horizon_is_sent(self, db_session):
        """Edge: changing the tracking start and preset horizon keeps the duration intuitive."""
        user = await _make_user(db_session, "updhorizon@example.com")
        goal = await _make_goal(db_session, user.id, time_horizon_months=12)
        reset_start = utcnow() - timedelta(days=1)

        body = GoalUpdate(start_date=reset_start, time_horizon_months=6)
        result = await update_goal(
            goal_id=goal.id, body=body, db=db_session, current_user=user,
        )

        assert result["start_date"].startswith(reset_start.date().isoformat())
        assert result["time_horizon_months"] == 6
        expected_target_date = (reset_start + relativedelta(months=6)).date().isoformat()
        assert result["target_date"].startswith(expected_target_date)

    @pytest.mark.asyncio
    async def test_rejects_future_start_date(self, db_session):
        """Failure: tracking cannot start in the future."""
        user = await _make_user(db_session, "updstartfuture@example.com")
        goal = await _make_goal(db_session, user.id)
        future_start = utcnow() + timedelta(days=1)

        body = GoalUpdate(start_date=future_start)
        with pytest.raises(HTTPException) as exc:
            await update_goal(
                goal_id=goal.id, body=body, db=db_session, current_user=user,
            )

        assert exc.value.status_code == 400
        assert "start_date cannot be in the future" in exc.value.detail

    @pytest.mark.asyncio
    async def test_rejects_start_date_after_target_date(self, db_session):
        """Failure: tracking cannot start after the goal deadline."""
        user = await _make_user(db_session, "updstartbad@example.com")
        goal = await _make_goal(db_session, user.id)
        goal.target_date = utcnow() - timedelta(days=10)
        invalid_start = utcnow() - timedelta(days=1)

        body = GoalUpdate(start_date=invalid_start)
        with pytest.raises(HTTPException) as exc:
            await update_goal(
                goal_id=goal.id, body=body, db=db_session, current_user=user,
            )

        assert exc.value.status_code == 400
        assert "start_date must be before target_date" in exc.value.detail

    @pytest.mark.asyncio
    async def test_other_user_cannot_update(self, db_session):
        """Multi-user isolation on PUT."""
        u1 = await _make_user(db_session, "up1@example.com")
        u2 = await _make_user(db_session, "up2@example.com")
        goal = await _make_goal(db_session, u1.id)

        with pytest.raises(HTTPException) as exc:
            await update_goal(
                goal_id=goal.id, body=GoalUpdate(name="hacked"),
                db=db_session, current_user=u2,
            )
        assert exc.value.status_code == 404


class TestDeleteGoal:
    @pytest.mark.asyncio
    async def test_deletes_own_goal(self, db_session):
        user = await _make_user(db_session, "dg@example.com")
        goal = await _make_goal(db_session, user.id)

        result = await delete_goal(
            goal_id=goal.id, db=db_session, current_user=user,
        )
        assert result == {"detail": "Goal deleted", "deleted_linked_ids": []}

    @pytest.mark.asyncio
    async def test_other_user_cannot_delete(self, db_session):
        u1 = await _make_user(db_session, "dg1@example.com")
        u2 = await _make_user(db_session, "dg2@example.com")
        goal = await _make_goal(db_session, u1.id)

        with pytest.raises(HTTPException) as exc:
            await delete_goal(goal_id=goal.id, db=db_session, current_user=u2)
        assert exc.value.status_code == 404


# ---------------------------------------------------------------------------
# Tests: Schedules CRUD (list, create, delete)
# ---------------------------------------------------------------------------


class TestListSchedules:
    @pytest.mark.asyncio
    async def test_returns_only_current_user(self, db_session):
        u1 = await _make_user(db_session, "ls1@example.com")
        u2 = await _make_user(db_session, "ls2@example.com")
        await _make_schedule(db_session, u1.id, name="Mine")
        await _make_schedule(db_session, u2.id, name="Yours")

        result = await list_schedules(account_id=None, db=db_session, current_user=u1)
        names = [s["name"] for s in result]
        assert names == ["Mine"]


class TestCreateSchedule:
    @pytest.mark.asyncio
    async def test_creates_schedule_with_valid_body(self, db_session):
        """Happy path: creates a weekly schedule."""
        from app.reports_routers.schedules_router import create_schedule

        user = await _make_user(db_session, "cs@example.com")

        body = ScheduleCreate(
            name="Weekly Test",
            schedule_type="weekly",
            schedule_days=[0, 3],  # Mon, Thu
            period_window="full_prior",
        )
        result = await create_schedule(
            body=body, db=db_session, current_user=user,
        )
        assert result["name"] == "Weekly Test"
        assert result["schedule_type"] == "weekly"
        assert result["schedule_days"] == [0, 3]

    @pytest.mark.asyncio
    async def test_create_schedule_with_invalid_goal_id_raises(self, db_session):
        """Failure: goal_ids that don't belong to user → ValidationError."""
        from app.reports_routers.schedules_router import create_schedule

        user = await _make_user(db_session, "csg@example.com")
        body = ScheduleCreate(
            name="Weekly",
            schedule_type="weekly",
            schedule_days=[0],
            period_window="full_prior",
            goal_ids=[999999],
        )
        # create_schedule_record raises ValidationError from the service layer
        with pytest.raises(Exception) as exc:
            await create_schedule(body=body, db=db_session, current_user=user)
        # ValidationError message includes "Invalid goal IDs"
        assert "Invalid goal IDs" in str(exc.value) or "not found" in str(exc.value).lower()

    def test_schedule_create_rejects_trailing_without_lookback_value(self):
        """Failure: Pydantic validator rejects trailing without lookback_value."""
        with pytest.raises(Exception) as exc:
            ScheduleCreate(
                name="x", schedule_type="weekly",
                period_window="trailing",
            )
        assert "lookback_value is required" in str(exc.value)

    def test_schedule_create_auto_sets_lookback_unit_for_trailing(self):
        """Edge: lookback_unit defaults to 'days' when trailing + lookback_value set."""
        s = ScheduleCreate(
            name="x", schedule_type="weekly",
            period_window="trailing", lookback_value=30,
        )
        assert s.lookback_unit == "days"

    def test_schedule_create_accepts_all_configured_ai_providers(self):
        """Report schedules can select any provider supported by Settings."""
        for provider in ["claude", "openai", "gemini", "grok", "groq"]:
            schedule = ScheduleCreate(
                name="x",
                schedule_type="weekly",
                period_window="full_prior",
                ai_provider=provider,
            )
            assert schedule.ai_provider == provider

    def test_schedule_create_rejects_unsupported_ai_provider(self):
        """Failure: unknown providers are rejected before persistence."""
        with pytest.raises(Exception) as exc:
            ScheduleCreate(
                name="x",
                schedule_type="weekly",
                period_window="full_prior",
                ai_provider="not-real",
            )
        assert "ai_provider" in str(exc.value)


class TestReportAIProviders:
    @pytest.mark.asyncio
    async def test_returns_provider_options_with_user_configured_status(self, db_session):
        """Endpoint marks only the current user's active credentials as configured."""
        user = await _make_user(db_session, "providers@example.com")
        other = await _make_user(db_session, "providers-other@example.com")
        db_session.add_all([
            AIProviderCredential(user_id=user.id, provider="grok", api_key="key", is_active=True),
            AIProviderCredential(user_id=user.id, provider="groq", api_key="key", is_active=False),
            AIProviderCredential(user_id=other.id, provider="openai", api_key="key", is_active=True),
        ])
        await db_session.flush()

        result = await get_report_ai_providers(db=db_session, current_user=user)

        options = {option["value"]: option for option in result["providers"]}
        assert list(options) == ["claude", "openai", "gemini", "grok", "groq"]
        assert options["grok"]["configured"] is True
        assert options["groq"]["configured"] is False
        assert options["openai"]["configured"] is False


class TestDeleteSchedule:
    @pytest.mark.asyncio
    async def test_deletes_own_schedule(self, db_session):
        user = await _make_user(db_session, "ds@example.com")
        schedule = await _make_schedule(db_session, user.id)
        result = await delete_schedule(
            schedule_id=schedule.id, db=db_session, current_user=user,
        )
        assert result == {"detail": "Schedule deleted", "deleted_linked_ids": []}

    @pytest.mark.asyncio
    async def test_other_user_gets_403(self, db_session):
        """get_writable_schedule raises 403 for non-owner non-manager."""
        u1 = await _make_user(db_session, "ds1@example.com")
        u2 = await _make_user(db_session, "ds2@example.com")
        schedule = await _make_schedule(db_session, u1.id)
        with pytest.raises(HTTPException) as exc:
            await delete_schedule(
                schedule_id=schedule.id, db=db_session, current_user=u2,
            )
        assert exc.value.status_code == 403


# ---------------------------------------------------------------------------
# Tests: Reports (list, get, delete, bulk_delete, pdf)
# ---------------------------------------------------------------------------


class TestListReports:
    @pytest.mark.asyncio
    async def test_empty_returns_zero_total(self, db_session):
        user = await _make_user(db_session, "lrempty@example.com")
        result = await list_reports(
            limit=20, offset=0, schedule_id=None, account_id=None,
            db=db_session, current_user=user,
        )
        assert result["total"] == 0
        assert result["reports"] == []

    @pytest.mark.asyncio
    async def test_lists_current_user_reports(self, db_session):
        user = await _make_user(db_session, "lr1@example.com")
        other = await _make_user(db_session, "lr2@example.com")
        await _make_report(db_session, user.id)
        await _make_report(db_session, user.id)
        await _make_report(db_session, other.id)

        result = await list_reports(
            limit=20, offset=0, schedule_id=None, account_id=None,
            db=db_session, current_user=user,
        )
        assert result["total"] == 2
        assert len(result["reports"]) == 2

    @pytest.mark.asyncio
    async def test_pagination_limits_and_offset(self, db_session):
        user = await _make_user(db_session, "lrpg@example.com")
        for _ in range(5):
            await _make_report(db_session, user.id)

        first = await list_reports(
            limit=2, offset=0, schedule_id=None, account_id=None,
            db=db_session, current_user=user,
        )
        assert len(first["reports"]) == 2
        assert first["total"] == 5

        third_page = await list_reports(
            limit=2, offset=4, schedule_id=None, account_id=None,
            db=db_session, current_user=user,
        )
        assert len(third_page["reports"]) == 1


class TestGetReport:
    @pytest.mark.asyncio
    async def test_returns_report_with_html(self, db_session):
        user = await _make_user(db_session, "gr1@example.com")
        report = await _make_report(db_session, user.id, html_content="<html/>")

        result = await get_report(report_id=report.id, db=db_session, current_user=user)
        assert result["id"] == report.id
        assert result["html_content"] == "<html/>"

    @pytest.mark.asyncio
    async def test_other_user_blocked(self, db_session):
        u1 = await _make_user(db_session, "gr2@example.com")
        u2 = await _make_user(db_session, "gr3@example.com")
        report = await _make_report(db_session, u1.id)
        with pytest.raises(HTTPException) as exc:
            await get_report(report_id=report.id, db=db_session, current_user=u2)
        assert exc.value.status_code == 404


class TestDeleteReport:
    @pytest.mark.asyncio
    async def test_deletes_own_report(self, db_session):
        user = await _make_user(db_session, "dr1@example.com")
        report = await _make_report(db_session, user.id)
        result = await delete_report(
            report_id=report.id, db=db_session, current_user=user,
        )
        assert result == {"detail": "Report deleted"}

    @pytest.mark.asyncio
    async def test_nonexistent_404(self, db_session):
        user = await _make_user(db_session, "drnf@example.com")
        with pytest.raises(HTTPException) as exc:
            await delete_report(
                report_id=999999, db=db_session, current_user=user,
            )
        assert exc.value.status_code == 404

    @pytest.mark.asyncio
    async def test_other_user_blocked(self, db_session):
        """Multi-user isolation: cannot delete another user's report (→ 404)."""
        u1 = await _make_user(db_session, "dr2@example.com")
        u2 = await _make_user(db_session, "dr3@example.com")
        report = await _make_report(db_session, u1.id)
        with pytest.raises(HTTPException) as exc:
            await delete_report(
                report_id=report.id, db=db_session, current_user=u2,
            )
        assert exc.value.status_code == 404


class TestBulkDeleteReports:
    @pytest.mark.asyncio
    async def test_deletes_multiple(self, db_session):
        user = await _make_user(db_session, "bd1@example.com")
        r1 = await _make_report(db_session, user.id)
        r2 = await _make_report(db_session, user.id)
        await _make_report(db_session, user.id)  # Extra one that should remain

        body = BulkDeleteRequest(report_ids=[r1.id, r2.id])
        result = await bulk_delete_reports(
            body=body, db=db_session, current_user=user,
        )
        assert result["deleted"] == 2

    @pytest.mark.asyncio
    async def test_no_matches_raises_404(self, db_session):
        user = await _make_user(db_session, "bd2@example.com")
        body = BulkDeleteRequest(report_ids=[999998, 999999])
        with pytest.raises(HTTPException) as exc:
            await bulk_delete_reports(
                body=body, db=db_session, current_user=user,
            )
        assert exc.value.status_code == 404

    @pytest.mark.asyncio
    async def test_cannot_delete_other_users_reports(self, db_session):
        """Only OUR reports get deleted even if other_user IDs are in the list."""
        u1 = await _make_user(db_session, "bd3@example.com")
        u2 = await _make_user(db_session, "bd4@example.com")
        mine = await _make_report(db_session, u1.id)
        theirs = await _make_report(db_session, u2.id)

        body = BulkDeleteRequest(report_ids=[mine.id, theirs.id])
        result = await bulk_delete_reports(
            body=body, db=db_session, current_user=u1,
        )
        # Only 1 deleted — theirs is untouched
        assert result["deleted"] == 1

        # Verify theirs still exists
        from sqlalchemy import select as sa_select
        exists = await db_session.execute(
            sa_select(Report).where(Report.id == theirs.id)
        )
        assert exists.scalar_one_or_none() is not None


class TestDownloadReportPdf:
    @pytest.mark.asyncio
    async def test_returns_pdf_bytes(self, db_session):
        user = await _make_user(db_session, "pdf1@example.com")
        report = await _make_report(
            db_session, user.id, pdf_content=b"%PDF-1.4 fake",
        )
        # Set periodicity + period_end to build filename
        response = await download_report_pdf(
            report_id=report.id, db=db_session, current_user=user,
        )
        assert response.media_type == "application/pdf"
        assert response.body == b"%PDF-1.4 fake"
        assert "attachment; filename=" in response.headers["content-disposition"]

    @pytest.mark.asyncio
    async def test_404_when_pdf_missing(self, db_session):
        """Failure: report exists but pdf_content is None → 404."""
        user = await _make_user(db_session, "pdf2@example.com")
        report = await _make_report(db_session, user.id, pdf_content=None)
        with pytest.raises(HTTPException) as exc:
            await download_report_pdf(
                report_id=report.id, db=db_session, current_user=user,
            )
        assert exc.value.status_code == 404
        assert "PDF not available" in exc.value.detail

    @pytest.mark.asyncio
    async def test_404_when_report_not_owned(self, db_session):
        u1 = await _make_user(db_session, "pdf3@example.com")
        u2 = await _make_user(db_session, "pdf4@example.com")
        report = await _make_report(
            db_session, u1.id, pdf_content=b"%PDF...",
        )
        with pytest.raises(HTTPException) as exc:
            await download_report_pdf(
                report_id=report.id, db=db_session, current_user=u2,
            )
        assert exc.value.status_code == 404

    @pytest.mark.asyncio
    async def test_shared_member_can_download_pdf(self, db_session):
        """Shared-member access: manager on owner's account can download the PDF."""
        from app.models.sharing import AccountMembership

        owner = await _make_user(db_session, "pdf_owner@example.com")
        manager = await _make_user(db_session, "pdf_manager@example.com")
        account = await _make_account(db_session, owner.id, name="SharedPdfAcct")
        db_session.add(AccountMembership(
            account_id=account.id, user_id=manager.id, role="manager",
            invited_by_user_id=owner.id, expires_at=None,
        ))
        await db_session.flush()

        report = await _make_report(
            db_session, owner.id, account_id=account.id,
            pdf_content=b"%PDF-1.4 shared",
        )

        response = await download_report_pdf(
            report_id=report.id, db=db_session, current_user=manager,
        )
        assert response.media_type == "application/pdf"
        assert response.body == b"%PDF-1.4 shared"

    @pytest.mark.asyncio
    async def test_shared_member_delete_report_forbidden(self, db_session):
        """Security: shared member cannot delete the owner's report (owner-only write)."""
        from app.auth.dependencies import Perm  # noqa: F401 reused by require_permission
        from app.models.sharing import AccountMembership

        owner = await _make_user(db_session, "pdf_del_owner@example.com")
        manager = await _make_user(db_session, "pdf_del_mgr@example.com")
        account = await _make_account(db_session, owner.id, name="DelTestAcct")
        db_session.add(AccountMembership(
            account_id=account.id, user_id=manager.id, role="manager",
            invited_by_user_id=owner.id, expires_at=None,
        ))
        await db_session.flush()

        report = await _make_report(
            db_session, owner.id, account_id=account.id,
            pdf_content=b"%PDF-1.4 undeletable",
        )

        with pytest.raises(HTTPException) as exc:
            await delete_report(
                report_id=report.id, db=db_session, current_user=manager,
            )
        assert exc.value.status_code == 404


# ---------------------------------------------------------------------------
# create_goal happy path (sweep v2.160.4: schema previously missed
# minimap_threshold_days, causing AttributeError on every real POST /goals).
# ---------------------------------------------------------------------------


class TestCreateGoal:
    """Tests for create_goal endpoint — ensures schema and persistence work."""

    def test_goal_create_schema_includes_minimap_threshold_days(self):
        """Schema must declare minimap_threshold_days so create_goal can read it."""
        fields = set(GoalCreate.model_fields.keys())
        assert "minimap_threshold_days" in fields

    @pytest.mark.asyncio
    async def test_create_goal_persists_all_fields(self, db_session):
        """Happy path: POST /goals creates a ReportGoal with all fields populated."""
        user = await _make_user(db_session, "create_goal@example.com")
        account = await _make_account(db_session, user.id)

        body = GoalCreate(
            name="Retirement",
            target_type="balance",
            target_currency="USD",
            target_value=100000.0,
            time_horizon_months=24,
            account_id=account.id,
            chart_horizon="auto",
            show_minimap=True,
            minimap_threshold_days=45,
        )

        result = await create_goal(body=body, db=db_session, current_user=user)

        assert result["name"] == "Retirement"
        assert result["minimap_threshold_days"] == 45
        assert result["target_value"] == 100000.0
        assert result["account_id"] == account.id

    @pytest.mark.asyncio
    async def test_create_goal_defaults_minimap_threshold_days(self, db_session):
        """Edge case: when minimap_threshold_days is omitted it defaults to 90."""
        user = await _make_user(db_session, "create_goal_default@example.com")

        body = GoalCreate(
            name="Income",
            target_type="income",
            target_currency="USD",
            target_value=5000.0,
            income_period="monthly",
            time_horizon_months=12,
        )

        result = await create_goal(body=body, db=db_session, current_user=user)
        assert result["minimap_threshold_days"] == 90

    @pytest.mark.asyncio
    async def test_create_goal_accepts_offset_aware_target_date(self, db_session):
        """Browsers send toISOString() ("...Z"); an aware target_date compared
        against naive utcnow() raised TypeError (500)."""
        from datetime import timezone as _tz

        user = await _make_user(db_session, "create_goal_aware@example.com")
        target = (utcnow() + timedelta(days=400)).replace(tzinfo=_tz.utc)
        body = GoalCreate(
            name="Aware", target_type="balance", target_currency="USD",
            target_value=1000.0, time_horizon_months=12, target_date=target,
        )
        result = await create_goal(body=body, db=db_session, current_user=user)
        assert result["target_date"] == target.replace(tzinfo=None).isoformat()

    @pytest.mark.asyncio
    async def test_create_goal_with_live_link_without_ack_leaves_no_goal(self, db_session):
        """Failure case: linking toward a live account without ack is refused AND persists nothing."""
        from sqlalchemy import select

        user = await _make_user(db_session, "create_link_noack@example.com")
        src_acct = await _make_account(db_session, user.id, name="Src")
        dst_acct = await _make_account(db_session, user.id, name="Live Dst")
        body = GoalCreate(
            name="No Persist Goal",
            target_type="balance", target_currency="USD",
            target_value=1000.0, time_horizon_months=12,
            account_id=src_acct.id, link_account_ids=[dst_acct.id],
        )

        with pytest.raises(HTTPException) as exc_info:
            await create_goal(body=body, db=db_session, current_user=user)
        assert exc_info.value.status_code == 400

        rows = (await db_session.execute(
            select(ReportGoal).where(ReportGoal.name == "No Persist Goal")
        )).scalars().all()
        assert rows == []

    @pytest.mark.asyncio
    async def test_create_goal_with_live_link_and_ack_creates_linked_twin(self, db_session):
        """Happy path: linking toward a live account with ack creates the goal and its twin."""
        from sqlalchemy import select

        user = await _make_user(db_session, "create_link_ack@example.com")
        src_acct = await _make_account(db_session, user.id, name="Src")
        dst_acct = await _make_account(db_session, user.id, name="Live Dst")
        body = GoalCreate(
            name="Acked Link Goal",
            target_type="balance", target_currency="USD",
            target_value=1000.0, time_horizon_months=12,
            account_id=src_acct.id, link_account_ids=[dst_acct.id],
            acknowledge_live_risk=True,
        )

        result = await create_goal(body=body, db=db_session, current_user=user)

        assert result["account_id"] == src_acct.id
        assert result["link_group_id"] is not None
        assert dst_acct.id in result["linked_account_ids"]
        twins = (await db_session.execute(
            select(ReportGoal).where(ReportGoal.account_id == dst_acct.id)
        )).scalars().all()
        assert len(twins) == 1
        assert twins[0].link_group_id == result["link_group_id"]

    @pytest.mark.asyncio
    async def test_create_goal_with_paper_link_without_ack_succeeds(self, db_session):
        """Edge case: linking toward a paper account needs no ack (unchanged behavior)."""
        user = await _make_user(db_session, "create_link_paper@example.com")
        src_acct = await _make_account(db_session, user.id, name="Src")
        dst_acct = Account(
            user_id=user.id, name="Paper Trading", type="cex",
            exchange="paper", is_paper_trading=True, is_active=True,
        )
        db_session.add(dst_acct)
        await db_session.flush()
        body = GoalCreate(
            name="Paper Link Goal",
            target_type="balance", target_currency="USD",
            target_value=1000.0, time_horizon_months=12,
            account_id=src_acct.id, link_account_ids=[dst_acct.id],
        )

        result = await create_goal(body=body, db=db_session, current_user=user)

        assert result["account_id"] == src_acct.id
        assert dst_acct.id in result["linked_account_ids"]

    def test_goal_create_rejects_missing_income_period_for_income_target(self):
        """Failure case: income target_type without income_period is rejected."""
        with pytest.raises(ValueError):
            GoalCreate(
                name="Bad Income",
                target_type="income",
                target_currency="USD",
                target_value=1000.0,
                time_horizon_months=12,
            )


# ---------------------------------------------------------------------------
# RBAC annotation checks
# ---------------------------------------------------------------------------


class TestRBACAnnotations:
    """Verify mutation endpoints use require_permission with correct scopes."""

    def _get_inner(self, fn):
        sig = inspect.signature(fn)
        dep = sig.parameters["current_user"].default
        return dep.dependency

    def _get_perms(self, inner):
        closure_vars = inspect.getclosurevars(inner)
        perms = closure_vars.nonlocals.get("permissions")
        return [str(p) for p in perms]

    def test_update_goal_requires_reports_write(self):
        inner = self._get_inner(update_goal)
        assert "require_permission" in inner.__qualname__
        assert str(Perm.REPORTS_WRITE) in self._get_perms(inner)

    def test_delete_goal_requires_reports_delete(self):
        inner = self._get_inner(delete_goal)
        assert "require_permission" in inner.__qualname__
        assert str(Perm.REPORTS_DELETE) in self._get_perms(inner)

    def test_delete_schedule_requires_reports_delete(self):
        inner = self._get_inner(delete_schedule)
        assert "require_permission" in inner.__qualname__
        assert str(Perm.REPORTS_DELETE) in self._get_perms(inner)

    def test_delete_report_requires_reports_delete(self):
        inner = self._get_inner(delete_report)
        assert "require_permission" in inner.__qualname__
        assert str(Perm.REPORTS_DELETE) in self._get_perms(inner)

    def test_bulk_delete_requires_reports_delete(self):
        inner = self._get_inner(bulk_delete_reports)
        assert "require_permission" in inner.__qualname__
        assert str(Perm.REPORTS_DELETE) in self._get_perms(inner)

    def test_get_report_uses_get_current_user(self):
        """Read endpoints should NOT require require_permission."""
        inner = self._get_inner(get_report)
        assert "require_permission" not in inner.__qualname__

    def test_list_goals_uses_get_current_user(self):
        inner = self._get_inner(list_goals)
        assert "require_permission" not in inner.__qualname__

    def test_copy_goal_to_account_requires_reports_write(self):
        inner = self._get_inner(copy_goal_to_account)
        assert "require_permission" in inner.__qualname__
        assert str(Perm.REPORTS_WRITE) in self._get_perms(inner)


# ---------------------------------------------------------------------------
# copy_goal_to_account tests
# ---------------------------------------------------------------------------


class TestCopyGoalToAccount:
    """Tests for POST /api/reports/goals/{goal_id}/copy-to-account."""

    @pytest.mark.asyncio
    async def test_copy_goal_copies_fields_and_clears_achieved_at(self, db_session):
        """Happy path: copying a balance goal preserves config on target account."""
        user = await _make_user(db_session, "copy_goal_happy@example.com")
        src_acct = await _make_account(db_session, user.id, name="Coinbase")
        dst_acct = Account(
            user_id=user.id, name="Paper Trading", type="cex",
            exchange="paper", is_paper_trading=True, is_active=True,
        )
        db_session.add(dst_acct)
        await db_session.flush()

        goal = await _make_goal(
            db_session, user.id, account_id=src_acct.id,
            name="Reach 1 BTC", target_type="balance", target_currency="BTC",
            target_value=1.0, time_horizon_months=24,
        )
        goal.achieved_at = utcnow()
        goal.chart_horizon = "full"
        goal.show_minimap = False
        goal.minimap_threshold_days = 60
        await db_session.flush()

        copied = await copy_goal_to_account(
            goal_id=goal.id, target_account_id=dst_acct.id,
            db=db_session, current_user=user,
        )

        assert copied["id"] != goal.id
        assert copied["account_id"] == dst_acct.id
        assert copied["name"] == "Reach 1 BTC"
        assert copied["target_type"] == "balance"
        assert copied["target_currency"] == "BTC"
        assert copied["target_value"] == pytest.approx(1.0)
        assert copied["time_horizon_months"] == 24
        assert copied["achieved_at"] is None
        assert copied["chart_horizon"] == "full"
        assert copied["show_minimap"] is False
        assert copied["minimap_threshold_days"] == 60
        assert goal.account_id == src_acct.id

    @pytest.mark.asyncio
    async def test_copy_expenses_goal_copies_all_items_and_recalculates_target(self, db_session):
        """Happy path: expenses goal copies expense & savings items and recalculates target."""
        from datetime import date
        from sqlalchemy import select

        user = await _make_user(db_session, "copy_expenses@example.com")
        src_acct = await _make_account(db_session, user.id, name="Live")
        dst_acct = Account(
            user_id=user.id, name="Paper Trading", type="cex",
            exchange="paper", is_paper_trading=True, is_active=True,
        )
        db_session.add(dst_acct)
        await db_session.flush()

        goal = await _make_goal(
            db_session, user.id, account_id=src_acct.id,
            name="Make Employment Optional", target_type="expenses",
            target_currency="USD", target_value=1.0, time_horizon_months=27,
        )
        goal.expense_period = "monthly"
        goal.tax_withholding_pct = 37.0
        goal.expense_sort_mode = "amount_asc"
        await db_session.flush()

        item1 = ExpenseItem(
            goal_id=goal.id, user_id=user.id, category="Utilities",
            name="Internet", amount=100.0, frequency="monthly",
            due_day=15, sort_order=0, amount_mode="fixed", item_type="expense",
        )
        item2 = ExpenseItem(
            goal_id=goal.id, user_id=user.id, category="Donations",
            name="Tithes", amount=0.0, frequency="monthly",
            sort_order=1, amount_mode="percent_of_income",
            percent_of_income=10.0, percent_basis="post_tax", item_type="expense",
        )
        item3 = ExpenseItem(
            goal_id=goal.id, user_id=user.id, category="Buffer",
            name="Emergency Fund", amount=0.0, frequency="monthly",
            sort_order=2, amount_mode="fixed", item_type="savings_target",
            savings_target_amount=500.0, savings_target_date=date(2027, 1, 1),
            savings_is_recurring=True, savings_recurrence_months=12,
            savings_current_balance=50.0,
        )
        db_session.add_all([item1, item2, item3])
        await db_session.flush()

        copied = await copy_goal_to_account(
            goal_id=goal.id, target_account_id=dst_acct.id,
            db=db_session, current_user=user,
        )

        assert copied["name"] == "Make Employment Optional"
        assert copied["expense_period"] == "monthly"
        assert copied["tax_withholding_pct"] == pytest.approx(37.0)
        assert copied["expense_sort_mode"] == "amount_asc"
        assert copied["expense_item_count"] == 3
        assert copied["savings_target_count"] == 1
        assert copied["target_value"] == pytest.approx(100.0)

        items_res = await db_session.execute(
            select(ExpenseItem)
            .where(ExpenseItem.goal_id == copied["id"])
            .order_by(ExpenseItem.sort_order)
        )
        copied_items = items_res.scalars().all()
        assert len(copied_items) == 3
        assert [i.name for i in copied_items] == ["Internet", "Tithes", "Emergency Fund"]
        assert copied_items[1].percent_of_income == pytest.approx(10.0)
        assert copied_items[2].savings_target_amount == pytest.approx(500.0)
        assert copied_items[2].savings_is_recurring is True
        assert copied_items[2].savings_current_balance == pytest.approx(50.0)

    @pytest.mark.asyncio
    async def test_copy_goal_handles_duplicate_names_with_copy_suffix(self, db_session):
        """Edge case: exact name first, then ' (Copy)', then ' (Copy 2)'."""
        user = await _make_user(db_session, "copy_dup@example.com")
        src_acct = await _make_account(db_session, user.id, name="Live")
        dst_acct = await _make_account(db_session, user.id, name="Paper")
        goal = await _make_goal(db_session, user.id, account_id=src_acct.id, name="Freedom")

        ack = GoalCopyRequest(acknowledge_live_risk=True)
        first = await copy_goal_to_account(
            goal_id=goal.id, target_account_id=dst_acct.id, body=ack,
            db=db_session, current_user=user,
        )
        second = await copy_goal_to_account(
            goal_id=goal.id, target_account_id=dst_acct.id, body=ack,
            db=db_session, current_user=user,
        )
        third = await copy_goal_to_account(
            goal_id=goal.id, target_account_id=dst_acct.id, body=ack,
            db=db_session, current_user=user,
        )

        assert first["name"] == "Freedom"
        assert second["name"] == "Freedom (Copy)"
        assert third["name"] == "Freedom (Copy 2)"

    @pytest.mark.asyncio
    async def test_copy_goal_truncates_long_name_for_copy_suffix(self, db_session):
        """Edge case: 200-char goal name still fits within 200 chars when suffixed."""
        user = await _make_user(db_session, "copy_long@example.com")
        src_acct = await _make_account(db_session, user.id, name="Live")
        dst_acct = await _make_account(db_session, user.id, name="Paper")
        long_name = "A" * 200
        goal = await _make_goal(db_session, user.id, account_id=src_acct.id, name=long_name)

        ack = GoalCopyRequest(acknowledge_live_risk=True)
        first = await copy_goal_to_account(
            goal_id=goal.id, target_account_id=dst_acct.id, body=ack,
            db=db_session, current_user=user,
        )
        second = await copy_goal_to_account(
            goal_id=goal.id, target_account_id=dst_acct.id, body=ack,
            db=db_session, current_user=user,
        )
        assert first["name"] == long_name
        assert len(second["name"]) <= 200
        assert second["name"].endswith(" (Copy)")

    @pytest.mark.asyncio
    async def test_copy_goal_rejects_same_account_and_inactive_account(self, db_session):
        """Failure cases: copying to same account or inactive account returns 400."""
        user = await _make_user(db_session, "copy_fail_400@example.com")
        src_acct = await _make_account(db_session, user.id, name="Live")
        inactive_acct = Account(
            user_id=user.id, name="Old", type="cex", exchange="coinbase", is_active=False,
        )
        db_session.add(inactive_acct)
        await db_session.flush()
        goal = await _make_goal(db_session, user.id, account_id=src_acct.id, name="Test")

        with pytest.raises(HTTPException) as exc_same:
            await copy_goal_to_account(
                goal_id=goal.id, target_account_id=src_acct.id, db=db_session, current_user=user,
            )
        assert exc_same.value.status_code == 400

        with pytest.raises(HTTPException) as exc_inactive:
            await copy_goal_to_account(
                goal_id=goal.id, target_account_id=inactive_acct.id, db=db_session, current_user=user,
            )
        assert exc_inactive.value.status_code == 400

    @pytest.mark.asyncio
    async def test_copy_goal_cross_user_isolation_and_observer_denied(self, db_session):
        """Security: user B cannot copy user A's goal or write into user A's account."""
        owner = await _make_user(db_session, "copy_owner@example.com", superuser=False)
        other = await _make_user(db_session, "copy_other@example.com", superuser=False)
        observer = await _make_user(db_session, "copy_observer@example.com", superuser=False)

        owner_src = await _make_account(db_session, owner.id, name="Owner Live")
        owner_dst = await _make_account(db_session, owner.id, name="Owner Paper")
        other_acct = await _make_account(db_session, other.id, name="Other Live")
        goal = await _make_goal(db_session, owner.id, account_id=owner_src.id, name="Private")

        db_session.add(AccountMembership(
            account_id=owner_dst.id, user_id=observer.id, role="observer",
        ))
        db_session.add(AccountMembership(
            account_id=owner_src.id, user_id=observer.id, role="observer",
        ))
        await db_session.flush()

        # Unrelated user cannot see source goal -> 404
        with pytest.raises(HTTPException) as exc_src:
            await copy_goal_to_account(
                goal_id=goal.id, target_account_id=other_acct.id, db=db_session, current_user=other,
            )
        assert exc_src.value.status_code == 404

        # Owner cannot copy into unrelated user's account -> 404
        with pytest.raises(HTTPException) as exc_dst:
            await copy_goal_to_account(
                goal_id=goal.id, target_account_id=other_acct.id, db=db_session, current_user=owner,
            )
        assert exc_dst.value.status_code == 404

        # Observer on owner's accounts cannot write to target account -> 403
        with pytest.raises(HTTPException) as exc_obs:
            await copy_goal_to_account(
                goal_id=goal.id, target_account_id=owner_dst.id, db=db_session, current_user=observer,
            )
        assert exc_obs.value.status_code == 403

    @pytest.mark.asyncio
    async def test_copy_goal_with_include_schedules_clones_only_target_goal_link(self, db_session):
        """Happy path: include_schedules copies linked schedules without leaking other source goals."""
        from sqlalchemy import select

        user = await _make_user(db_session, "copy_sched_all@example.com")
        src_acct = await _make_account(db_session, user.id, name="Live")
        dst_acct = await _make_account(db_session, user.id, name="Paper")

        goal = await _make_goal(db_session, user.id, account_id=src_acct.id, name="Freedom")
        other_src_goal = await _make_goal(db_session, user.id, account_id=src_acct.id, name="Other")

        sched = ReportSchedule(
            user_id=user.id,
            account_id=src_acct.id,
            name="Weekly Report",
            periodicity="Weekly (Monday)",
            schedule_type="weekly",
            schedule_days="[0]",
            period_window="full_prior",
            is_enabled=True,
            show_expense_lookahead=True,
            recipients=[{"email": "a@example.com", "color_scheme": "emerald"}],
            ai_provider="claude",
            generate_ai_summary=True,
            last_run_at=utcnow(),
            chart_horizon="full",
            chart_lookahead_multiplier=1.5,
            show_minimap=False,
            retention_count=10,
            retention_days=90,
        )
        db_session.add(sched)
        await db_session.flush()
        db_session.add_all([
            ReportScheduleGoal(schedule_id=sched.id, goal_id=goal.id),
            ReportScheduleGoal(schedule_id=sched.id, goal_id=other_src_goal.id),
        ])
        await db_session.flush()

        copied = await copy_goal_to_account(
            goal_id=goal.id,
            target_account_id=dst_acct.id,
            body=GoalCopyRequest(include_schedules=True, acknowledge_live_risk=True),
            db=db_session,
            current_user=user,
        )

        assert len(copied["copied_schedules"]) == 1
        cs = copied["copied_schedules"][0]
        assert cs["id"] != sched.id
        assert cs["account_id"] == dst_acct.id
        assert cs["name"] == "Weekly Report"
        assert cs["goal_ids"] == [copied["id"]]
        assert cs["last_run_at"] is None
        assert cs["next_run_at"] is not None
        assert cs["ai_provider"] == "claude"
        assert cs["retention_count"] == 10

        links_res = await db_session.execute(
            select(ReportScheduleGoal.goal_id).where(ReportScheduleGoal.schedule_id == cs["id"])
        )
        assert list(links_res.scalars().all()) == [copied["id"]]

    @pytest.mark.asyncio
    async def test_copy_goal_with_selected_schedule_ids_and_duplicate_name_suffix(self, db_session):
        """Edge case: copies only selected schedule_ids and suffixes duplicate schedule names."""
        user = await _make_user(db_session, "copy_sched_sel@example.com")
        src_acct = await _make_account(db_session, user.id, name="Live")
        dst_acct = await _make_account(db_session, user.id, name="Paper")
        goal = await _make_goal(db_session, user.id, account_id=src_acct.id, name="Freedom")

        s1 = await _make_schedule(db_session, user.id, account_id=src_acct.id, name="Weekly Report")
        s2 = await _make_schedule(db_session, user.id, account_id=src_acct.id, name="Monthly Report")
        existing_dst = await _make_schedule(
            db_session, user.id, account_id=dst_acct.id, name="Weekly Report",
        )
        assert existing_dst.id is not None
        db_session.add_all([
            ReportScheduleGoal(schedule_id=s1.id, goal_id=goal.id),
            ReportScheduleGoal(schedule_id=s2.id, goal_id=goal.id),
        ])
        await db_session.flush()

        copied = await copy_goal_to_account(
            goal_id=goal.id,
            target_account_id=dst_acct.id,
            body=GoalCopyRequest(schedule_ids=[s1.id], acknowledge_live_risk=True),
            db=db_session,
            current_user=user,
        )

        assert [s["name"] for s in copied["copied_schedules"]] == ["Weekly Report (Copy)"]

    @pytest.mark.asyncio
    async def test_copy_goal_rejects_unlinked_schedule_id(self, db_session):
        """Failure case: passing a schedule_id not linked to the source goal raises 400."""
        user = await _make_user(db_session, "copy_sched_bad@example.com")
        src_acct = await _make_account(db_session, user.id, name="Live")
        dst_acct = await _make_account(db_session, user.id, name="Paper")
        goal = await _make_goal(db_session, user.id, account_id=src_acct.id, name="Freedom")
        unrelated = await _make_schedule(
            db_session, user.id, account_id=src_acct.id, name="Unrelated",
        )

        with pytest.raises(HTTPException) as exc:
            await copy_goal_to_account(
                goal_id=goal.id,
                target_account_id=dst_acct.id,
                body=GoalCopyRequest(
                    schedule_ids=[unrelated.id], acknowledge_live_risk=True,
                ),
                db=db_session,
                current_user=user,
            )
        assert exc.value.status_code == 400


class TestLinkedGoalBalanceIsPerAccount:
    """Decision 1: savings_current_balance never syncs; siblings keep their own value."""

    @pytest.mark.asyncio
    async def test_linked_clone_and_sync_ignore_balance(self, db_session):
        """Manual-only sync: expense create/update stay local; sync carries everything but balance."""
        from sqlalchemy import select
        from app.reports_routers._shared import GoalSyncRequest
        from app.reports_routers.goals_router import sync_goal_to_linked
        from app.routers.reports_generation_router import (
            ExpenseItemCreate,
            ExpenseItemUpdate,
            create_expense_item,
            update_expense_item,
        )

        user = await _make_user(db_session, "link_bal@example.com")
        src_acct = await _make_account(db_session, user.id, name="Live")
        dst_acct = await _make_account(db_session, user.id, name="Paper")
        goal = await _make_goal(
            db_session, user.id, account_id=src_acct.id, name="Savings",
            target_type="expenses", target_value=1.0,
        )

        # dst is a live (non-paper) account: linking requires the risk acknowledgement.
        with pytest.raises(HTTPException) as exc_info:
            await copy_goal_to_account(
                goal_id=goal.id,
                body=GoalCopyRequest(target_account_ids=[dst_acct.id], link=True),
                db=db_session,
                current_user=user,
            )
        assert exc_info.value.status_code == 400

        copied = await copy_goal_to_account(
            goal_id=goal.id,
            body=GoalCopyRequest(
                target_account_ids=[dst_acct.id], link=True,
                acknowledge_live_risk=True,
            ),
            db=db_session,
            current_user=user,
        )
        assert copied["link_group_id"] is not None
        assert copied["in_sync"] is True
        clone_id = copied["id"]

        item = await create_expense_item(
            goal_id=goal.id,
            body=ExpenseItemCreate(
                category="Buffer", name="Emergency Fund", amount=0.0, frequency="monthly",
                item_type="savings_target", savings_target_amount=1200.0,
                savings_target_date="2027-06-01", savings_current_balance=300.0,
            ),
            db=db_session,
            current_user=user,
        )

        # Nothing propagates automatically.
        sib_items = (await db_session.execute(
            select(ExpenseItem).where(ExpenseItem.goal_id == clone_id)
        )).scalars().all()
        assert sib_items == []

        # Manual sync creates the sibling item with a zero balance.
        await sync_goal_to_linked(
            goal_id=goal.id,
            body=GoalSyncRequest(acknowledge_live_risk=True),
            db=db_session,
            current_user=user,
        )
        sib_items = (await db_session.execute(
            select(ExpenseItem).where(ExpenseItem.goal_id == clone_id)
        )).scalars().all()
        assert len(sib_items) == 1
        assert (sib_items[0].savings_current_balance or 0.0) == pytest.approx(0.0)

        # Update stays local; the next manual sync carries the definition but not the balance.
        await update_expense_item(
            goal_id=goal.id,
            item_id=item["id"],
            body=ExpenseItemUpdate(name="Rainy Day Fund", savings_current_balance=500.0),
            db=db_session,
            current_user=user,
        )
        await db_session.refresh(sib_items[0])
        assert sib_items[0].name == "Emergency Fund"
        await sync_goal_to_linked(
            goal_id=goal.id,
            body=GoalSyncRequest(acknowledge_live_risk=True),
            db=db_session,
            current_user=user,
        )
        await db_session.refresh(sib_items[0])
        assert sib_items[0].name == "Rainy Day Fund"
        assert (sib_items[0].savings_current_balance or 0.0) == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# delete_goal / delete_schedule with delete_linked=true
# ---------------------------------------------------------------------------


class TestDeleteLinkedSiblings:
    """Opt-in 'also delete linked siblings' for goal/schedule deletion."""

    async def _make_linked_goals(self, db_session, user, group="grp-1"):
        acct_a = await _make_account(db_session, user.id, name="Linked A")
        acct_b = await _make_account(db_session, user.id, name="Linked B")
        goal_a = await _make_goal(db_session, user.id, account_id=acct_a.id, name="Goal A")
        goal_b = await _make_goal(db_session, user.id, account_id=acct_b.id, name="Goal B")
        goal_a.link_group_id = group
        goal_b.link_group_id = group
        await db_session.flush()
        return acct_a, acct_b, goal_a, goal_b

    @pytest.mark.asyncio
    async def test_default_detaches_only(self, db_session):
        """Default: target deleted, linked sibling survives (unlinked by singleton cleanup)."""
        user = await _make_user(db_session, "dls_default@example.com")
        _, _, goal_a, goal_b = await self._make_linked_goals(db_session, user)

        result = await delete_goal(goal_id=goal_a.id, db=db_session, current_user=user)

        assert result == {"detail": "Goal deleted", "deleted_linked_ids": []}
        assert await db_session.get(ReportGoal, goal_a.id) is None
        survivor = await db_session.get(ReportGoal, goal_b.id)
        assert survivor is not None
        await db_session.refresh(survivor)
        assert survivor.link_group_id is None

    @pytest.mark.asyncio
    async def test_true_deletes_siblings_and_cascades_expense_items(self, db_session):
        """delete_linked=true: siblings deleted, ORM cascade removes their expense items."""
        from sqlalchemy import select

        user = await _make_user(db_session, "dls_cascade@example.com")
        _, _, goal_a, goal_b = await self._make_linked_goals(db_session, user, group="grp-cascade")
        db_session.add(ExpenseItem(
            goal_id=goal_b.id, user_id=user.id, category="Rent",
            name="Rent", amount=500.0, frequency="monthly",
        ))
        await db_session.flush()

        result = await delete_goal(
            goal_id=goal_a.id, delete_linked=True, db=db_session, current_user=user,
        )

        assert result["detail"] == "Goal deleted"
        assert result["deleted_linked_ids"] == [goal_b.id]
        assert await db_session.get(ReportGoal, goal_a.id) is None
        assert await db_session.get(ReportGoal, goal_b.id) is None
        remaining_items = (await db_session.execute(
            select(ExpenseItem).where(ExpenseItem.goal_id == goal_b.id)
        )).scalars().all()
        assert remaining_items == []

    @pytest.mark.asyncio
    async def test_true_with_unwritable_sibling_deletes_nothing(self, db_session):
        """All-or-nothing: a sibling the caller cannot write to 403s before anything is deleted."""
        from app.models.sharing import AccountMembership

        owner = await _make_user(db_session, "dls_owner@example.com")
        manager = await _make_user(db_session, "dls_mgr@example.com")
        acct_a = await _make_account(db_session, owner.id, name="Owner A")
        acct_b = await _make_account(db_session, owner.id, name="Owner B")
        db_session.add_all([
            AccountMembership(
                account_id=acct_a.id, user_id=manager.id, role="manager",
                invited_by_user_id=owner.id, expires_at=None,
            ),
            AccountMembership(
                account_id=acct_b.id, user_id=manager.id, role="observer",
                invited_by_user_id=owner.id, expires_at=None,
            ),
        ])
        await db_session.flush()
        goal_a = await _make_goal(db_session, owner.id, account_id=acct_a.id, name="Goal A")
        goal_b = await _make_goal(db_session, owner.id, account_id=acct_b.id, name="Goal B")
        goal_a.link_group_id = "grp-mixed"
        goal_b.link_group_id = "grp-mixed"
        await db_session.flush()

        with pytest.raises(HTTPException) as exc:
            await delete_goal(
                goal_id=goal_a.id, delete_linked=True, db=db_session, current_user=manager,
            )
        assert exc.value.status_code == 403
        assert await db_session.get(ReportGoal, goal_a.id) is not None
        assert await db_session.get(ReportGoal, goal_b.id) is not None
        await db_session.refresh(goal_a)
        await db_session.refresh(goal_b)
        assert goal_a.link_group_id == "grp-mixed"
        assert goal_b.link_group_id == "grp-mixed"

    @pytest.mark.asyncio
    async def test_true_on_unlinked_goal_is_plain_delete(self, db_session):
        """delete_linked=true with no link_group_id behaves exactly like false."""
        user = await _make_user(db_session, "dls_plain@example.com")
        goal = await _make_goal(db_session, user.id)
        assert goal.link_group_id is None

        result = await delete_goal(
            goal_id=goal.id, delete_linked=True, db=db_session, current_user=user,
        )

        assert result == {"detail": "Goal deleted", "deleted_linked_ids": []}
        assert await db_session.get(ReportGoal, goal.id) is None

    @pytest.mark.asyncio
    async def test_schedule_default_detaches_only(self, db_session):
        """Default: target schedule deleted, linked sibling survives."""
        user = await _make_user(db_session, "dls_sched_def@example.com")
        sched_a = await _make_schedule(db_session, user.id, name="Sched A")
        sched_b = await _make_schedule(db_session, user.id, name="Sched B")
        sched_a.link_group_id = "sched-grp-1"
        sched_b.link_group_id = "sched-grp-1"
        await db_session.flush()

        result = await delete_schedule(schedule_id=sched_a.id, db=db_session, current_user=user)

        assert result == {"detail": "Schedule deleted", "deleted_linked_ids": []}
        assert await db_session.get(ReportSchedule, sched_a.id) is None
        assert await db_session.get(ReportSchedule, sched_b.id) is not None

    @pytest.mark.asyncio
    async def test_schedule_true_deletes_siblings(self, db_session):
        """delete_linked=true: every schedule in the group is deleted."""
        user = await _make_user(db_session, "dls_sched_true@example.com")
        sched_a = await _make_schedule(db_session, user.id, name="Sched A")
        sched_b = await _make_schedule(db_session, user.id, name="Sched B")
        sched_a.link_group_id = "sched-grp-2"
        sched_b.link_group_id = "sched-grp-2"
        await db_session.flush()

        result = await delete_schedule(
            schedule_id=sched_a.id, delete_linked=True, db=db_session, current_user=user,
        )

        assert result["detail"] == "Schedule deleted"
        assert result["deleted_linked_ids"] == [sched_b.id]
        assert await db_session.get(ReportSchedule, sched_a.id) is None
        assert await db_session.get(ReportSchedule, sched_b.id) is None


class TestBulkDeleteAccountScoping:
    """Server half of Frontend H1: when the bulk-delete request carries an
    account_id, reports belonging to a different account (or user) must
    not be deletable through it."""

    @pytest.mark.asyncio
    async def test_bulk_delete_with_account_id_skips_other_account(self, db_session):
        user = await _make_user(db_session, "bdacct1@example.com")
        acct_a = await _make_account(db_session, user.id, "Acct A")
        acct_b = await _make_account(db_session, user.id, "Acct B")
        mine_a = await _make_report(db_session, user.id, account_id=acct_a.id)
        mine_b = await _make_report(db_session, user.id, account_id=acct_b.id)

        body = BulkDeleteRequest(report_ids=[mine_a.id, mine_b.id])
        result = await bulk_delete_reports(
            body=body, db=db_session, current_user=user, account_id=acct_a.id,
        )
        assert result["deleted"] == 1

        from sqlalchemy import select as sa_select
        exists = await db_session.execute(
            sa_select(Report).where(Report.id == mine_b.id)
        )
        assert exists.scalar_one_or_none() is not None

    @pytest.mark.asyncio
    async def test_bulk_delete_with_account_id_skips_other_user(self, db_session):
        u1 = await _make_user(db_session, "bdacct2@example.com")
        u2 = await _make_user(db_session, "bdacct3@example.com")
        acct = await _make_account(db_session, u1.id, "Acct")
        theirs = await _make_report(db_session, u2.id, account_id=acct.id)

        body = BulkDeleteRequest(report_ids=[theirs.id])
        with pytest.raises(HTTPException) as exc:
            await bulk_delete_reports(
                body=body, db=db_session, current_user=u1, account_id=acct.id,
            )
        assert exc.value.status_code == 404
