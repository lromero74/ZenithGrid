"""Report schedules router — schedules CRUD plus schedule link/sync/copy.

Split from routers.reports_crud_router (file-size cap). Routes, decorators,
dependencies, and error paths are unchanged; only the module moved.
"""

from typing import Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.auth.dependencies import get_current_user, require_permission, Perm
from app.database import get_db, get_read_db
from app.models import (
    Account,
    ReportGoal,
    ReportSchedule,
    ReportScheduleGoal,
    User,
)
from app.services.account.account_access import accessible_account_ids
from app.services.reports.report_access import get_writable_schedule
from app.services.reports.report_link_service import (
    account_display_name,
    clone_schedule_to_account,
    ensure_live_ack_for_account_ids,
    get_linked_accounts_map,
    resolve_writable_target_accounts,
    schedule_sync_diff,
    schedules_in_sync_map,
    sync_linked_schedule_update,
    unlink_schedule,
)
from app.reports_routers._shared import (
    ScheduleCopyRequest,
    ScheduleCreate,
    ScheduleSyncRequest,
    ScheduleUpdate,
    _resolve_report_user_id,
    _resolve_write_user_id,
    _schedule_to_dict,
)

router = APIRouter(prefix="/api/reports", tags=["reports"])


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
            # Read-scoped rows, not group-membership rows: a sibling on an
            # account the viewer cannot read must not appear in the preview
            # (the sync path re-checks each target with get_writable_schedule;
            # preview is a read and uses the read predicate).
            or_(
                ReportSchedule.user_id == current_user.id,
                ReportSchedule.account_id.in_(
                    await accessible_account_ids(db, current_user.id)
                ),
            ),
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
    acct_ids = {s.account_id for s in siblings if s.account_id is not None}
    names: Dict[int, str] = {}
    if acct_ids:
        acc_res = await db.execute(
            select(Account.id, Account.name).where(Account.id.in_(acct_ids))
        )
        names = {row[0]: row[1] for row in acc_res.fetchall()}
    return {
        s.id: schedule_sync_diff(
            source, s, source_keys, keys_by_sched.get(s.id, []), scope=scope,
            sibling_account_name=account_display_name(s.account_id, names),
        )
        for s in siblings
    }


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
