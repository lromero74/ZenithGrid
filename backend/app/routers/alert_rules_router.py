"""CRUD for user-configured risk-alert rules."""

import logging
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import get_current_user, require_permission, Perm
from app.database import get_db
from app.models import AlertRule, User
from app.services.account.account_access import accessible_account_ids
from app.services.alert_rules_service import RULE_TYPES

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/alert-rules", tags=["alert-rules"])

# Cap rules per user so the scheduler's "load all enabled rules every cycle" stays
# bounded and one user can't degrade evaluation for everyone.
MAX_RULES_PER_USER = 50


class AlertRuleCreate(BaseModel):
    rule_type: str
    threshold: float = Field(..., ge=0, le=1e9)
    account_id: Optional[int] = None  # null = all of the user's accounts
    enabled: bool = True
    cooldown_minutes: int = Field(360, ge=1, le=525600)  # 1 min .. 1 year
    notify_email: bool = False

    @field_validator("rule_type")
    @classmethod
    def _valid_type(cls, v: str) -> str:
        if v not in RULE_TYPES:
            raise ValueError(f"Unknown rule_type. Allowed: {sorted(RULE_TYPES)}")
        return v

    @field_validator("threshold")
    @classmethod
    def _positive(cls, v: float) -> float:
        if v < 0:
            raise ValueError("threshold must be >= 0")
        return v


class AlertRuleUpdate(BaseModel):
    threshold: Optional[float] = Field(None, ge=0, le=1e9)
    enabled: Optional[bool] = None
    cooldown_minutes: Optional[int] = Field(None, ge=1, le=525600)
    notify_email: Optional[bool] = None


class AlertRuleResponse(BaseModel):
    id: int
    rule_type: str
    threshold: float
    account_id: Optional[int]
    enabled: bool
    cooldown_minutes: int
    notify_email: bool
    last_triggered_at: Optional[str] = None

    model_config = ConfigDict(from_attributes=True)

    @field_validator("last_triggered_at", mode="before")
    @classmethod
    def _iso(cls, v):
        return v.isoformat() if hasattr(v, "isoformat") else v


async def _get_owned_rule(db: AsyncSession, rule_id: int, user_id: int) -> AlertRule:
    rule = (await db.execute(
        select(AlertRule).where(AlertRule.id == rule_id, AlertRule.user_id == user_id)
    )).scalars().first()
    if not rule:
        raise HTTPException(status_code=404, detail="Alert rule not found")
    return rule


@router.get("", response_model=List[AlertRuleResponse])
async def list_alert_rules(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    rules = (await db.execute(
        select(AlertRule).where(AlertRule.user_id == current_user.id).order_by(AlertRule.id)
    )).scalars().all()
    return rules


@router.post("", response_model=AlertRuleResponse, status_code=201)
async def create_alert_rule(
    body: AlertRuleCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.PREFERENCES_WRITE)),
):
    # Cap the number of rules per user (keeps the scheduler's per-cycle load bounded).
    existing = (await db.execute(
        select(func.count()).select_from(AlertRule).where(AlertRule.user_id == current_user.id)
    )).scalar_one()
    if existing >= MAX_RULES_PER_USER:
        raise HTTPException(
            status_code=400,
            detail=f"Alert rule limit reached ({MAX_RULES_PER_USER}). Delete a rule first.",
        )
    # If pinned to an account, verify the user can access it.
    if body.account_id is not None:
        if body.account_id not in await accessible_account_ids(db, current_user.id):
            raise HTTPException(status_code=403, detail="No access to that account")
    rule = AlertRule(
        user_id=current_user.id,
        account_id=body.account_id,
        rule_type=body.rule_type,
        threshold=body.threshold,
        enabled=body.enabled,
        cooldown_minutes=max(1, body.cooldown_minutes),
        notify_email=body.notify_email,
    )
    db.add(rule)
    await db.commit()
    await db.refresh(rule)
    return rule


@router.patch("/{rule_id}", response_model=AlertRuleResponse)
async def update_alert_rule(
    rule_id: int,
    body: AlertRuleUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.PREFERENCES_WRITE)),
):
    rule = await _get_owned_rule(db, rule_id, current_user.id)
    if body.threshold is not None:
        if body.threshold < 0:
            raise HTTPException(status_code=422, detail="threshold must be >= 0")
        rule.threshold = body.threshold
    if body.enabled is not None:
        rule.enabled = body.enabled
    if body.cooldown_minutes is not None:
        rule.cooldown_minutes = max(1, body.cooldown_minutes)
    if body.notify_email is not None:
        rule.notify_email = body.notify_email
    await db.commit()
    await db.refresh(rule)
    return rule


@router.delete("/{rule_id}", status_code=204)
async def delete_alert_rule(
    rule_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.PREFERENCES_WRITE)),
):
    rule = await _get_owned_rule(db, rule_id, current_user.id)
    await db.delete(rule)
    await db.commit()
