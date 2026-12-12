"""Report goals router — goals CRUD plus goal link/sync/copy.

Split from routers.reports_crud_router (file-size cap). Routes, decorators,
dependencies, and error paths are unchanged; only the module moved.
"""

from typing import Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.auth.dependencies import get_current_user, require_permission, Perm
from app.database import get_db, get_read_db
from app.models import (
    Account,
    AIProviderCredential,
    ExpenseItem,
    ReportGoal,
    ReportSchedule,
    ReportScheduleGoal,
    User,
)
from app.services.account.account_access import accessible_accounts_filter
from app.services.reports.report_access import (
    accessible_goal_filter,
    get_accessible_goal,
    get_writable_goal,
)
from app.services.reports.report_ai_service import get_report_ai_provider_options
from app.services.reports.report_link_service import (
    account_display_name,
    clone_goal_to_account,
    clone_schedule_to_account,
    ensure_live_ack_for_account_ids,
    get_linked_accounts_map,
    goal_sync_diff,
    goals_in_sync_map,
    resolve_writable_target_accounts,
    schedules_in_sync_map,
    sync_linked_goal_update,
    unlink_goal,
)
from app.reports_routers._shared import (
    GoalCopyRequest,
    GoalCreate,
    GoalSyncRequest,
    GoalUpdate,
    _goal_to_dict,
    _resolve_report_user_id,
    _resolve_write_user_id,
    _schedule_to_dict,
)
from app.utils.timeutil import utcnow

router = APIRouter(prefix="/api/reports", tags=["reports"])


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
            # Same read predicate the direct goal fetch enforces: a
            # legacy mixed-user group must not leak across users.
            accessible_goal_filter(current_user.id),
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
    acct_ids = {s.account_id for s in siblings if s.account_id is not None}
    names: Dict[int, str] = {}
    if acct_ids:
        acc_res = await db.execute(
            select(Account.id, Account.name).where(Account.id.in_(acct_ids))
        )
        names = {row[0]: row[1] for row in acc_res.fetchall()}
    return {
        s.id: goal_sync_diff(
            source, source_items, s, items_by_goal.get(s.id, []), scope=scope,
            sibling_account_name=account_display_name(s.account_id, names),
        )
        for s in siblings
    }
