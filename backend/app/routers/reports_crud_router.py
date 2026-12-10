"""
Reports CRUD Router

CRUD endpoints for financial goals, report schedules,
and viewing/downloading generated reports.
"""

import json
from app.utils.timeutil import NaiveUtcDatetime, utcnow
import logging
from typing import Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import and_, delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import selectinload

from app.auth.dependencies import get_current_user, require_permission, Perm
from app.database import get_db, get_read_db
from app.models import (
    Account,
    AIProviderCredential,
    ExpenseItem,
    Report,
    ReportGoal,
    ReportSchedule,
    ReportScheduleGoal,
    User,
)
from app.services.account.account_access import (
    accessible_account_ids,
    accessible_accounts_filter,
    manager_accounts_filter,
)
from app.services.reports.report_access import (
    get_accessible_goal,
    get_writable_goal,
    get_writable_schedule,
    report_to_dict,
)
from app.services.reports.report_ai_service import get_report_ai_provider_options
from app.services.reports.report_link_service import (
    clone_goal_to_account,
    clone_schedule_to_account,
    ensure_live_ack_for_account_ids,
    get_linked_accounts_map,
    goal_sync_diff,
    goals_in_sync_map,
    resolve_writable_target_accounts,
    schedule_sync_diff,
    schedules_in_sync_map,
    sync_linked_goal_update,
    sync_linked_schedule_update,
    unlink_goal,
    unlink_schedule,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/reports", tags=["reports"])

_REPORT_AI_PROVIDER_PATTERN = "^(claude|openai|gemini|grok|groq)$"


async def _resolve_report_user_id(
    db: AsyncSession, current_user_id: int, account_id: Optional[int]
) -> int:
    """
    Return the user_id to use when querying report rows.

    Goals, schedules, and history are stored with the account OWNER's user_id.
    When a member (observer/manager) requests data for a specific account, we
    resolve the owner's user_id so the query returns the correct rows.

    When no account_id is given, returns current_user_id (observer sees only
    their own records, which is the correct behaviour for unscoped requests).
    """
    if account_id is None:
        return current_user_id

    result = await db.execute(
        select(Account.user_id).where(
            Account.id == account_id,
            accessible_accounts_filter(current_user_id),
        )
    )
    row = result.first()
    if not row:
        raise HTTPException(status_code=404, detail=f"Account {account_id} not found or not accessible")
    return row[0]


# ----- Pydantic Schemas -----

class GoalCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    target_type: str = Field(..., pattern="^(balance|profit|both|income|expenses)$")
    target_currency: str = Field("USD", pattern="^(USD|BTC)$")
    target_value: float = Field(..., gt=0)
    target_balance_value: Optional[float] = None
    target_profit_value: Optional[float] = None
    income_period: Optional[str] = Field(
        None, pattern="^(daily|weekly|monthly|yearly)$"
    )
    expense_period: Optional[str] = Field(
        None, pattern="^(weekly|monthly|quarterly|yearly)$"
    )
    tax_withholding_pct: Optional[float] = Field(None, ge=0, le=100)
    expense_sort_mode: Optional[str] = Field(
        None, pattern="^(amount_asc|amount_desc|custom)$"
    )
    time_horizon_months: int = Field(..., ge=1, le=120)
    target_date: Optional[NaiveUtcDatetime] = None
    account_id: Optional[int] = None
    link_account_ids: Optional[List[int]] = Field(
        None, description="Also create linked goals on these accounts (shared link_group_id)",
    )
    acknowledge_live_risk: bool = Field(
        False, description="Required when any link_account_ids target is non-paper (live)",
    )
    chart_horizon: Optional[str] = Field("auto", pattern=r"^(auto|elapsed|full|[0-9]+)$")
    show_minimap: Optional[bool] = True  # Legacy; minimap now controlled per schedule
    minimap_threshold_days: Optional[int] = Field(90, ge=1)

    @model_validator(mode="after")
    def validate_goal_fields(self):
        if self.target_type == "income" and not self.income_period:
            raise ValueError("income_period is required when target_type is 'income'")
        if self.target_type == "expenses" and not self.expense_period:
            raise ValueError("expense_period is required when target_type is 'expenses'")
        return self


class GoalUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=200)
    target_type: Optional[str] = Field(None, pattern="^(balance|profit|both|income|expenses)$")
    target_currency: Optional[str] = Field(None, pattern="^(USD|BTC)$")
    target_value: Optional[float] = Field(None, gt=0)
    target_balance_value: Optional[float] = None
    target_profit_value: Optional[float] = None
    income_period: Optional[str] = Field(
        None, pattern="^(daily|weekly|monthly|yearly)$"
    )
    expense_period: Optional[str] = Field(
        None, pattern="^(weekly|monthly|quarterly|yearly)$"
    )
    tax_withholding_pct: Optional[float] = Field(None, ge=0, le=100)
    expense_sort_mode: Optional[str] = Field(
        None, pattern="^(amount_asc|amount_desc|custom)$"
    )
    time_horizon_months: Optional[int] = Field(None, ge=1, le=120)
    start_date: Optional[NaiveUtcDatetime] = None
    target_date: Optional[NaiveUtcDatetime] = None
    is_active: Optional[bool] = None
    chart_horizon: Optional[str] = Field(None, pattern=r"^(auto|elapsed|full|[0-9]+)$")
    show_minimap: Optional[bool] = None  # Legacy; minimap now controlled per schedule
    minimap_threshold_days: Optional[int] = Field(None, ge=1)


class RecipientItem(BaseModel):
    email: str = Field(..., min_length=5)
    color_scheme: str = Field(
        "dark", pattern="^(dark|clean)$",
    )


class ScheduleCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    # New flexible schedule fields (primary)
    schedule_type: str = Field(
        ..., pattern="^(daily|weekly|monthly|quarterly|yearly)$"
    )
    schedule_days: Optional[List[int]] = None
    quarter_start_month: Optional[int] = Field(None, ge=1, le=12)
    period_window: str = Field(
        "full_prior",
        pattern="^(full_prior|wtd|mtd|qtd|ytd|trailing)$",
    )
    lookback_value: Optional[int] = Field(None, ge=1)
    lookback_unit: Optional[str] = Field(
        None, pattern="^(days|weeks|months|years)$"
    )
    force_standard_days: Optional[List[int]] = None
    # Legacy periodicity — auto-generated if not provided
    periodicity: Optional[str] = None
    account_id: Optional[int] = None
    recipients: List[RecipientItem] = Field(default_factory=list)
    ai_provider: Optional[str] = Field(
        None, pattern=_REPORT_AI_PROVIDER_PATTERN
    )
    generate_ai_summary: bool = True
    goal_ids: List[int] = Field(default_factory=list)
    is_enabled: bool = True
    show_expense_lookahead: bool = True
    chart_horizon: Optional[str] = Field("auto", pattern=r"^(auto|elapsed|full|[0-9]+)$")
    chart_lookahead_multiplier: Optional[float] = Field(1.0, ge=0.01, le=10.0)
    show_minimap: Optional[bool] = True
    retention_count: Optional[int] = Field(None, ge=1)
    retention_days: Optional[int] = Field(None, ge=1)

    @model_validator(mode="after")
    def validate_schedule_fields(self):
        if (
            self.schedule_type == "quarterly"
            and self.quarter_start_month is None
        ):
            self.quarter_start_month = 1
        if self.period_window == "trailing":
            if not self.lookback_value:
                raise ValueError(
                    "lookback_value is required when "
                    "period_window is 'trailing'"
                )
            if not self.lookback_unit:
                self.lookback_unit = "days"
        return self


class ScheduleUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=200)
    schedule_type: Optional[str] = Field(
        None, pattern="^(daily|weekly|monthly|quarterly|yearly)$"
    )
    schedule_days: Optional[List[int]] = None
    quarter_start_month: Optional[int] = Field(None, ge=1, le=12)
    period_window: Optional[str] = Field(
        None,
        pattern="^(full_prior|wtd|mtd|qtd|ytd|trailing)$",
    )
    lookback_value: Optional[int] = Field(None, ge=1)
    lookback_unit: Optional[str] = Field(
        None, pattern="^(days|weeks|months|years)$"
    )
    force_standard_days: Optional[List[int]] = None
    periodicity: Optional[str] = None
    account_id: Optional[int] = None
    recipients: Optional[List[RecipientItem]] = None
    ai_provider: Optional[str] = Field(None, pattern=_REPORT_AI_PROVIDER_PATTERN)
    generate_ai_summary: Optional[bool] = None
    goal_ids: Optional[List[int]] = None
    is_enabled: Optional[bool] = None
    show_expense_lookahead: Optional[bool] = None
    chart_horizon: Optional[str] = Field(None, pattern=r"^(auto|elapsed|full|[0-9]+)$")
    chart_lookahead_multiplier: Optional[float] = Field(None, ge=0.01, le=10.0)
    show_minimap: Optional[bool] = None
    retention_count: Optional[int] = Field(None, ge=1)
    retention_days: Optional[int] = Field(None, ge=1)


class BulkDeleteRequest(BaseModel):
    report_ids: List[int] = Field(..., min_length=1, max_length=100)


# ----- Helper Functions -----

def _normalize_recipient_for_api(item) -> dict:
    """
    Normalize a stored recipient to {email, color_scheme} dict.

    Handles legacy plain string format and old object format.
    """
    if isinstance(item, dict) and "email" in item:
        return {
            "email": item["email"],
            "color_scheme": item.get("color_scheme", "dark"),
        }
    return {"email": str(item), "color_scheme": "dark"}


def _goal_to_dict(
    goal: ReportGoal,
    linked_account_ids: Optional[List[int]] = None,
    in_sync: Optional[bool] = None,
) -> dict:
    d = {
        "id": goal.id,
        "account_id": goal.account_id,
        "name": goal.name,
        "target_type": goal.target_type,
        "target_currency": goal.target_currency,
        "target_value": goal.target_value,
        "target_balance_value": goal.target_balance_value,
        "target_profit_value": goal.target_profit_value,
        "income_period": goal.income_period,
        "expense_period": goal.expense_period,
        "tax_withholding_pct": goal.tax_withholding_pct or 0,
        "expense_sort_mode": goal.expense_sort_mode or "amount_asc",
        "time_horizon_months": goal.time_horizon_months,
        "start_date": goal.start_date.isoformat() if goal.start_date else None,
        "target_date": goal.target_date.isoformat() if goal.target_date else None,
        "is_active": goal.is_active,
        "achieved_at": goal.achieved_at.isoformat() if goal.achieved_at else None,
        "created_at": goal.created_at.isoformat() if goal.created_at else None,
        "chart_horizon": goal.chart_horizon or "auto",
        "show_minimap": goal.show_minimap if goal.show_minimap is not None else True,
        "minimap_threshold_days": goal.minimap_threshold_days or 90,
        "link_group_id": getattr(goal, "link_group_id", None),
        "linked_account_ids": list(linked_account_ids) if linked_account_ids else [],
        # Drift indicator: True when unlinked or matching every linked sibling.
        "in_sync": in_sync,
    }
    # Include expense item count split (only if relationship is already loaded)
    if goal.target_type == "expenses":
        state = sa_inspect(goal)
        if "expense_items" not in state.unloaded:
            items = goal.expense_items or []
            active_items = [i for i in items if getattr(i, "is_active", True)]
            d["expense_item_count"] = len(active_items)
            d["savings_target_count"] = sum(
                1 for i in active_items if getattr(i, "item_type", "expense") == "savings_target"
            )
            # Recompute target_value from items instead of trusting stale cached value.
            # Only fixed-amount expense items contribute; savings targets (amount=0)
            # and percent_of_income items are excluded from this total.
            from app.services.expense_service import normalize_to_monthly, normalize_monthly_to_period
            period = goal.expense_period or "monthly"
            # Sum in id order: float addition is order-sensitive and the Rust
            # port sums in id order, so both sides must agree deterministically
            # (a 1-ulp difference flips the rounded cent at .xx5 boundaries).
            total_monthly = sum(
                normalize_to_monthly(i.amount, i.frequency, getattr(i, "frequency_n", None))
                for i in sorted(active_items, key=lambda i: getattr(i, "id", 0) or 0)
                if (getattr(i, "amount_mode", "fixed") or "fixed") == "fixed"
                and (getattr(i, "item_type", "expense") or "expense") == "expense"
                and i.amount > 0
            )
            if total_monthly > 0:
                d["target_value"] = round(normalize_monthly_to_period(total_monthly, period), 2)
        else:
            d["expense_item_count"] = 0
            d["savings_target_count"] = 0
    else:
        d["expense_item_count"] = 0
        d["savings_target_count"] = 0
    return d


def _parse_json_list(raw: Optional[str]) -> Optional[list]:
    """Parse a JSON string to a list, or return None."""
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return None


def _schedule_to_dict(
    schedule: ReportSchedule,
    linked_account_ids: Optional[List[int]] = None,
    in_sync: Optional[bool] = None,
) -> dict:
    goal_ids = (
        [link.goal_id for link in schedule.goal_links]
        if schedule.goal_links else []
    )
    # Normalize recipients to object format
    raw_recipients = schedule.recipients or []
    recipients = [_normalize_recipient_for_api(r) for r in raw_recipients]
    schedule_days = _parse_json_list(schedule.schedule_days)
    return {
        "id": schedule.id,
        "name": schedule.name,
        "periodicity": schedule.periodicity,
        "schedule_type": schedule.schedule_type,
        "schedule_days": schedule_days,
        "quarter_start_month": schedule.quarter_start_month,
        "period_window": schedule.period_window or "full_prior",
        "lookback_value": schedule.lookback_value,
        "lookback_unit": schedule.lookback_unit,
        "force_standard_days": _parse_json_list(
            schedule.force_standard_days
        ),
        "account_id": schedule.account_id,
        "is_enabled": schedule.is_enabled,
        "recipients": recipients,
        "ai_provider": schedule.ai_provider,
        "generate_ai_summary": (
            schedule.generate_ai_summary
            if schedule.generate_ai_summary is not None else True
        ),
        "show_expense_lookahead": (
            schedule.show_expense_lookahead
            if schedule.show_expense_lookahead is not None else True
        ),
        "chart_horizon": schedule.chart_horizon or "auto",
        "chart_lookahead_multiplier": (
            schedule.chart_lookahead_multiplier
            if schedule.chart_lookahead_multiplier is not None else 1.0
        ),
        "show_minimap": (
            schedule.show_minimap
            if schedule.show_minimap is not None else True
        ),
        "goal_ids": goal_ids,
        "last_run_at": (
            schedule.last_run_at.isoformat()
            if schedule.last_run_at else None
        ),
        "next_run_at": (
            schedule.next_run_at.isoformat()
            if schedule.next_run_at else None
        ),
        "created_at": (
            schedule.created_at.isoformat()
            if schedule.created_at else None
        ),
        "retention_count": schedule.retention_count,
        "retention_days": schedule.retention_days,
        "link_group_id": getattr(schedule, "link_group_id", None),
        "linked_account_ids": list(linked_account_ids) if linked_account_ids else [],
        # Drift indicator: True when unlinked or matching every linked sibling.
        "in_sync": in_sync,
    }


async def _get_user_goal(
    db: AsyncSession, goal_id: int, user_id: int,
) -> ReportGoal:
    """Helper to fetch and validate goal ownership (write paths only)."""
    result = await db.execute(
        select(ReportGoal).where(
            ReportGoal.id == goal_id,
            ReportGoal.user_id == user_id,
        )
    )
    goal = result.scalar_one_or_none()
    if not goal:
        raise HTTPException(status_code=404, detail="Goal not found")
    return goal


async def _get_accessible_report(
    db: AsyncSession, report_id: int, current_user_id: int,
) -> Report:
    """Fetch a report the user can read: owner OR observer/manager of owner's account."""
    from sqlalchemy import or_
    result = await db.execute(
        select(Report).where(
            Report.id == report_id,
            or_(
                Report.user_id == current_user_id,
                Report.user_id.in_(
                    select(Account.user_id).where(
                        accessible_accounts_filter(current_user_id),
                        Account.user_id != current_user_id,
                    )
                ),
            ),
        ).options(selectinload(Report.schedule))
    )
    report = result.scalar_one_or_none()
    if not report:
        raise HTTPException(status_code=404, detail="Report not found")
    return report


async def _resolve_write_user_id(
    db: AsyncSession, current_user: User, account_id: Optional[int],
) -> int:
    """
    Return the user_id to store on report objects created for a shared account.

    When a manager creates goals, schedules, or expense items on another user's
    account, the record is attributed to the account OWNER so that the owner
    (and other members) see it via _resolve_report_user_id.

    - Own account or no account_id → returns current_user.id
    - Manager on another account    → returns account.user_id (the owner)
    - No write access               → raises 403
    """
    if account_id is None:
        return current_user.id
    result = await db.execute(
        select(Account.user_id).where(
            Account.id == account_id,
            manager_accounts_filter(current_user.id),
        )
    )
    row = result.first()
    if not row:
        raise HTTPException(status_code=403, detail="Insufficient access to account")
    return row[0]


# ----- Goals CRUD -----


@router.get("/ai-providers")
async def get_report_ai_providers(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Return report-summary AI providers and whether the current user configured each one."""
    result = await db.execute(
        select(AIProviderCredential.provider).where(
            AIProviderCredential.user_id == current_user.id,
            AIProviderCredential.is_active.is_(True),
            AIProviderCredential.api_key.isnot(None),
        )
    )
    configured = {provider for provider in result.scalars().all()}

    providers = []
    for option in get_report_ai_provider_options():
        credential_provider = option.get("credential_provider", option["value"])
        providers.append({
            "value": option["value"],
            "label": option["label"],
            "configured": credential_provider in configured,
        })

    return {"providers": providers}


@router.get("/goals")
async def list_goals(
    account_id: Optional[int] = Query(None, description="Filter by account ID"),
    db: AsyncSession = Depends(get_read_db),
    current_user: User = Depends(get_current_user),
) -> List[dict]:
    """List all goals for the current user, optionally filtered by account."""
    uid = await _resolve_report_user_id(db, current_user.id, account_id)
    filters = [ReportGoal.user_id == uid]
    if account_id:
        filters.append(ReportGoal.account_id == account_id)
    result = await db.execute(
        select(ReportGoal)
        .where(and_(*filters))
        .options(selectinload(ReportGoal.expense_items))
        .order_by(ReportGoal.created_at.desc())
    )
    goals = list(result.scalars().all())
    link_map = await get_linked_accounts_map(db, ReportGoal, goals)
    sync_map = await goals_in_sync_map(db, goals)
    return [_goal_to_dict(g, link_map.get(g.id, []), sync_map.get(g.id)) for g in goals]


@router.post("/goals")
async def create_goal(
    body: GoalCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.REPORTS_WRITE)),
) -> dict:
    """Create a new financial goal."""
    from dateutil.relativedelta import relativedelta

    start_date = utcnow()

    if body.target_date:
        # Custom date provided — use it, back-compute horizon
        if body.target_date <= start_date:
            raise HTTPException(
                status_code=400, detail="target_date must be in the future"
            )
        target_date = body.target_date
        delta = relativedelta(target_date, start_date)
        body.time_horizon_months = max(delta.years * 12 + delta.months, 1)
    else:
        target_date = start_date + relativedelta(months=body.time_horizon_months)

    # For expenses goals, target_value starts at 0 (auto-computed from items)
    target_value = body.target_value
    if body.target_type == "expenses":
        target_value = body.target_value  # Will be recalculated when items are added

    write_uid = await _resolve_write_user_id(db, current_user, body.account_id)

    # Validate link targets BEFORE creating anything: resolving here enforces
    # the live-risk acknowledgement up front so a refused link leaves no goal behind.
    targets = []
    if body.link_account_ids:
        targets = await resolve_writable_target_accounts(
            db, current_user, list(body.link_account_ids), body.account_id,
            acknowledge_live_risk=body.acknowledge_live_risk,
        )

    goal = ReportGoal(
        user_id=write_uid,
        account_id=body.account_id,
        name=body.name,
        target_type=body.target_type,
        target_currency=body.target_currency,
        target_value=target_value,
        target_balance_value=body.target_balance_value,
        target_profit_value=body.target_profit_value,
        income_period=body.income_period,
        expense_period=body.expense_period,
        tax_withholding_pct=body.tax_withholding_pct or 0,
        expense_sort_mode=body.expense_sort_mode or "amount_asc",
        time_horizon_months=body.time_horizon_months,
        start_date=start_date,
        target_date=target_date,
        chart_horizon=body.chart_horizon or "auto",
        show_minimap=body.show_minimap if body.show_minimap is not None else True,
        minimap_threshold_days=body.minimap_threshold_days or 90,
    )
    db.add(goal)
    await db.commit()
    await db.refresh(goal)

    if targets:
        for target in targets:
            await clone_goal_to_account(db, goal, target, current_user.id, link=True)
        await db.commit()
        await db.refresh(goal)

    link_map = await get_linked_accounts_map(db, ReportGoal, [goal])
    sync_map = await goals_in_sync_map(db, [goal])
    return _goal_to_dict(goal, link_map.get(goal.id, []), sync_map.get(goal.id))


@router.put("/goals/{goal_id}")
async def update_goal(
    goal_id: int,
    body: GoalUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.REPORTS_WRITE)),
) -> dict:
    """Update an existing goal."""
    goal = await get_writable_goal(db, goal_id, current_user)

    from dateutil.relativedelta import relativedelta

    update_data = body.model_dump(exclude_unset=True)

    new_start_date = update_data.pop("start_date", None)

    if new_start_date is not None:
        if new_start_date > utcnow():
            raise HTTPException(
                status_code=400, detail="start_date cannot be in the future"
            )
        goal.start_date = new_start_date

    # Handle target_date vs time_horizon_months
    custom_target_date = update_data.pop("target_date", None)
    if custom_target_date is not None:
        if custom_target_date <= utcnow():
            raise HTTPException(
                status_code=400, detail="target_date must be in the future"
            )
        # Set target_date directly, back-compute horizon
        goal.target_date = custom_target_date
        delta = relativedelta(custom_target_date, goal.start_date)
        goal.time_horizon_months = max(delta.years * 12 + delta.months, 1)
        update_data.pop("time_horizon_months", None)

    for key, value in update_data.items():
        setattr(goal, key, value)

    # Recompute target_date if horizon changed (and no custom date)
    if custom_target_date is None and "time_horizon_months" in update_data:
        goal.target_date = goal.start_date + relativedelta(
            months=goal.time_horizon_months
        )

    if goal.start_date >= goal.target_date:
        raise HTTPException(
            status_code=400, detail="start_date must be before target_date"
        )

    goal.updated_at = utcnow()
    await db.commit()
    await db.refresh(goal)

    # Manual-only sync: edits never propagate automatically. Siblings are
    # updated solely through POST /goals/{id}/sync-to-linked.
    link_map = await get_linked_accounts_map(db, ReportGoal, [goal])
    sync_map = await goals_in_sync_map(db, [goal])
    return _goal_to_dict(goal, link_map.get(goal.id, []), sync_map.get(goal.id))


@router.delete("/goals/{goal_id}")
async def delete_goal(
    goal_id: int,
    delete_linked: bool = False,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.REPORTS_DELETE)),
) -> dict:
    """Delete a goal.

    Detach-only by default (siblings in the same link group are kept).
    Pass delete_linked=true to also delete every linked sibling.
    """
    goal = await get_writable_goal(db, goal_id, current_user)

    siblings: List[ReportGoal] = []
    if delete_linked and goal.link_group_id:
        result = await db.execute(
            select(ReportGoal).where(
                ReportGoal.link_group_id == goal.link_group_id,
                ReportGoal.user_id == goal.user_id,
                ReportGoal.id != goal.id,
            )
        )
        siblings = list(result.scalars().all())
        # Validate FIRST: every sibling must pass write access. A single
        # failure raises before anything is deleted (all-or-nothing).
        for sibling in siblings:
            await get_writable_goal(db, sibling.id, current_user)

    deleted_linked_ids = [s.id for s in siblings]

    # Unlink first so the deleted goal leaves its group; a remaining
    # singleton has its link_group_id cleared by cleanup.
    await unlink_goal(db, goal)
    await db.delete(goal)
    for sibling in siblings:
        await db.delete(sibling)
    await db.commit()
    return {"detail": "Goal deleted", "deleted_linked_ids": deleted_linked_ids}


@router.post("/goals/{goal_id}/unlink")
async def unlink_goal_endpoint(
    goal_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.REPORTS_WRITE)),
) -> dict:
    """Detach a goal from its link group (siblings are untouched)."""
    goal = await get_writable_goal(db, goal_id, current_user)
    await unlink_goal(db, goal)
    await db.commit()
    await db.refresh(goal)
    link_map = await get_linked_accounts_map(db, ReportGoal, [goal])
    sync_map = await goals_in_sync_map(db, [goal])
    return _goal_to_dict(goal, link_map.get(goal.id, []), sync_map.get(goal.id))


class GoalCopyRequest(BaseModel):
    target_account_ids: Optional[List[int]] = Field(
        None, description="Target accounts (alternative to ?target_account_id=)",
    )
    link: bool = Field(False, description="Create linked goals sharing link_group_id")
    include_schedules: bool = False
    schedule_ids: Optional[List[int]] = None
    link_schedules: bool = Field(False, description="Link (instead of copy) all selected schedules")
    link_schedule_ids: Optional[List[int]] = Field(
        None, description="Per-schedule link choice; listed schedules are linked, rest copied",
    )
    acknowledge_live_risk: bool = Field(
        False, description="Required when any target account is non-paper (live)",
    )


class ScheduleCopyRequest(BaseModel):
    target_account_ids: List[int] = Field(..., min_length=1)
    link: bool = Field(False, description="Create linked schedules sharing link_group_id")
    acknowledge_live_risk: bool = Field(
        False, description="Required when any target account is non-paper (live)",
    )


async def _clone_schedules_for_goal_copy(
    db: AsyncSession,
    source_goal: ReportGoal,
    new_goal_id: int,
    target_account: Account,
    write_uid: int,
    body: Optional[GoalCopyRequest],
    link_goal: bool,
) -> List[ReportSchedule]:
    """Clone schedules linked to source_goal onto target_account, mapped to new_goal.

    schedule_ids selects which schedules; link_schedule_ids / link_schedules
    choose per-schedule link vs plain copy. include_schedules without ids
    copies all as plain copies (backwards compat).
    """
    requested_ids = body.schedule_ids if body and body.schedule_ids is not None else None
    include_all = bool(body and body.include_schedules)
    if not include_all and not requested_ids:
        return []

    linked_res = await db.execute(
        select(ReportSchedule)
        .join(ReportScheduleGoal, ReportScheduleGoal.schedule_id == ReportSchedule.id)
        .where(
            ReportScheduleGoal.goal_id == source_goal.id,
            ReportSchedule.user_id == source_goal.user_id,
        )
        .order_by(ReportSchedule.id)
    )
    linked_by_id = {s.id: s for s in linked_res.scalars().all()}

    if requested_ids is not None:
        invalid = set(requested_ids) - set(linked_by_id.keys())
        if invalid:
            raise HTTPException(
                status_code=400,
                detail=f"Schedule IDs not linked to source goal: {sorted(invalid)}",
            )
        to_copy = [linked_by_id[sid] for sid in dict.fromkeys(requested_ids)]
    else:
        to_copy = list(linked_by_id.values())

    link_ids = set(body.link_schedule_ids) if body and body.link_schedule_ids is not None else None
    link_all = bool(body and body.link_schedules)

    explicit_map = {source_goal.id: new_goal_id}
    out: List[ReportSchedule] = []
    for src in to_copy:
        if link_ids is not None:
            sched_link = link_goal and src.id in link_ids
        elif link_all:
            sched_link = link_goal
        elif requested_ids is not None:
            # Explicit per-goal selection inherits the goal link mode.
            sched_link = link_goal
        else:
            # include_schedules without ids: plain copies (backwards compat).
            sched_link = False
        out.append(await clone_schedule_to_account(
            db, src, target_account, write_uid,
            link=sched_link, explicit_goal_map=explicit_map,
        ))
    if not out:
        return []
    await db.flush()
    loaded = await db.execute(
        select(ReportSchedule)
        .where(ReportSchedule.id.in_([s.id for s in out]))
        .options(selectinload(ReportSchedule.goal_links))
        .order_by(ReportSchedule.id)
    )
    return list(loaded.scalars().all())


async def _copy_goal_to_target_accounts(
    db: AsyncSession,
    current_user: User,
    source_goal: ReportGoal,
    requested_ids: List[int],
    body: Optional[GoalCopyRequest],
    link: bool,
) -> dict:
    """Clone source_goal onto each target account (linked when link=True).

    Returns the first clone's dict, enriched with copied_goals (link or
    multi-target mode) and copied_schedules (first target's schedules).
    """
    targets = await resolve_writable_target_accounts(
        db, current_user, requested_ids, source_goal.account_id,
        acknowledge_live_risk=bool(body and body.acknowledge_live_risk),
    )

    clones: List[ReportGoal] = []
    first_schedules: List[ReportSchedule] = []
    for idx, target in enumerate(targets):
        write_uid = target.user_id if target.user_id is not None else current_user.id
        new_goal = await clone_goal_to_account(db, source_goal, target, write_uid, link=link)
        scheds = await _clone_schedules_for_goal_copy(
            db, source_goal, new_goal.id, target, write_uid, body, link,
        )
        clones.append(new_goal)
        if idx == 0:
            first_schedules = scheds

    await db.commit()
    loaded_res = await db.execute(
        select(ReportGoal)
        .where(ReportGoal.id.in_([c.id for c in clones]))
        .options(selectinload(ReportGoal.expense_items))
        .order_by(ReportGoal.id)
    )
    loaded_goals = list(loaded_res.scalars().all())
    link_map = await get_linked_accounts_map(db, ReportGoal, loaded_goals)
    sched_map = await get_linked_accounts_map(db, ReportSchedule, first_schedules)
    goal_sync_map = await goals_in_sync_map(db, loaded_goals)
    sched_sync_map = await schedules_in_sync_map(db, first_schedules)

    primary = loaded_goals[0]
    result = _goal_to_dict(primary, link_map.get(primary.id, []), goal_sync_map.get(primary.id))
    if link or len(loaded_goals) > 1:
        result["copied_goals"] = [
            _goal_to_dict(g, link_map.get(g.id, []), goal_sync_map.get(g.id))
            for g in loaded_goals
        ]
    result["copied_schedules"] = [
        _schedule_to_dict(s, sched_map.get(s.id, []), sched_sync_map.get(s.id))
        for s in first_schedules
    ]
    return result


@router.post("/goals/{goal_id}/copy-to-account", status_code=201)
async def copy_goal_to_account(
    goal_id: int,
    target_account_id: Optional[int] = Query(None, description="Target account ID"),
    body: Optional[GoalCopyRequest] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.REPORTS_WRITE)),
) -> dict:
    """Copy a financial goal (and optionally its expense items & linked schedules) to other account(s).

    Pass link=true in the body to create linked goals (shared link_group_id)
    instead of independent copies. Target accounts come from
    body.target_account_ids or the legacy ?target_account_id= query param.
    """
    source_goal = await get_accessible_goal(db, goal_id, current_user.id)
    if source_goal.account_id is not None and source_goal.user_id != current_user.id:
        src_acc_res = await db.execute(
            select(Account.id).where(
                Account.id == source_goal.account_id,
                accessible_accounts_filter(current_user.id),
            )
        )
        if src_acc_res.first() is None:
            raise HTTPException(status_code=404, detail="Goal not found")

    link = bool(body and body.link)
    requested_ids = list(body.target_account_ids) if body and body.target_account_ids else None
    if requested_ids is None:
        if target_account_id is None:
            raise HTTPException(status_code=400, detail="Target account is required")
        requested_ids = [target_account_id]

    return await _copy_goal_to_target_accounts(db, current_user, source_goal, requested_ids, body, link)


@router.post("/goals/{goal_id}/link-to-account", status_code=201)
async def link_goal_to_account(
    goal_id: int,
    target_account_id: int = Query(..., description="Target account ID"),
    body: Optional[GoalCopyRequest] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.REPORTS_WRITE)),
) -> dict:
    """Create a linked copy of a goal on another account in one call (link=true clone)."""
    source_goal = await get_accessible_goal(db, goal_id, current_user.id)
    if source_goal.account_id is not None and source_goal.user_id != current_user.id:
        src_acc_res = await db.execute(
            select(Account.id).where(
                Account.id == source_goal.account_id,
                accessible_accounts_filter(current_user.id),
            )
        )
        if src_acc_res.first() is None:
            raise HTTPException(status_code=404, detail="Goal not found")

    merged = body.model_copy(update={"link": True}) if body else GoalCopyRequest(link=True)
    requested_ids = list(merged.target_account_ids) if merged.target_account_ids else [target_account_id]
    return await _copy_goal_to_target_accounts(
        db, current_user, source_goal, requested_ids, merged, True,
    )


class GoalSyncRequest(BaseModel):
    target_goal_ids: Optional[List[int]] = Field(
        None, description="Sync only these siblings (default: all siblings in the link group)",
    )
    acknowledge_live_risk: bool = Field(
        False, description="Required when any target account is non-paper (live)",
    )
    scope: Literal["all", "definition", "items"] = Field(
        "all",
        description="What to sync: whole config (default), definition fields only, or expense items only",
    )


class ScheduleSyncRequest(BaseModel):
    target_schedule_ids: Optional[List[int]] = Field(
        None, description="Sync only these siblings (default: all siblings in the link group)",
    )
    acknowledge_live_risk: bool = Field(
        False, description="Required when any target account is non-paper (live)",
    )
    scope: Literal["all", "definition", "items"] = Field(
        "all",
        description="What to sync: whole config (default), definition fields only, or goal links only",
    )


async def _resolve_goal_sync_targets(
    db: AsyncSession,
    current_user: User,
    source_goal: ReportGoal,
    target_goal_ids: Optional[List[int]],
) -> List[ReportGoal]:
    """Validate explicit sync targets: siblings the user may write, else all siblings."""
    res = await db.execute(
        select(ReportGoal).where(
            ReportGoal.link_group_id == source_goal.link_group_id,
            ReportGoal.user_id == source_goal.user_id,
            ReportGoal.id != source_goal.id,
        )
    )
    siblings = list(res.scalars().all())
    if target_goal_ids is None:
        chosen = siblings
    else:
        by_id = {s.id: s for s in siblings}
        unknown = [gid for gid in dict.fromkeys(target_goal_ids) if gid not in by_id]
        if unknown:
            raise HTTPException(
                status_code=404,
                detail=f"Target goals not in this link group: {unknown}",
            )
        chosen = [by_id[gid] for gid in dict.fromkeys(target_goal_ids)]
    for target in chosen:
        await get_writable_goal(db, target.id, current_user)
    return chosen


@router.post("/goals/{goal_id}/sync-to-linked")
async def sync_goal_to_linked(
    goal_id: int,
    body: GoalSyncRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.REPORTS_WRITE)),
) -> dict:
    """Manually push this goal's definition + expense items to linked siblings.

    Nothing syncs automatically: edits, expense changes, and reorders only
    reach siblings through this endpoint. Scope narrows the push ("all",
    "definition", "items"). Sync toward a non-paper (live) account requires
    acknowledge_live_risk=true. Per-account state (saved-so-far balances,
    progress snapshots, achieved_at) is never touched.
    """
    goal = await get_writable_goal(db, goal_id, current_user)
    if not goal.link_group_id:
        raise HTTPException(status_code=400, detail="Goal is not linked to any group")
    targets = await _resolve_goal_sync_targets(db, current_user, goal, body.target_goal_ids)
    await ensure_live_ack_for_account_ids(
        db, [t.account_id for t in targets], body.acknowledge_live_risk,
    )
    synced = await sync_linked_goal_update(db, goal, [t.id for t in targets], scope=body.scope)
    await db.commit()
    await db.refresh(goal)
    link_map = await get_linked_accounts_map(db, ReportGoal, [goal])
    sync_map = await goals_in_sync_map(db, [goal])
    result = _goal_to_dict(goal, link_map.get(goal.id, []), sync_map.get(goal.id))
    result["synced_goal_ids"] = [s.id for s in synced]
    return result


@router.get("/goals/{goal_id}/sync-preview")
async def goal_sync_preview(
    goal_id: int,
    target_goal_id: Optional[int] = Query(
        None, description="Preview only this sibling (default: all siblings in the link group)",
    ),
    scope: Literal["all", "definition", "items"] = Query(
        "all", description="Preview the whole config, definition fields only, or expense items only",
    ),
    db: AsyncSession = Depends(get_read_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Read-only preview of what POST sync-to-linked would change per sibling.

    Compares the same field lists the sync copies (never a second
    allowlist) and reports field diffs plus added/removed/changed expense
    items, keyed by sibling goal ID. Values are JSON-safe primitives.
    Performs no writes and assigns no link groups.
    """
    source = await get_accessible_goal(db, goal_id, current_user.id)
    if not source.link_group_id:
        raise HTTPException(status_code=400, detail="Goal is not linked to any group")
    res = await db.execute(
        select(ReportGoal).where(
            ReportGoal.link_group_id == source.link_group_id,
            ReportGoal.user_id == source.user_id,
            ReportGoal.id != source.id,
        )
    )
    siblings = list(res.scalars().all())
    if target_goal_id is not None:
        siblings = [s for s in siblings if s.id == target_goal_id]
        if not siblings:
            raise HTTPException(
                status_code=404, detail="Target goal not found in this link group",
            )
    items_res = await db.execute(
        select(ExpenseItem).where(
            ExpenseItem.goal_id.in_([source.id] + [s.id for s in siblings])
        )
    )
    items_by_goal: Dict[int, List[ExpenseItem]] = {}
    for item in items_res.scalars().all():
        items_by_goal.setdefault(item.goal_id, []).append(item)
    source_items = items_by_goal.get(source.id, [])
    return {
        s.id: goal_sync_diff(
            source, source_items, s, items_by_goal.get(s.id, []), scope=scope,
        )
        for s in siblings
    }


@router.post("/schedules/{schedule_id}/copy-to-account", status_code=201)
async def copy_schedule_to_account(
    schedule_id: int,
    body: ScheduleCopyRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.REPORTS_WRITE)),
) -> dict:
    """Copy (or link) a report schedule to other account(s), mapping linked goals."""
    schedule, _uid = await get_writable_schedule(db, schedule_id, current_user)
    targets = await resolve_writable_target_accounts(
        db, current_user, list(body.target_account_ids), schedule.account_id,
        acknowledge_live_risk=body.acknowledge_live_risk,
    )
    clones: List[ReportSchedule] = []
    for target in targets:
        write_uid = target.user_id if target.user_id is not None else current_user.id
        clones.append(await clone_schedule_to_account(
            db, schedule, target, write_uid, link=body.link,
        ))
    await db.commit()
    loaded = await db.execute(
        select(ReportSchedule)
        .where(ReportSchedule.id.in_([c.id for c in clones]))
        .options(selectinload(ReportSchedule.goal_links))
        .order_by(ReportSchedule.id)
    )
    loaded_clones = list(loaded.scalars().all())
    link_map = await get_linked_accounts_map(db, ReportSchedule, loaded_clones)
    sync_map = await schedules_in_sync_map(db, loaded_clones)
    result = _schedule_to_dict(
        loaded_clones[0], link_map.get(loaded_clones[0].id, []), sync_map.get(loaded_clones[0].id)
    )
    if len(loaded_clones) > 1:
        result["copied_schedules"] = [
            _schedule_to_dict(s, link_map.get(s.id, []), sync_map.get(s.id))
            for s in loaded_clones
        ]
    return result


@router.post("/schedules/{schedule_id}/unlink")
async def unlink_schedule_endpoint(
    schedule_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.REPORTS_WRITE)),
) -> dict:
    """Detach a schedule from its link group (siblings are untouched)."""
    schedule, _uid = await get_writable_schedule(db, schedule_id, current_user)
    await unlink_schedule(db, schedule)
    await db.commit()
    loaded = await db.execute(
        select(ReportSchedule)
        .where(ReportSchedule.id == schedule.id)
        .options(selectinload(ReportSchedule.goal_links))
    )
    reloaded = loaded.scalar_one()
    link_map = await get_linked_accounts_map(db, ReportSchedule, [reloaded])
    sync_map = await schedules_in_sync_map(db, [reloaded])
    return _schedule_to_dict(reloaded, link_map.get(reloaded.id, []), sync_map.get(reloaded.id))


async def _resolve_schedule_sync_targets(
    db: AsyncSession,
    current_user: User,
    source_schedule: ReportSchedule,
    target_schedule_ids: Optional[List[int]],
) -> List[ReportSchedule]:
    """Validate explicit sync targets: siblings the user may write, else all siblings."""
    res = await db.execute(
        select(ReportSchedule).where(
            ReportSchedule.link_group_id == source_schedule.link_group_id,
            ReportSchedule.user_id == source_schedule.user_id,
            ReportSchedule.id != source_schedule.id,
        )
    )
    siblings = list(res.scalars().all())
    if target_schedule_ids is None:
        chosen = siblings
    else:
        by_id = {s.id: s for s in siblings}
        unknown = [sid for sid in dict.fromkeys(target_schedule_ids) if sid not in by_id]
        if unknown:
            raise HTTPException(
                status_code=404,
                detail=f"Target schedules not in this link group: {unknown}",
            )
        chosen = [by_id[sid] for sid in dict.fromkeys(target_schedule_ids)]
    for target in chosen:
        await get_writable_schedule(db, target.id, current_user)
    return chosen


@router.post("/schedules/{schedule_id}/sync-to-linked")
async def sync_schedule_to_linked(
    schedule_id: int,
    body: ScheduleSyncRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.REPORTS_WRITE)),
) -> dict:
    """Manually push this schedule's definition + goal links to linked siblings.

    Nothing syncs automatically: edits only reach siblings through this
    endpoint. Scope narrows the push ("all", "definition", "items" meaning
    goal links). Sync toward a non-paper (live) account requires
    acknowledge_live_risk=true. Run state is never copied: last_run_at is
    untouched and next_run_at is recomputed per sibling.
    """
    schedule, _uid = await get_writable_schedule(db, schedule_id, current_user)
    if not schedule.link_group_id:
        raise HTTPException(status_code=400, detail="Schedule is not linked to any group")
    targets = await _resolve_schedule_sync_targets(
        db, current_user, schedule, body.target_schedule_ids,
    )
    await ensure_live_ack_for_account_ids(
        db, [t.account_id for t in targets], body.acknowledge_live_risk,
    )
    synced = await sync_linked_schedule_update(db, schedule, [t.id for t in targets], scope=body.scope)
    await db.commit()
    loaded = await db.execute(
        select(ReportSchedule)
        .where(ReportSchedule.id == schedule.id)
        .options(selectinload(ReportSchedule.goal_links))
    )
    reloaded = loaded.scalar_one()
    link_map = await get_linked_accounts_map(db, ReportSchedule, [reloaded])
    sync_map = await schedules_in_sync_map(db, [reloaded])
    result = _schedule_to_dict(reloaded, link_map.get(reloaded.id, []), sync_map.get(reloaded.id))
    result["synced_schedule_ids"] = [s.id for s in synced]
    return result


@router.get("/schedules/{schedule_id}/sync-preview")
async def schedule_sync_preview(
    schedule_id: int,
    target_schedule_id: Optional[int] = Query(
        None, description="Preview only this sibling (default: all siblings in the link group)",
    ),
    scope: Literal["all", "definition", "items"] = Query(
        "all",
        description="Preview the whole config, definition fields only, or goal links only",
    ),
    db: AsyncSession = Depends(get_read_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Read-only preview of what POST sync-to-linked would change per sibling.

    Compares the same field lists the sync copies (never a second
    allowlist) and reports field diffs plus added/removed goal links BY
    NAME, keyed by sibling schedule ID. Values are JSON-safe primitives.
    Performs no writes and assigns no link groups.
    """
    src_res = await db.execute(
        select(ReportSchedule).where(ReportSchedule.id == schedule_id)
    )
    source = src_res.scalar_one_or_none()
    if source is None:
        raise HTTPException(status_code=404, detail="Schedule not found")
    if source.user_id != current_user.id:
        readable = await accessible_account_ids(db, current_user.id)
        if source.account_id not in readable:
            raise HTTPException(status_code=404, detail="Schedule not found")
    if not source.link_group_id:
        raise HTTPException(status_code=400, detail="Schedule is not linked to any group")
    sib_res = await db.execute(
        select(ReportSchedule).where(
            ReportSchedule.link_group_id == source.link_group_id,
            ReportSchedule.user_id == source.user_id,
            ReportSchedule.id != source.id,
        )
    )
    siblings = list(sib_res.scalars().all())
    if target_schedule_id is not None:
        siblings = [s for s in siblings if s.id == target_schedule_id]
        if not siblings:
            raise HTTPException(
                status_code=404, detail="Target schedule not found in this link group",
            )
    link_res = await db.execute(
        select(
            ReportScheduleGoal.schedule_id,
            ReportGoal.link_group_id,
            ReportGoal.name,
        )
        .join(ReportGoal, ReportGoal.id == ReportScheduleGoal.goal_id)
        .where(ReportScheduleGoal.schedule_id.in_([source.id] + [s.id for s in siblings]))
    )
    keys_by_sched: Dict[int, List[tuple]] = {}
    for sched_id, grp, name in link_res.fetchall():
        # Grouped links only: sync maps goals across accounts by
        # link_group_id and leaves ungrouped goal links alone.
        if grp:
            keys_by_sched.setdefault(sched_id, []).append((grp, name or ""))
    source_keys = keys_by_sched.get(source.id, [])
    return {
        s.id: schedule_sync_diff(
            source, s, source_keys, keys_by_sched.get(s.id, []), scope=scope,
        )
        for s in siblings
    }


# ----- Schedules CRUD -----

@router.get("/schedules")
async def list_schedules(
    account_id: Optional[int] = Query(None, description="Filter by account ID"),
    db: AsyncSession = Depends(get_read_db),
    current_user: User = Depends(get_current_user),
) -> List[dict]:
    """List all report schedules for the current user, optionally filtered by account."""
    uid = await _resolve_report_user_id(db, current_user.id, account_id)
    filters = [ReportSchedule.user_id == uid]
    if account_id:
        filters.append(ReportSchedule.account_id == account_id)
    result = await db.execute(
        select(ReportSchedule)
        .where(and_(*filters))
        .options(selectinload(ReportSchedule.goal_links))
        .order_by(ReportSchedule.created_at.desc())
    )
    schedules = list(result.scalars().all())
    link_map = await get_linked_accounts_map(db, ReportSchedule, schedules)
    sync_map = await schedules_in_sync_map(db, schedules)
    return [_schedule_to_dict(s, link_map.get(s.id, []), sync_map.get(s.id)) for s in schedules]


@router.post("/schedules")
async def create_schedule(
    body: ScheduleCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.REPORTS_WRITE)),
) -> dict:
    """Create a new report schedule."""
    from app.services.reports.report_schedule_service import create_schedule_record
    write_uid = await _resolve_write_user_id(db, current_user, body.account_id)
    schedule = await create_schedule_record(db, write_uid, body)
    link_map = await get_linked_accounts_map(db, ReportSchedule, [schedule])
    sync_map = await schedules_in_sync_map(db, [schedule])
    return _schedule_to_dict(schedule, link_map.get(schedule.id, []), sync_map.get(schedule.id))


@router.put("/schedules/{schedule_id}")
async def update_schedule(
    schedule_id: int,
    body: ScheduleUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.REPORTS_WRITE)),
) -> dict:
    """Update an existing report schedule.

    Manual-only sync: edits never propagate automatically. Siblings are
    updated solely through POST /schedules/{id}/sync-to-linked.
    """
    from app.services.reports.report_schedule_service import update_schedule_record
    _schedule, effective_uid = await get_writable_schedule(db, schedule_id, current_user)
    schedule = await update_schedule_record(db, effective_uid, schedule_id, body)
    loaded = await db.execute(
        select(ReportSchedule)
        .where(ReportSchedule.id == schedule.id)
        .options(selectinload(ReportSchedule.goal_links))
    )
    reloaded = loaded.scalar_one()
    link_map = await get_linked_accounts_map(db, ReportSchedule, [reloaded])
    sync_map = await schedules_in_sync_map(db, [reloaded])
    return _schedule_to_dict(reloaded, link_map.get(reloaded.id, []), sync_map.get(reloaded.id))


@router.delete("/schedules/{schedule_id}")
async def delete_schedule(
    schedule_id: int,
    delete_linked: bool = False,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.REPORTS_DELETE)),
) -> dict:
    """Delete a report schedule.

    Detach-only by default (siblings in the same link group are kept).
    Pass delete_linked=true to also delete every linked sibling.
    """
    schedule, _uid = await get_writable_schedule(db, schedule_id, current_user)

    siblings: List[ReportSchedule] = []
    if delete_linked and schedule.link_group_id:
        result = await db.execute(
            select(ReportSchedule).where(
                ReportSchedule.link_group_id == schedule.link_group_id,
                ReportSchedule.user_id == schedule.user_id,
                ReportSchedule.id != schedule.id,
            )
        )
        siblings = list(result.scalars().all())
        # Validate FIRST: every sibling must pass write access. A single
        # failure raises before anything is deleted (all-or-nothing).
        for sibling in siblings:
            await get_writable_schedule(db, sibling.id, current_user)

    deleted_linked_ids = [s.id for s in siblings]

    # Unlink first so the deleted schedule leaves its group; a remaining
    # singleton has its link_group_id cleared by cleanup.
    await unlink_schedule(db, schedule)
    await db.delete(schedule)
    for sibling in siblings:
        await db.delete(sibling)
    await db.commit()
    return {"detail": "Schedule deleted", "deleted_linked_ids": deleted_linked_ids}


# ----- Reports -----

@router.get("/history")
async def list_reports(
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    schedule_id: Optional[int] = Query(None),
    account_id: Optional[int] = Query(None, description="Filter by account ID"),
    db: AsyncSession = Depends(get_read_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """List generated reports (paginated), optionally filtered by account."""
    uid = await _resolve_report_user_id(db, current_user.id, account_id)
    filters = [Report.user_id == uid]
    if schedule_id:
        filters.append(Report.schedule_id == schedule_id)
    if account_id:
        filters.append(Report.account_id == account_id)

    # Get total count
    from sqlalchemy import func
    count_result = await db.execute(
        select(func.count(Report.id)).where(and_(*filters))
    )
    total = count_result.scalar()

    # Get page (eager-load schedule for name)
    result = await db.execute(
        select(Report)
        .where(and_(*filters))
        .options(selectinload(Report.schedule))
        .order_by(Report.created_at.desc())
        .offset(offset)
        .limit(limit)
    )
    reports = result.scalars().all()

    return {
        "total": total,
        "reports": [report_to_dict(r) for r in reports],
    }


@router.get("/{report_id}")
async def get_report(
    report_id: int,
    db: AsyncSession = Depends(get_read_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Get a single report with HTML content for in-app viewing."""
    report = await _get_accessible_report(db, report_id, current_user.id)
    return report_to_dict(report, include_html=True)


@router.delete("/{report_id}")
async def delete_report(
    report_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.REPORTS_DELETE)),
) -> dict:
    """Delete a report from history."""
    result = await db.execute(
        select(Report).where(
            Report.id == report_id,
            Report.user_id == current_user.id,
        )
    )
    report = result.scalar_one_or_none()
    if not report:
        raise HTTPException(status_code=404, detail="Report not found")

    await db.delete(report)
    await db.commit()
    return {"detail": "Report deleted"}


@router.post("/bulk-delete")
async def bulk_delete_reports(
    body: BulkDeleteRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.REPORTS_DELETE)),
) -> dict:
    """Delete multiple reports at once."""
    # Use bulk DELETE instead of individual db.delete() per report
    del_result = await db.execute(
        delete(Report).where(
            Report.id.in_(body.report_ids),
            Report.user_id == current_user.id,
        )
    )
    deleted_count = del_result.rowcount
    if deleted_count == 0:
        raise HTTPException(status_code=404, detail="No matching reports found")
    await db.commit()
    return {"deleted": deleted_count}


@router.get("/{report_id}/pdf")
async def download_report_pdf(
    report_id: int,
    db: AsyncSession = Depends(get_read_db),
    current_user: User = Depends(get_current_user),
):
    """Download a report as PDF. Any member with read access to the account can download."""
    report = await _get_accessible_report(db, report_id, current_user.id)

    if not report.pdf_content:
        raise HTTPException(status_code=404, detail="PDF not available for this report")

    period_str = ""
    if report.period_end:
        period_str = report.period_end.strftime("%Y-%m-%d")
    filename = f"report_{period_str}_{report.periodicity}.pdf"

    return Response(
        content=report.pdf_content,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
