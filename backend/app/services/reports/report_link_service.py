"""Service helpers for copying and linking financial goals and report schedules across accounts."""

import uuid
from typing import Dict, Iterable, List, Optional, Sequence, Set

from fastapi import HTTPException
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    Account,
    ExpenseItem,
    ReportGoal,
    ReportSchedule,
    ReportScheduleGoal,
    User,
)
from app.services.account.account_access import accessible_accounts_filter, manager_accounts_filter
from app.services.expense_service import recalculate_goal_target
from app.services.reports.report_schedule_timing import compute_next_run_flexible
from app.utils.timeutil import utcnow


def unique_copied_name(base_name: str, existing_names: Set[str], max_len: int = 200) -> str:
    """Keep base_name when unused on target account; else append ' (Copy)' / ' (Copy N)'."""
    if base_name not in existing_names:
        return base_name
    for idx in range(1, 10000):
        suffix = " (Copy)" if idx == 1 else f" (Copy {idx})"
        candidate = f"{base_name[:max_len - len(suffix)]}{suffix}"
        if candidate not in existing_names:
            return candidate
    raise HTTPException(status_code=409, detail="Too many copies on target account")


async def get_linked_accounts_map(
    db: AsyncSession,
    model,
    rows: Sequence,
) -> Dict[int, List[int]]:
    """Return {row.id: sorted distinct account_ids} for rows belonging to a link_group_id."""
    groups = {r.link_group_id for r in rows if getattr(r, "link_group_id", None)}
    if not groups:
        return {}

    res = await db.execute(
        select(model.id, model.user_id, model.link_group_id, model.account_id).where(
            model.link_group_id.in_(groups),
            model.account_id.isnot(None),
        )
    )
    by_user_group: Dict[tuple, Set[int]] = {}
    for _, uid, gid, acct_id in res.fetchall():
        by_user_group.setdefault((uid, gid), set()).add(acct_id)

    return {
        r.id: sorted(by_user_group.get((r.user_id, r.link_group_id), set()))
        for r in rows
        if getattr(r, "link_group_id", None)
    }


async def resolve_writable_target_accounts(
    db: AsyncSession,
    current_user: User,
    target_account_ids: Sequence[int],
    source_account_id: Optional[int],
) -> List[Account]:
    """Validate target account IDs for copy/link operations (writable + active + distinct)."""
    ordered_ids = list(dict.fromkeys(target_account_ids))
    if not ordered_ids:
        raise HTTPException(status_code=400, detail="At least one target account ID is required")

    accounts: List[Account] = []
    for target_id in ordered_ids:
        if source_account_id is not None and target_id == source_account_id:
            raise HTTPException(
                status_code=400, detail="Target account must be different from source account"
            )
        writable_res = await db.execute(
            select(Account).where(
                Account.id == target_id,
                manager_accounts_filter(current_user.id),
            )
        )
        account = writable_res.scalar_one_or_none()
        if account is None:
            readable_res = await db.execute(
                select(Account.id).where(
                    Account.id == target_id,
                    accessible_accounts_filter(current_user.id),
                )
            )
            if readable_res.first() is not None:
                raise HTTPException(status_code=403, detail="Insufficient access to target account")
            raise HTTPException(status_code=404, detail="Target account not found or not accessible")
        if not account.is_active:
            raise HTTPException(status_code=400, detail="Target account is inactive")
        accounts.append(account)
    return accounts


async def _ensure_source_expense_link_groups(db: AsyncSession, source_items: Sequence[ExpenseItem]) -> None:
    """Assign a stable link_group_id to any source expense item that lacks one."""
    changed = False
    for item in source_items:
        if not item.link_group_id:
            item.link_group_id = uuid.uuid4().hex
            changed = True
    if changed:
        await db.flush()


async def clone_goal_to_account(
    db: AsyncSession,
    source_goal: ReportGoal,
    target_account: Account,
    fallback_user_id: int,
    link: bool = False,
) -> ReportGoal:
    """Create a copy of source_goal (and its expense items) on target_account."""
    write_uid = target_account.user_id if target_account.user_id is not None else fallback_user_id

    if link and not source_goal.link_group_id:
        source_goal.link_group_id = uuid.uuid4().hex
        await db.flush()

    existing_res = await db.execute(
        select(ReportGoal.name).where(
            ReportGoal.user_id == write_uid,
            ReportGoal.account_id == target_account.id,
        )
    )
    copied_name = unique_copied_name(source_goal.name, set(existing_res.scalars().all()))

    new_goal = ReportGoal(
        user_id=write_uid,
        account_id=target_account.id,
        name=copied_name,
        target_type=source_goal.target_type,
        target_currency=source_goal.target_currency,
        target_value=source_goal.target_value,
        target_balance_value=source_goal.target_balance_value,
        target_profit_value=source_goal.target_profit_value,
        income_period=source_goal.income_period,
        lookback_days=source_goal.lookback_days,
        time_horizon_months=source_goal.time_horizon_months,
        start_date=source_goal.start_date,
        target_date=source_goal.target_date,
        is_active=source_goal.is_active,
        achieved_at=None,
        expense_period=source_goal.expense_period,
        tax_withholding_pct=source_goal.tax_withholding_pct,
        expense_sort_mode=source_goal.expense_sort_mode,
        chart_horizon=source_goal.chart_horizon,
        show_minimap=source_goal.show_minimap,
        minimap_threshold_days=source_goal.minimap_threshold_days,
        link_group_id=source_goal.link_group_id if link else None,
    )
    db.add(new_goal)
    await db.flush()

    if source_goal.target_type == "expenses":
        items_res = await db.execute(
            select(ExpenseItem)
            .where(ExpenseItem.goal_id == source_goal.id)
            .order_by(ExpenseItem.sort_order, ExpenseItem.id)
        )
        src_items = list(items_res.scalars().all())
        if link:
            await _ensure_source_expense_link_groups(db, src_items)
        for item in src_items:
            db.add(ExpenseItem(
                goal_id=new_goal.id,
                user_id=write_uid,
                category=item.category,
                name=item.name,
                amount=item.amount,
                frequency=item.frequency,
                frequency_n=item.frequency_n,
                frequency_anchor=item.frequency_anchor,
                due_day=item.due_day,
                due_month=item.due_month,
                login_url=item.login_url,
                amount_mode=item.amount_mode,
                percent_of_income=item.percent_of_income,
                percent_basis=item.percent_basis,
                is_active=item.is_active,
                sort_order=item.sort_order,
                item_type=item.item_type,
                savings_target_amount=item.savings_target_amount,
                savings_target_date=item.savings_target_date,
                savings_is_recurring=item.savings_is_recurring,
                savings_recurrence_months=item.savings_recurrence_months,
                assumed_growth_rate_pct=item.assumed_growth_rate_pct,
                savings_current_balance=item.savings_current_balance,
                link_group_id=item.link_group_id if link else None,
            ))
        await db.flush()
        recalculated = await recalculate_goal_target(db, new_goal)
        if recalculated == 0 and source_goal.target_value > 0:
            new_goal.target_value = source_goal.target_value

    return new_goal


async def _map_goal_ids_for_target_account(
    db: AsyncSession,
    source_goal_ids: Iterable[int],
    target_account_id: int,
    owner_user_id: int,
    explicit_goal_map: Optional[Dict[int, int]] = None,
) -> List[int]:
    """Map source goal IDs to target_account equivalents via explicit_goal_map or link_group_id."""
    mapped: List[int] = []
    unmapped_src_ids: List[int] = []
    for gid in source_goal_ids:
        if explicit_goal_map and gid in explicit_goal_map:
            mapped.append(explicit_goal_map[gid])
        else:
            unmapped_src_ids.append(gid)

    if unmapped_src_ids:
        src_groups_res = await db.execute(
            select(ReportGoal.link_group_id).where(
                ReportGoal.id.in_(unmapped_src_ids),
                ReportGoal.link_group_id.isnot(None),
            )
        )
        groups = [row[0] for row in src_groups_res.fetchall() if row[0]]
        if groups:
            target_goals_res = await db.execute(
                select(ReportGoal.id).where(
                    ReportGoal.user_id == owner_user_id,
                    ReportGoal.account_id == target_account_id,
                    ReportGoal.link_group_id.in_(groups),
                )
            )
            for row in target_goals_res.fetchall():
                if row[0] not in mapped:
                    mapped.append(row[0])
    return mapped


async def clone_schedule_to_account(
    db: AsyncSession,
    source_schedule: ReportSchedule,
    target_account: Account,
    fallback_user_id: int,
    link: bool = False,
    explicit_goal_map: Optional[Dict[int, int]] = None,
) -> ReportSchedule:
    """Create a copy of source_schedule on target_account, mapping linked goals."""
    write_uid = target_account.user_id if target_account.user_id is not None else fallback_user_id

    if link and not source_schedule.link_group_id:
        source_schedule.link_group_id = uuid.uuid4().hex
        await db.flush()

    existing_res = await db.execute(
        select(ReportSchedule.name).where(
            ReportSchedule.user_id == write_uid,
            ReportSchedule.account_id == target_account.id,
        )
    )
    copied_name = unique_copied_name(source_schedule.name, set(existing_res.scalars().all()))

    new_sched = ReportSchedule(
        user_id=write_uid,
        account_id=target_account.id,
        name=copied_name,
        periodicity=source_schedule.periodicity,
        schedule_type=source_schedule.schedule_type,
        schedule_days=source_schedule.schedule_days,
        quarter_start_month=source_schedule.quarter_start_month,
        period_window=source_schedule.period_window,
        lookback_value=source_schedule.lookback_value,
        lookback_unit=source_schedule.lookback_unit,
        force_standard_days=source_schedule.force_standard_days,
        show_expense_lookahead=source_schedule.show_expense_lookahead,
        is_enabled=source_schedule.is_enabled,
        recipients=(
            list(source_schedule.recipients)
            if isinstance(source_schedule.recipients, list)
            else source_schedule.recipients
        ),
        ai_provider=source_schedule.ai_provider,
        generate_ai_summary=source_schedule.generate_ai_summary,
        last_run_at=None,
        chart_horizon=source_schedule.chart_horizon,
        chart_lookahead_multiplier=source_schedule.chart_lookahead_multiplier,
        show_minimap=source_schedule.show_minimap,
        retention_count=source_schedule.retention_count,
        retention_days=source_schedule.retention_days,
        link_group_id=source_schedule.link_group_id if link else None,
    )
    new_sched.next_run_at = compute_next_run_flexible(new_sched, utcnow())
    db.add(new_sched)
    await db.flush()

    src_links_res = await db.execute(
        select(ReportScheduleGoal.goal_id).where(ReportScheduleGoal.schedule_id == source_schedule.id)
    )
    src_goal_ids = [row[0] for row in src_links_res.fetchall()]
    mapped_goal_ids = await _map_goal_ids_for_target_account(
        db, src_goal_ids, target_account.id, write_uid, explicit_goal_map=explicit_goal_map,
    )
    for gid in mapped_goal_ids:
        db.add(ReportScheduleGoal(schedule_id=new_sched.id, goal_id=gid))
    await db.flush()
    return new_sched


async def sync_linked_goal_update(db: AsyncSession, source_goal: ReportGoal) -> None:
    """Propagate goal definition fields to sibling goals sharing source_goal.link_group_id."""
    if not source_goal.link_group_id:
        return
    res = await db.execute(
        select(ReportGoal).where(
            ReportGoal.link_group_id == source_goal.link_group_id,
            ReportGoal.user_id == source_goal.user_id,
            ReportGoal.id != source_goal.id,
        )
    )
    siblings = list(res.scalars().all())
    now = utcnow()
    for sib in siblings:
        sib.name = source_goal.name
        sib.target_type = source_goal.target_type
        sib.target_currency = source_goal.target_currency
        sib.target_value = source_goal.target_value
        sib.target_balance_value = source_goal.target_balance_value
        sib.target_profit_value = source_goal.target_profit_value
        sib.income_period = source_goal.income_period
        sib.lookback_days = source_goal.lookback_days
        sib.time_horizon_months = source_goal.time_horizon_months
        sib.start_date = source_goal.start_date
        sib.target_date = source_goal.target_date
        sib.is_active = source_goal.is_active
        sib.expense_period = source_goal.expense_period
        sib.tax_withholding_pct = source_goal.tax_withholding_pct
        sib.expense_sort_mode = source_goal.expense_sort_mode
        sib.chart_horizon = source_goal.chart_horizon
        sib.show_minimap = source_goal.show_minimap
        sib.minimap_threshold_days = source_goal.minimap_threshold_days
        sib.updated_at = now
        if sib.target_type == "expenses":
            recalc = await recalculate_goal_target(db, sib)
            if recalc == 0 and source_goal.target_value > 0:
                sib.target_value = source_goal.target_value


async def _get_sibling_goals(db: AsyncSession, goal: ReportGoal) -> List[ReportGoal]:
    if not goal.link_group_id:
        return []
    res = await db.execute(
        select(ReportGoal).where(
            ReportGoal.link_group_id == goal.link_group_id,
            ReportGoal.user_id == goal.user_id,
            ReportGoal.id != goal.id,
        )
    )
    return list(res.scalars().all())


async def sync_linked_expense_create(
    db: AsyncSession, goal: ReportGoal, item: ExpenseItem,
) -> None:
    """Propagate a newly added expense item to all sibling goals in goal.link_group_id."""
    siblings = await _get_sibling_goals(db, goal)
    if not siblings:
        return
    if not item.link_group_id:
        item.link_group_id = uuid.uuid4().hex
        await db.flush()
    for sib in siblings:
        # NOTE: savings_current_balance is intentionally NOT copied — it is
        # per-account ("amount saved so far"); the sibling keeps its own value
        # (0.0 default for a newly created item). Initial clones via
        # clone_goal_to_account still copy the source value once.
        db.add(ExpenseItem(
            goal_id=sib.id,
            user_id=sib.user_id,
            category=item.category,
            name=item.name,
            amount=item.amount,
            frequency=item.frequency,
            frequency_n=item.frequency_n,
            frequency_anchor=item.frequency_anchor,
            due_day=item.due_day,
            due_month=item.due_month,
            login_url=item.login_url,
            amount_mode=item.amount_mode,
            percent_of_income=item.percent_of_income,
            percent_basis=item.percent_basis,
            is_active=item.is_active,
            sort_order=item.sort_order,
            item_type=item.item_type,
            savings_target_amount=item.savings_target_amount,
            savings_target_date=item.savings_target_date,
            savings_is_recurring=item.savings_is_recurring,
            savings_recurrence_months=item.savings_recurrence_months,
            assumed_growth_rate_pct=item.assumed_growth_rate_pct,
            link_group_id=item.link_group_id,
        ))
        await db.flush()
        await recalculate_goal_target(db, sib)


async def sync_linked_expense_update(
    db: AsyncSession, goal: ReportGoal, item: ExpenseItem,
) -> None:
    """Propagate an expense item update to matching items on sibling goals."""
    if not goal.link_group_id or not item.link_group_id:
        return
    siblings = await _get_sibling_goals(db, goal)
    if not siblings:
        return
    sib_ids = [s.id for s in siblings]
    res = await db.execute(
        select(ExpenseItem).where(
            ExpenseItem.goal_id.in_(sib_ids),
            ExpenseItem.link_group_id == item.link_group_id,
        )
    )
    sib_items_by_goal = {it.goal_id: it for it in res.scalars().all()}
    now = utcnow()
    for sib in siblings:
        sib_item = sib_items_by_goal.get(sib.id)
        if sib_item is None:
            continue
        sib_item.category = item.category
        sib_item.name = item.name
        sib_item.amount = item.amount
        sib_item.frequency = item.frequency
        sib_item.frequency_n = item.frequency_n
        sib_item.frequency_anchor = item.frequency_anchor
        sib_item.due_day = item.due_day
        sib_item.due_month = item.due_month
        sib_item.login_url = item.login_url
        sib_item.amount_mode = item.amount_mode
        sib_item.percent_of_income = item.percent_of_income
        sib_item.percent_basis = item.percent_basis
        sib_item.is_active = item.is_active
        sib_item.sort_order = item.sort_order
        sib_item.item_type = item.item_type
        sib_item.savings_target_amount = item.savings_target_amount
        sib_item.savings_target_date = item.savings_target_date
        sib_item.savings_is_recurring = item.savings_is_recurring
        sib_item.savings_recurrence_months = item.savings_recurrence_months
        sib_item.assumed_growth_rate_pct = item.assumed_growth_rate_pct
        # NOTE: savings_current_balance is per-account and never synced.
        sib_item.updated_at = now
        await recalculate_goal_target(db, sib)


async def sync_linked_expense_delete(
    db: AsyncSession, goal: ReportGoal, deleted_item_link_group_id: Optional[str],
) -> None:
    """Propagate expense item deletion to sibling goals and recalculate targets."""
    if not goal.link_group_id or not deleted_item_link_group_id:
        return
    siblings = await _get_sibling_goals(db, goal)
    if not siblings:
        return
    sib_ids = [s.id for s in siblings]
    await db.execute(
        delete(ExpenseItem).where(
            ExpenseItem.goal_id.in_(sib_ids),
            ExpenseItem.link_group_id == deleted_item_link_group_id,
        )
    )
    for sib in siblings:
        await recalculate_goal_target(db, sib)


async def sync_linked_expense_reorder(
    db: AsyncSession, goal: ReportGoal, ordered_items: Sequence[ExpenseItem],
) -> None:
    """Propagate expense item sort_order to sibling goals."""
    siblings = await _get_sibling_goals(db, goal)
    if not siblings:
        return
    order_by_group = {
        it.link_group_id: it.sort_order
        for it in ordered_items
        if it.link_group_id
    }
    if not order_by_group:
        return
    sib_ids = [s.id for s in siblings]
    res = await db.execute(
        select(ExpenseItem).where(
            ExpenseItem.goal_id.in_(sib_ids),
            ExpenseItem.link_group_id.in_(list(order_by_group.keys())),
        )
    )
    for sib_item in res.scalars().all():
        if sib_item.link_group_id in order_by_group:
            sib_item.sort_order = order_by_group[sib_item.link_group_id]


async def sync_linked_schedule_update(
    db: AsyncSession,
    schedule: ReportSchedule,
    prev_linked_goal_groups: Set[str],
    new_linked_goal_groups: Optional[Set[str]],
) -> None:
    """Propagate schedule definition updates (and linked-goal changes) across link_group_id."""
    if not schedule.link_group_id:
        return
    res = await db.execute(
        select(ReportSchedule).where(
            ReportSchedule.link_group_id == schedule.link_group_id,
            ReportSchedule.user_id == schedule.user_id,
            ReportSchedule.id != schedule.id,
        )
    )
    siblings = list(res.scalars().all())
    now = utcnow()
    for sib in siblings:
        sib.name = schedule.name
        sib.periodicity = schedule.periodicity
        sib.schedule_type = schedule.schedule_type
        sib.schedule_days = schedule.schedule_days
        sib.quarter_start_month = schedule.quarter_start_month
        sib.period_window = schedule.period_window
        sib.lookback_value = schedule.lookback_value
        sib.lookback_unit = schedule.lookback_unit
        sib.force_standard_days = schedule.force_standard_days
        sib.show_expense_lookahead = schedule.show_expense_lookahead
        sib.is_enabled = schedule.is_enabled
        sib.recipients = (
            list(schedule.recipients) if isinstance(schedule.recipients, list) else schedule.recipients
        )
        sib.ai_provider = schedule.ai_provider
        sib.generate_ai_summary = schedule.generate_ai_summary
        sib.chart_horizon = schedule.chart_horizon
        sib.chart_lookahead_multiplier = schedule.chart_lookahead_multiplier
        sib.show_minimap = schedule.show_minimap
        sib.retention_count = schedule.retention_count
        sib.retention_days = schedule.retention_days
        sib.next_run_at = schedule.next_run_at
        sib.updated_at = now

        if new_linked_goal_groups is not None and sib.account_id is not None:
            removed_groups = prev_linked_goal_groups - new_linked_goal_groups
            if removed_groups:
                rem_res = await db.execute(
                    select(ReportGoal.id).where(
                        ReportGoal.user_id == sib.user_id,
                        ReportGoal.account_id == sib.account_id,
                        ReportGoal.link_group_id.in_(removed_groups),
                    )
                )
                rem_goal_ids = [r[0] for r in rem_res.fetchall()]
                if rem_goal_ids:
                    await db.execute(
                        delete(ReportScheduleGoal).where(
                            ReportScheduleGoal.schedule_id == sib.id,
                            ReportScheduleGoal.goal_id.in_(rem_goal_ids),
                        )
                    )
            if new_linked_goal_groups:
                add_res = await db.execute(
                    select(ReportGoal.id).where(
                        ReportGoal.user_id == sib.user_id,
                        ReportGoal.account_id == sib.account_id,
                        ReportGoal.link_group_id.in_(new_linked_goal_groups),
                    )
                )
                existing_links_res = await db.execute(
                    select(ReportScheduleGoal.goal_id).where(ReportScheduleGoal.schedule_id == sib.id)
                )
                existing_link_ids = {r[0] for r in existing_links_res.fetchall()}
                for (gid,) in add_res.fetchall():
                    if gid not in existing_link_ids:
                        db.add(ReportScheduleGoal(schedule_id=sib.id, goal_id=gid))


async def cleanup_singleton_goal_group(db: AsyncSession, link_group_id: Optional[str]) -> None:
    """Clear link_group_id if only one goal remains in that group."""
    if not link_group_id:
        return
    res = await db.execute(select(ReportGoal.id).where(ReportGoal.link_group_id == link_group_id))
    remaining = [r[0] for r in res.fetchall()]
    if len(remaining) == 1:
        await db.execute(
            update(ReportGoal).where(ReportGoal.id == remaining[0]).values(link_group_id=None)
        )
        await db.execute(
            update(ExpenseItem).where(ExpenseItem.goal_id == remaining[0]).values(link_group_id=None)
        )


async def cleanup_singleton_schedule_group(db: AsyncSession, link_group_id: Optional[str]) -> None:
    """Clear link_group_id if only one schedule remains in that group."""
    if not link_group_id:
        return
    res = await db.execute(
        select(ReportSchedule.id).where(ReportSchedule.link_group_id == link_group_id)
    )
    remaining = [r[0] for r in res.fetchall()]
    if len(remaining) == 1:
        await db.execute(
            update(ReportSchedule).where(ReportSchedule.id == remaining[0]).values(link_group_id=None)
        )


async def unlink_goal(db: AsyncSession, goal: ReportGoal) -> None:
    """Detach goal (and its expense items) from its link group."""
    old_group = goal.link_group_id
    goal.link_group_id = None
    await db.execute(
        update(ExpenseItem).where(ExpenseItem.goal_id == goal.id).values(link_group_id=None)
    )
    await db.flush()
    await cleanup_singleton_goal_group(db, old_group)


async def unlink_schedule(db: AsyncSession, schedule: ReportSchedule) -> None:
    """Detach schedule from its link group."""
    old_group = schedule.link_group_id
    schedule.link_group_id = None
    await db.flush()
    await cleanup_singleton_schedule_group(db, old_group)
