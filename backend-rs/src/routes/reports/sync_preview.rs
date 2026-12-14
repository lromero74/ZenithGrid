//! Read-only linked-sync previews (goals and schedules) plus the diff helpers
//! the bot preview shares. Mirrors `goal_sync_diff` / `schedule_sync_diff` /
//! `json_safe` in report_link_service.py: the compared field lists are the
//! same ones sync copies, and nothing here writes.

use std::collections::{BTreeMap, HashMap};

use axum::Json;
use axum::extract::{Path, RawQuery, State};
use serde_json::{Map, Value, json};
use sqlx::PgPool;

use super::schedule_links::recipient_keys;
use super::{
    EXPENSE_COLUMNS, ExpenseRow, GOAL_COLUMNS, GoalRow, ScheduleRow, fetch_schedule,
    get_accessible_goal, group_key,
};
use crate::AppState;
use crate::access::accessible_account_ids;
use crate::auth::CurrentUser;
use crate::error::{ApiError, ApiResult};
use crate::params::{Params, i32col};
use crate::pytime::isoformat;

/// Synced fields in order, as (name, JSON-safe value) pairs.
pub(crate) type Fields = Vec<(&'static str, Value)>;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Scope {
    All,
    Definition,
    Items,
}

impl Scope {
    /// The `Literal["all", "definition", "items"]` values.
    pub(crate) fn parse(raw: &str) -> Option<Scope> {
        match raw {
            "all" => Some(Scope::All),
            "definition" => Some(Scope::Definition),
            "items" => Some(Scope::Items),
            _ => None,
        }
    }
    pub(crate) fn has_definition(self) -> bool {
        matches!(self, Scope::All | Scope::Definition)
    }
    pub(crate) fn has_items(self) -> bool {
        matches!(self, Scope::All | Scope::Items)
    }
}

/// The pydantic `literal_error` for a bad `scope`, located under `loc_root` ("query" / "body").
pub(crate) fn scope_literal_error(loc_root: &str, input: Value) -> Value {
    json!({
        "type": "literal_error", "loc": [loc_root, "scope"],
        "msg": "Input should be 'all', 'definition' or 'items'",
        "input": input,
        "ctx": {"expected": "'all', 'definition' or 'items'"},
    })
}

/// Finish query validation the way FastAPI does for
/// `scope: Literal["all", "definition", "items"] = "all"`: errors from the
/// path and earlier query params come first, the scope error last.
pub(crate) fn finish_with_scope(p: Params, raw_scope: Option<String>) -> ApiResult<Scope> {
    let scope = match raw_scope.as_deref() {
        None => Some(Scope::All),
        Some(raw) => Scope::parse(raw),
    };
    let bad = raw_scope.filter(|_| scope.is_none());
    let scope_error = bad.map(|raw| scope_literal_error("query", json!(raw)));
    match (p.finish(), scope_error) {
        (Ok(()), None) => Ok(scope.expect("valid scope")),
        (Ok(()), Some(err)) => Err(ApiError {
            status: axum::http::StatusCode::UNPROCESSABLE_ENTITY,
            detail: Value::Array(vec![err]),
            bearer_challenge: false,
            retry_after: None,
        }),
        (Err(mut e), err) => {
            if let (Value::Array(items), Some(err)) = (&mut e.detail, err) {
                items.push(err);
            }
            Err(e)
        }
    }
}

/// Python `==` over JSON-shaped values: ints and floats compare numerically,
/// bools are the ints they subclass, and dict key order is irrelevant
/// (`1 == 1.0`, `True == 1`, `{"a":1,"b":2} == {"b":2,"a":1}`).
pub(crate) fn py_eq(a: &Value, b: &Value) -> bool {
    match (a, b) {
        (Value::Bool(flag), Value::Number(_)) => py_eq(&json!(i64::from(*flag)), b),
        (Value::Number(_), Value::Bool(flag)) => py_eq(a, &json!(i64::from(*flag))),
        (Value::Number(x), Value::Number(y)) => match (x.as_i64(), y.as_i64()) {
            (Some(i), Some(j)) => i == j,
            _ => x.as_f64() == y.as_f64(),
        },
        (Value::Array(x), Value::Array(y)) => {
            x.len() == y.len() && x.iter().zip(y).all(|(l, r)| py_eq(l, r))
        }
        (Value::Object(x), Value::Object(y)) => {
            x.len() == y.len()
                && x.iter()
                    .all(|(k, v)| y.get(k).is_some_and(|other| py_eq(v, other)))
        }
        _ => a == b,
    }
}

/// `{"field", "source", "target"}` entries for every differing field.
pub(crate) fn field_diffs(source: &Fields, sibling: &Fields, skip: &[&str]) -> Vec<Value> {
    source
        .iter()
        .zip(sibling)
        .filter(|((name, _), _)| !skip.contains(name))
        .filter(|((_, new), (_, old))| !py_eq(old, new))
        .map(|((name, new), (_, old))| json!({"field": name, "source": new, "target": old}))
        .collect()
}

/// `account_display_name`: stored name, else `Account <id>` (`None` for NULL).
pub(crate) async fn sibling_account_names(
    db: &PgPool,
    account_ids: &[Option<i32>],
) -> ApiResult<HashMap<i32, Option<String>>> {
    let ids: Vec<i32> = account_ids.iter().flatten().copied().collect();
    if ids.is_empty() {
        return Ok(HashMap::new());
    }
    let rows: Vec<(i32, Option<String>)> =
        sqlx::query_as("SELECT id, name FROM trading.accounts WHERE id = ANY($1)")
            .bind(&ids)
            .fetch_all(db)
            .await?;
    Ok(rows.into_iter().collect())
}

pub(crate) fn account_display_name(
    account_id: Option<i32>,
    names: &HashMap<i32, Option<String>>,
) -> Value {
    match account_id.and_then(|id| names.get(&id)) {
        Some(name) => json!(name),
        None => json!(format!(
            "Account {}",
            account_id.map_or_else(|| "None".to_string(), |id| id.to_string())
        )),
    }
}

fn goal_fields(g: &GoalRow) -> Fields {
    vec![
        ("name", json!(g.name)),
        ("target_type", json!(g.target_type)),
        ("target_currency", json!(g.target_currency)),
        ("target_value", json!(g.target_value)),
        ("target_balance_value", json!(g.target_balance_value)),
        ("target_profit_value", json!(g.target_profit_value)),
        ("income_period", json!(g.income_period)),
        ("lookback_days", json!(g.lookback_days)),
        ("time_horizon_months", json!(g.time_horizon_months)),
        ("start_date", json!(isoformat(&g.start_date))),
        ("target_date", json!(isoformat(&g.target_date))),
        ("is_active", json!(g.is_active)),
        ("expense_period", json!(g.expense_period)),
        ("tax_withholding_pct", json!(g.tax_withholding_pct)),
        ("expense_sort_mode", json!(g.expense_sort_mode)),
        ("chart_horizon", json!(g.chart_horizon)),
        ("show_minimap", json!(g.show_minimap)),
        ("minimap_threshold_days", json!(g.minimap_threshold_days)),
    ]
}

// ITEM_SYNC_FIELDS in report_link_service.py (never the saved-so-far balance).
fn item_fields(i: &ExpenseRow) -> Fields {
    vec![
        ("category", json!(i.category)),
        ("name", json!(i.name)),
        ("amount", json!(i.amount)),
        ("frequency", json!(i.frequency)),
        ("frequency_n", json!(i.frequency_n)),
        ("frequency_anchor", json!(i.frequency_anchor)),
        ("due_day", json!(i.due_day)),
        ("due_month", json!(i.due_month)),
        ("login_url", json!(i.login_url)),
        ("amount_mode", json!(i.amount_mode)),
        ("percent_of_income", json!(i.percent_of_income)),
        ("percent_basis", json!(i.percent_basis)),
        ("is_active", json!(i.is_active)),
        ("sort_order", json!(i.sort_order)),
        ("item_type", json!(i.item_type)),
        ("savings_target_amount", json!(i.savings_target_amount)),
        (
            "savings_target_date",
            json!(
                i.savings_target_date
                    .map(|d| d.format("%Y-%m-%d").to_string())
            ),
        ),
        ("savings_is_recurring", json!(i.savings_is_recurring)),
        (
            "savings_recurrence_months",
            json!(i.savings_recurrence_months),
        ),
        ("assumed_growth_rate_pct", json!(i.assumed_growth_rate_pct)),
    ]
}

fn item_preview(i: &ExpenseRow) -> Value {
    Value::Object(
        item_fields(i)
            .into_iter()
            .map(|(k, v)| (k.to_string(), v))
            .collect(),
    )
}

/// `{i.link_group_id: i for i in items if i.link_group_id}`: a duplicate
/// group keeps its first position but the last item.
fn items_by_group(items: &[ExpenseRow]) -> Vec<(&str, &ExpenseRow)> {
    let mut out: Vec<(&str, &ExpenseRow)> = Vec::new();
    for item in items {
        if let Some(group) = group_key(item.link_group_id.as_deref()) {
            match out.iter_mut().find(|(g, _)| *g == group) {
                Some(slot) => slot.1 = item,
                None => out.push((group, item)),
            }
        }
    }
    out
}

fn goal_sync_diff(
    source: &GoalRow,
    source_items: &[ExpenseRow],
    sibling: &GoalRow,
    sibling_items: &[ExpenseRow],
    scope: Scope,
    account_name: Value,
) -> Value {
    let mut diffs = Vec::new();
    let (mut added, mut removed, mut changed) = (Vec::new(), Vec::new(), Vec::new());
    if scope.has_definition() {
        // Expenses goals recompute target_value; it is not a user setting.
        let skip: &[&str] = if source.target_type == "expenses" && sibling.target_type == "expenses"
        {
            &["target_value"]
        } else {
            &[]
        };
        diffs = field_diffs(&goal_fields(source), &goal_fields(sibling), skip);
    }
    if scope.has_items() {
        let src = items_by_group(source_items);
        let sib = items_by_group(sibling_items);
        for (group, item) in &src {
            if !sib.iter().any(|(g, _)| g == group) {
                added.push(item_preview(item));
            }
        }
        for item in source_items {
            if group_key(item.link_group_id.as_deref()).is_none() {
                added.push(item_preview(item));
            }
        }
        for (group, item) in &sib {
            if !src.iter().any(|(g, _)| g == group) {
                removed.push(item_preview(item));
            }
        }
        for (group, src_item) in &src {
            if let Some((_, sib_item)) = sib.iter().find(|(g, _)| g == group) {
                let names: Vec<&str> = item_fields(src_item)
                    .iter()
                    .zip(item_fields(sib_item))
                    .filter(|((_, a), (_, b))| !py_eq(a, b))
                    .map(|((name, _), _)| *name)
                    .collect();
                if !names.is_empty() {
                    changed.push(json!({"name": src_item.name, "changed_fields": names}));
                }
            }
        }
    }
    let in_sync = diffs.is_empty() && added.is_empty() && removed.is_empty() && changed.is_empty();
    json!({
        "in_sync": in_sync,
        "field_diffs": diffs,
        "added_items": added,
        "removed_items": removed,
        "changed_items": changed,
        "sibling_account_id": sibling.account_id,
        "sibling_account_name": account_name,
    })
}

/// GET /api/reports/goals/{goal_id}/sync-preview (goal_sync_preview).
pub(super) async fn goal_sync_preview(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_goal_id): Path<String>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let goal_id = p.path_int("goal_id", &raw_goal_id);
    let target = p.query_opt_int("target_goal_id");
    let raw_scope = p.query_opt_str("scope");
    let scope = finish_with_scope(p, raw_scope)?;
    let goal_id = goal_id.expect("validated");

    let source = get_accessible_goal(&state.db, goal_id, user.user.id).await?;
    let Some(group) = group_key(source.link_group_id.as_deref()) else {
        return Err(ApiError::bad_request("Goal is not linked to any group"));
    };
    // Same owner as the (already readable) source, so the read predicate
    // Python re-applies to siblings holds for every row returned here.
    let mut siblings: Vec<GoalRow> = sqlx::query_as(&format!(
        "SELECT {GOAL_COLUMNS} FROM reporting.report_goals \
         WHERE link_group_id = $1 AND user_id = $2 AND id <> $3 ORDER BY id"
    ))
    .bind(group)
    .bind(source.user_id)
    .bind(source.id)
    .fetch_all(&state.db)
    .await?;
    if let Some(target) = target {
        siblings.retain(|s| i64::from(s.id) == target);
        if siblings.is_empty() {
            return Err(ApiError::not_found(
                "Target goal not found in this link group",
            ));
        }
    }
    let mut ids: Vec<i32> = siblings.iter().map(|s| s.id).collect();
    ids.push(source.id);
    let rows: Vec<ExpenseRow> = sqlx::query_as(&format!(
        "SELECT {EXPENSE_COLUMNS} FROM reporting.expense_items \
         WHERE goal_id = ANY($1) ORDER BY id"
    ))
    .bind(&ids)
    .fetch_all(&state.db)
    .await?;
    let mut by_goal: HashMap<i32, Vec<ExpenseRow>> = HashMap::new();
    for row in rows {
        by_goal.entry(row.goal_id).or_default().push(row);
    }
    let none: Vec<ExpenseRow> = Vec::new();
    let names = sibling_account_names(
        &state.db,
        &siblings.iter().map(|s| s.account_id).collect::<Vec<_>>(),
    )
    .await?;
    let source_items = by_goal.get(&source.id).unwrap_or(&none);
    let mut out = Map::new();
    for s in &siblings {
        out.insert(
            s.id.to_string(),
            goal_sync_diff(
                &source,
                source_items,
                s,
                by_goal.get(&s.id).unwrap_or(&none),
                scope,
                account_display_name(s.account_id, &names),
            ),
        );
    }
    Ok(Json(Value::Object(out)))
}

// SCHEDULE_SYNC_FIELDS in report_link_service.py.
fn schedule_fields(s: &ScheduleRow) -> Fields {
    vec![
        ("name", json!(s.name)),
        ("periodicity", json!(s.periodicity)),
        ("schedule_type", json!(s.schedule_type)),
        ("schedule_days", json!(s.schedule_days)),
        ("quarter_start_month", json!(s.quarter_start_month)),
        ("period_window", json!(s.period_window)),
        ("lookback_value", json!(s.lookback_value)),
        ("lookback_unit", json!(s.lookback_unit)),
        ("force_standard_days", json!(s.force_standard_days)),
        ("show_expense_lookahead", json!(s.show_expense_lookahead)),
        ("is_enabled", json!(s.is_enabled)),
        ("ai_provider", json!(s.ai_provider)),
        ("ai_provider_fallback", json!(s.ai_provider_fallback)),
        ("generate_ai_summary", json!(s.generate_ai_summary)),
        ("chart_horizon", json!(s.chart_horizon)),
        (
            "chart_lookahead_multiplier",
            json!(s.chart_lookahead_multiplier),
        ),
        ("show_minimap", json!(s.show_minimap)),
        ("retention_count", json!(s.retention_count)),
        ("retention_days", json!(s.retention_days)),
    ]
}

/// Sorted multiset difference `a - b` (Counter subtraction, `.elements()`).
fn multiset_minus(a: &[String], b: &[String]) -> Vec<String> {
    let mut counts: BTreeMap<&str, i64> = BTreeMap::new();
    for name in b {
        *counts.entry(name).or_default() += 1;
    }
    let mut out = Vec::new();
    for name in a {
        match counts.get_mut(name.as_str()) {
            Some(n) if *n > 0 => *n -= 1,
            _ => out.push(name.clone()),
        }
    }
    out.sort();
    out
}

fn schedule_sync_diff(
    source: &ScheduleRow,
    sibling: &ScheduleRow,
    source_keys: &[(String, String)],
    sibling_keys: &[(String, String)],
    scope: Scope,
    account_name: Value,
) -> Value {
    let mut diffs = Vec::new();
    let (mut added, mut removed) = (Vec::new(), Vec::new());
    if scope.has_definition() {
        diffs = field_diffs(&schedule_fields(source), &schedule_fields(sibling), &[]);
        let src = recipient_keys(source.recipients.as_ref());
        let sib = recipient_keys(sibling.recipients.as_ref());
        if src != sib {
            let listed = |keys: &[(String, String)]| -> Vec<Value> {
                keys.iter().map(|(a, b)| json!([a, b])).collect()
            };
            diffs.push(json!({
                "field": "recipients", "source": listed(&src), "target": listed(&sib),
            }));
        }
    }
    let links_match = if scope.has_items() {
        let src: Vec<String> = source_keys.iter().map(|(_, n)| n.clone()).collect();
        let sib: Vec<String> = sibling_keys.iter().map(|(_, n)| n.clone()).collect();
        added = multiset_minus(&src, &sib);
        removed = multiset_minus(&sib, &src);
        let (mut a, mut b) = (source_keys.to_vec(), sibling_keys.to_vec());
        a.sort();
        b.sort();
        a == b
    } else {
        true
    };
    let in_sync = links_match && diffs.is_empty() && added.is_empty() && removed.is_empty();
    json!({
        "in_sync": in_sync,
        "field_diffs": diffs,
        "added_goal_links": added,
        "removed_goal_links": removed,
        "sibling_account_id": sibling.account_id,
        "sibling_account_name": account_name,
    })
}

/// GET /api/reports/schedules/{schedule_id}/sync-preview (schedule_sync_preview).
pub(super) async fn schedule_sync_preview(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_schedule_id): Path<String>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let schedule_id = p.path_int("schedule_id", &raw_schedule_id);
    let target = p.query_opt_int("target_schedule_id");
    let raw_scope = p.query_opt_str("scope");
    let scope = finish_with_scope(p, raw_scope)?;
    let schedule_id = schedule_id.expect("validated");

    let source = fetch_schedule(&state.db, i32col(schedule_id)?)
        .await?
        .ok_or_else(|| ApiError::not_found("Schedule not found"))?;
    let readable = accessible_account_ids(&state.db, user.user.id).await?;
    if source.user_id != user.user.id
        && !source
            .account_id
            .is_some_and(|account| readable.contains(&account))
    {
        return Err(ApiError::not_found("Schedule not found"));
    }
    let Some(group) = group_key(source.link_group_id.as_deref()) else {
        return Err(ApiError::bad_request("Schedule is not linked to any group"));
    };
    let mut siblings: Vec<ScheduleRow> = sqlx::query_as(&format!(
        "SELECT {} FROM reporting.report_schedules \
         WHERE link_group_id = $1 AND user_id = $2 AND id <> $3 \
         AND (user_id = $4 OR account_id = ANY($5)) ORDER BY id",
        super::SCHEDULE_COLUMNS
    ))
    .bind(group)
    .bind(source.user_id)
    .bind(source.id)
    .bind(user.user.id)
    .bind(&readable)
    .fetch_all(&state.db)
    .await?;
    if let Some(target) = target {
        siblings.retain(|s| i64::from(s.id) == target);
        if siblings.is_empty() {
            return Err(ApiError::not_found(
                "Target schedule not found in this link group",
            ));
        }
    }
    let mut ids: Vec<i32> = siblings.iter().map(|s| s.id).collect();
    ids.push(source.id);
    // Grouped goal links only: sync maps goals across accounts by group id.
    let links: Vec<(i32, Option<String>, Option<String>)> = sqlx::query_as(
        "SELECT l.schedule_id, g.link_group_id, g.name \
         FROM reporting.report_schedule_goals l \
         JOIN reporting.report_goals g ON g.id = l.goal_id \
         WHERE l.schedule_id = ANY($1)",
    )
    .bind(&ids)
    .fetch_all(&state.db)
    .await?;
    let mut keys: HashMap<i32, Vec<(String, String)>> = HashMap::new();
    for (schedule, grp, name) in links {
        if let Some(grp) = grp.filter(|g| !g.is_empty()) {
            keys.entry(schedule)
                .or_default()
                .push((grp, name.unwrap_or_default()));
        }
    }
    let names = sibling_account_names(
        &state.db,
        &siblings.iter().map(|s| s.account_id).collect::<Vec<_>>(),
    )
    .await?;
    let none: Vec<(String, String)> = Vec::new();
    let source_keys = keys.get(&source.id).unwrap_or(&none);
    let mut out = Map::new();
    for s in &siblings {
        out.insert(
            s.id.to_string(),
            schedule_sync_diff(
                &source,
                s,
                source_keys,
                keys.get(&s.id).unwrap_or(&none),
                scope,
                account_display_name(s.account_id, &names),
            ),
        );
    }
    Ok(Json(Value::Object(out)))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn py_eq_matches_python_equality() {
        assert!(py_eq(&json!(1), &json!(1.0)));
        assert!(py_eq(
            &json!({"a": 1, "b": [2]}),
            &json!({"b": [2.0], "a": 1})
        ));
        assert!(!py_eq(&json!({"a": 1}), &json!({"a": 1, "b": 2})));
        assert!(!py_eq(&json!(null), &json!(0)));
    }

    #[test]
    fn py_eq_treats_bools_as_the_ints_they_are_in_python() {
        // Python: True == 1, False == 0, True == 1.0 (bool subclasses int).
        for (flag, number) in [
            (true, json!(1)),
            (true, json!(1.0)),
            (false, json!(0)),
            (false, json!(0.0)),
        ] {
            assert!(py_eq(&json!(flag), &number), "{flag} == {number}");
            assert!(py_eq(&number, &json!(flag)), "{number} == {flag}");
        }
        assert!(!py_eq(&json!(true), &json!(2)));
        assert!(!py_eq(&json!(false), &json!(1)));
        assert!(!py_eq(&json!(true), &json!(0.5)));
        assert!(!py_eq(&json!(true), &json!("1")));
        assert!(!py_eq(&json!(false), &json!(null)));
        assert!(!py_eq(&json!(true), &json!(false)));
        // The same equality inside containers.
        assert!(py_eq(&json!([true, {"a": 0}]), &json!([1, {"a": false}])));
        assert!(!py_eq(&json!([true]), &json!([2])));
    }

    #[test]
    fn multiset_minus_is_counter_subtraction() {
        let a = vec!["b".to_string(), "a".to_string(), "a".to_string()];
        let b = vec!["a".to_string(), "c".to_string()];
        assert_eq!(multiset_minus(&a, &b), vec!["a", "b"]);
        assert_eq!(multiset_minus(&b, &a), vec!["c"]);
        assert!(multiset_minus(&a, &a).is_empty());
    }

    #[test]
    fn field_diffs_skips_and_orders() {
        let src: Fields = vec![("x", json!(1)), ("y", json!(2))];
        let sib: Fields = vec![("x", json!(9)), ("y", json!(3))];
        let all = field_diffs(&src, &sib, &[]);
        assert_eq!(all.len(), 2);
        assert_eq!(all[0]["field"], "x");
        assert_eq!(field_diffs(&src, &sib, &["x"]).len(), 1);
    }

    #[test]
    fn display_name_falls_back_like_python() {
        let names = HashMap::from([(1, Some("Main".to_string()))]);
        assert_eq!(account_display_name(Some(1), &names), json!("Main"));
        assert_eq!(account_display_name(Some(2), &names), json!("Account 2"));
        assert_eq!(account_display_name(None, &names), json!("Account None"));
    }
}
