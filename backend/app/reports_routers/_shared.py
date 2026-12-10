"""Shared schemas and helpers for the reports routers.

Split from routers.reports_crud_router (file-size cap): request/response
schemas and row-serialization helpers used by the goals, schedules, and
history routers. Single home so the three routers cannot drift.
"""

import json
from typing import List, Literal, Optional

from fastapi import HTTPException
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import selectinload

from app.models import (
    Account,
    Report,
    ReportGoal,
    ReportSchedule,
    User,
)
from app.services.account.account_access import (
    accessible_accounts_filter,
    manager_accounts_filter,
)
from app.utils.timeutil import NaiveUtcDatetime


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
    ai_provider_fallback: bool = False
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
    ai_provider_fallback: Optional[bool] = None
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
        "ai_provider_fallback": (
            getattr(schedule, "ai_provider_fallback", None) or False
        ),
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
