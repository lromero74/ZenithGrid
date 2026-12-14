//! POST /api/reports/goals/{goal_id}/sync-to-linked and
//! POST /api/reports/schedules/{schedule_id}/sync-to-linked (`sync_goal_to_linked` /
//! `sync_schedule_to_linked` and `sync_linked_goal_update` / `sync_linked_schedule_update` in
//! report_link_service.py), plus the pieces the bot route shares: the `scope` body field, the
//! live-risk acknowledgement and the Python-None JSON write rule.
//!
//! Manual config sync only: nothing here trades, calls an exchange or touches per-account state
//! (saved-so-far balances, progress snapshots, `achieved_at`, run times). One transaction: the
//! sibling rows are locked first (`FOR UPDATE`), so the owner/group/id filter of that one
//! statement is the only thing deciding which rows are written, and every error returns before
//! the commit.
//!
//! Two Python defects found while porting are fixed in both backends instead of mirrored: the
//! sibling's derived `target_value` was recalculated before its item writes were flushed
//! (`autoflush=False`), so created items were missed and deleted ones still counted; and the
//! recalculation also overwrote the target of a non-expenses sibling.

use std::collections::{BTreeSet, HashMap, HashSet};

use axum::Json;
use axum::body::Bytes;
use axum::extract::{Path, State};
use chrono::NaiveDateTime;
use serde_json::{Map, Value, json};
use sqlx::PgConnection;

use super::sync_preview::{Scope, scope_literal_error};
use super::{
    EXPENSE_COLUMNS, ExpenseRow, GOAL_COLUMNS, GoalRow, REPORTS_WRITE, SCHEDULE_COLUMNS,
    ScheduleRow, get_writable_goal, get_writable_schedule, goal_target_from_items, goal_to_dict,
    group_key, load_goal_links, load_schedule_links, next_run_flexible, path_int,
    schedule_goal_ids, schedule_to_dict,
};
use crate::AppState;
use crate::auth::{CurrentUser, require_permission};
use crate::error::{ApiError, ApiResult};
use crate::jbody::{self, Errors};
use crate::pytime::utcnow;

/// `scope: Literal["all", "definition", "items"] = "all"` in a JSON body. Any value that is not
/// one of the three strings (including an explicit null) is a `literal_error`.
pub(crate) fn body_scope(errors: &mut Errors, obj: &Map<String, Value>) -> Option<Scope> {
    match obj.get("scope") {
        None => Some(Scope::All),
        Some(value) => {
            let parsed = value.as_str().and_then(Scope::parse);
            if parsed.is_none() {
                errors.push(scope_literal_error("body", value.clone()));
            }
            parsed
        }
    }
}

/// `ensure_live_ack_for_account_ids`: sync toward a non-paper account (`is_paper_trading` false or
/// NULL) needs `acknowledge_live_risk`. Accounts are looked up by id alone; the callers only pass
/// accounts of rows they already proved writable.
pub(crate) async fn ensure_live_ack(
    conn: &mut PgConnection,
    account_ids: &[Option<i32>],
    acknowledge: bool,
) -> ApiResult<()> {
    let ids: Vec<i32> = account_ids
        .iter()
        .flatten()
        .copied()
        .collect::<BTreeSet<_>>()
        .into_iter()
        .collect();
    if ids.is_empty() {
        return Ok(());
    }
    // ORDER BY id keeps the error text deterministic (Python names them in table order).
    let accounts: Vec<(String, Option<bool>)> = sqlx::query_as(
        "SELECT name, is_paper_trading FROM trading.accounts WHERE id = ANY($1) ORDER BY id",
    )
    .bind(&ids)
    .fetch_all(conn)
    .await?;
    let live: Vec<&str> = accounts
        .iter()
        .filter(|(_, paper)| !paper.unwrap_or(false))
        .map(|(name, _)| name.as_str())
        .collect();
    if !live.is_empty() && !acknowledge {
        return Err(ApiError::bad_request(format!(
            "Target includes non-paper (live) account(s) ({}). Pass acknowledge_live_risk=true \
             to confirm you understand this affects live configuration.",
            live.join(", ")
        )));
    }
    Ok(())
}

/// What SQLAlchemy writes for a JSON column assigned from another row: a Python `None` is stored
/// as JSON `null` (never SQL NULL), and nothing is written when both sides are `None`.
pub(crate) fn python_json_write(new: &Option<Value>, old: &Option<Value>) -> Option<Value> {
    let is_none = |value: &Option<Value>| matches!(value, None | Some(Value::Null));
    match (is_none(new), is_none(old)) {
        (true, true) => old.clone(),
        (true, false) => Some(Value::Null),
        (false, _) => new.clone(),
    }
}

/// `target_goal_ids` / `target_schedule_ids`, `acknowledge_live_risk` and `scope` (pydantic field
/// order, so the 422 detail lists errors in the same order as FastAPI).
struct SyncBody {
    target_ids: Option<Vec<i64>>,
    acknowledge: bool,
    scope: Scope,
}

fn parse_sync_body(errors: &mut Errors, raw: &[u8], ids_field: &str) -> Option<SyncBody> {
    let obj = jbody::parse_object(raw, errors)?;
    let target_ids = jbody::opt_int_list_present(errors, &obj, ids_field);
    let acknowledge = jbody::opt_bool_default(errors, &obj, "acknowledge_live_risk", false);
    let scope = body_scope(errors, &obj);
    Some(SyncBody {
        target_ids: target_ids?,
        acknowledge: acknowledge?,
        scope: scope?,
    })
}

/// `_resolve_*_sync_targets`: every sibling, or exactly the requested ids (deduplicated, request
/// order). Ids that are not siblings of the source (including the source itself) are a 404 that
/// names them.
fn requested_targets<'a, T>(
    siblings: &'a [T],
    requested: Option<&[i64]>,
    id_of: impl Fn(&T) -> i32,
    noun: &str,
) -> ApiResult<Vec<&'a T>> {
    let Some(requested) = requested else {
        return Ok(siblings.iter().collect());
    };
    let mut seen = HashSet::new();
    let ordered: Vec<i64> = requested
        .iter()
        .copied()
        .filter(|id| seen.insert(*id))
        .collect();
    let find = |wanted: i64| siblings.iter().find(|s| i64::from(id_of(s)) == wanted);
    let unknown: Vec<String> = ordered
        .iter()
        .filter(|id| find(**id).is_none())
        .map(ToString::to_string)
        .collect();
    if !unknown.is_empty() {
        return Err(ApiError::not_found(format!(
            "Target {noun} not in this link group: [{}]",
            unknown.join(", ")
        )));
    }
    Ok(ordered.iter().filter_map(|id| find(*id)).collect())
}

/// The chosen siblings in sibling order (the order Python syncs and reports them in).
fn in_sibling_order<'a, T>(
    siblings: &'a [T],
    chosen: &[&T],
    id_of: impl Fn(&T) -> i32,
) -> Vec<&'a T> {
    let wanted: HashSet<i32> = chosen.iter().map(|t| id_of(t)).collect();
    siblings
        .iter()
        .filter(|s| wanted.contains(&id_of(s)))
        .collect()
}

// ---------------------------------------------------------------------------
// Goals
// ---------------------------------------------------------------------------

/// POST /api/reports/goals/{goal_id}/sync-to-linked
pub(super) async fn sync_goal_to_linked(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, REPORTS_WRITE)?;
    let mut errors = Errors::default();
    let goal_id = path_int(&mut errors, "goal_id", &raw_id);
    let body = parse_sync_body(&mut errors, &body, "target_goal_ids");
    errors.finish()?;
    let (goal_id, body) = (goal_id.expect("validated"), body.expect("validated"));

    let goal = get_writable_goal(&state.db, goal_id, &user).await?;
    let Some(group) = group_key(goal.link_group_id.as_deref()) else {
        return Err(ApiError::bad_request("Goal is not linked to any group"));
    };
    let mut tx = state.db.begin().await?;
    // Same owner only (rule 12): another owner's goal in the group is never a sibling.
    let siblings: Vec<GoalRow> = sqlx::query_as(&format!(
        "SELECT {GOAL_COLUMNS} FROM reporting.report_goals \
         WHERE link_group_id = $1 AND user_id = $2 AND id <> $3 ORDER BY id FOR UPDATE"
    ))
    .bind(group)
    .bind(goal.user_id)
    .bind(goal.id)
    .fetch_all(&mut *tx)
    .await?;
    let chosen = requested_targets(&siblings, body.target_ids.as_deref(), |g| g.id, "goals")?;
    for target in &chosen {
        get_writable_goal(&state.db, i64::from(target.id), &user).await?;
    }
    let accounts: Vec<Option<i32>> = chosen.iter().map(|g| g.account_id).collect();
    ensure_live_ack(&mut tx, &accounts, body.acknowledge).await?;

    let targets = in_sibling_order(&siblings, &chosen, |g| g.id);
    apply_goal_sync(&mut tx, &goal, &targets, body.scope).await?;
    tx.commit().await?;

    let synced: Vec<i32> = targets.iter().map(|g| g.id).collect();
    // The refreshed source, through the same write-scoped lookup as the request's own.
    let goal = get_writable_goal(&state.db, i64::from(goal.id), &user).await?;
    let links = load_goal_links(
        &state.db,
        goal.user_id,
        std::slice::from_ref(&goal),
        &HashMap::new(),
    )
    .await?;
    let mut out = goal_to_dict(&goal, None, links.get(&goal.id))?;
    out["synced_goal_ids"] = json!(synced);
    Ok(Json(out))
}

/// `sync_linked_goal_update`: definition fields and/or expense items onto each target.
async fn apply_goal_sync(
    conn: &mut PgConnection,
    source: &GoalRow,
    targets: &[&GoalRow],
    scope: Scope,
) -> ApiResult<()> {
    let now = utcnow();
    let source_expenses = source.target_type == "expenses";
    let items_phase = scope.has_items() && source_expenses && !targets.is_empty();
    let source_items = if items_phase {
        source_items_with_groups(conn, source.id, now).await?
    } else {
        Vec::new()
    };
    let source_groups: HashSet<&str> = source_items
        .iter()
        .filter_map(|item| group_key(item.link_group_id.as_deref()))
        .collect();

    for sibling in targets {
        let mut target_value = sibling.target_value;
        if scope.has_definition() {
            target_value = if source_expenses {
                // The sibling is an expenses goal now: its target is derived from its own items
                // (as they stand before the item phase), falling back to the source's when it
                // has none.
                let derived =
                    goal_target_from_items(conn, sibling.id, source.expense_period.as_deref())
                        .await?;
                if derived == 0.0 && source.target_value > 0.0 {
                    source.target_value
                } else {
                    derived
                }
            } else {
                source.target_value
            };
        }
        if items_phase {
            reconcile_items(conn, &source_items, &source_groups, sibling, now).await?;
            // Only an expenses goal has a derived target, and the definition phase has already
            // made the sibling one when it ran.
            let (sibling_type, sibling_period) = if scope.has_definition() {
                (&source.target_type, &source.expense_period)
            } else {
                (&sibling.target_type, &sibling.expense_period)
            };
            if sibling_type == "expenses" {
                target_value =
                    goal_target_from_items(conn, sibling.id, sibling_period.as_deref()).await?;
            }
        }
        if scope.has_definition() {
            write_goal_definition(conn, source, sibling.id, target_value, now).await?;
        } else if target_value != sibling.target_value {
            // Items only: the row is written (and its updated_at bumped) only when the derived
            // target moved, like SQLAlchemy's onupdate.
            sqlx::query(
                "UPDATE reporting.report_goals SET target_value = $2, updated_at = $3 WHERE id = $1",
            )
            .bind(sibling.id)
            .bind(target_value)
            .bind(now)
            .execute(&mut *conn)
            .await?;
        }
    }
    Ok(())
}

/// GOAL_SYNC_FIELDS onto one sibling (`target_value` is the already-derived value).
async fn write_goal_definition(
    conn: &mut PgConnection,
    source: &GoalRow,
    sibling_id: i32,
    target_value: f64,
    now: NaiveDateTime,
) -> ApiResult<()> {
    sqlx::query(
        "UPDATE reporting.report_goals SET name = $2, target_type = $3, target_currency = $4, \
         target_value = $5, target_balance_value = $6, target_profit_value = $7, \
         income_period = $8, lookback_days = $9, time_horizon_months = $10, start_date = $11, \
         target_date = $12, is_active = $13, expense_period = $14, tax_withholding_pct = $15, \
         expense_sort_mode = $16, chart_horizon = $17, show_minimap = $18, \
         minimap_threshold_days = $19, updated_at = $20 WHERE id = $1",
    )
    .bind(sibling_id)
    .bind(&source.name)
    .bind(&source.target_type)
    .bind(&source.target_currency)
    .bind(target_value)
    .bind(source.target_balance_value)
    .bind(source.target_profit_value)
    .bind(&source.income_period)
    .bind(source.lookback_days)
    .bind(source.time_horizon_months)
    .bind(source.start_date)
    .bind(source.target_date)
    .bind(source.is_active)
    .bind(&source.expense_period)
    .bind(source.tax_withholding_pct)
    .bind(&source.expense_sort_mode)
    .bind(&source.chart_horizon)
    .bind(source.show_minimap)
    .bind(source.minimap_threshold_days)
    .bind(now)
    .execute(conn)
    .await?;
    Ok(())
}

/// `_ensure_source_expense_link_groups`: the source goal's items in `(sort_order, id)` order,
/// each given a fresh group when it has none (empty string counts as none).
async fn source_items_with_groups(
    conn: &mut PgConnection,
    source_goal_id: i32,
    now: NaiveDateTime,
) -> ApiResult<Vec<ExpenseRow>> {
    let mut items: Vec<ExpenseRow> = sqlx::query_as(&format!(
        "SELECT {EXPENSE_COLUMNS} FROM reporting.expense_items \
         WHERE goal_id = $1 ORDER BY sort_order, id"
    ))
    .bind(source_goal_id)
    .fetch_all(&mut *conn)
    .await?;
    for item in &mut items {
        if group_key(item.link_group_id.as_deref()).is_some() {
            continue;
        }
        let group = uuid::Uuid::new_v4().simple().to_string();
        sqlx::query(
            "UPDATE reporting.expense_items SET link_group_id = $2, updated_at = $3 WHERE id = $1",
        )
        .bind(item.id)
        .bind(&group)
        .bind(now)
        .execute(&mut *conn)
        .await?;
        item.link_group_id = Some(group);
    }
    Ok(items)
}

/// `sync_linked_goal_items` for one sibling: items matched by link group are updated in place
/// (the saved-so-far balance is never touched), source items the sibling lacks are created with a
/// zero balance, sibling items whose group left the source are deleted, and local-only items (no
/// group) on the sibling stay.
async fn reconcile_items(
    conn: &mut PgConnection,
    source_items: &[ExpenseRow],
    source_groups: &HashSet<&str>,
    sibling: &GoalRow,
    now: NaiveDateTime,
) -> ApiResult<()> {
    let sibling_items: Vec<ExpenseRow> = sqlx::query_as(&format!(
        "SELECT {EXPENSE_COLUMNS} FROM reporting.expense_items WHERE goal_id = $1 ORDER BY id"
    ))
    .bind(sibling.id)
    .fetch_all(&mut *conn)
    .await?;
    // `{i.link_group_id: i for i in items if i.link_group_id}`: a repeated group keeps the last.
    let mut by_group: HashMap<&str, &ExpenseRow> = HashMap::new();
    for item in &sibling_items {
        if let Some(group) = group_key(item.link_group_id.as_deref()) {
            by_group.insert(group, item);
        }
    }
    for item in source_items {
        let group = group_key(item.link_group_id.as_deref()).expect("groups assigned above");
        match by_group.get(group) {
            None => insert_item(conn, sibling, item, group, now).await?,
            Some(existing) => update_item(conn, existing.id, item, now).await?,
        }
    }
    let mut stale: Vec<i32> = by_group
        .iter()
        .filter(|(group, _)| !source_groups.contains(*group))
        .map(|(_, item)| item.id)
        .collect();
    stale.sort_unstable();
    for item_id in stale {
        sqlx::query("DELETE FROM reporting.expense_items WHERE id = $1")
            .bind(item_id)
            .execute(&mut *conn)
            .await?;
    }
    Ok(())
}

async fn insert_item(
    conn: &mut PgConnection,
    sibling: &GoalRow,
    item: &ExpenseRow,
    group: &str,
    now: NaiveDateTime,
) -> ApiResult<()> {
    sqlx::query(
        "INSERT INTO reporting.expense_items (goal_id, user_id, link_group_id, \
         savings_current_balance, category, name, amount, frequency, frequency_n, \
         frequency_anchor, due_day, due_month, login_url, amount_mode, percent_of_income, \
         percent_basis, is_active, sort_order, item_type, savings_target_amount, \
         savings_target_date, savings_is_recurring, savings_recurrence_months, \
         assumed_growth_rate_pct, created_at, updated_at) \
         VALUES ($1, $2, $3, 0.0, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, \
         $18, $19, $20, $21, $22, $23, $24, $24)",
    )
    .bind(sibling.id)
    .bind(sibling.user_id)
    .bind(group)
    .bind(&item.category)
    .bind(&item.name)
    .bind(item.amount)
    .bind(&item.frequency)
    .bind(item.frequency_n)
    .bind(&item.frequency_anchor)
    .bind(item.due_day)
    .bind(item.due_month)
    .bind(&item.login_url)
    .bind(&item.amount_mode)
    .bind(item.percent_of_income)
    .bind(&item.percent_basis)
    .bind(item.is_active)
    .bind(item.sort_order)
    .bind(&item.item_type)
    .bind(item.savings_target_amount)
    .bind(item.savings_target_date)
    .bind(item.savings_is_recurring)
    .bind(item.savings_recurrence_months)
    .bind(item.assumed_growth_rate_pct)
    .bind(now)
    .execute(conn)
    .await?;
    Ok(())
}

/// ITEM_SYNC_FIELDS onto a matched sibling item; written (and `updated_at` bumped) only when a
/// field actually differs, like SQLAlchemy.
async fn update_item(
    conn: &mut PgConnection,
    sibling_item_id: i32,
    item: &ExpenseRow,
    now: NaiveDateTime,
) -> ApiResult<()> {
    sqlx::query(
        "UPDATE reporting.expense_items SET category = $2, name = $3, amount = $4, \
         frequency = $5, frequency_n = $6, frequency_anchor = $7, due_day = $8, due_month = $9, \
         login_url = $10, amount_mode = $11, percent_of_income = $12, percent_basis = $13, \
         is_active = $14, sort_order = $15, item_type = $16, savings_target_amount = $17, \
         savings_target_date = $18, savings_is_recurring = $19, savings_recurrence_months = $20, \
         assumed_growth_rate_pct = $21, updated_at = $22 \
         WHERE id = $1 AND (category IS DISTINCT FROM $2 OR name IS DISTINCT FROM $3 \
         OR amount IS DISTINCT FROM $4 OR frequency IS DISTINCT FROM $5 \
         OR frequency_n IS DISTINCT FROM $6 OR frequency_anchor IS DISTINCT FROM $7 \
         OR due_day IS DISTINCT FROM $8 OR due_month IS DISTINCT FROM $9 \
         OR login_url IS DISTINCT FROM $10 OR amount_mode IS DISTINCT FROM $11 \
         OR percent_of_income IS DISTINCT FROM $12 OR percent_basis IS DISTINCT FROM $13 \
         OR is_active IS DISTINCT FROM $14 OR sort_order IS DISTINCT FROM $15 \
         OR item_type IS DISTINCT FROM $16 OR savings_target_amount IS DISTINCT FROM $17 \
         OR savings_target_date IS DISTINCT FROM $18 OR savings_is_recurring IS DISTINCT FROM $19 \
         OR savings_recurrence_months IS DISTINCT FROM $20 \
         OR assumed_growth_rate_pct IS DISTINCT FROM $21)",
    )
    .bind(sibling_item_id)
    .bind(&item.category)
    .bind(&item.name)
    .bind(item.amount)
    .bind(&item.frequency)
    .bind(item.frequency_n)
    .bind(&item.frequency_anchor)
    .bind(item.due_day)
    .bind(item.due_month)
    .bind(&item.login_url)
    .bind(&item.amount_mode)
    .bind(item.percent_of_income)
    .bind(&item.percent_basis)
    .bind(item.is_active)
    .bind(item.sort_order)
    .bind(&item.item_type)
    .bind(item.savings_target_amount)
    .bind(item.savings_target_date)
    .bind(item.savings_is_recurring)
    .bind(item.savings_recurrence_months)
    .bind(item.assumed_growth_rate_pct)
    .bind(now)
    .execute(conn)
    .await?;
    Ok(())
}

// ---------------------------------------------------------------------------
// Schedules
// ---------------------------------------------------------------------------

/// POST /api/reports/schedules/{schedule_id}/sync-to-linked
pub(super) async fn sync_schedule_to_linked(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, REPORTS_WRITE)?;
    let mut errors = Errors::default();
    let schedule_id = path_int(&mut errors, "schedule_id", &raw_id);
    let body = parse_sync_body(&mut errors, &body, "target_schedule_ids");
    errors.finish()?;
    let (schedule_id, body) = (schedule_id.expect("validated"), body.expect("validated"));

    let (schedule, _) = get_writable_schedule(&state.db, schedule_id, &user).await?;
    let Some(group) = group_key(schedule.link_group_id.as_deref()) else {
        return Err(ApiError::bad_request("Schedule is not linked to any group"));
    };
    let mut tx = state.db.begin().await?;
    // Same owner only (rule 12): another owner's schedule in the group is never a sibling.
    let siblings: Vec<ScheduleRow> = sqlx::query_as(&format!(
        "SELECT {SCHEDULE_COLUMNS} FROM reporting.report_schedules \
         WHERE link_group_id = $1 AND user_id = $2 AND id <> $3 ORDER BY id FOR UPDATE"
    ))
    .bind(group)
    .bind(schedule.user_id)
    .bind(schedule.id)
    .fetch_all(&mut *tx)
    .await?;
    let chosen = requested_targets(&siblings, body.target_ids.as_deref(), |s| s.id, "schedules")?;
    for target in &chosen {
        get_writable_schedule(&state.db, i64::from(target.id), &user).await?;
    }
    let accounts: Vec<Option<i32>> = chosen.iter().map(|s| s.account_id).collect();
    ensure_live_ack(&mut tx, &accounts, body.acknowledge).await?;

    let targets = in_sibling_order(&siblings, &chosen, |s| s.id);
    apply_schedule_sync(&mut tx, &schedule, &targets, body.scope).await?;
    tx.commit().await?;

    let synced: Vec<i32> = targets.iter().map(|s| s.id).collect();
    // The refreshed source, through the same write-scoped lookup as the request's own.
    let (schedule, _) = get_writable_schedule(&state.db, i64::from(schedule.id), &user).await?;
    let links =
        load_schedule_links(&state.db, schedule.user_id, std::slice::from_ref(&schedule)).await?;
    let goal_ids = schedule_goal_ids(&state.db, schedule.id).await?;
    let mut out = schedule_to_dict(&schedule, goal_ids, links.get(&schedule.id));
    out["synced_schedule_ids"] = json!(synced);
    Ok(Json(out))
}

/// `sync_linked_schedule_update`: definition (+ recipients, recomputed `next_run_at`) and/or the
/// goal links of each target.
async fn apply_schedule_sync(
    conn: &mut PgConnection,
    source: &ScheduleRow,
    targets: &[&ScheduleRow],
    scope: Scope,
) -> ApiResult<()> {
    let now = utcnow();
    let source_groups = if scope.has_items() {
        goal_groups_linked_to(conn, source.id).await?
    } else {
        BTreeSet::new()
    };
    for sibling in targets {
        if scope.has_definition() {
            // Run state is never copied: last_run_at stays, next_run_at is derived from the
            // copied definition.
            let next_run = next_run_flexible(
                source.schedule_type.as_deref(),
                source.schedule_days.as_deref(),
                source.quarter_start_month,
                utcnow(),
            )?;
            write_schedule_definition(conn, source, sibling, next_run, now).await?;
        }
        if !scope.has_items() {
            continue;
        }
        // A sibling without an account has no account's goals to link.
        let Some(account_id) = sibling.account_id else {
            continue;
        };
        sync_goal_links(conn, sibling, account_id, &source_groups).await?;
    }
    Ok(())
}

/// SCHEDULE_SYNC_FIELDS + recipients onto one sibling.
async fn write_schedule_definition(
    conn: &mut PgConnection,
    source: &ScheduleRow,
    sibling: &ScheduleRow,
    next_run: NaiveDateTime,
    now: NaiveDateTime,
) -> ApiResult<()> {
    sqlx::query(
        "UPDATE reporting.report_schedules SET name = $2, periodicity = $3, schedule_type = $4, \
         schedule_days = $5, quarter_start_month = $6, period_window = $7, lookback_value = $8, \
         lookback_unit = $9, force_standard_days = $10, show_expense_lookahead = $11, \
         is_enabled = $12, ai_provider = $13, ai_provider_fallback = $14, \
         generate_ai_summary = $15, chart_horizon = $16, chart_lookahead_multiplier = $17, \
         show_minimap = $18, retention_count = $19, retention_days = $20, recipients = $21, \
         next_run_at = $22, updated_at = $23 WHERE id = $1",
    )
    .bind(sibling.id)
    .bind(&source.name)
    .bind(&source.periodicity)
    .bind(&source.schedule_type)
    .bind(&source.schedule_days)
    .bind(source.quarter_start_month)
    .bind(&source.period_window)
    .bind(source.lookback_value)
    .bind(&source.lookback_unit)
    .bind(&source.force_standard_days)
    .bind(source.show_expense_lookahead)
    .bind(source.is_enabled)
    .bind(&source.ai_provider)
    .bind(source.ai_provider_fallback)
    .bind(source.generate_ai_summary)
    .bind(&source.chart_horizon)
    .bind(source.chart_lookahead_multiplier)
    .bind(source.show_minimap)
    .bind(source.retention_count)
    .bind(source.retention_days)
    .bind(python_json_write(&source.recipients, &sibling.recipients))
    .bind(next_run)
    .bind(now)
    .execute(conn)
    .await?;
    Ok(())
}

/// `_schedule_goal_link_groups`: the link groups of the goals a schedule is linked to (goals
/// without a group, or with an empty one, do not map across accounts).
async fn goal_groups_linked_to(
    conn: &mut PgConnection,
    schedule_id: i32,
) -> ApiResult<BTreeSet<String>> {
    let groups: Vec<(String,)> = sqlx::query_as(
        "SELECT DISTINCT g.link_group_id FROM reporting.report_schedule_goals l \
         JOIN reporting.report_goals g ON g.id = l.goal_id \
         WHERE l.schedule_id = $1 AND g.link_group_id IS NOT NULL AND g.link_group_id <> ''",
    )
    .bind(schedule_id)
    .fetch_all(conn)
    .await?;
    Ok(groups.into_iter().map(|(group,)| group).collect())
}

/// Goal links of one sibling: drop links to goals of groups the source no longer links, then link
/// the sibling account's own goals (same owner) of every group the source links. Links to goals
/// without a group, and to goals of other groups on other accounts, are never touched.
async fn sync_goal_links(
    conn: &mut PgConnection,
    sibling: &ScheduleRow,
    account_id: i32,
    source_groups: &BTreeSet<String>,
) -> ApiResult<()> {
    let sibling_groups = goal_groups_linked_to(conn, sibling.id).await?;
    let removed: Vec<&str> = sibling_groups
        .difference(source_groups)
        .map(String::as_str)
        .collect();
    if !removed.is_empty() {
        let goal_ids: Vec<(i32,)> = sqlx::query_as(
            "SELECT id FROM reporting.report_goals \
             WHERE user_id = $1 AND account_id = $2 AND link_group_id = ANY($3)",
        )
        .bind(sibling.user_id)
        .bind(account_id)
        .bind(&removed)
        .fetch_all(&mut *conn)
        .await?;
        if !goal_ids.is_empty() {
            let goal_ids: Vec<i32> = goal_ids.into_iter().map(|(id,)| id).collect();
            sqlx::query(
                "DELETE FROM reporting.report_schedule_goals \
                 WHERE schedule_id = $1 AND goal_id = ANY($2)",
            )
            .bind(sibling.id)
            .bind(&goal_ids)
            .execute(&mut *conn)
            .await?;
        }
    }
    if source_groups.is_empty() {
        return Ok(());
    }
    let groups: Vec<&str> = source_groups.iter().map(String::as_str).collect();
    let goal_ids: Vec<(i32,)> = sqlx::query_as(
        "SELECT id FROM reporting.report_goals \
         WHERE user_id = $1 AND account_id = $2 AND link_group_id = ANY($3) ORDER BY id",
    )
    .bind(sibling.user_id)
    .bind(account_id)
    .bind(&groups)
    .fetch_all(&mut *conn)
    .await?;
    let existing: Vec<(i32,)> = sqlx::query_as(
        "SELECT goal_id FROM reporting.report_schedule_goals WHERE schedule_id = $1",
    )
    .bind(sibling.id)
    .fetch_all(&mut *conn)
    .await?;
    let existing: HashSet<i32> = existing.into_iter().map(|(id,)| id).collect();
    for (goal_id,) in goal_ids {
        if existing.contains(&goal_id) {
            continue;
        }
        sqlx::query(
            "INSERT INTO reporting.report_schedule_goals (schedule_id, goal_id) VALUES ($1, $2)",
        )
        .bind(sibling.id)
        .bind(goal_id)
        .execute(&mut *conn)
        .await?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn python_none_json_rules() {
        let obj = Some(json!({"a": 1}));
        assert_eq!(python_json_write(&obj, &None), obj);
        // None over a value is JSON null, not SQL NULL.
        assert_eq!(python_json_write(&None, &obj), Some(Value::Null));
        assert_eq!(
            python_json_write(&Some(Value::Null), &obj),
            Some(Value::Null)
        );
        // None over None leaves the stored representation alone.
        assert_eq!(python_json_write(&None, &None), None);
        assert_eq!(
            python_json_write(&None, &Some(Value::Null)),
            Some(Value::Null)
        );
    }

    #[test]
    fn requested_targets_dedupes_keeps_request_order_and_names_unknown_ids() {
        let siblings = [2, 3, 5];
        let chosen = requested_targets(&siblings, Some(&[5, 2, 5][..]), |s| *s, "goals").unwrap();
        assert_eq!(chosen, vec![&5, &2]);
        let all = requested_targets(&siblings, None, |s| *s, "goals").unwrap();
        assert_eq!(all, vec![&2, &3, &5]);
        assert!(
            requested_targets(&siblings, Some(&[][..]), |s| *s, "goals")
                .unwrap()
                .is_empty()
        );
        let err =
            requested_targets(&siblings, Some(&[9, 2, 8, 9][..]), |s| *s, "schedules").unwrap_err();
        assert_eq!(
            err.detail,
            json!("Target schedules not in this link group: [9, 8]")
        );
    }

    #[test]
    fn in_sibling_order_follows_the_sibling_list_not_the_request() {
        let siblings = [2, 3, 5];
        let chosen = requested_targets(&siblings, Some(&[5, 2][..]), |s| *s, "goals").unwrap();
        assert_eq!(in_sibling_order(&siblings, &chosen, |s| *s), vec![&2, &5]);
    }

    #[test]
    fn body_scope_accepts_only_the_three_literals() {
        let parse = |value: Value| {
            let mut errors = Errors::default();
            let obj = json!({"scope": value}).as_object().cloned().unwrap();
            (body_scope(&mut errors, &obj), errors.items)
        };
        assert_eq!(parse(json!("items")).0, Some(Scope::Items));
        for bad in [json!("bogus"), json!(5), Value::Null, json!(true)] {
            let (scope, errors) = parse(bad.clone());
            assert!(scope.is_none());
            assert_eq!(errors[0]["type"], "literal_error");
            assert_eq!(errors[0]["loc"], json!(["body", "scope"]));
            assert_eq!(errors[0]["input"], bad);
        }
        let mut errors = Errors::default();
        assert_eq!(body_scope(&mut errors, &Map::new()), Some(Scope::All));
        assert!(errors.items.is_empty());
    }
}
