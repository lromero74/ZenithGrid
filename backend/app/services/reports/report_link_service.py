"""Service helpers for copying and linking financial goals and report schedules across accounts."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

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


async def ensure_live_ack_for_accounts(
    accounts: Sequence[Account], acknowledge_live_risk: bool = False,
) -> None:
    """Require explicit opt-in when an operation targets a non-paper (live) account.

    Copy/link/sync toward a live account never happens silently: without
    ``acknowledge_live_risk=True`` in the request body the operation is refused
    with 400. Accounts with no paper flag set (NULL) are treated as live.
    """
    live_names = [a.name for a in accounts if not a.is_paper_trading]
    if live_names and not acknowledge_live_risk:
        raise HTTPException(
            status_code=400,
            detail=(
                "Target includes non-paper (live) account(s) "
                f"({', '.join(live_names)}). Pass acknowledge_live_risk=true "
                "to confirm you understand this affects live configuration."
            ),
        )


async def ensure_live_ack_for_account_ids(
    db: AsyncSession, account_ids: Sequence[int], acknowledge_live_risk: bool = False,
) -> None:
    """Load accounts by ID and enforce the live-risk acknowledgement."""
    ids = sorted({a for a in account_ids if a is not None})
    if not ids:
        return
    res = await db.execute(select(Account).where(Account.id.in_(ids)))
    await ensure_live_ack_for_accounts(list(res.scalars().all()), acknowledge_live_risk)


def account_display_name(account_id: Optional[int], names_by_id: Dict[int, str]) -> str:
    """Stored account name, or ``Account <id>`` (mirrors the badge tooltip fallback)."""
    return names_by_id.get(account_id, f"Account {account_id}")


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


# ----- Manual-sync field contracts -----
#
# These tuples are the single source of truth for what manual sync copies AND
# what the drift compare checks. Per-account state is NEVER listed here:
# goal achieved_at / progress snapshots, expense savings_current_balance,
# schedule last_run_at / next_run_at (recomputed on sync instead of copied).

GOAL_SYNC_FIELDS = (
    "name", "target_type", "target_currency", "target_value",
    "target_balance_value", "target_profit_value", "income_period",
    "lookback_days", "time_horizon_months", "start_date", "target_date",
    "is_active", "expense_period", "tax_withholding_pct",
    "expense_sort_mode", "chart_horizon", "show_minimap",
    "minimap_threshold_days",
)

EXPENSES_DERIVED_FIELDS = ("target_value",)
"""Goal fields derived by recalculation, never a user setting.

For target_type == 'expenses', target_value is recomputed by
recalculate_goal_target() from the goal's active items — linked expenses
goals holding values from different recalc times must not show drift on
it, and sync must not copy the stale value (recalc runs after sync
instead). Balance/profit/income goals keep syncing target_value normally.
"""

ITEM_SYNC_FIELDS = (
    "category", "name", "amount", "frequency", "frequency_n",
    "frequency_anchor", "due_day", "due_month", "login_url",
    "amount_mode", "percent_of_income", "percent_basis", "is_active",
    "sort_order", "item_type", "savings_target_amount",
    "savings_target_date", "savings_is_recurring",
    "savings_recurrence_months", "assumed_growth_rate_pct",
)

SCHEDULE_SYNC_FIELDS = (
    "name", "periodicity", "schedule_type", "schedule_days",
    "quarter_start_month", "period_window", "lookback_value",
    "lookback_unit", "force_standard_days", "show_expense_lookahead",
    "is_enabled", "ai_provider", "ai_provider_fallback", "generate_ai_summary", "chart_horizon",
    "chart_lookahead_multiplier", "show_minimap", "retention_count",
    "retention_days",
)


def _normalize_recipient_key(raw) -> tuple:
    """Normalize a stored recipient (object or plain string) to a comparable key."""
    if isinstance(raw, dict) and "email" in raw:
        return (str(raw["email"]), str(raw.get("color_scheme", "dark")))
    return (str(raw), "dark")


def goal_compare_fields(a: ReportGoal, b: ReportGoal) -> tuple:
    """Field list for goal drift compare and sync preview diffs.

    Skips EXPENSES_DERIVED_FIELDS only when BOTH goals are expenses-type
    (a stale recalc time is not drift). Mixed-type pairs compare every
    field: the type change itself is drift.
    """
    if a.target_type == "expenses" and b.target_type == "expenses":
        return tuple(f for f in GOAL_SYNC_FIELDS if f not in EXPENSES_DERIVED_FIELDS)
    return GOAL_SYNC_FIELDS


def compare_goal_fields(a: ReportGoal, b: ReportGoal) -> bool:
    """Pure compare of the synced goal definition (ignores per-account state)."""
    return all(getattr(a, f) == getattr(b, f) for f in goal_compare_fields(a, b))


def _item_config_key(item: ExpenseItem) -> tuple:
    """Comparable config tuple for one expense item (excludes saved-so-far balance)."""
    return tuple(getattr(item, f) for f in ITEM_SYNC_FIELDS)


def compare_goal_items(items_a: Sequence[ExpenseItem], items_b: Sequence[ExpenseItem]) -> bool:
    """Pure compare of two goals' expense item sets (ignores saved-so-far balances).

    Items carrying a link_group_id are matched by group; ungrouped (never
    synced, local-only) items are compared as multisets of config tuples.
    """
    groups_a = {i.link_group_id: i for i in items_a if i.link_group_id}
    groups_b = {i.link_group_id: i for i in items_b if i.link_group_id}
    if set(groups_a) != set(groups_b):
        return False
    for grp, item_a in groups_a.items():
        if _item_config_key(item_a) != _item_config_key(groups_b[grp]):
            return False
    local_a = sorted(_item_config_key(i) for i in items_a if not i.link_group_id)
    local_b = sorted(_item_config_key(i) for i in items_b if not i.link_group_id)
    return local_a == local_b


def compare_schedule_fields(a: ReportSchedule, b: ReportSchedule) -> bool:
    """Pure compare of the synced schedule definition (ignores run state)."""
    if any(getattr(a, f) != getattr(b, f) for f in SCHEDULE_SYNC_FIELDS):
        return False
    rec_a = sorted(_normalize_recipient_key(r) for r in (a.recipients or []))
    rec_b = sorted(_normalize_recipient_key(r) for r in (b.recipients or []))
    return rec_a == rec_b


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
    acknowledge_live_risk: bool = False,
) -> List[Account]:
    """Validate target account IDs for copy/link operations (writable + active + distinct).

    Copy/link toward a non-paper (live) account additionally requires
    ``acknowledge_live_risk=True`` (paper->live safety).
    """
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
    await ensure_live_ack_for_accounts(accounts, acknowledge_live_risk)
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
        ai_provider_fallback=source_schedule.ai_provider_fallback,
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


async def sync_linked_goal_items(
    db: AsyncSession, source_goal: ReportGoal, siblings: Sequence[ReportGoal],
) -> None:
    """Reconcile expense items from source_goal onto each sibling (whole-config sync).

    Items matched by link_group_id are updated in place (never touching the
    sibling's saved-so-far balance); source items missing on a sibling are
    created with a zero balance; sibling items whose group no longer exists on
    the source are deleted. Local-only items (no group) on either side are left
    alone. Runs only for expenses-type goals.
    """
    if source_goal.target_type != "expenses" or not siblings:
        return
    src_res = await db.execute(
        select(ExpenseItem)
        .where(ExpenseItem.goal_id == source_goal.id)
        .order_by(ExpenseItem.sort_order, ExpenseItem.id)
    )
    src_items = list(src_res.scalars().all())
    await _ensure_source_expense_link_groups(db, src_items)
    source_groups = {i.link_group_id for i in src_items if i.link_group_id}

    sib_ids = [s.id for s in siblings]
    items_res = await db.execute(
        select(ExpenseItem).where(ExpenseItem.goal_id.in_(sib_ids))
    )
    items_by_goal: Dict[int, List[ExpenseItem]] = {}
    for it in items_res.scalars().all():
        items_by_goal.setdefault(it.goal_id, []).append(it)

    for sib in siblings:
        by_group = {
            it.link_group_id: it
            for it in items_by_goal.get(sib.id, [])
            if it.link_group_id
        }
        for item in src_items:
            sib_item = by_group.get(item.link_group_id)
            if sib_item is None:
                # NOTE: savings_current_balance is per-account ("amount saved
                # so far") — sync-created items start at zero, mirroring the
                # old per-item expense-create propagation.
                db.add(ExpenseItem(
                    goal_id=sib.id,
                    user_id=sib.user_id,
                    link_group_id=item.link_group_id,
                    savings_current_balance=0.0,
                    **{f: getattr(item, f) for f in ITEM_SYNC_FIELDS},
                ))
            else:
                for f in ITEM_SYNC_FIELDS:
                    setattr(sib_item, f, getattr(item, f))
        for grp, stale in by_group.items():
            if grp not in source_groups:
                await db.delete(stale)
        await recalculate_goal_target(db, sib)
    await db.flush()


async def sync_linked_goal_update(
    db: AsyncSession,
    source_goal: ReportGoal,
    target_goal_ids: Optional[Iterable[int]] = None,
    scope: str = "all",
) -> List[ReportGoal]:
    """Manual whole-config sync: goal definition + expense items to linked siblings.

    Called ONLY from the explicit POST /goals/{id}/sync-to-linked endpoint
    (never automatically). When target_goal_ids is given, only those siblings
    are updated; otherwise every sibling in the link group is updated.
    Scope narrows what is copied: "all" (default, definition + items),
    "definition" (GOAL_SYNC_FIELDS only, items untouched), "items" (expense
    items only, definition untouched). Per-account state (saved-so-far
    balances, progress snapshots, achieved_at) is never touched. Returns the
    updated siblings.
    """
    scope = validate_sync_scope(scope)
    if not source_goal.link_group_id:
        return []
    res = await db.execute(
        select(ReportGoal).where(
            ReportGoal.link_group_id == source_goal.link_group_id,
            ReportGoal.user_id == source_goal.user_id,
            ReportGoal.id != source_goal.id,
        )
    )
    siblings = list(res.scalars().all())
    if target_goal_ids is not None:
        wanted = set(target_goal_ids)
        siblings = [s for s in siblings if s.id in wanted]
    if scope in ("all", "definition"):
        now = utcnow()
        skip_derived = source_goal.target_type == "expenses"
        for sib in siblings:
            for f in GOAL_SYNC_FIELDS:
                if skip_derived and f in EXPENSES_DERIVED_FIELDS:
                    continue
                setattr(sib, f, getattr(source_goal, f))
            sib.updated_at = now
            if sib.target_type == "expenses":
                recalc = await recalculate_goal_target(db, sib)
                if recalc == 0 and source_goal.target_value > 0:
                    sib.target_value = source_goal.target_value
    if scope in ("all", "items"):
        await sync_linked_goal_items(db, source_goal, siblings)
    return siblings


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


async def _schedule_goal_link_groups(db: AsyncSession, schedule: ReportSchedule) -> Set[str]:
    """Return the link_group_ids of goals currently linked to a schedule."""
    goal_ids = [link.goal_id for link in schedule.goal_links or []]
    if not goal_ids:
        return set()
    res = await db.execute(
        select(ReportGoal.link_group_id).where(
            ReportGoal.id.in_(goal_ids),
            ReportGoal.link_group_id.isnot(None),
        )
    )
    return {row[0] for row in res.fetchall() if row[0]}


async def sync_linked_schedule_update(
    db: AsyncSession,
    schedule: ReportSchedule,
    target_schedule_ids: Optional[Iterable[int]] = None,
    scope: str = "all",
) -> List[ReportSchedule]:
    """Manual whole-config sync: schedule definition + goal links to linked siblings.

    Called ONLY from the explicit POST /schedules/{id}/sync-to-linked
    endpoint (never automatically). When target_schedule_ids is given, only
    those siblings are updated; otherwise every sibling in the link group is
    updated. Scope narrows what is copied: "all" (default, definition +
    goal links), "definition" (SCHEDULE_SYNC_FIELDS + recipients only, goal
    links untouched), "items" (goal links only, definition untouched). Run
    state is never copied: last_run_at is untouched and next_run_at is
    recomputed for each sibling. Returns the updated siblings.
    """
    scope = validate_sync_scope(scope)
    if not schedule.link_group_id:
        return []
    res = await db.execute(
        select(ReportSchedule).where(
            ReportSchedule.link_group_id == schedule.link_group_id,
            ReportSchedule.user_id == schedule.user_id,
            ReportSchedule.id != schedule.id,
        )
    )
    siblings = list(res.scalars().all())
    if target_schedule_ids is not None:
        wanted = set(target_schedule_ids)
        siblings = [s for s in siblings if s.id in wanted]

    new_linked_goal_groups: Set[str] = set()
    if scope in ("all", "items"):
        new_linked_goal_groups = await _schedule_goal_link_groups(db, schedule)
    now = utcnow()
    for sib in siblings:
        if scope in ("all", "definition"):
            for f in SCHEDULE_SYNC_FIELDS:
                setattr(sib, f, getattr(schedule, f))
            sib.recipients = (
                list(schedule.recipients)
                if isinstance(schedule.recipients, list)
                else schedule.recipients
            )
            # Recompute (never copy): run timing derives from definition + now,
            # and last_run_at stays exactly as the sibling's own runs left it.
            sib.next_run_at = compute_next_run_flexible(sib, utcnow())
            sib.updated_at = now

        if scope not in ("all", "items"):
            continue
        if sib.account_id is None:
            continue
        sib_groups = await _schedule_goal_link_groups(db, sib)
        removed_groups = sib_groups - new_linked_goal_groups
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
    return siblings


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


async def goals_in_sync_map(
    db: AsyncSession, goals: Sequence[ReportGoal],
) -> Dict[int, bool]:
    """Map each goal ID to whether it matches every linked sibling.

    Compares the synced definition (goal_compare_fields) and the full expense
    item set, ignoring per-account state. Ungrouped goals are trivially in
    sync. Siblings and their items are batch-loaded (two queries total, no
    N+1), and — like every other query here — scoped to the same owner via
    (user_id, link_group_id).
    """
    result: Dict[int, bool] = {g.id: True for g in goals if not g.link_group_id}
    grouped = [g for g in goals if g.link_group_id]
    if not grouped:
        return result
    pairs = {(g.user_id, g.link_group_id) for g in grouped}
    user_ids = {u for u, _ in pairs}
    group_ids = {grp for _, grp in pairs}
    sib_res = await db.execute(
        select(ReportGoal).where(
            ReportGoal.user_id.in_(user_ids),
            ReportGoal.link_group_id.in_(group_ids),
        )
    )
    all_goals = list(sib_res.scalars().all())
    by_group: Dict[tuple, List[ReportGoal]] = {}
    for row in all_goals:
        by_group.setdefault((row.user_id, row.link_group_id), []).append(row)
    items_res = await db.execute(
        select(ExpenseItem).where(
            ExpenseItem.goal_id.in_([row.id for row in all_goals])
        )
    )
    items_by_goal: Dict[int, List[ExpenseItem]] = {}
    for it in items_res.scalars().all():
        items_by_goal.setdefault(it.goal_id, []).append(it)
    for goal in grouped:
        others = [s for s in by_group.get((goal.user_id, goal.link_group_id), []) if s.id != goal.id]
        goal_items = items_by_goal.get(goal.id, [])
        result[goal.id] = all(
            compare_goal_fields(goal, sib)
            and compare_goal_items(goal_items, items_by_goal.get(sib.id, []))
            for sib in others
        )
    return result


async def schedules_in_sync_map(
    db: AsyncSession, schedules: Sequence[ReportSchedule],
) -> Dict[int, bool]:
    """Map each schedule ID to whether it matches every linked sibling.

    Compares the synced definition (SCHEDULE_SYNC_FIELDS + recipients) and
    the linked-goal set (by goal link_group_id, falling back to goal name
    for unlinked goals). Siblings and goal links are batch-loaded (two
    queries total). Run state (last_run_at/next_run_at) is ignored.
    """
    result: Dict[int, bool] = {s.id: True for s in schedules if not s.link_group_id}
    grouped = [s for s in schedules if s.link_group_id]
    if not grouped:
        return result
    pairs = {(s.user_id, s.link_group_id) for s in grouped}
    user_ids = {u for u, _ in pairs}
    group_ids = {grp for _, grp in pairs}
    sib_res = await db.execute(
        select(ReportSchedule).where(
            ReportSchedule.user_id.in_(user_ids),
            ReportSchedule.link_group_id.in_(group_ids),
        )
    )
    all_scheds = list(sib_res.scalars().all())
    by_group: Dict[tuple, List[ReportSchedule]] = {}
    for row in all_scheds:
        by_group.setdefault((row.user_id, row.link_group_id), []).append(row)
    link_res = await db.execute(
        select(
            ReportScheduleGoal.schedule_id,
            ReportGoal.link_group_id,
            ReportGoal.name,
        )
        .join(ReportGoal, ReportGoal.id == ReportScheduleGoal.goal_id)
        .where(ReportScheduleGoal.schedule_id.in_([s.id for s in all_scheds]))
    )
    goal_keys: Dict[int, List[tuple]] = {}
    for sched_id, grp, name in link_res.fetchall():
        goal_keys.setdefault(sched_id, []).append((grp or "", name or ""))

    def _key(sched: ReportSchedule) -> tuple:
        return (
            tuple(getattr(sched, f) for f in SCHEDULE_SYNC_FIELDS),
            tuple(sorted(_normalize_recipient_key(r) for r in (sched.recipients or []))),
            tuple(sorted(goal_keys.get(sched.id, []))),
        )

    for sched in grouped:
        others = [s for s in by_group.get((sched.user_id, sched.link_group_id), []) if s.id != sched.id]
        own_key = _key(sched)
        result[sched.id] = all(_key(sib) == own_key for sib in others)
    return result


SYNC_SCOPES = ("all", "definition", "items")


def validate_sync_scope(scope: str) -> str:
    """Reject unknown manual-sync scopes (endpoints validate via Literal; services re-check)."""
    if scope not in SYNC_SCOPES:
        raise ValueError(f"Unknown sync scope: {scope!r} (expected one of {SYNC_SCOPES})")
    return scope


def json_safe(value: Any) -> Any:
    """Recursively convert ORM values to JSON-safe primitives.

    Floats pass through; datetimes/dates become ISO strings, Decimals become
    floats, dict keys are stringified, tuples become lists. Anything else
    (str/int/bool/None) is returned unchanged.
    """
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {str(k): json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(v) for v in value]
    return value


def _item_to_preview_dict(item: ExpenseItem) -> Dict[str, Any]:
    """Serialize one expense item's synced config (never the saved-so-far balance)."""
    return {f: json_safe(getattr(item, f)) for f in ITEM_SYNC_FIELDS}


def goal_sync_diff(
    source_goal: ReportGoal,
    source_items: Sequence[ExpenseItem],
    sibling_goal: ReportGoal,
    sibling_items: Sequence[ExpenseItem],
    scope: str = "all",
    sibling_account_name: Optional[str] = None,
) -> Dict[str, Any]:
    """Pure preview of what ``sync_linked_goal_update(source -> sibling)`` would change.

    Compares exactly the field lists that sync copies (goal_compare_fields
    for the definition, ITEM_SYNC_FIELDS for items matched by link_group_id —
    never a second allowlist). Source items with no group yet are reported
    as added: sync groups and propagates them. Sibling local-only items are
    ignored, mirroring sync, which leaves them alone. Scope narrows the
    preview the same way it narrows sync: "definition" reports field diffs
    only, "items" item diffs only. Performs no I/O and never assigns
    link_group_ids. ``in_sync`` is scope-aware: True when the scoped sync
    would change nothing. Each entry also carries the sibling's identity;
    the endpoint passes the resolved name, else ``Account <id>``.
    """
    validate_sync_scope(scope)
    field_diffs: List[Dict[str, Any]] = []
    added_items: List[Dict[str, Any]] = []
    removed_items: List[Dict[str, Any]] = []
    changed_items: List[Dict[str, Any]] = []
    if scope in ("all", "definition"):
        for f in goal_compare_fields(source_goal, sibling_goal):
            new, old = getattr(source_goal, f), getattr(sibling_goal, f)
            if old != new:
                field_diffs.append({"field": f, "source": json_safe(new), "target": json_safe(old)})
    if scope in ("all", "items"):
        src_by_group = {i.link_group_id: i for i in source_items if i.link_group_id}
        sib_by_group = {i.link_group_id: i for i in sibling_items if i.link_group_id}
        for grp, item in src_by_group.items():
            if grp not in sib_by_group:
                added_items.append(_item_to_preview_dict(item))
        for item in source_items:
            if not item.link_group_id:
                added_items.append(_item_to_preview_dict(item))
        for grp, item in sib_by_group.items():
            if grp not in src_by_group:
                removed_items.append(_item_to_preview_dict(item))
        for grp, src_item in src_by_group.items():
            if grp in sib_by_group:
                sib_item = sib_by_group[grp]
                changed = [f for f in ITEM_SYNC_FIELDS
                           if getattr(src_item, f) != getattr(sib_item, f)]
                if changed:
                    changed_items.append({"name": src_item.name, "changed_fields": changed})
    in_sync = not (field_diffs or added_items or removed_items or changed_items)
    if sibling_account_name is None:
        sibling_account_name = f"Account {sibling_goal.account_id}"
    return {
        "in_sync": in_sync,
        "field_diffs": field_diffs,
        "added_items": added_items,
        "removed_items": removed_items,
        "changed_items": changed_items,
        "sibling_account_id": sibling_goal.account_id,
        "sibling_account_name": sibling_account_name,
    }


def schedule_sync_diff(
    source: ReportSchedule,
    sibling: ReportSchedule,
    source_goal_keys: Sequence[Tuple[str, str]] = (),
    sibling_goal_keys: Sequence[Tuple[str, str]] = (),
    scope: str = "all",
    sibling_account_name: Optional[str] = None,
) -> Dict[str, Any]:
    """Pure preview of what ``sync_linked_schedule_update(source -> sibling)`` would change.

    Compares exactly what sync copies (SCHEDULE_SYNC_FIELDS + recipients for
    the definition; linked-goal sets for the links — never a second
    allowlist). Goal keys are ``(link_group_id, goal name)`` tuples for
    grouped goals only: sync maps goals across accounts by link_group_id, so
    ungrouped goal links are left alone by sync (and by this preview), even
    though the drift badge counts them. Added/removed links are reported BY
    NAME for hover text. Scope narrows the preview the same way it narrows
    sync. Performs no I/O. ``in_sync`` is scope-aware: True when the scoped
    sync would change nothing. Each entry also carries the sibling's
    identity; the endpoint passes the resolved name, else ``Account <id>``.
    """
    from collections import Counter

    validate_sync_scope(scope)
    field_diffs: List[Dict[str, Any]] = []
    added_goal_links: List[str] = []
    removed_goal_links: List[str] = []
    if scope in ("all", "definition"):
        for f in SCHEDULE_SYNC_FIELDS:
            new, old = getattr(source, f), getattr(sibling, f)
            if old != new:
                field_diffs.append({"field": f, "source": json_safe(new), "target": json_safe(old)})
        src_recips = sorted(_normalize_recipient_key(r) for r in (source.recipients or []))
        sib_recips = sorted(_normalize_recipient_key(r) for r in (sibling.recipients or []))
        if src_recips != sib_recips:
            field_diffs.append({
                "field": "recipients",
                "source": [list(k) for k in src_recips],
                "target": [list(k) for k in sib_recips],
            })
    if scope in ("all", "items"):
        src_names = sorted(n for _, n in source_goal_keys)
        sib_names = sorted(n for _, n in sibling_goal_keys)
        added_goal_links = sorted((Counter(src_names) - Counter(sib_names)).elements())
        removed_goal_links = sorted((Counter(sib_names) - Counter(src_names)).elements())
        links_match = sorted(source_goal_keys) == sorted(sibling_goal_keys)
    else:
        links_match = True
    in_sync = links_match and not (field_diffs or added_goal_links or removed_goal_links)
    if sibling_account_name is None:
        sibling_account_name = f"Account {sibling.account_id}"
    return {
        "in_sync": in_sync,
        "field_diffs": field_diffs,
        "added_goal_links": added_goal_links,
        "removed_goal_links": removed_goal_links,
        "sibling_account_id": sibling.account_id,
        "sibling_account_name": sibling_account_name,
    }
