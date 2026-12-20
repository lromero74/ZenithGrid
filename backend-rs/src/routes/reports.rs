//! Port of `app/routers/reports_crud_router.py` (goals/schedules/reports CRUD,
//! history, bulk-delete, PDF download, AI providers) and the expense/trend
//! endpoints of `app/routers/reports_generation_router.py`.
//!
//! NOT ported: `POST /api/reports/preview` — it runs the full synchronous
//! generation pipeline (market-data gathering over positions/snapshots, goal
//! progress rollups, HTML render, fpdf2 PDF, AI summary, email). That is a
//! multi-thousand-line pipeline, deferred the same way automation's
//! `POST /rules/{rule_id}/test` (live exchange client) and blacklist's
//! `POST /ai-review` (external AI) stay python-only. Unregistered paths fall
//! through to the `x-zenith-unrouted` fallback so the ledger keeps them
//! python-side.
//!
//! `POST /api/reports/generate` IS ported: its immediate response is just the
//! `pending` report row (the heavy work runs in a fire-and-forget asyncio
//! task that cannot affect a differential snapshot taken right after the
//! response). The async completion worker itself has no Rust equivalent yet —
//! a generated row stays `pending` on the Rust side until the Python worker
//! path exists there too.
//!
//! Account scoping (HARD RULE): every balance/position/budget aggregate is
//! filtered by `account_id`; goal/schedule/report reads resolve the account
//! owner's `user_id` exactly like `_resolve_report_user_id`; cache keys are
//! not used here at all. No secrets are logged. No bots are started.

use std::collections::HashMap;

use axum::body::Bytes;
use axum::extract::{Path, RawQuery, State};
use axum::http::{HeaderValue, StatusCode};
use axum::response::Response;
use axum::routing::{get, post, put};
use axum::{Json, Router};
use chrono::{Datelike, NaiveDate, NaiveDateTime};
use serde_json::{Map, Value, json};

use crate::AppState;
use crate::access::{accessible_account_ids, manager_account_ids};
use crate::auth::{CurrentUser, require_permission};
use crate::error::{ApiError, ApiResult};
use crate::jbody::{self, Errors};
use crate::params::i32col;
use crate::pyfmt::py_round;
use crate::pytime::{isoformat, local_today, opt_iso, utcnow};

mod goal_links;
mod schedule_links;
pub(crate) mod sync_preview;
pub(crate) mod sync_to_linked;
pub(crate) mod unlink;

use goal_links::load_goal_links;
use schedule_links::load_schedule_links;

pub const REPORTS_WRITE: &str = "reports:write";
pub const REPORTS_DELETE: &str = "reports:delete";

pub fn router() -> Router<AppState> {
    Router::new()
        .route("/api/reports/ai-providers", get(get_ai_providers))
        .route(
            "/api/reports/expense-categories",
            get(get_expense_categories),
        )
        .route("/api/reports/goals", get(list_goals).post(create_goal))
        .route(
            "/api/reports/goals/{goal_id}",
            put(update_goal).delete(delete_goal),
        )
        .route(
            "/api/reports/goals/{goal_id}/expenses",
            get(list_expense_items).post(create_expense_item),
        )
        .route(
            "/api/reports/goals/{goal_id}/expenses/reorder",
            put(reorder_expense_items),
        )
        .route(
            "/api/reports/goals/{goal_id}/expenses/{item_id}",
            put(update_expense_item).delete(delete_expense_item),
        )
        .route(
            "/api/reports/goals/{goal_id}/sync-preview",
            get(sync_preview::goal_sync_preview),
        )
        .route(
            "/api/reports/goals/{goal_id}/sync-to-linked",
            post(sync_to_linked::sync_goal_to_linked),
        )
        .route("/api/reports/goals/{goal_id}/trend", get(get_goal_trend))
        .route(
            "/api/reports/goals/{goal_id}/unlink",
            post(unlink::unlink_goal),
        )
        .route(
            "/api/reports/schedules",
            get(list_schedules).post(create_schedule),
        )
        .route(
            "/api/reports/schedules/{schedule_id}",
            put(update_schedule).delete(delete_schedule),
        )
        .route(
            "/api/reports/schedules/{schedule_id}/sync-preview",
            get(sync_preview::schedule_sync_preview),
        )
        .route(
            "/api/reports/schedules/{schedule_id}/sync-to-linked",
            post(sync_to_linked::sync_schedule_to_linked),
        )
        .route(
            "/api/reports/schedules/{schedule_id}/unlink",
            post(unlink::unlink_schedule),
        )
        .route("/api/reports/history", get(list_reports))
        .route("/api/reports/bulk-delete", post(bulk_delete_reports))
        .route("/api/reports/generate", post(generate_report))
        .route(
            "/api/reports/{report_id}",
            get(get_report).delete(delete_report),
        )
        .route("/api/reports/{report_id}/pdf", get(download_report_pdf))
}

// ---------------------------------------------------------------------------
// Row structs (reporting schema)
// ---------------------------------------------------------------------------

#[derive(sqlx::FromRow, Clone)]
struct GoalRow {
    id: i32,
    user_id: i32,
    account_id: Option<i32>,
    name: String,
    target_type: String,
    target_currency: String,
    target_value: f64,
    target_balance_value: Option<f64>,
    target_profit_value: Option<f64>,
    income_period: Option<String>,
    /// Needed for the drift compare only (`GOAL_SYNC_FIELDS`); never
    /// serialized (Python `_goal_to_dict` omits it too).
    lookback_days: Option<i32>,
    expense_period: Option<String>,
    tax_withholding_pct: Option<f64>,
    expense_sort_mode: Option<String>,
    time_horizon_months: i32,
    start_date: NaiveDateTime,
    target_date: NaiveDateTime,
    is_active: Option<bool>,
    achieved_at: Option<NaiveDateTime>,
    created_at: Option<NaiveDateTime>,
    chart_horizon: Option<String>,
    show_minimap: Option<bool>,
    minimap_threshold_days: Option<i32>,
    link_group_id: Option<String>,
}

const GOAL_COLUMNS: &str = "id, user_id, account_id, name, target_type, \
    target_currency, target_value, target_balance_value, target_profit_value, \
    income_period, lookback_days, expense_period, tax_withholding_pct, expense_sort_mode, \
    time_horizon_months, start_date, target_date, is_active, achieved_at, \
    created_at, chart_horizon, show_minimap, minimap_threshold_days, link_group_id";

#[derive(sqlx::FromRow, Clone)]
struct ExpenseRow {
    id: i32,
    goal_id: i32,
    category: String,
    name: String,
    amount: f64,
    frequency: String,
    frequency_n: Option<i32>,
    frequency_anchor: Option<String>,
    due_day: Option<i32>,
    due_month: Option<i32>,
    login_url: Option<String>,
    amount_mode: Option<String>,
    percent_of_income: Option<f64>,
    percent_basis: Option<String>,
    is_active: Option<bool>,
    sort_order: Option<i32>,
    created_at: Option<NaiveDateTime>,
    item_type: String,
    savings_target_amount: Option<f64>,
    savings_target_date: Option<NaiveDate>,
    savings_is_recurring: bool,
    savings_recurrence_months: Option<i32>,
    assumed_growth_rate_pct: Option<f64>,
    savings_current_balance: f64,
    /// Needed for the drift compare only (grouped vs local items); never
    /// serialized (Python `_expense_item_to_dict` omits it too).
    link_group_id: Option<String>,
}

const EXPENSE_COLUMNS: &str = "id, goal_id, category, name, amount, \
    frequency, frequency_n, frequency_anchor, due_day, due_month, login_url, \
    amount_mode, percent_of_income, percent_basis, is_active, sort_order, \
    created_at, item_type, savings_target_amount, savings_target_date, \
    savings_is_recurring, savings_recurrence_months, assumed_growth_rate_pct, \
    savings_current_balance, link_group_id";

struct ReportLinkMetadata {
    account_ids: Vec<i32>,
    has_drift: bool,
}

fn group_key(group: Option<&str>) -> Option<&str> {
    group.filter(|id| !id.is_empty())
}

#[derive(sqlx::FromRow, Clone)]
struct ScheduleRow {
    id: i32,
    user_id: i32,
    account_id: Option<i32>,
    name: String,
    periodicity: String,
    schedule_type: Option<String>,
    schedule_days: Option<String>,
    quarter_start_month: Option<i32>,
    period_window: Option<String>,
    lookback_value: Option<i32>,
    lookback_unit: Option<String>,
    force_standard_days: Option<String>,
    show_expense_lookahead: Option<bool>,
    is_enabled: Option<bool>,
    recipients: Option<Value>,
    ai_provider: Option<String>,
    ai_provider_fallback: Option<bool>,
    generate_ai_summary: Option<bool>,
    last_run_at: Option<NaiveDateTime>,
    next_run_at: Option<NaiveDateTime>,
    created_at: Option<NaiveDateTime>,
    chart_horizon: Option<String>,
    chart_lookahead_multiplier: Option<f64>,
    show_minimap: Option<bool>,
    retention_count: Option<i32>,
    retention_days: Option<i32>,
    link_group_id: Option<String>,
}

const SCHEDULE_COLUMNS: &str = "id, user_id, account_id, name, periodicity, \
    schedule_type, schedule_days, quarter_start_month, period_window, \
    lookback_value, lookback_unit, force_standard_days, show_expense_lookahead, \
    is_enabled, recipients, ai_provider, ai_provider_fallback, generate_ai_summary, last_run_at, \
    next_run_at, created_at, chart_horizon, chart_lookahead_multiplier, \
    show_minimap, retention_count, retention_days, link_group_id";

#[derive(sqlx::FromRow, Clone)]
struct ReportRow {
    id: i32,
    user_id: i32,
    account_id: Option<i32>,
    schedule_id: Option<i32>,
    schedule_name: Option<String>,
    period_start: NaiveDateTime,
    period_end: NaiveDateTime,
    periodicity: String,
    report_data: Option<Value>,
    html_content: Option<String>,
    pdf_content: Option<Vec<u8>>,
    ai_summary: Option<String>,
    ai_provider_used: Option<String>,
    delivery_status: String,
    delivered_at: Option<NaiveDateTime>,
    delivery_recipients: Option<Value>,
    generation_status: Option<String>,
    generation_error: Option<String>,
    created_at: Option<NaiveDateTime>,
}

#[derive(sqlx::FromRow)]
struct SnapshotRow {
    current_value: f64,
    progress_pct: f64,
    on_track: Option<bool>,
    snapshot_date: NaiveDateTime,
}

// ---------------------------------------------------------------------------
// Serializers (mirror report_access._goal_to_dict / _schedule_to_dict /
// report_to_dict and the generation router's _expense_item_to_dict)
// ---------------------------------------------------------------------------

const DAYS_PER_MONTH: f64 = 30.4375;

fn normalize_to_monthly(amount: f64, frequency: &str, frequency_n: Option<i32>) -> Result<f64, ()> {
    match frequency {
        "daily" => Ok(amount * DAYS_PER_MONTH),
        "weekly" => Ok(amount * 52.0 / 12.0),
        "biweekly" => Ok(amount * 26.0 / 12.0),
        "every_n_days" => match frequency_n {
            Some(n) if n > 0 => Ok(amount * DAYS_PER_MONTH / f64::from(n)),
            _ => Err(()),
        },
        "semi_monthly" => Ok(amount * 2.0),
        "monthly" => Ok(amount),
        "quarterly" => Ok(amount / 3.0),
        "semi_annual" => Ok(amount / 6.0),
        "yearly" => Ok(amount / 12.0),
        _ => Err(()),
    }
}

/// `getattr(item, "amount_mode", "fixed") or "fixed"` == "fixed".
fn is_fixed_mode(amount_mode: Option<&str>) -> bool {
    matches!(amount_mode, None | Some("fixed") | Some(""))
}

fn normalize_monthly_to_period(monthly: f64, period: &str) -> Result<f64, ()> {
    match period {
        "weekly" => Ok(monthly * 12.0 / 52.0),
        "monthly" => Ok(monthly),
        "quarterly" => Ok(monthly * 3.0),
        "yearly" => Ok(monthly * 12.0),
        _ => Err(()),
    }
}

/// Expense-item stats for `_goal_to_dict`: active-item counts plus the
/// recomputed target (only fixed-amount `expense` items with a positive
/// amount contribute to the sum).
fn goal_expense_stats(
    all: &[ExpenseRow],
    period: &str,
) -> Result<(i64, i64, Option<f64>), ApiError> {
    // Id order: float addition is order-sensitive and Python sums in id
    // order, so both sides must agree deterministically (a 1-ulp
    // difference flips the rounded cent at .xx5 boundaries).
    let mut ordered: Vec<&ExpenseRow> = all.iter().collect();
    ordered.sort_by_key(|i| i.id);
    let mut total_monthly = 0.0;
    let mut count = 0i64;
    let mut savings = 0i64;
    for i in ordered {
        if i.is_active == Some(false) {
            continue;
        }
        count += 1;
        if i.item_type == "savings_target" {
            savings += 1;
        }
        if is_fixed_mode(i.amount_mode.as_deref()) && (i.item_type == "expense") && i.amount > 0.0 {
            // Schema validation guarantees a known frequency, so an unknown
            // one here is a poisoned row: Python raises ValueError -> 500.
            total_monthly += normalize_to_monthly(i.amount, &i.frequency, i.frequency_n)
                .map_err(|()| ApiError::internal(format!("Unknown frequency: {}", i.frequency)))?;
        }
    }
    let recomputed = if total_monthly > 0.0 {
        Some(py_round(
            normalize_monthly_to_period(total_monthly, period)
                .map_err(|()| ApiError::internal(format!("Unknown period: {period}")))?,
            2,
        ))
    } else {
        None
    };
    Ok((count, savings, recomputed))
}

fn goal_to_dict(
    g: &GoalRow,
    items: Option<&[ExpenseRow]>,
    links: Option<&ReportLinkMetadata>,
) -> Result<Value, ApiError> {
    let mut target_value = g.target_value;
    let (expense_item_count, savings_target_count) = match (g.target_type.as_str(), items) {
        ("expenses", Some(all)) => {
            let period = g.expense_period.as_deref().unwrap_or("monthly");
            let (count, savings, recomputed) = goal_expense_stats(all, period)?;
            if let Some(v) = recomputed {
                target_value = v;
            }
            (count, savings)
        }
        _ => (0, 0),
    };
    Ok(json!({
        "id": g.id,
        "account_id": g.account_id,
        "name": g.name,
        "target_type": g.target_type,
        "target_currency": g.target_currency,
        "target_value": target_value,
        "target_balance_value": g.target_balance_value,
        "target_profit_value": g.target_profit_value,
        "income_period": g.income_period,
        "expense_period": g.expense_period,
        "tax_withholding_pct": g.tax_withholding_pct.unwrap_or(0.0),
        "expense_sort_mode": g.expense_sort_mode.clone().unwrap_or_else(|| "amount_asc".to_string()),
        "time_horizon_months": g.time_horizon_months,
        "start_date": isoformat(&g.start_date),
        "target_date": isoformat(&g.target_date),
        "is_active": g.is_active,
        "achieved_at": opt_iso(&g.achieved_at),
        "created_at": opt_iso(&g.created_at),
        "chart_horizon": g.chart_horizon.clone().unwrap_or_else(|| "auto".to_string()),
        "show_minimap": g.show_minimap.unwrap_or(true),
        "minimap_threshold_days": g.minimap_threshold_days.unwrap_or(90),
        "link_group_id": g.link_group_id,
        "linked_account_ids": links.map_or(&[][..], |m| m.account_ids.as_slice()),
        "in_sync": links.is_none_or(|m| !m.has_drift),
        "expense_item_count": expense_item_count,
        "savings_target_count": savings_target_count,
    }))
}

fn parse_json_list(raw: Option<&str>) -> Option<Vec<Value>> {
    let s = raw.filter(|v| !v.is_empty())?;
    serde_json::from_str::<Value>(s).ok().and_then(|v| match v {
        Value::Array(items) => Some(items),
        _ => None,
    })
}

fn normalize_recipient(item: &Value) -> Value {
    match item {
        Value::Object(map) => match map.get("email") {
            Some(Value::String(email)) => json!({
                "email": email,
                "color_scheme": map.get("color_scheme").and_then(Value::as_str).unwrap_or("dark"),
            }),
            _ => json!({"email": item.to_string(), "color_scheme": "dark"}),
        },
        Value::String(s) => json!({"email": s, "color_scheme": "dark"}),
        _ => json!({"email": item.to_string(), "color_scheme": "dark"}),
    }
}

fn schedule_to_dict(
    s: &ScheduleRow,
    goal_ids: Vec<i32>,
    links: Option<&ReportLinkMetadata>,
) -> Value {
    // Python: stored recipients may be legacy plain strings or old objects;
    // a dict WITHOUT "email" falls to str(item) — for a dict that is its
    // debug-ish str(). serde has no Python-str(); reproduce: JSON rendering.
    let recipients = match &s.recipients {
        Some(Value::Array(items)) => items.iter().map(normalize_recipient).collect(),
        _ => Vec::new(),
    };
    json!({
        "id": s.id,
        "name": s.name,
        "periodicity": s.periodicity,
        "schedule_type": s.schedule_type,
        "schedule_days": parse_json_list(s.schedule_days.as_deref()),
        "quarter_start_month": s.quarter_start_month,
        "period_window": s.period_window.clone().unwrap_or_else(|| "full_prior".to_string()),
        "lookback_value": s.lookback_value,
        "lookback_unit": s.lookback_unit,
        "force_standard_days": parse_json_list(s.force_standard_days.as_deref()),
        "account_id": s.account_id,
        "is_enabled": s.is_enabled,
        "recipients": recipients,
        "ai_provider": s.ai_provider,
        "ai_provider_fallback": s.ai_provider_fallback.unwrap_or(false),
        "generate_ai_summary": s.generate_ai_summary.unwrap_or(true),
        "show_expense_lookahead": s.show_expense_lookahead.unwrap_or(true),
        "chart_horizon": s.chart_horizon.clone().unwrap_or_else(|| "auto".to_string()),
        "chart_lookahead_multiplier": s.chart_lookahead_multiplier.unwrap_or(1.0),
        "show_minimap": s.show_minimap.unwrap_or(true),
        "goal_ids": goal_ids,
        "last_run_at": opt_iso(&s.last_run_at),
        "next_run_at": opt_iso(&s.next_run_at),
        "created_at": opt_iso(&s.created_at),
        "retention_count": s.retention_count,
        "retention_days": s.retention_days,
        "link_group_id": s.link_group_id,
        "linked_account_ids": links.map_or(&[][..], |m| m.account_ids.as_slice()),
        "in_sync": links.is_none_or(|m| !m.has_drift),
    })
}

fn report_to_dict(r: &ReportRow, include_html: bool) -> Value {
    // Python tries to JSON-parse a string ai_summary and keeps the parsed
    // object only when it is a dict containing "simple" or "comfortable".
    let ai_summary = match &r.ai_summary {
        Some(s) => match serde_json::from_str::<Value>(s) {
            Ok(Value::Object(map))
                if map.contains_key("simple") || map.contains_key("comfortable") =>
            {
                Value::Object(map)
            }
            _ => Value::String(s.clone()),
        },
        None => Value::Null,
    };
    let mut out = json!({
        "id": r.id,
        "account_id": r.account_id,
        "schedule_id": r.schedule_id,
        "schedule_name": r.schedule_name,
        "period_start": isoformat(&r.period_start),
        "period_end": isoformat(&r.period_end),
        "periodicity": r.periodicity,
        "report_data": r.report_data.clone().unwrap_or(Value::Null),
        "ai_summary": ai_summary,
        "ai_provider_used": r.ai_provider_used,
        "delivery_status": r.delivery_status,
        "delivered_at": opt_iso(&r.delivered_at),
        "delivery_recipients": r.delivery_recipients.clone().unwrap_or(Value::Null),
        "generation_status": r.generation_status.clone().unwrap_or_else(|| "complete".to_string()),
        "generation_error": r.generation_error,
        "has_pdf": r.pdf_content.is_some(),
        "created_at": opt_iso(&r.created_at),
    });
    if include_html {
        out["html_content"] = match &r.html_content {
            Some(h) => Value::String(h.clone()),
            None => Value::Null,
        };
    }
    out
}

// --- Savings math (expense_service.py) ---

fn compute_gross_target(
    target_amount: f64,
    tax_pct: f64,
    is_recurring: bool,
    current_balance: f64,
    annual_growth_rate_pct: f64,
    recurrence_months: Option<i32>,
) -> f64 {
    let gross_withdrawal = if tax_pct > 0.0 {
        target_amount / (1.0 - tax_pct / 100.0)
    } else {
        target_amount
    };
    if is_recurring {
        gross_withdrawal
            + current_balance.max(compute_self_sustaining_hold(
                gross_withdrawal,
                annual_growth_rate_pct,
                recurrence_months,
            ))
    } else {
        gross_withdrawal
    }
}

fn compute_self_sustaining_hold(
    gross_withdrawal: f64,
    annual_growth_rate_pct: f64,
    recurrence_months: Option<i32>,
) -> f64 {
    let n = match recurrence_months {
        Some(n) if n > 0 => f64::from(n),
        _ => return 0.0,
    };
    let r = annual_growth_rate_pct / 100.0 / 12.0;
    if r <= 0.0 {
        return 0.0;
    }
    let factor = (1.0 + r).powf(n);
    if !factor.is_finite() {
        return 0.0;
    }
    let denom = factor - 1.0;
    if denom <= 0.0 {
        0.0
    } else {
        gross_withdrawal / denom
    }
}

#[allow(clippy::too_many_arguments)]
fn savings_capital_required(
    target_amount: f64,
    target_date: NaiveDate,
    annual_growth_rate_pct: f64,
    tax_pct: f64,
    is_recurring: bool,
    current_balance: f64,
    recurrence_months: Option<i32>,
    today: NaiveDate,
) -> f64 {
    if target_date <= today {
        return 0.0;
    }
    let days_remaining = (target_date - today).num_days() as f64;
    let n = days_remaining / DAYS_PER_MONTH;
    if n <= 0.0 {
        return 0.0;
    }
    let gross = compute_gross_target(
        target_amount,
        tax_pct,
        is_recurring,
        current_balance,
        annual_growth_rate_pct,
        recurrence_months,
    );
    let r = annual_growth_rate_pct / 100.0 / 12.0;
    if r == 0.0 {
        return gross;
    }
    let v = gross / (1.0 + r).powf(n);
    if v.is_finite() { v } else { 0.0 }
}

#[allow(clippy::too_many_arguments)]
fn monthly_savings_contribution(
    target_amount: f64,
    target_date: NaiveDate,
    current_balance: f64,
    annual_growth_rate_pct: f64,
    tax_pct: f64,
    is_recurring: bool,
    recurrence_months: Option<i32>,
    today: NaiveDate,
) -> f64 {
    if target_date <= today {
        return 0.0;
    }
    let gross = compute_gross_target(
        target_amount,
        tax_pct,
        is_recurring,
        current_balance,
        annual_growth_rate_pct,
        recurrence_months,
    );
    if current_balance >= gross {
        return 0.0;
    }
    let days_remaining = (target_date - today).num_days() as f64;
    let n = days_remaining / DAYS_PER_MONTH;
    if n <= 0.0 {
        return 0.0;
    }
    let r = annual_growth_rate_pct / 100.0 / 12.0;
    if r == 0.0 {
        return (gross - current_balance) / n;
    }
    let factor = (1.0 + r).powf(n);
    let denom = factor - 1.0;
    if denom <= 0.0 {
        return 0.0;
    }
    // max(0.0, nan) is 0.0 in CPython (nan > 0.0 is False, max keeps 0.0);
    // Rust f64::max would propagate nan, so gate on finiteness instead.
    let v = r * (gross - current_balance * factor) / denom;
    if v.is_finite() { v.max(0.0) } else { 0.0 }
}

fn expense_item_to_dict(
    item: &ExpenseRow,
    period: Option<&str>,
    account_annual_return_pct: f64,
    tax_pct: f64,
    today: NaiveDate,
) -> Value {
    let item_type = if item.item_type.is_empty() {
        "expense"
    } else {
        item.item_type.as_str()
    };
    let mut d = json!({
        "id": item.id,
        "goal_id": item.goal_id,
        "category": item.category,
        "name": item.name,
        "amount": item.amount,
        "frequency": item.frequency,
        "frequency_n": item.frequency_n,
        "frequency_anchor": item.frequency_anchor,
        "due_day": item.due_day,
        "due_month": item.due_month,
        "login_url": item.login_url,
        "amount_mode": match item.amount_mode.as_deref() { None | Some("") => "fixed", Some(m) => m },
        "percent_of_income": item.percent_of_income,
        "percent_basis": item.percent_basis,
        "is_active": item.is_active,
        "sort_order": item.sort_order.unwrap_or(0),
        "created_at": opt_iso(&item.created_at),
        "item_type": item_type,
        "savings_target_amount": item.savings_target_amount,
        "savings_target_date": item.savings_target_date.map(|dt| dt.format("%Y-%m-%d").to_string()),
        "savings_is_recurring": item.savings_is_recurring,
        "savings_recurrence_months": item.savings_recurrence_months,
        "assumed_growth_rate_pct": item.assumed_growth_rate_pct,
        "savings_current_balance": item.savings_current_balance,
    });
    if let Some(p) = period {
        if item_type == "savings_target" {
            let target_amount = item.savings_target_amount.unwrap_or(0.0);
            let current_balance = item.savings_current_balance;
            let is_recurring = item.savings_is_recurring;
            let rate_override = item.assumed_growth_rate_pct;
            let growth_rate = match rate_override {
                Some(r) if r > 0.0 => r,
                _ => account_annual_return_pct,
            };
            let source = match rate_override {
                Some(r) if r > 0.0 => "override",
                _ => "account",
            };
            let target_date = item.savings_target_date.unwrap_or(today);
            let gross = compute_gross_target(
                target_amount,
                tax_pct,
                is_recurring,
                current_balance,
                growth_rate,
                item.savings_recurrence_months,
            );
            let capital_required = savings_capital_required(
                target_amount,
                target_date,
                growth_rate,
                tax_pct,
                is_recurring,
                current_balance,
                item.savings_recurrence_months,
                today,
            );
            let monthly = monthly_savings_contribution(
                target_amount,
                target_date,
                current_balance,
                growth_rate,
                tax_pct,
                is_recurring,
                item.savings_recurrence_months,
                today,
            );
            d["effective_growth_rate_pct"] = json!(py_round(growth_rate, 4));
            d["growth_rate_source"] = json!(source);
            d["gross_target"] = json!(py_round(gross, 2));
            d["capital_required"] = json!(py_round(capital_required, 2));
            d["capital_gap"] = json!(py_round((capital_required - current_balance).max(0.0), 2));
            d["monthly_contribution"] = json!(py_round(monthly, 2));
            d["normalized_amount"] = match normalize_monthly_to_period(monthly, p) {
                Ok(v) => json!(py_round(v, 2)),
                Err(()) => Value::Null,
            };
        } else {
            d["normalized_amount"] =
                match normalize_to_monthly(item.amount, &item.frequency, item.frequency_n)
                    .ok()
                    .and_then(|m| normalize_monthly_to_period(m, p).ok())
                {
                    Some(v) => json!(py_round(v, 2)),
                    None => Value::Null,
                };
        }
    }
    d
}

// --- Coverage waterfall (compute_expense_coverage) ---

struct WaterfallEntry {
    normalized_amount: f64,
    is_savings: bool,
    sort_order: i32,
    item_idx: usize,
}

fn normalize_coverage_entries(
    items: &[ExpenseRow],
    period: &str,
    projected_income: f64,
    income_after_tax: f64,
    sort_mode: &str,
) -> Result<Vec<WaterfallEntry>, ApiError> {
    let mut entries = Vec::with_capacity(items.len());
    for (idx, item) in items.iter().enumerate() {
        let item_type = if item.item_type.is_empty() {
            "expense"
        } else {
            item.item_type.as_str()
        };
        let sort_key = item.sort_order.unwrap_or(0);
        if item_type == "savings_target" {
            entries.push(WaterfallEntry {
                normalized_amount: 0.0,
                is_savings: true,
                sort_order: sort_key,
                item_idx: idx,
            });
            continue;
        }
        let amount_mode = match item.amount_mode.as_deref() {
            None | Some("") => "fixed",
            Some(m) => m,
        };
        let norm = if amount_mode == "percent_of_income"
            && item.percent_of_income.unwrap_or(0.0) != 0.0
        {
            let basis = if item.percent_basis.as_deref() == Some("pre_tax") {
                projected_income
            } else {
                income_after_tax
            };
            py_round(item.percent_of_income.unwrap_or(0.0) / 100.0 * basis, 2)
        } else {
            // A poisoned frequency/period raises ValueError in Python (500);
            // surface the same 500 here instead of a fabricated 0.0.
            let m = normalize_to_monthly(item.amount, &item.frequency, item.frequency_n).map_err(
                |()| ApiError::internal(format!("Unknown frequency: {}", item.frequency)),
            )?;
            let p = normalize_monthly_to_period(m, period)
                .map_err(|()| ApiError::internal(format!("Unknown period: {period}")))?;
            py_round(p, 2)
        };
        entries.push(WaterfallEntry {
            normalized_amount: norm,
            is_savings: false,
            sort_order: sort_key,
            item_idx: idx,
        });
    }
    if sort_mode == "custom" {
        // Python's sorted() is stable; sort_by is stable too.
        entries.sort_by_key(|e| e.sort_order);
    } else if sort_mode == "amount_desc" {
        entries.sort_by(|a, b| {
            i32::from(a.is_savings)
                .cmp(&i32::from(b.is_savings))
                .then_with(|| {
                    // Values are py_round'ed non-negatives (-0.0 cannot occur),
                    // so total_cmp matches Python float ordering.
                    b.normalized_amount.total_cmp(&a.normalized_amount)
                })
        });
    } else {
        entries.sort_by(|a, b| {
            i32::from(a.is_savings)
                .cmp(&i32::from(b.is_savings))
                .then_with(|| a.normalized_amount.total_cmp(&b.normalized_amount))
        });
    }
    Ok(entries)
}

fn build_savings_target_entry(
    item: &ExpenseRow,
    period: &str,
    tax_pct: f64,
    account_annual_return_pct: f64,
    today: NaiveDate,
) -> Map<String, Value> {
    let target_amount = item.savings_target_amount.unwrap_or(0.0);
    let target_date = item.savings_target_date;
    let current_balance = item.savings_current_balance;
    let rate_override = item.assumed_growth_rate_pct;
    let growth_rate = match rate_override {
        Some(r) if r > 0.0 => r,
        _ => account_annual_return_pct,
    };
    let source = match rate_override {
        Some(r) if r > 0.0 => "override",
        _ => "account",
    };
    let is_recurring = item.savings_is_recurring;
    let recurrence_months = item.savings_recurrence_months;
    let months_remaining = match target_date {
        Some(d) if d > today => py_round((d - today).num_days() as f64 / DAYS_PER_MONTH, 0) as i64,
        _ => 0,
    };
    let gross = compute_gross_target(
        target_amount,
        tax_pct,
        is_recurring,
        current_balance,
        growth_rate,
        recurrence_months,
    );
    let gross_withdrawal = if tax_pct > 0.0 {
        target_amount / (1.0 - tax_pct / 100.0)
    } else {
        target_amount
    };
    let eff_date = target_date.unwrap_or(today);
    let capital_required = savings_capital_required(
        target_amount,
        eff_date,
        growth_rate,
        tax_pct,
        is_recurring,
        current_balance,
        recurrence_months,
        today,
    );
    let monthly = monthly_savings_contribution(
        target_amount,
        eff_date,
        current_balance,
        growth_rate,
        tax_pct,
        is_recurring,
        recurrence_months,
        today,
    );
    let monthly_in_period = normalize_monthly_to_period(monthly, period).unwrap_or(0.0);
    let savings_pct = if target_amount > 0.0 {
        (current_balance / target_amount * 100.0).min(100.0)
    } else {
        0.0
    };
    let capital_gap = (capital_required - current_balance).max(0.0);
    let status = if target_date.is_some_and(|d| d <= today) {
        if current_balance >= target_amount {
            "funded"
        } else {
            "past_due"
        }
    } else if capital_gap <= 0.0 {
        "funded"
    } else {
        "pending"
    };
    let mut m = Map::new();
    m.insert("id".to_string(), json!(item.id));
    m.insert("name".to_string(), json!(item.name));
    m.insert("category".to_string(), json!(item.category));
    m.insert(
        "target_amount".to_string(),
        json!(py_round(target_amount, 2)),
    );
    m.insert("gross_target".to_string(), json!(py_round(gross, 2)));
    m.insert(
        "target_date".to_string(),
        target_date
            .map(|d| json!(d.format("%Y-%m-%d").to_string()))
            .unwrap_or(Value::Null),
    );
    m.insert(
        "current_balance".to_string(),
        json!(py_round(current_balance, 2)),
    );
    m.insert(
        "capital_required".to_string(),
        json!(py_round(capital_required, 2)),
    );
    m.insert("capital_gap".to_string(), json!(py_round(capital_gap, 2)));
    m.insert("savings_pct".to_string(), json!(py_round(savings_pct, 1)));
    m.insert("months_remaining".to_string(), json!(months_remaining));
    m.insert(
        "monthly_contribution".to_string(),
        json!(py_round(monthly, 2)),
    );
    m.insert(
        "normalized_amount".to_string(),
        json!(py_round(monthly_in_period, 2)),
    );
    m.insert("assumed_growth_rate_pct".to_string(), json!(growth_rate));
    m.insert("growth_rate_source".to_string(), json!(source));
    m.insert("is_recurring".to_string(), json!(is_recurring));
    m.insert(
        "recurrence_months".to_string(),
        match recurrence_months {
            Some(n) => json!(n),
            None => Value::Null,
        },
    );
    m.insert("savings_on_track".to_string(), json!(capital_gap <= 0.0));
    m.insert(
        "is_ready".to_string(),
        json!(current_balance >= gross_withdrawal),
    );
    m.insert(
        "tax_amount".to_string(),
        json!(py_round(gross_withdrawal - target_amount, 2)),
    );
    m.insert(
        "recurrence_hold".to_string(),
        json!(if is_recurring {
            py_round(gross - gross_withdrawal, 2)
        } else {
            0.0
        }),
    );
    m.insert(
        "sort_order".to_string(),
        json!(item.sort_order.unwrap_or(0)),
    );
    m.insert("status".to_string(), json!(status));
    m.insert("coverage_pct".to_string(), json!(0.0));
    m
}

struct Waterfall {
    remaining_balance: f64,
    current_income: f64,
    /// Name of the first savings target with a capital gap (F2): items
    /// below it are gated (marker only), never zeroed or "blocked".
    gate_source_name: Option<String>,
    has_balance_context: bool,
    adjusted_balance: Option<f64>,
    has_uncovered_expense_above: bool,
    normalized: Vec<Map<String, Value>>,
    savings_entries: Vec<Map<String, Value>>,
    total_expenses: f64,
    total_savings_contributions: f64,
    covered_count: i64,
    partial_idx: Option<usize>,
    next_uncovered_idx: Option<usize>,
    first_gap_savings_idx: Option<usize>,
    first_blocked_after_savings_idx: Option<usize>,
}

fn apply_savings_target_entry(
    entry: &mut Map<String, Value>,
    item: &ExpenseRow,
    state: &mut Waterfall,
    period: &str,
    tax_pct: f64,
    income_rate: f64,
    today: NaiveDate,
) {
    let cap_req = entry["capital_required"].as_f64().unwrap_or(0.0);
    // No settled payments reach the Rust routes (no caller supplies them),
    // so the F3 "paid" branch of the Python waterfall has no input here.
    let dynamic_reserved = if state.has_balance_context {
        // F1 + F6: the reservation is a balance-basis fact — clamped at
        // >= 0 and reported regardless of uncovered expenses above or a
        // prior savings gate.
        cap_req.min(state.remaining_balance.max(0.0))
    } else if state.gate_source_name.is_some() || state.has_uncovered_expense_above {
        // Income-fallback path (no balance context): legacy behaviour.
        0.0
    } else {
        cap_req.min(state.remaining_balance)
    };
    let cap_gap = (cap_req - dynamic_reserved).max(0.0);
    entry.insert(
        "dynamic_reserved".to_string(),
        json!(py_round(dynamic_reserved, 2)),
    );
    entry.insert("capital_gap".to_string(), json!(py_round(cap_gap, 2)));
    if state.has_balance_context {
        if let Some(gate) = &state.gate_source_name {
            entry.insert("gated_by_savings_gap".to_string(), json!(gate));
        }
        if state.has_uncovered_expense_above {
            entry.insert("gated_by_uncovered_expense_above".to_string(), json!(true));
        }
    }
    let income_earmarked = dynamic_reserved * income_rate;
    entry.insert(
        "income_earmarked".to_string(),
        json!(py_round(income_earmarked, 2)),
    );
    state.remaining_balance -= dynamic_reserved;
    state.current_income -= income_earmarked;
    if cap_gap > 0.0 {
        let monthly = monthly_savings_contribution(
            item.savings_target_amount.unwrap_or(0.0),
            item.savings_target_date.unwrap_or(today),
            dynamic_reserved,
            entry["assumed_growth_rate_pct"].as_f64().unwrap_or(0.0),
            tax_pct,
            item.savings_is_recurring,
            item.savings_recurrence_months,
            today,
        );
        entry.insert(
            "monthly_contribution".to_string(),
            json!(py_round(monthly, 2)),
        );
        let norm = normalize_monthly_to_period(monthly, period).unwrap_or(0.0);
        entry.insert("normalized_amount".to_string(), json!(py_round(norm, 2)));
    } else {
        entry.insert("monthly_contribution".to_string(), json!(0.0));
        entry.insert("normalized_amount".to_string(), json!(0.0));
    }
    entry.insert("dynamic_on_track".to_string(), json!(cap_gap <= 0.0));
    let status = entry["status"].as_str().unwrap_or("").to_string();
    if status != "past_due" {
        if !state.has_balance_context
            && (state.has_uncovered_expense_above
                || (state.gate_source_name.is_some() && dynamic_reserved == 0.0))
        {
            // Income-fallback path only (goal snapshots): legacy gated label.
            entry.insert("status".to_string(), json!("blocked"));
            entry.insert("coverage_pct".to_string(), json!(0.0));
        } else if state.has_balance_context {
            // Capital-reservation path — one vocabulary at every numeric
            // balance, across the zero boundary (F5).
            if cap_gap <= 0.0 {
                entry.insert("status".to_string(), json!("funded"));
                entry.insert("coverage_pct".to_string(), json!(100.0));
            } else if dynamic_reserved > 0.0 {
                entry.insert("status".to_string(), json!("partial"));
                // F2(a): a gapped target never displays a rounded-up 100.0%.
                entry.insert(
                    "coverage_pct".to_string(),
                    json!((py_round(dynamic_reserved / cap_req * 100.0, 1)).min(99.9)),
                );
            } else {
                entry.insert("status".to_string(), json!("uncovered"));
                entry.insert("coverage_pct".to_string(), json!(0.0));
            }
            if cap_gap > 0.0 {
                // F2(b): this target gates items below (marker, not zeroing).
                if state.gate_source_name.is_none() {
                    state.gate_source_name = Some(entry["name"].as_str().unwrap_or("").to_string());
                }
                if state.first_gap_savings_idx.is_none() {
                    state.first_gap_savings_idx = Some(state.savings_entries.len());
                }
            }
        } else if cap_gap <= 0.0 {
            entry.insert("status".to_string(), json!("funded"));
            entry.insert("coverage_pct".to_string(), json!(100.0));
        } else {
            let norm_contrib = entry["normalized_amount"].as_f64().unwrap_or(0.0);
            if state.current_income >= norm_contrib && norm_contrib > 0.0 {
                entry.insert("status".to_string(), json!("covered"));
                entry.insert("coverage_pct".to_string(), json!(100.0));
                state.current_income -= norm_contrib;
            } else if state.current_income > 0.0 && norm_contrib > 0.0 {
                entry.insert("status".to_string(), json!("partial"));
                entry.insert(
                    "coverage_pct".to_string(),
                    json!((py_round(state.current_income / norm_contrib * 100.0, 1)).min(99.9)),
                );
                entry.insert(
                    "shortfall".to_string(),
                    json!(py_round(norm_contrib - state.current_income, 2)),
                );
                state.current_income = 0.0;
            } else if norm_contrib <= 0.0 {
                entry.insert("status".to_string(), json!("funded"));
                entry.insert("coverage_pct".to_string(), json!(100.0));
            } else {
                entry.insert("status".to_string(), json!("uncovered"));
                entry.insert("coverage_pct".to_string(), json!(0.0));
            }
        }
    }
    state.total_savings_contributions += entry["normalized_amount"].as_f64().unwrap_or(0.0);
    state.savings_entries.push(entry.clone());
}

fn apply_expense_entry(item: &ExpenseRow, normalized_amount: f64, state: &mut Waterfall) {
    // Base fields mirror _normalize_coverage_entries' expense dict.
    let mut entry = Map::new();
    entry.insert("id".to_string(), json!(item.id));
    entry.insert("name".to_string(), json!(item.name));
    entry.insert("category".to_string(), json!(item.category));
    entry.insert("amount".to_string(), json!(item.amount));
    entry.insert("frequency".to_string(), json!(item.frequency));
    entry.insert("due_day".to_string(), json!(item.due_day));
    entry.insert("due_month".to_string(), json!(item.due_month));
    entry.insert("frequency_anchor".to_string(), json!(item.frequency_anchor));
    entry.insert("frequency_n".to_string(), json!(item.frequency_n));
    entry.insert("login_url".to_string(), json!(item.login_url));
    entry.insert(
        "sort_order".to_string(),
        json!(item.sort_order.unwrap_or(0)),
    );
    entry.insert("normalized_amount".to_string(), json!(normalized_amount));
    let amount_mode = match item.amount_mode.as_deref() {
        None | Some("") => "fixed",
        Some(m) => m,
    };
    entry.insert("amount_mode".to_string(), json!(amount_mode));
    if amount_mode == "percent_of_income" {
        entry.insert(
            "percent_of_income".to_string(),
            json!(item.percent_of_income),
        );
        entry.insert("percent_basis".to_string(), json!(item.percent_basis));
    }
    let amt = normalized_amount;
    state.total_expenses += amt;
    if state.has_balance_context && state.gate_source_name.is_some() {
        // F2(b): gated, not zeroed — the income-basis verdict below still
        // runs exactly as if the gate were not there; the gate is a marker.
        entry.insert(
            "gated_by_savings_gap".to_string(),
            json!(state.gate_source_name.clone().unwrap_or_default()),
        );
        if state.first_gap_savings_idx.is_some() && state.first_blocked_after_savings_idx.is_none()
        {
            state.first_blocked_after_savings_idx = Some(state.normalized.len());
        }
    }
    if state.current_income >= amt {
        entry.insert("status".to_string(), json!("covered"));
        entry.insert("coverage_pct".to_string(), json!(100.0));
        state.current_income -= amt;
        state.covered_count += 1;
    } else if state.current_income > 0.0 {
        entry.insert("status".to_string(), json!("partial"));
        entry.insert(
            "coverage_pct".to_string(),
            json!(if amt == 0.0 {
                0.0
            } else {
                py_round(state.current_income / amt * 100.0, 1)
            }),
        );
        entry.insert(
            "shortfall".to_string(),
            json!(py_round(amt - state.current_income, 2)),
        );
        state.partial_idx = Some(state.normalized.len());
        state.current_income = 0.0;
        state.has_uncovered_expense_above = true;
    } else {
        entry.insert("status".to_string(), json!("uncovered"));
        entry.insert("coverage_pct".to_string(), json!(0.0));
        state.has_uncovered_expense_above = true;
        if state.next_uncovered_idx.is_none() && state.partial_idx.is_some() {
            state.next_uncovered_idx = Some(state.normalized.len());
        }
    }
    state.normalized.push(entry);
}

#[allow(clippy::too_many_arguments)]
fn compute_expense_coverage(
    items: &[ExpenseRow],
    period: &str,
    projected_income: f64,
    tax_pct: f64,
    sort_mode: &str,
    account_annual_return_pct: f64,
    account_balance: Option<f64>,
    today: NaiveDate,
) -> Result<Value, ApiError> {
    let income_after_tax = projected_income * (1.0 - tax_pct / 100.0);
    // F5: None means "no balance context" (the income-fallback behaviour
    // goal snapshots have always used); any numeric balance (0, positive,
    // or negative alike) takes the capital-reservation path. No Rust
    // caller supplies settled payments, so the F4 payment-adjusted basis
    // is the raw balance here.
    let has_balance = account_balance.is_some();
    let adjusted_balance = account_balance;
    let income_rate = match adjusted_balance {
        Some(b) if b > 0.0 => income_after_tax / b,
        _ => 0.0,
    };
    let entries =
        normalize_coverage_entries(items, period, projected_income, income_after_tax, sort_mode)?;
    let mut state = Waterfall {
        remaining_balance: adjusted_balance.unwrap_or(0.0),
        current_income: income_after_tax,
        gate_source_name: None,
        has_balance_context: has_balance,
        adjusted_balance,
        has_uncovered_expense_above: false,
        normalized: Vec::new(),
        savings_entries: Vec::new(),
        total_expenses: 0.0,
        total_savings_contributions: 0.0,
        covered_count: 0,
        partial_idx: None,
        next_uncovered_idx: None,
        first_gap_savings_idx: None,
        first_blocked_after_savings_idx: None,
    };
    for e in &entries {
        let item = &items[e.item_idx];
        if e.is_savings {
            let mut map =
                build_savings_target_entry(item, period, tax_pct, account_annual_return_pct, today);
            apply_savings_target_entry(
                &mut map,
                item,
                &mut state,
                period,
                tax_pct,
                income_rate,
                today,
            );
        } else {
            apply_expense_entry(item, e.normalized_amount, &mut state);
        }
    }
    // Python: when no partial item exists, next_uncovered is the FIRST
    // uncovered expense (the in-loop assignment only fires after a partial).
    if state.partial_idx.is_none() {
        state.next_uncovered_idx = state
            .normalized
            .iter()
            .position(|m| m["status"] == json!("uncovered"));
    }
    let shortfall = (state.total_expenses - income_after_tax).max(0.0);
    let coverage_pct = if state.total_expenses > 0.0 {
        (income_after_tax / state.total_expenses * 100.0).min(100.0)
    } else {
        100.0
    };
    let savings_coverage_pct = if state.total_savings_contributions > 0.0 {
        ((income_after_tax - state.total_expenses).max(0.0) / state.total_savings_contributions
            * 100.0)
            .min(100.0)
    } else {
        100.0
    };
    let mut out = json!({
        "total_expenses": py_round(state.total_expenses, 2),
        "total_savings_contributions": py_round(state.total_savings_contributions, 2),
        "total_claims": py_round(state.total_expenses + state.total_savings_contributions, 2),
        "income_after_tax": py_round(income_after_tax, 2),
        "coverage_pct": py_round(coverage_pct, 1),
        "savings_coverage_pct": py_round(savings_coverage_pct, 1),
        "shortfall": py_round(shortfall, 2),
        "covered_count": state.covered_count,
        "total_count": state.normalized.len() as i64,
        "items": state.normalized.iter().map(|m| Value::Object(m.clone())).collect::<Vec<_>>(),
        "savings_targets": state.savings_entries.iter().map(|m| Value::Object(m.clone())).collect::<Vec<_>>(),
        "account_annual_return_pct": py_round(account_annual_return_pct, 4),
        // F4: composition disclosed — the (payment-adjusted) balance basis
        // this evaluation ran on; null when no balance context was supplied.
        "account_balance": match state.adjusted_balance {
            Some(b) => json!(py_round(b, 2)),
            None => Value::Null,
        },
        "free_balance": py_round(state.remaining_balance, 2),
        "income_earmarked_for_savings": py_round(
            state.savings_entries.iter().map(|m| m["income_earmarked"].as_f64().unwrap_or(0.0)).sum::<f64>(), 2),
    });
    if let Some(i) = state.partial_idx {
        out["partial_item_name"] = state.normalized[i]["name"].clone();
        out["partial_item_shortfall"] = state.normalized[i]["shortfall"].clone();
    }
    if let Some(i) = state.next_uncovered_idx {
        out["next_uncovered_name"] = state.normalized[i]["name"].clone();
        out["next_uncovered_amount"] = state.normalized[i]["normalized_amount"].clone();
    }
    if let Some(i) = state.first_gap_savings_idx {
        out["first_gap_savings_name"] = state.savings_entries[i]["name"].clone();
        out["first_gap_savings_cap_gap"] = state.savings_entries[i]["capital_gap"].clone();
        out["first_gap_savings_capital_required"] =
            state.savings_entries[i]["capital_required"].clone();
    }
    if let Some(i) = state.first_blocked_after_savings_idx {
        out["first_blocked_after_savings_name"] = state.normalized[i]["name"].clone();
        out["first_blocked_after_savings_amount"] =
            state.normalized[i]["normalized_amount"].clone();
    }
    Ok(out)
}

// --- Schedule timing math (report_schedule_timing.py) ---

const RUN_HOUR: u32 = 6;
const WEEKDAY_NAMES: [&str; 7] = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const MONTH_NAMES: [&str; 13] = [
    "", "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
];

fn window_label(window: &str) -> &str {
    match window {
        "full_prior" => "full prior period",
        "wtd" => "WTD",
        "mtd" => "MTD",
        "qtd" => "QTD",
        "ytd" => "YTD",
        _ => window,
    }
}

fn days_in_month(year: i32, month: u32) -> u32 {
    let (y, m) = if month == 12 {
        (year + 1, 1)
    } else {
        (year, month + 1)
    };
    NaiveDate::from_ymd_opt(y, m, 1)
        .unwrap()
        .pred_opt()
        .unwrap()
        .day()
}

/// dateutil.relativedelta month arithmetic with day clamping.
fn add_months(dt: NaiveDateTime, n: i32) -> NaiveDateTime {
    let total = dt.year() * 12 + (dt.month() as i32 - 1) + n;
    let y = total.div_euclid(12);
    let m = (total.rem_euclid(12) + 1) as u32;
    let d = dt.day().min(days_in_month(y, m));
    NaiveDate::from_ymd_opt(y, m, d)
        .unwrap()
        .and_time(dt.time())
}

fn at_run_time(dt: NaiveDateTime) -> NaiveDateTime {
    dt.date().and_hms_opt(RUN_HOUR, 0, 0).unwrap()
}

/// `json.dumps(list_of_int)` with Python's default separators (`", "`).
fn py_json_int_list(items: &[i64]) -> String {
    format!(
        "[{}]",
        items
            .iter()
            .map(|n| n.to_string())
            .collect::<Vec<_>>()
            .join(", ")
    )
}

fn parse_days_json(raw: Option<&str>) -> Option<Vec<i64>> {
    let s = raw.filter(|v| !v.is_empty())?;
    let v: Value = serde_json::from_str(s).ok()?;
    let arr = v.as_array()?;
    arr.iter()
        .map(|x| match x {
            Value::Number(n) => n.as_i64().or_else(|| {
                n.as_f64().and_then(|f| {
                    if f.fract() == 0.0 && f >= i64::MIN as f64 && f <= i64::MAX as f64 {
                        Some(f as i64)
                    } else {
                        None
                    }
                })
            }),
            Value::Bool(b) => Some(i64::from(*b)),
            Value::String(st) => jbody::parse_lax_int(&Value::String(st.clone())).ok(),
            _ => None,
        })
        .collect::<Option<Vec<_>>>()
}

/// Python's `_resolve_day_of_month`: -1 means last-day-of-month, positive
/// days clamp to the month length, anything else (0, <-1) flows into
/// `datetime(y, m, d)` which raises ValueError -> 500.
fn resolve_dom_clamped(y: i32, m: i64, d: i64) -> Result<NaiveDate, ApiError> {
    if !(1..=12).contains(&m) {
        return Err(ApiError::internal(format!("Invalid month: {m}")));
    }
    let last = days_in_month(y, m as u32);
    let day = if d == -1 {
        last
    } else if d >= 1 {
        d.min(last as i64) as u32
    } else {
        return Err(ApiError::internal(format!("Invalid day: {d}")));
    };
    NaiveDate::from_ymd_opt(y, m as u32, day)
        .ok_or_else(|| ApiError::internal(format!("Invalid date: {y}-{m}-{day}")))
}

/// Raw `datetime(y, m, d)` constructor (quarterly/yearly fallbacks pass the
/// unclamped day through): anything out of range raises -> 500.
fn resolve_ymd_raw(y: i32, m: i64, d: i64) -> Result<NaiveDate, ApiError> {
    if !(1..=12).contains(&m) || !(1..=31).contains(&d) {
        return Err(ApiError::internal(format!("Invalid date: {y}-{m}-{d}")));
    }
    NaiveDate::from_ymd_opt(y, m as u32, d as u32)
        .ok_or_else(|| ApiError::internal(format!("Invalid date: {y}-{m}-{d}")))
}

/// Non-empty day list or the per-type default (`[]` is falsy in Python, so it
/// takes the default too).
fn run_days_or(days: &Option<Vec<i64>>, default: i64) -> Vec<i64> {
    match days {
        Some(d) if !d.is_empty() => {
            let mut s = d.clone();
            s.sort();
            s
        }
        _ => vec![default],
    }
}

fn next_run_flexible(
    schedule_type: Option<&str>,
    schedule_days: Option<&str>,
    quarter_start_month: Option<i32>,
    after: NaiveDateTime,
) -> Result<NaiveDateTime, ApiError> {
    use chrono::TimeDelta;
    let stype = schedule_type.unwrap_or("weekly");
    let days = parse_days_json(schedule_days);
    match stype {
        "daily" => Ok(at_run_time(after + TimeDelta::days(1))),
        "weekly" => {
            let run_days = run_days_or(&days, 0);
            for offset in 1..=7 {
                let candidate = after + TimeDelta::days(offset);
                if run_days.contains(&i64::from(candidate.weekday().num_days_from_monday())) {
                    return Ok(at_run_time(candidate));
                }
            }
            Ok(at_run_time(after + TimeDelta::days(7)))
        }
        "monthly" => {
            let run_days = run_days_or(&days, 1);
            for month_offset in 0..3 {
                let check = add_months(after, month_offset);
                for d in &run_days {
                    let date = resolve_dom_clamped(check.year(), check.month() as i64, *d)?;
                    let candidate = at_run_time(date.and_hms_opt(0, 0, 0).unwrap());
                    if candidate > after {
                        return Ok(candidate);
                    }
                }
            }
            Ok(at_run_time(add_months(after.with_day(1).unwrap(), 1)))
        }
        "quarterly" => {
            let qstart = quarter_start_month.unwrap_or(1);
            let run_day = days.as_ref().and_then(|d| d.first().copied()).unwrap_or(1);
            let mut q_months: Vec<i64> = (0..4)
                .map(|i| (i64::from(qstart) + 3 * i - 1).rem_euclid(12) + 1)
                .collect();
            q_months.sort();
            for year_offset in 0..2 {
                let y = after.year() + year_offset;
                for m in &q_months {
                    let date = resolve_dom_clamped(y, *m, run_day)?;
                    let candidate = at_run_time(date.and_hms_opt(0, 0, 0).unwrap());
                    if candidate > after {
                        return Ok(candidate);
                    }
                }
            }
            let date = resolve_ymd_raw(after.year() + 1, q_months[0], run_day)?;
            Ok(at_run_time(date.and_hms_opt(0, 0, 0).unwrap()))
        }
        "yearly" => {
            let run_month = days.as_ref().and_then(|d| d.first().copied()).unwrap_or(1);
            let run_day = days.as_ref().and_then(|d| d.get(1).copied()).unwrap_or(1);
            for year_offset in 0..2 {
                let y = after.year() + year_offset;
                let date = resolve_dom_clamped(y, run_month, run_day)?;
                let candidate = at_run_time(date.and_hms_opt(0, 0, 0).unwrap());
                if candidate > after {
                    return Ok(candidate);
                }
            }
            let date = resolve_ymd_raw(after.year() + 2, run_month, run_day)?;
            Ok(at_run_time(date.and_hms_opt(0, 0, 0).unwrap()))
        }
        _ => Ok(at_run_time(after + TimeDelta::days(7))),
    }
}

fn should_auto_prior(
    schedule_type: Option<&str>,
    window: &str,
    period_end_midnight: NaiveDateTime,
    force_standard_days: Option<&str>,
) -> bool {
    let stype = schedule_type.unwrap_or("weekly");
    let (is_start, key) = match (stype, window) {
        ("monthly", "mtd") if period_end_midnight.day() == 1 => (true, 1i64),
        ("weekly", "wtd") if period_end_midnight.weekday().num_days_from_monday() == 0 => (true, 0),
        _ => (false, 0),
    };
    if !is_start {
        return false;
    }
    let forced = parse_days_json(force_standard_days).unwrap_or_default();
    !forced.contains(&key)
}

fn full_prior_bounds(
    stype: &str,
    period_end: NaiveDateTime,
    quarter_start_month: Option<i32>,
) -> NaiveDateTimePair {
    use chrono::TimeDelta;
    match stype {
        "daily" => NaiveDateTimePair(period_end - TimeDelta::days(1), period_end),
        "weekly" => {
            let wd = period_end.weekday().num_days_from_monday() as i64;
            let monday = period_end - TimeDelta::days(wd + 7);
            NaiveDateTimePair(monday, monday + TimeDelta::days(7))
        }
        "monthly" => {
            let first = period_end.with_day(1).unwrap();
            NaiveDateTimePair((first - TimeDelta::days(1)).with_day(1).unwrap(), first)
        }
        "quarterly" => {
            let qstart = quarter_start_month.unwrap_or(1);
            let mut q_months: Vec<i64> = (0..4)
                .map(|i| (i64::from(qstart) + 3 * i - 1).rem_euclid(12) + 1)
                .collect();
            q_months.sort();
            let (cur_month, cur_year) = match q_months
                .iter()
                .filter(|m| **m <= period_end.month() as i64)
                .max()
            {
                Some(m) => (*m as u32, period_end.year()),
                None => (
                    *q_months.iter().max().unwrap() as u32,
                    period_end.year() - 1,
                ),
            };
            let q_end = NaiveDate::from_ymd_opt(cur_year, cur_month, 1)
                .unwrap()
                .and_hms_opt(0, 0, 0)
                .unwrap();
            NaiveDateTimePair(add_months(q_end, -3), q_end)
        }
        "yearly" => {
            let end = NaiveDate::from_ymd_opt(period_end.year(), 1, 1)
                .unwrap()
                .and_hms_opt(0, 0, 0)
                .unwrap();
            NaiveDateTimePair(
                NaiveDate::from_ymd_opt(end.year() - 1, 1, 1)
                    .unwrap()
                    .and_hms_opt(0, 0, 0)
                    .unwrap(),
                end,
            )
        }
        _ => NaiveDateTimePair(period_end - TimeDelta::days(7), period_end),
    }
}

struct NaiveDateTimePair(NaiveDateTime, NaiveDateTime);

fn period_bounds_flexible(
    schedule_type: Option<&str>,
    quarter_start_month: Option<i32>,
    period_window: Option<&str>,
    lookback_value: Option<i32>,
    lookback_unit: Option<&str>,
    force_standard_days: Option<&str>,
    run_at: NaiveDateTime,
) -> NaiveDateTimePair {
    use chrono::TimeDelta;
    let window = period_window.unwrap_or("full_prior");
    let midnight = run_at.date().and_hms_opt(0, 0, 0).unwrap();
    let period_end = if window == "full_prior" {
        midnight
    } else {
        run_at
    };
    if (window == "mtd" || window == "wtd")
        && should_auto_prior(schedule_type, window, midnight, force_standard_days)
    {
        let stype = schedule_type.unwrap_or("weekly");
        return full_prior_bounds(stype, midnight, quarter_start_month);
    }
    match window {
        "trailing" => {
            let val = lookback_value.unwrap_or(7);
            let start = match lookback_unit.unwrap_or("days") {
                "days" => midnight - TimeDelta::days(i64::from(val)),
                "weeks" => midnight - TimeDelta::weeks(i64::from(val)),
                "months" => add_months(midnight, -val),
                "years" => {
                    let y = midnight.year() - val;
                    let d = midnight.day().min(days_in_month(y, midnight.month()));
                    NaiveDate::from_ymd_opt(y, midnight.month(), d)
                        .unwrap()
                        .and_time(midnight.time())
                }
                _ => midnight - TimeDelta::days(i64::from(val)),
            };
            NaiveDateTimePair(start, period_end)
        }
        "wtd" => {
            let wd = midnight.weekday().num_days_from_monday() as i64;
            NaiveDateTimePair(midnight - TimeDelta::days(wd), period_end)
        }
        "mtd" => NaiveDateTimePair(midnight.with_day(1).unwrap(), period_end),
        "qtd" => {
            let qstart = quarter_start_month.unwrap_or(1);
            let mut q_months: Vec<i64> = (0..4)
                .map(|i| (i64::from(qstart) + 3 * i - 1).rem_euclid(12) + 1)
                .collect();
            q_months.sort();
            let mut qm = q_months[0];
            for m in &q_months {
                if *m <= midnight.month() as i64 {
                    qm = *m;
                }
            }
            let mut start = NaiveDate::from_ymd_opt(midnight.year(), qm as u32, 1)
                .unwrap()
                .and_hms_opt(0, 0, 0)
                .unwrap();
            if qm > midnight.month() as i64 {
                start = NaiveDate::from_ymd_opt(midnight.year() - 1, qm as u32, 1)
                    .unwrap()
                    .and_hms_opt(0, 0, 0)
                    .unwrap();
            }
            NaiveDateTimePair(start, period_end)
        }
        "ytd" => NaiveDateTimePair(
            NaiveDate::from_ymd_opt(midnight.year(), 1, 1)
                .unwrap()
                .and_hms_opt(0, 0, 0)
                .unwrap(),
            period_end,
        ),
        _ => {
            let stype = schedule_type.unwrap_or("weekly");
            full_prior_bounds(stype, period_end, quarter_start_month)
        }
    }
}

fn period_bounds_legacy(periodicity: &str, run_at: NaiveDateTime) -> NaiveDateTimePair {
    use chrono::TimeDelta;
    let midnight = |dt: NaiveDateTime| dt.date().and_hms_opt(0, 0, 0).unwrap();
    match periodicity {
        "daily" => {
            let end = midnight(run_at);
            NaiveDateTimePair(end - TimeDelta::days(1), end)
        }
        "weekly" => {
            let end = midnight(run_at);
            NaiveDateTimePair(end - TimeDelta::days(7), end)
        }
        "biweekly" => {
            let end = midnight(run_at);
            NaiveDateTimePair(end - TimeDelta::days(14), end)
        }
        "monthly" => {
            let end = midnight(run_at).with_day(1).unwrap();
            NaiveDateTimePair((end - TimeDelta::days(1)).with_day(1).unwrap(), end)
        }
        "quarterly" => {
            let end = midnight(run_at).with_day(1).unwrap();
            let start = if end.month() <= 3 {
                NaiveDate::from_ymd_opt(end.year() - 1, end.month() + 9, 1)
                    .unwrap()
                    .and_hms_opt(0, 0, 0)
                    .unwrap()
            } else {
                NaiveDate::from_ymd_opt(end.year(), end.month() - 3, 1)
                    .unwrap()
                    .and_hms_opt(0, 0, 0)
                    .unwrap()
            };
            NaiveDateTimePair(start, end)
        }
        "yearly" => {
            let end = NaiveDate::from_ymd_opt(run_at.year(), 1, 1)
                .unwrap()
                .and_hms_opt(0, 0, 0)
                .unwrap();
            NaiveDateTimePair(
                NaiveDate::from_ymd_opt(end.year() - 1, 1, 1)
                    .unwrap()
                    .and_hms_opt(0, 0, 0)
                    .unwrap(),
                end,
            )
        }
        _ => NaiveDateTimePair(run_at - TimeDelta::days(7), run_at),
    }
}

fn ordinal(n: i64) -> String {
    let suffix = if (11..=13).contains(&n.rem_euclid(100)) {
        "th"
    } else {
        match n.rem_euclid(10) {
            1 => "st",
            2 => "nd",
            3 => "rd",
            _ => "th",
        }
    };
    format!("{n}{suffix}")
}

fn build_periodicity_label(
    schedule_type: &str,
    schedule_days: Option<&str>,
    quarter_start_month: Option<i32>,
    period_window: &str,
    lookback_value: Option<i32>,
    lookback_unit: Option<String>,
    force_standard_days: Option<&str>,
) -> Result<String, ApiError> {
    let days = parse_days_json(schedule_days);
    let forced = parse_days_json(force_standard_days).unwrap_or_default();
    let is_auto_prior = |day_val: i64| -> bool {
        if forced.contains(&day_val) {
            return false;
        }
        if schedule_type == "monthly" && period_window == "mtd" {
            return day_val == 1;
        }
        if schedule_type == "weekly" && period_window == "wtd" {
            return day_val == 0;
        }
        false
    };
    let sched_part = match schedule_type {
        "daily" => "Daily".to_string(),
        "weekly" => match &days {
            Some(d) if !d.is_empty() => {
                let mut s = d.clone();
                s.sort();
                let names: Vec<String> = s
                    .iter()
                    .filter(|d| matches!(*d, 0..=6))
                    .map(|d| {
                        let mut name = WEEKDAY_NAMES[*d as usize].to_string();
                        if is_auto_prior(*d) {
                            name.push_str(" (wrap-up)");
                        }
                        name
                    })
                    .collect();
                format!("Every {}", names.join(", "))
            }
            _ => "Weekly".to_string(),
        },
        "monthly" => match &days {
            Some(d) if !d.is_empty() => {
                let mut s = d.clone();
                s.sort_by_key(|x| (*x == -1, *x));
                let strs: Vec<String> = s
                    .iter()
                    .map(|d| {
                        if *d == -1 {
                            "last".to_string()
                        } else {
                            let mut label = ordinal(*d);
                            if is_auto_prior(*d) {
                                label.push_str(" (wrap-up)");
                            }
                            label
                        }
                    })
                    .collect();
                format!("Monthly on {}", strs.join(" & "))
            }
            _ => "Monthly".to_string(),
        },
        "quarterly" => {
            let qm = quarter_start_month.unwrap_or(1);
            let name = MONTH_NAMES
                .get(usize::try_from(qm).unwrap_or(usize::MAX))
                .ok_or_else(|| ApiError::internal(format!("Invalid month: {qm}")))?;
            let run_day = days.as_ref().and_then(|d| d.first().copied()).unwrap_or(1);
            format!("Quarterly from {name}, day {run_day}")
        }
        "yearly" => match &days {
            Some(d) if d.len() >= 2 => {
                let (m, day) = (d[0], d[1]);
                // MONTH_NAMES[m] raises IndexError (500) for m outside 1-12.
                let name = MONTH_NAMES
                    .get(usize::try_from(m).unwrap_or(usize::MAX))
                    .ok_or_else(|| ApiError::internal(format!("Invalid month: {m}")))?;
                format!("Yearly on {name} {day}")
            }
            _ => "Yearly".to_string(),
        },
        _ => {
            if schedule_type.is_empty() {
                "Custom".to_string()
            } else {
                let mut c = schedule_type.chars();
                match c.next() {
                    Some(f) => f.to_uppercase().collect::<String>() + &c.as_str().to_lowercase(),
                    None => "Custom".to_string(),
                }
            }
        }
    };
    let window_part = if period_window == "trailing" {
        match lookback_value {
            Some(v) => {
                let unit = lookback_unit.unwrap_or_else(|| "days".to_string());
                let abbrev = match unit.as_str() {
                    "days" => "d",
                    "weeks" => "w",
                    "months" => "mo",
                    "years" => "y",
                    _ => unit.as_str(),
                };
                format!("trailing {v}{abbrev}")
            }
            // WINDOW_LABELS["trailing"] is None -> f-string renders "None".
            None => "None".to_string(),
        }
    } else {
        window_label(period_window).to_string()
    };
    Ok(format!("{sched_part} - {window_part}"))
}

// ---------------------------------------------------------------------------
// Body validation (pydantic v2 lax shapes; field order = schema order, model
// validators run only when all fields pass)
// ---------------------------------------------------------------------------

type Pattern = Option<(&'static str, fn(&str) -> bool)>;

fn missing(errors: &mut Errors, whole: &Map<String, Value>, name: &str) {
    errors.push(json!({"type": "missing", "loc": ["body", name],
        "msg": "Field required", "input": whole}));
}

fn check_str_len(
    errors: &mut Errors,
    name: &str,
    sub: Option<serde_json::Value>,
    s: &str,
    min_len: Option<usize>,
    max_len: Option<usize>,
) -> bool {
    let loc = match &sub {
        Some(idx) => json!(["body", name, idx]),
        None => json!(["body", name]),
    };
    let len = s.chars().count();
    if let Some(m) = min_len
        && len < m
    {
        errors.push(json!({"type": "string_too_short", "loc": loc,
            "msg": format!("String should have at least {m} character{}",
                if m == 1 { "" } else { "s" }),
            "input": s, "ctx": {"min_length": m}}));
        return false;
    }
    if let Some(m) = max_len
        && len > m
    {
        errors.push(json!({"type": "string_too_long", "loc": loc,
            "msg": format!("String should have at most {m} character{}",
                if m == 1 { "" } else { "s" }),
            "input": s, "ctx": {"max_length": m}}));
        return false;
    }
    true
}

fn check_pattern(
    errors: &mut Errors,
    name: &str,
    sub: Option<serde_json::Value>,
    s: &str,
    pattern: &str,
    matches: bool,
) -> bool {
    if matches {
        return true;
    }
    let loc = match &sub {
        Some(idx) => json!(["body", name, idx]),
        None => json!(["body", name]),
    };
    errors.push(json!({"type": "string_pattern_mismatch", "loc": loc,
        "msg": format!("String should match pattern '{pattern}'"),
        "input": s, "ctx": {"pattern": pattern}}));
    false
}

/// Required string with optional length/pattern checks.
#[allow(clippy::too_many_arguments)]
fn v_req_str(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    whole: &Map<String, Value>,
    name: &str,
    min_len: Option<usize>,
    max_len: Option<usize>,
    pattern: Pattern,
) -> Option<String> {
    match obj.get(name) {
        None => {
            missing(errors, whole, name);
            None
        }
        Some(Value::String(s)) => {
            let mut ok = check_str_len(errors, name, None, s, min_len, max_len);
            if let Some((pat, f)) = pattern {
                ok = check_pattern(errors, name, None, s, pat, f(s)) && ok;
            }
            if ok { Some(s.clone()) } else { None }
        }
        Some(v) => {
            errors.push(json!({"type": "string_type", "loc": ["body", name],
                "msg": "Input should be a valid string", "input": v}));
            None
        }
    }
}

/// Optional string with a default: absent-or-null yields the default.
/// (Used for `Optional[...] = <default>` create fields where None falls
/// through to an `or`-fallback.)
#[allow(clippy::too_many_arguments)]
fn v_def_str(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    name: &str,
    default: &str,
    min_len: Option<usize>,
    max_len: Option<usize>,
    pattern: Pattern,
) -> Option<String> {
    match obj.get(name) {
        None | Some(Value::Null) => Some(default.to_string()),
        Some(Value::String(s)) => {
            let mut ok = check_str_len(errors, name, None, s, min_len, max_len);
            if let Some((pat, f)) = pattern {
                ok = check_pattern(errors, name, None, s, pat, f(s)) && ok;
            }
            if ok { Some(s.clone()) } else { None }
        }
        Some(v) => {
            errors.push(json!({"type": "string_type", "loc": ["body", name],
                "msg": "Input should be a valid string", "input": v}));
            None
        }
    }
}

/// Non-optional field with a default: absent yields the default, explicit
/// null is a type error (e.g. `period_window: str = "full_prior"`).
#[allow(clippy::too_many_arguments)]
fn v_reqdef_str(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    name: &str,
    default: &str,
    min_len: Option<usize>,
    max_len: Option<usize>,
    pattern: Pattern,
) -> Option<String> {
    match obj.get(name) {
        None => Some(default.to_string()),
        Some(Value::Null) => {
            errors.push(json!({"type": "string_type", "loc": ["body", name],
                "msg": "Input should be a valid string", "input": Value::Null}));
            None
        }
        Some(Value::String(s)) => {
            let mut ok = check_str_len(errors, name, None, s, min_len, max_len);
            if let Some((pat, f)) = pattern {
                ok = check_pattern(errors, name, None, s, pat, f(s)) && ok;
            }
            if ok { Some(s.clone()) } else { None }
        }
        Some(v) => {
            errors.push(json!({"type": "string_type", "loc": ["body", name],
                "msg": "Input should be a valid string", "input": v}));
            None
        }
    }
}

/// Optional string kept as `Option<String>` (absent-or-null -> None).
fn v_opt_str(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    name: &str,
    min_len: Option<usize>,
    max_len: Option<usize>,
    pattern: Pattern,
) -> Option<Option<String>> {
    match obj.get(name) {
        None | Some(Value::Null) => Some(None),
        Some(Value::String(s)) => {
            let mut ok = check_str_len(errors, name, None, s, min_len, max_len);
            if let Some((pat, f)) = pattern {
                ok = check_pattern(errors, name, None, s, pat, f(s)) && ok;
            }
            if ok { Some(Some(s.clone())) } else { None }
        }
        Some(v) => {
            errors.push(json!({"type": "string_type", "loc": ["body", name],
                "msg": "Input should be a valid string", "input": v}));
            None
        }
    }
}

enum FBound {
    Ge(f64, Value),
    Gt(f64, Value),
    Le(f64, Value),
}

fn check_float_bounds(
    errors: &mut Errors,
    loc: Value,
    input: &Value,
    f: f64,
    bounds: &[FBound],
) -> bool {
    for b in bounds {
        match b {
            FBound::Ge(g, ctx) => {
                if f < *g {
                    errors.push(json!({"type": "greater_than_equal", "loc": loc,
                        "msg": format!("Input should be greater than or equal to {g}"),
                        "input": input, "ctx": {"ge": ctx}}));
                    return false;
                }
            }
            FBound::Gt(g, ctx) => {
                if f <= *g {
                    errors.push(json!({"type": "greater_than", "loc": loc,
                        "msg": format!("Input should be greater than {g}"),
                        "input": input, "ctx": {"gt": ctx}}));
                    return false;
                }
            }
            FBound::Le(l, ctx) => {
                if f > *l {
                    errors.push(json!({"type": "less_than_equal", "loc": loc,
                        "msg": format!("Input should be less than or equal to {l}"),
                        "input": input, "ctx": {"le": ctx}}));
                    return false;
                }
            }
        }
    }
    true
}

fn parse_float_field(errors: &mut Errors, name: &str, v: &Value) -> Option<f64> {
    let loc = json!(["body", name]);
    match jbody::parse_lax_float(v) {
        Err("float_type") => {
            errors.push(json!({"type": "float_type", "loc": loc,
                "msg": "Input should be a valid number", "input": v}));
            None
        }
        Err(_) => {
            errors.push(json!({"type": "float_parsing", "loc": loc,
                "msg": "Input should be a valid number, unable to parse string as a number",
                "input": v}));
            None
        }
        Ok(f) => Some(f),
    }
}

/// Required float with bounds.
fn v_req_float(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    whole: &Map<String, Value>,
    name: &str,
    bounds: &[FBound],
) -> Option<f64> {
    match obj.get(name) {
        None => {
            missing(errors, whole, name);
            None
        }
        Some(v) => {
            let f = parse_float_field(errors, name, v)?;
            if check_float_bounds(errors, json!(["body", name]), v, f, bounds) {
                Some(f)
            } else {
                None
            }
        }
    }
}

/// Optional float (`None` default): absent-or-null -> None.
fn v_opt_float(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    name: &str,
    bounds: &[FBound],
) -> Option<Option<f64>> {
    match obj.get(name) {
        None | Some(Value::Null) => Some(None),
        Some(v) => {
            let f = parse_float_field(errors, name, v)?;
            if check_float_bounds(errors, json!(["body", name]), v, f, bounds) {
                Some(Some(f))
            } else {
                None
            }
        }
    }
}

/// Optional float with a default: absent-or-null -> default.
fn v_def_float(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    name: &str,
    default: f64,
    bounds: &[FBound],
) -> Option<f64> {
    match obj.get(name) {
        None | Some(Value::Null) => Some(default),
        Some(v) => {
            let f = parse_float_field(errors, name, v)?;
            if check_float_bounds(errors, json!(["body", name]), v, f, bounds) {
                Some(f)
            } else {
                None
            }
        }
    }
}

/// Non-optional float with a default: absent -> default, null -> type error.
fn v_reqdef_float(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    name: &str,
    default: f64,
    bounds: &[FBound],
) -> Option<f64> {
    match obj.get(name) {
        None => Some(default),
        Some(v) => {
            let f = parse_float_field(errors, name, v)?;
            if check_float_bounds(errors, json!(["body", name]), v, f, bounds) {
                Some(f)
            } else {
                None
            }
        }
    }
}

fn parse_int_field(errors: &mut Errors, name: &str, v: &Value) -> Option<i64> {
    let loc = json!(["body", name]);
    match jbody::parse_lax_int(v) {
        Err(kind) => {
            let msg = match kind {
                "int_parsing" => {
                    "Input should be a valid integer, unable to parse string as an integer"
                }
                "int_from_float" => {
                    "Input should be a valid integer, got a number with a fractional part"
                }
                _ => "Input should be a valid integer",
            };
            errors.push(json!({"type": kind, "loc": loc, "msg": msg, "input": v}));
            None
        }
        Ok(n) => Some(n),
    }
}

fn check_int_bounds(
    errors: &mut Errors,
    name: &str,
    input: &Value,
    n: i64,
    ge: Option<i64>,
    le: Option<i64>,
) -> bool {
    let loc = json!(["body", name]);
    if let Some(g) = ge
        && n < g
    {
        errors.push(json!({"type": "greater_than_equal", "loc": loc,
            "msg": format!("Input should be greater than or equal to {g}"),
            "input": input, "ctx": {"ge": g}}));
        return false;
    }
    if let Some(l) = le
        && n > l
    {
        errors.push(json!({"type": "less_than_equal", "loc": loc,
            "msg": format!("Input should be less than or equal to {l}"),
            "input": input, "ctx": {"le": l}}));
        return false;
    }
    true
}

/// Required int with bounds.
fn v_req_int(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    whole: &Map<String, Value>,
    name: &str,
    ge: Option<i64>,
    le: Option<i64>,
) -> Option<i64> {
    match obj.get(name) {
        None => {
            missing(errors, whole, name);
            None
        }
        Some(v) => {
            let n = parse_int_field(errors, name, v)?;
            if check_int_bounds(errors, name, v, n, ge, le) {
                Some(n)
            } else {
                None
            }
        }
    }
}

/// Optional int (`None` default): absent-or-null -> None.
fn v_opt_int(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    name: &str,
    ge: Option<i64>,
    le: Option<i64>,
) -> Option<Option<i64>> {
    match obj.get(name) {
        None | Some(Value::Null) => Some(None),
        Some(v) => {
            let n = parse_int_field(errors, name, v)?;
            if check_int_bounds(errors, name, v, n, ge, le) {
                Some(Some(n))
            } else {
                None
            }
        }
    }
}

/// Optional int with a default: absent-or-null -> default.
fn v_def_int(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    name: &str,
    default: i64,
    ge: Option<i64>,
    le: Option<i64>,
) -> Option<i64> {
    match obj.get(name) {
        None | Some(Value::Null) => Some(default),
        Some(v) => {
            let n = parse_int_field(errors, name, v)?;
            if check_int_bounds(errors, name, v, n, ge, le) {
                Some(n)
            } else {
                None
            }
        }
    }
}

fn parse_bool_field(errors: &mut Errors, name: &str, v: &Value) -> Option<bool> {
    let loc = json!(["body", name]);
    match jbody::parse_lax_bool(v) {
        Ok(b) => Some(b),
        Err("bool_type") => {
            errors.push(json!({"type": "bool_type", "loc": loc,
                "msg": "Input should be a valid boolean", "input": v}));
            None
        }
        Err(_) => {
            errors.push(json!({"type": "bool_parsing", "loc": loc,
                "msg": "Input should be a valid boolean, unable to interpret input", "input": v}));
            None
        }
    }
}

/// Non-optional bool with a default: absent -> default, null -> type error.
fn v_reqdef_bool(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    name: &str,
    default: bool,
) -> Option<bool> {
    match obj.get(name) {
        None => Some(default),
        Some(v) => parse_bool_field(errors, name, v),
    }
}

/// Optional bool (`None` default): absent-or-null -> None.
fn v_opt_bool(errors: &mut Errors, obj: &Map<String, Value>, name: &str) -> Option<Option<bool>> {
    match obj.get(name) {
        None | Some(Value::Null) => Some(None),
        Some(v) => parse_bool_field(errors, name, v).map(Some),
    }
}

/// Optional bool with a default: absent-or-null -> default.
fn v_def_bool(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    name: &str,
    default: bool,
) -> Option<bool> {
    match obj.get(name) {
        None | Some(Value::Null) => Some(default),
        Some(v) => parse_bool_field(errors, name, v),
    }
}

/// Optional datetime (`None` default): absent-or-null -> None; otherwise
/// pydantic-style parsing normalized to naive UTC.
fn v_opt_datetime(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    name: &str,
) -> Option<Option<NaiveDateTime>> {
    match obj.get(name) {
        None | Some(Value::Null) => Some(None),
        Some(Value::String(s)) => match crate::params::parse_py_datetime(s) {
            Ok(dt) => Some(Some(dt)),
            Err(e) => {
                errors.push(json!({
                    "type": "datetime_from_date_parsing", "loc": ["body", name],
                    "msg": format!("Input should be a valid datetime or date, {e}"),
                    "input": s, "ctx": {"error": e},
                }));
                None
            }
        },
        Some(v) => {
            // Pydantic datetimes from numbers/bools: numbers are NOT valid
            // datetime inputs (only str/bytes/datetime/date); bool is not
            // valid either. Both surface as datetime_from_date_parsing?
            // Probed against live Python in the parity suite.
            errors.push(json!({
                "type": "datetime_from_date_parsing", "loc": ["body", name],
                "msg": "Input should be a valid datetime or date, input is not a valid datetime",
                "input": v,
            }));
            None
        }
    }
}

/// Required list of lax ints with length bounds.
fn v_req_list_int(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    whole: &Map<String, Value>,
    name: &str,
    min_len: Option<usize>,
    max_len: Option<usize>,
) -> Option<Vec<i64>> {
    let items = match obj.get(name) {
        None => {
            missing(errors, whole, name);
            return None;
        }
        Some(Value::Array(items)) => items,
        Some(v) => {
            errors.push(json!({"type": "list_type", "loc": ["body", name],
                "msg": "Input should be a valid list", "input": v}));
            return None;
        }
    };
    v_list_int_items(errors, name, items, min_len, max_len)
}

/// Optional list of lax ints (`None` default): absent-or-null -> None.
fn v_opt_list_int(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    name: &str,
    min_len: Option<usize>,
    max_len: Option<usize>,
) -> Option<Option<Vec<i64>>> {
    match obj.get(name) {
        None | Some(Value::Null) => Some(None),
        Some(Value::Array(items)) => {
            v_list_int_items(errors, name, items, min_len, max_len).map(Some)
        }
        Some(v) => {
            errors.push(json!({"type": "list_type", "loc": ["body", name],
                "msg": "Input should be a valid list", "input": v}));
            None
        }
    }
}

fn v_list_int_items(
    errors: &mut Errors,
    name: &str,
    items: &[Value],
    min_len: Option<usize>,
    max_len: Option<usize>,
) -> Option<Vec<i64>> {
    let mut out = Vec::with_capacity(items.len());
    let mut ok = true;
    for (i, item) in items.iter().enumerate() {
        match jbody::parse_lax_int(item) {
            Err(kind) => {
                let msg = match kind {
                    "int_parsing" => {
                        "Input should be a valid integer, unable to parse string as an integer"
                    }
                    "int_from_float" => {
                        "Input should be a valid integer, got a number with a fractional part"
                    }
                    _ => "Input should be a valid integer",
                };
                errors.push(json!({"type": kind, "loc": ["body", name, i],
                    "msg": msg, "input": item}));
                ok = false;
            }
            Ok(n) => out.push(n),
        }
    }
    if let Some(m) = min_len
        && items.len() < m
    {
        errors.push(json!({"type": "too_short", "loc": ["body", name],
            "msg": format!("Data should have at least {m} item{}",
                if m == 1 { "" } else { "s" }),
            "input": items, "ctx": {"min_length": m}}));
        ok = false;
    }
    if let Some(m) = max_len
        && items.len() > m
    {
        errors.push(json!({"type": "too_long", "loc": ["body", name],
            "msg": format!("Data should have at most {m} item{}",
                if m == 1 { "" } else { "s" }),
            "input": items, "ctx": {"max_length": m}}));
        ok = false;
    }
    if ok { Some(out) } else { None }
}

/// Non-optional list of lax ints with a `[]` default: absent -> vec![],
/// explicit null is a type error.
fn v_def_list_int(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    name: &str,
    min_len: Option<usize>,
    max_len: Option<usize>,
) -> Option<Vec<i64>> {
    match obj.get(name) {
        None => Some(Vec::new()),
        Some(Value::Array(items)) => v_list_int_items(errors, name, items, min_len, max_len),
        Some(v) => {
            errors.push(json!({"type": "list_type", "loc": ["body", name],
                "msg": "Input should be a valid list", "input": v}));
            None
        }
    }
}

struct Recipient {
    email: String,
    color_scheme: String,
}

/// `recipients: List[RecipientItem]` with a `[]` default.
fn v_def_recipients(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    name: &str,
) -> Option<Vec<Recipient>> {
    let items = match obj.get(name) {
        None => return Some(Vec::new()),
        Some(Value::Array(items)) => items,
        Some(v) => {
            errors.push(json!({"type": "list_type", "loc": ["body", name],
                "msg": "Input should be a valid list", "input": v}));
            return None;
        }
    };
    let mut out = Vec::with_capacity(items.len());
    let mut ok = true;
    for (i, item) in items.iter().enumerate() {
        let map = match item {
            Value::Object(m) => m,
            _ => {
                errors.push(json!({
                    "type": "model_type", "loc": ["body", name, i],
                    "msg": "Input should be a valid dictionary or instance of RecipientItem",
                    "input": item, "ctx": {"class_name": "RecipientItem"}}));
                ok = false;
                continue;
            }
        };
        // Pydantic validates every field and collects all item errors.
        let email = match map.get("email") {
            None => {
                errors.push(json!({"type": "missing", "loc": ["body", name, i, "email"],
                    "msg": "Field required", "input": item}));
                ok = false;
                None
            }
            Some(Value::String(em)) => {
                if em.chars().count() < 5 {
                    errors.push(json!({"type": "string_too_short",
                        "loc": ["body", name, i, "email"],
                        "msg": "String should have at least 5 characters",
                        "input": em, "ctx": {"min_length": 5}}));
                    ok = false;
                    None
                } else {
                    Some(em.clone())
                }
            }
            Some(v) => {
                errors.push(json!({"type": "string_type",
                    "loc": ["body", name, i, "email"],
                    "msg": "Input should be a valid string", "input": v}));
                ok = false;
                None
            }
        };
        let color = match map.get("color_scheme") {
            None => Some("dark".to_string()),
            Some(Value::String(cs)) => {
                if !matches!(cs.as_str(), "dark" | "clean") {
                    errors.push(json!({"type": "string_pattern_mismatch",
                        "loc": ["body", name, i, "color_scheme"],
                        "msg": "String should match pattern '^(dark|clean)$'",
                        "input": cs, "ctx": {"pattern": "^(dark|clean)$"}}));
                    ok = false;
                    None
                } else {
                    Some(cs.clone())
                }
            }
            Some(v) => {
                errors.push(json!({"type": "string_type",
                    "loc": ["body", name, i, "color_scheme"],
                    "msg": "Input should be a valid string", "input": v}));
                ok = false;
                None
            }
        };
        if let (Some(email), Some(color_scheme)) = (email, color) {
            out.push(Recipient {
                email,
                color_scheme,
            });
        } else {
            ok = false;
        }
    }
    if ok { Some(out) } else { None }
}

/// Optional recipients (`None` default, update path): absent-or-null ->
/// None; otherwise a validated list (null items etc. are item errors).
fn v_opt_recipients(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    name: &str,
) -> Option<Option<Vec<Recipient>>> {
    match obj.get(name) {
        None | Some(Value::Null) => Some(None),
        Some(Value::Array(_)) => {
            // Reuse the default-list parser for item shapes; absence of the
            // key is the only `None` source here.
            let mut tmp = Map::new();
            tmp.insert(name.to_string(), obj.get(name).unwrap().clone());
            v_def_recipients(errors, &tmp, name).map(Some)
        }
        Some(v) => {
            errors.push(json!({"type": "list_type", "loc": ["body", name],
                "msg": "Input should be a valid list", "input": v}));
            None
        }
    }
}

// ---------------------------------------------------------------------------
// Access helpers (report_access.py + _resolve_report_user_id)
// ---------------------------------------------------------------------------

/// Lax path int (pydantic v2 lax: "5.0" parses, underscores ok). Huge ids
/// become i64::MAX and 500 at the integer-column bind, exactly like asyncpg's
/// int4 overflow in Python.
fn path_int(errors: &mut Errors, name: &str, raw: &str) -> Option<i64> {
    match crate::params::parse_py_int(raw) {
        Some(crate::params::PyInt::Small(v)) => Some(v),
        Some(crate::params::PyInt::Big { .. }) => Some(i64::MAX),
        None => {
            errors.push(json!({
                "type": "int_parsing", "loc": ["path", name],
                "msg": "Input should be a valid integer, unable to parse string as an integer",
                "input": raw,
            }));
            None
        }
    }
}

/// Lax query account id: absent -> None (no error); present -> the int.
/// Values that overflow i32 500 at the integer-column bind (via i32col),
/// exactly like asyncpg's int4 overflow in Python.
fn qacct(errors: &mut Errors, map: &HashMap<String, String>, name: &str) -> Option<Option<i64>> {
    let raw = match map.get(name) {
        None => return Some(None),
        Some(r) => r,
    };
    match crate::params::parse_py_int(raw) {
        Some(crate::params::PyInt::Small(v)) => Some(Some(v)),
        Some(crate::params::PyInt::Big { negative, digits }) => {
            let v: i128 = digits.parse().unwrap_or(i128::MAX);
            let v = if negative { -v } else { v };
            Some(Some(
                v.clamp(i128::from(i64::MIN), i128::from(i64::MAX)) as i64
            ))
        }
        None => {
            errors.push(json!({
                "type": "int_parsing", "loc": ["query", name],
                "msg": "Input should be a valid integer, unable to parse string as an integer",
                "input": raw,
            }));
            None
        }
    }
}

/// `_resolve_report_user_id`: reads resolve to the account OWNER's user_id so
/// members see the owner's rows; unknown/inaccessible accounts are 404.
async fn resolve_report_user_id(
    db: &sqlx::PgPool,
    current_user_id: i32,
    account_id: Option<i64>,
) -> Result<i32, ApiError> {
    match account_id {
        None => Ok(current_user_id),
        Some(aid) => {
            // i32col first: asyncpg's int4 bind overflows on huge ids (500).
            let aid32 = i32col(aid)?;
            let owner: Option<Option<i32>> = sqlx::query_scalar(
                "SELECT user_id FROM trading.accounts WHERE id = $1 AND (user_id = $2                  OR id IN (SELECT account_id FROM auth.account_memberships                  WHERE user_id = $2 AND (expires_at IS NULL                  OR expires_at > (now() AT TIME ZONE 'utc'))))",
            )
            .bind(aid32)
            .bind(current_user_id)
            .fetch_optional(db)
            .await?;
            match owner {
                Some(Some(uid)) => Ok(uid),
                _ => Err(ApiError::not_found(format!(
                    "Account {aid} not found or not accessible"
                ))),
            }
        }
    }
}

/// `_resolve_write_user_id`: creates attribute rows to the account owner;
/// unmanaged accounts are 403.
async fn resolve_write_user_id(
    db: &sqlx::PgPool,
    current_user_id: i32,
    account_id: Option<i64>,
) -> Result<i32, ApiError> {
    match account_id {
        None => Ok(current_user_id),
        Some(aid) => {
            // i32col first: asyncpg's int4 bind overflows on huge ids (500).
            let aid32 = i32col(aid)?;
            let owner: Option<Option<i32>> = sqlx::query_scalar(
                "SELECT user_id FROM trading.accounts WHERE id = $1 AND (user_id = $2                  OR id IN (SELECT account_id FROM auth.account_memberships                  WHERE user_id = $2 AND role IN ('owner', 'manager') AND (expires_at IS NULL                  OR expires_at > (now() AT TIME ZONE 'utc'))))",
            )
            .bind(aid32)
            .bind(current_user_id)
            .fetch_optional(db)
            .await?;
            match owner {
                Some(Some(uid)) => Ok(uid),
                _ => Err(ApiError::forbidden("Insufficient access to account")),
            }
        }
    }
}

async fn fetch_goal(db: &sqlx::PgPool, goal_id: i32) -> Result<Option<GoalRow>, ApiError> {
    sqlx::query_as(&format!(
        "SELECT {GOAL_COLUMNS} FROM reporting.report_goals WHERE id = $1"
    ))
    .bind(goal_id)
    .fetch_optional(db)
    .await
    .map_err(ApiError::from)
}

/// `get_accessible_goal`: owner rows, or rows owned by someone sharing an
/// accessible account with the caller. Otherwise 404.
async fn get_accessible_goal(
    db: &sqlx::PgPool,
    goal_id: i64,
    current_user_id: i32,
) -> Result<GoalRow, ApiError> {
    let gid = i32col(goal_id)?;
    let goal = fetch_goal(db, gid).await?;
    let Some(goal) = goal else {
        return Err(ApiError::not_found("Goal not found"));
    };
    if goal.user_id == current_user_id {
        return Ok(goal);
    }
    // Another user's goal: readable iff the caller can access an account
    // owned by that user (and it isn't the caller's own account).
    let accessible = accessible_account_ids(db, current_user_id).await?;
    if accessible.is_empty() {
        return Err(ApiError::not_found("Goal not found"));
    }
    let row: Option<(i32,)> = sqlx::query_as(
        "SELECT 1 FROM trading.accounts WHERE user_id = $1 AND user_id != $2 \
         AND id = ANY($3)",
    )
    .bind(goal.user_id)
    .bind(current_user_id)
    .bind(&accessible)
    .fetch_optional(db)
    .await?;
    if row.is_some() {
        Ok(goal)
    } else {
        Err(ApiError::not_found("Goal not found"))
    }
}

/// `get_writable_goal`: 404 when not readable at all, 403 when readable but
/// the caller's membership on the goal's account is not manager/owner.
async fn get_writable_goal(
    db: &sqlx::PgPool,
    goal_id: i64,
    user: &CurrentUser,
) -> Result<GoalRow, ApiError> {
    let goal = get_accessible_goal(db, goal_id, user.user.id).await?;
    if goal.user_id == user.user.id {
        return Ok(goal);
    }
    let mgr = manager_account_ids(db, user.user.id).await?;
    match goal.account_id {
        Some(aid) if mgr.contains(&aid) => Ok(goal),
        _ => Err(ApiError::forbidden(
            "Insufficient access to modify this goal",
        )),
    }
}

async fn fetch_schedule(
    db: &sqlx::PgPool,
    schedule_id: i32,
) -> Result<Option<ScheduleRow>, ApiError> {
    sqlx::query_as(&format!(
        "SELECT {SCHEDULE_COLUMNS} FROM reporting.report_schedules WHERE id = $1"
    ))
    .bind(schedule_id)
    .fetch_optional(db)
    .await
    .map_err(ApiError::from)
}

async fn schedule_goal_ids(db: &sqlx::PgPool, schedule_id: i32) -> Result<Vec<i32>, ApiError> {
    let rows: Vec<(i32,)> = sqlx::query_as(
        "SELECT goal_id FROM reporting.report_schedule_goals WHERE schedule_id = $1",
    )
    .bind(schedule_id)
    .fetch_all(db)
    .await?;
    Ok(rows.into_iter().map(|(g,)| g).collect())
}

/// `get_writable_schedule` (+ the read side used by generate/preview):
/// any existing id resolves; non-owners need a manager membership on the
/// schedule's account. Returns (schedule, effective_user_id).
async fn get_writable_schedule(
    db: &sqlx::PgPool,
    schedule_id: i64,
    user: &CurrentUser,
) -> Result<(ScheduleRow, i32), ApiError> {
    let sid = i32col(schedule_id)?;
    let schedule = fetch_schedule(db, sid).await?;
    let Some(schedule) = schedule else {
        return Err(ApiError::not_found("Schedule not found"));
    };
    let sched_uid = schedule.user_id;
    if sched_uid == user.user.id {
        return Ok((schedule, sched_uid));
    }
    let mgr = manager_account_ids(db, user.user.id).await?;
    match schedule.account_id {
        Some(aid) if mgr.contains(&aid) => Ok((schedule, sched_uid)),
        _ => Err(ApiError::forbidden("Insufficient access to schedule")),
    }
}

async fn fetch_accessible_report(
    db: &sqlx::PgPool,
    report_id: i32,
    current_user_id: i32,
) -> Result<Option<ReportRow>, ApiError> {
    let row: Option<ReportRow> = sqlx::query_as(
        "SELECT r.id, r.user_id, r.account_id, r.schedule_id, s.name AS schedule_name, \
         r.period_start, r.period_end, r.periodicity, r.report_data, r.html_content, \
         r.pdf_content, r.ai_summary, r.ai_provider_used, r.delivery_status, \
         r.delivered_at, r.delivery_recipients, r.generation_status, \
         r.generation_error, r.created_at \
         FROM reporting.reports r LEFT JOIN reporting.report_schedules s \
         ON s.id = r.schedule_id WHERE r.id = $1",
    )
    .bind(report_id)
    .fetch_optional(db)
    .await?;
    let Some(row) = row else { return Ok(None) };
    if row.user_id == current_user_id {
        return Ok(Some(row));
    }
    let accessible = accessible_account_ids(db, current_user_id).await?;
    if accessible.is_empty() {
        return Ok(None);
    }
    let shared: Option<(i32,)> = sqlx::query_as(
        "SELECT 1 FROM trading.accounts WHERE user_id = $1 AND user_id != $2 \
         AND id = ANY($3)",
    )
    .bind(row.user_id)
    .bind(current_user_id)
    .bind(&accessible)
    .fetch_optional(db)
    .await?;
    Ok(if shared.is_some() { Some(row) } else { None })
}

async fn get_accessible_report(
    db: &sqlx::PgPool,
    report_id: i64,
    current_user_id: i32,
) -> Result<ReportRow, ApiError> {
    let rid = i32col(report_id)?;
    match fetch_accessible_report(db, rid, current_user_id).await? {
        Some(r) => Ok(r),
        None => Err(ApiError::not_found("Report not found")),
    }
}

// ---------------------------------------------------------------------------
// Trading metrics (report_data_service.get_user_trading_metrics)
// ---------------------------------------------------------------------------

/// Append-only snapshot vintages (trade-hold Phase 0): a day can hold
/// several captures per account; only the latest capture (max id) per
/// (account_id, snapshot_date) counts. Mirrors the Python max(id) reads
/// (`get_user_trading_metrics_vintage`, goal snapshot backfill) — without
/// it these SUMs double-count a re-captured day.
///
/// The fragments are scoped to the same user/account/date window the
/// outer query already restricts to. An unscoped
/// `SELECT MAX(id) ... GROUP BY account_id, snapshot_date` forces a
/// seq scan + hash aggregate over the WHOLE table on every narrow
/// read (measured 2026-12-20 on synthetic data with the prod indexes:
/// 43,800 rows -> 634 buffers / ~25 ms; 584,400 rows -> 696 ms, cost
/// growing with total table size; scoped: 13-23 buffers / ~0.2-1.6 ms,
/// flat). Scoping cannot change results: an account belongs to one
/// user, and the outer query only ever joins ids inside its window.
/// Binds for LATEST_CAPTURE_IDS_ON_DATE: $1 user, $2 account?, $3 date.
/// Binds for LATEST_CAPTURE_IDS_IN_RANGE: $1 user, $2 from, $3 to,
/// $4 account?.
const LATEST_CAPTURE_IDS_ON_DATE: &str = "SELECT MAX(id) FROM reporting.account_value_snapshots \
    WHERE user_id = $1 AND ($2::int IS NULL OR account_id = $2) AND snapshot_date = $3 \
    GROUP BY account_id, snapshot_date";
const LATEST_CAPTURE_IDS_IN_RANGE: &str = "SELECT MAX(id) FROM reporting.account_value_snapshots \
    WHERE user_id = $1 AND snapshot_date >= $2 AND snapshot_date <= $3 \
    AND ($4::int IS NULL OR account_id = $4) \
    GROUP BY account_id, snapshot_date";

/// Returns `(annual_return_pct, account_balance)` scoped to `user_id` and,
/// when given, a single `account_id` (HARD RULE: never just user-level).
async fn user_trading_metrics(
    db: &sqlx::PgPool,
    user_id: i32,
    is_btc: bool,
    account_id: Option<i32>,
    now: NaiveDateTime,
) -> Result<(f64, f64), ApiError> {
    let profit_col = if is_btc { "profit_quote" } else { "profit_usd" };
    let cutoff = now - chrono::TimeDelta::days(30);
    let total_profit: Option<f64> = sqlx::query_scalar(&format!(
        "SELECT COALESCE(SUM({profit_col}), 0) FROM trading.positions \
         WHERE user_id = $1 AND status = 'closed' AND closed_at >= $2 \
         AND ($3::int IS NULL OR account_id = $3)"
    ))
    .bind(user_id)
    .bind(cutoff)
    .bind(account_id)
    .fetch_one(db)
    .await?;
    let total_profit = total_profit.unwrap_or(0.0);
    let value_col = if is_btc {
        "total_value_btc"
    } else {
        "total_value_usd"
    };
    let latest: Option<NaiveDateTime> = sqlx::query_scalar(
        "SELECT MAX(snapshot_date) FROM reporting.account_value_snapshots \
         WHERE user_id = $1 AND ($2::int IS NULL OR account_id = $2)",
    )
    .bind(user_id)
    .bind(account_id)
    .fetch_one(db)
    .await?;
    let Some(latest) = latest else {
        return Ok((0.0, 0.0));
    };
    let balance: Option<f64> = sqlx::query_scalar(&format!(
        "SELECT COALESCE(SUM({value_col}), 0) FROM reporting.account_value_snapshots \
         WHERE user_id = $1 AND ($2::int IS NULL OR account_id = $2) \
         AND snapshot_date = $3 AND id IN ({LATEST_CAPTURE_IDS_ON_DATE})"
    ))
    .bind(user_id)
    .bind(account_id)
    .bind(latest)
    .fetch_one(db)
    .await?;
    let balance = balance.unwrap_or(0.0);
    if total_profit <= 0.0 || balance <= 0.0 {
        return Ok((0.0, balance));
    }
    // F4: the return comes from the income flow's own history, relative to
    // the AVERAGE snapshot balance over the same lookback — never the
    // latest point balance as a denominator, and never the compound
    // (1 + daily/balance)^365 annualization.
    let average: Option<f64> = sqlx::query_scalar(&format!(
        "SELECT AVG({value_col}) FROM reporting.account_value_snapshots \
         WHERE user_id = $1 AND ($2::int IS NULL OR account_id = $2) \
         AND snapshot_date >= $3"
    ))
    .bind(user_id)
    .bind(account_id)
    .bind(cutoff)
    .fetch_one(db)
    .await?;
    // Python: `r_avg.scalar() or account_balance` — None and 0.0 both fall
    // back to the point balance.
    let average_balance = match average {
        Some(a) if a != 0.0 => a,
        _ => balance,
    };
    Ok((
        py_round(
            annual_return_from_history(total_profit, 30.0, average_balance),
            4,
        ),
        balance,
    ))
}

/// `annual_return_from_history` (report_data_service.py): realized profit
/// over the lookback relative to the average balance over the same window.
fn annual_return_from_history(total_profit: f64, lookback_days: f64, average_balance: f64) -> f64 {
    if total_profit <= 0.0 || lookback_days <= 0.0 || average_balance <= 0.0 {
        return 0.0;
    }
    let daily_profit = total_profit / lookback_days;
    py_round(daily_profit / average_balance * 365.0 * 100.0, 4)
}

/// `realized_profit_run_rate` (report_data_service.py): total profit over
/// the lookback, scaled to the target period. It never reads a balance,
/// so a deposit vintage cannot lower it and negative profit flows
/// through (F4).
fn realized_profit_run_rate(total_profit: f64, lookback_days: f64, period_days: f64) -> f64 {
    if lookback_days <= 0.0 {
        return 0.0;
    }
    total_profit / lookback_days * period_days
}

/// Total closed-position profit over the last 30 days, scoped to
/// `user_id` and, when given, a single `account_id` (HARD RULE).
async fn closed_profit_total_30d(
    db: &sqlx::PgPool,
    user_id: i32,
    is_btc: bool,
    account_id: Option<i32>,
    now: NaiveDateTime,
) -> Result<f64, ApiError> {
    let profit_col = if is_btc { "profit_quote" } else { "profit_usd" };
    let cutoff = now - chrono::TimeDelta::days(30);
    let total: Option<f64> = sqlx::query_scalar(&format!(
        "SELECT COALESCE(SUM({profit_col}), 0) FROM trading.positions \
         WHERE user_id = $1 AND status = 'closed' AND closed_at >= $2 \
         AND ($3::int IS NULL OR account_id = $3)"
    ))
    .bind(user_id)
    .bind(cutoff)
    .bind(account_id)
    .fetch_one(db)
    .await?;
    Ok(total.unwrap_or(0.0))
}

// ---------------------------------------------------------------------------
// Query params (strict ints like FastAPI; path errors before query errors
// before body errors in the combined 422)
// ---------------------------------------------------------------------------

fn raw_query_map(raw: Option<&str>) -> HashMap<String, String> {
    let mut map = HashMap::new();
    if let Some(q) = raw {
        for (k, v) in crate::params::form_urlencoded_pairs(q) {
            map.insert(k, v);
        }
    }
    map
}

/// Absent -> default; present -> strict int with ge/le or 422.
fn qbounded(
    errors: &mut Errors,
    map: &HashMap<String, String>,
    name: &str,
    default: i64,
    ge: Option<i64>,
    le: Option<i64>,
) -> i64 {
    let raw = match map.get(name) {
        None => return default,
        Some(r) => r,
    };
    let loc = json!(["query", name]);
    let v: i64 = match crate::params::parse_py_int(raw) {
        Some(crate::params::PyInt::Small(v)) => v,
        // Unbounded in Python: bigger than any bound, smaller than none.
        Some(crate::params::PyInt::Big { .. }) => {
            if let Some(l) = le {
                errors.push(json!({"type": "less_than_equal", "loc": loc,
                    "msg": format!("Input should be less than or equal to {l}"),
                    "input": raw, "ctx": {"le": l}}));
                return default;
            }
            i64::MAX
        }
        None => {
            errors.push(json!({
                "type": "int_parsing", "loc": ["query", name],
                "msg": "Input should be a valid integer, unable to parse string as an integer",
                "input": raw,
            }));
            return default;
        }
    };
    if let Some(g) = ge
        && v < g
    {
        errors.push(json!({"type": "greater_than_equal", "loc": loc,
            "msg": format!("Input should be greater than or equal to {g}"),
            "input": raw, "ctx": {"ge": g}}));
        return default;
    }
    if let Some(l) = le
        && v > l
    {
        errors.push(json!({"type": "less_than_equal", "loc": loc,
            "msg": format!("Input should be less than or equal to {l}"),
            "input": raw, "ctx": {"le": l}}));
        return default;
    }
    v
}

// ---------------------------------------------------------------------------
// Handlers
// ---------------------------------------------------------------------------

const AI_PROVIDER_OPTIONS: [(&str, &str, &str); 5] = [
    ("claude", "Claude (Anthropic)", "claude"),
    ("openai", "OpenAI (GPT)", "openai"),
    ("gemini", "Google Gemini", "gemini"),
    ("grok", "xAI (Grok)", "grok"),
    ("groq", "Groq (gpt-oss 120B)", "groq"),
];

/// GET /api/reports/ai-providers
async fn get_ai_providers(
    State(state): State<AppState>,
    user: CurrentUser,
) -> ApiResult<Json<Value>> {
    let rows: Vec<(String,)> = sqlx::query_as(
        "SELECT provider FROM content.ai_provider_credentials \
         WHERE user_id = $1 AND is_active IS TRUE AND api_key IS NOT NULL",
    )
    .bind(user.user.id)
    .fetch_all(&state.db)
    .await?;
    let configured: std::collections::HashSet<&str> = rows.iter().map(|(p,)| p.as_str()).collect();
    let providers: Vec<Value> = AI_PROVIDER_OPTIONS
        .iter()
        .map(|(value, label, cred)| {
            json!({"value": value, "label": label, "configured": configured.contains(cred)})
        })
        .collect();
    Ok(Json(json!({"providers": providers})))
}

async fn goals_for_list(
    db: &sqlx::PgPool,
    uid: i32,
    account_id: Option<i32>,
) -> Result<Vec<GoalRow>, ApiError> {
    sqlx::query_as(&format!(
        "SELECT {GOAL_COLUMNS} FROM reporting.report_goals \
         WHERE user_id = $1 AND ($2::int IS NULL OR account_id = $2) \
         ORDER BY created_at DESC"
    ))
    .bind(uid)
    .bind(account_id)
    .fetch_all(db)
    .await
    .map_err(ApiError::from)
}

async fn items_for_goals(
    db: &sqlx::PgPool,
    goal_ids: &[i32],
) -> Result<HashMap<i32, Vec<ExpenseRow>>, ApiError> {
    let mut map: HashMap<i32, Vec<ExpenseRow>> = HashMap::new();
    if goal_ids.is_empty() {
        return Ok(map);
    }
    let rows: Vec<ExpenseRow> = sqlx::query_as(&format!(
        "SELECT {EXPENSE_COLUMNS} FROM reporting.expense_items WHERE goal_id = ANY($1)"
    ))
    .bind(goal_ids)
    .fetch_all(db)
    .await?;
    for r in rows {
        map.entry(r.goal_id).or_default().push(r);
    }
    Ok(map)
}

/// GET /api/reports/goals
async fn list_goals(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut errors = Errors::default();
    let map = raw_query_map(query.as_deref());
    let account_id = qacct(&mut errors, &map, "account_id");
    errors.finish()?;
    let account_id = account_id.expect("validated");
    let aid32 = match account_id {
        None => None,
        Some(n) => Some(i32col(n)?),
    };
    let uid = resolve_report_user_id(&state.db, user.user.id, account_id).await?;
    let goals = goals_for_list(&state.db, uid, aid32).await?;
    let exp_ids: Vec<i32> = goals
        .iter()
        .filter(|g| g.target_type == "expenses")
        .map(|g| g.id)
        .collect();
    let items = items_for_goals(&state.db, &exp_ids).await?;
    let links = load_goal_links(&state.db, uid, &goals, &items).await?;
    let mut out = Vec::with_capacity(goals.len());
    for g in &goals {
        out.push(goal_to_dict(
            g,
            items.get(&g.id).map(Vec::as_slice),
            links.get(&g.id),
        )?);
    }
    Ok(Json(Value::Array(out)))
}

const PAT_TARGET_TYPE: &str = "^(balance|profit|both|income|expenses)$";
const PAT_CURRENCY: &str = "^(USD|BTC)$";
const PAT_INCOME_PERIOD: &str = "^(daily|weekly|monthly|yearly)$";
const PAT_EXPENSE_PERIOD: &str = "^(weekly|monthly|quarterly|yearly)$";
const PAT_SORT_MODE: &str = "^(amount_asc|amount_desc|custom)$";
const PAT_CHART_HORIZON: &str = "^(auto|elapsed|full|[0-9]+)$";
const PAT_SCHEDULE_TYPE: &str = "^(daily|weekly|monthly|quarterly|yearly)$";
const PAT_PERIOD_WINDOW: &str = "^(full_prior|wtd|mtd|qtd|ytd|trailing)$";
const PAT_LOOKBACK_UNIT: &str = "^(days|weeks|months|years)$";
const PAT_AI_PROVIDER: &str = "^(claude|openai|gemini|grok|groq)$";
const PAT_FREQUENCY: &str =
    "^(daily|weekly|biweekly|every_n_days|semi_monthly|monthly|quarterly|semi_annual|yearly)$";
const PAT_AMOUNT_MODE: &str = "^(fixed|percent_of_income)$";
const PAT_PERCENT_BASIS: &str = "^(pre_tax|post_tax)$";
const PAT_ITEM_TYPE: &str = "^(expense|savings_target)$";

fn is_target_type(s: &str) -> bool {
    matches!(s, "balance" | "profit" | "both" | "income" | "expenses")
}
fn is_currency(s: &str) -> bool {
    matches!(s, "USD" | "BTC")
}
fn is_income_period(s: &str) -> bool {
    matches!(s, "daily" | "weekly" | "monthly" | "yearly")
}
fn is_expense_period(s: &str) -> bool {
    matches!(s, "weekly" | "monthly" | "quarterly" | "yearly")
}
fn is_sort_mode(s: &str) -> bool {
    matches!(s, "amount_asc" | "amount_desc" | "custom")
}
fn is_chart_horizon(s: &str) -> bool {
    matches!(s, "auto" | "elapsed" | "full")
        || (!s.is_empty() && s.bytes().all(|b| b.is_ascii_digit()))
}
fn is_schedule_type(s: &str) -> bool {
    matches!(s, "daily" | "weekly" | "monthly" | "quarterly" | "yearly")
}
fn is_period_window(s: &str) -> bool {
    matches!(s, "full_prior" | "wtd" | "mtd" | "qtd" | "ytd" | "trailing")
}
fn is_lookback_unit(s: &str) -> bool {
    matches!(s, "days" | "weeks" | "months" | "years")
}
fn is_ai_provider(s: &str) -> bool {
    matches!(s, "claude" | "openai" | "gemini" | "grok" | "groq")
}
fn is_frequency(s: &str) -> bool {
    matches!(
        s,
        "daily"
            | "weekly"
            | "biweekly"
            | "every_n_days"
            | "semi_monthly"
            | "monthly"
            | "quarterly"
            | "semi_annual"
            | "yearly"
    )
}
fn is_amount_mode(s: &str) -> bool {
    matches!(s, "fixed" | "percent_of_income")
}
fn is_percent_basis(s: &str) -> bool {
    matches!(s, "pre_tax" | "post_tax")
}
fn is_item_type(s: &str) -> bool {
    matches!(s, "expense" | "savings_target")
}

/// `model_validator(mode="after")` ValueError shape.
fn model_value_error(errors: &mut Errors, whole: &Map<String, Value>, msg: &str) {
    errors.push(json!({"type": "value_error", "loc": ["body"],
        "msg": format!("Value error, {msg}"), "input": whole, "ctx": {"error": {}}}));
}

/// Completed calendar months from `start` to `end` (end > start), minimum 1 —
/// mirrors `relativedelta(end, start)`'s years*12+months back-compute.
fn full_months_between(start: NaiveDateTime, end: NaiveDateTime) -> i32 {
    let mut m = (end.year() - start.year()) * 12 + (end.month() as i32 - start.month() as i32);
    if add_months(start, m) > end {
        m -= 1;
    }
    m.max(1)
}

/// POST /api/reports/goals
#[allow(clippy::too_many_lines)]
async fn create_goal(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, REPORTS_WRITE)?;
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let v = match &obj {
        None => {
            errors.finish()?;
            unreachable!("parse_object always errors on None")
        }
        Some(o) => {
            let whole = o.clone();
            let name = v_req_str(&mut errors, o, &whole, "name", Some(1), Some(200), None);
            let target_type = v_req_str(
                &mut errors,
                o,
                &whole,
                "target_type",
                None,
                None,
                Some((PAT_TARGET_TYPE, is_target_type)),
            );
            let target_currency = v_reqdef_str(
                &mut errors,
                o,
                "target_currency",
                "USD",
                None,
                None,
                Some((PAT_CURRENCY, is_currency)),
            );
            let target_value = v_req_float(
                &mut errors,
                o,
                &whole,
                "target_value",
                &[FBound::Gt(0.0, json!(0))],
            );
            let target_balance_value = v_opt_float(&mut errors, o, "target_balance_value", &[]);
            let target_profit_value = v_opt_float(&mut errors, o, "target_profit_value", &[]);
            let income_period = v_opt_str(
                &mut errors,
                o,
                "income_period",
                None,
                None,
                Some((PAT_INCOME_PERIOD, is_income_period)),
            );
            let expense_period = v_opt_str(
                &mut errors,
                o,
                "expense_period",
                None,
                None,
                Some((PAT_EXPENSE_PERIOD, is_expense_period)),
            );
            let tax_withholding_pct = v_opt_float(
                &mut errors,
                o,
                "tax_withholding_pct",
                &[FBound::Ge(0.0, json!(0)), FBound::Le(100.0, json!(100))],
            );
            let expense_sort_mode = v_opt_str(
                &mut errors,
                o,
                "expense_sort_mode",
                None,
                None,
                Some((PAT_SORT_MODE, is_sort_mode)),
            );
            let time_horizon_months = v_req_int(
                &mut errors,
                o,
                &whole,
                "time_horizon_months",
                Some(1),
                Some(120),
            );
            let target_date = v_opt_datetime(&mut errors, o, "target_date");
            let account_id = v_opt_int(&mut errors, o, "account_id", None, None);
            let chart_horizon = v_def_str(
                &mut errors,
                o,
                "chart_horizon",
                "auto",
                None,
                None,
                Some((PAT_CHART_HORIZON, is_chart_horizon)),
            );
            let show_minimap = v_def_bool(&mut errors, o, "show_minimap", true);
            let minimap_threshold_days =
                v_def_int(&mut errors, o, "minimap_threshold_days", 90, Some(1), None);
            errors.finish()?;
            (
                name.expect("validated"),
                target_type.expect("validated"),
                target_currency.expect("validated"),
                target_value.expect("validated"),
                target_balance_value.expect("validated"),
                target_profit_value.expect("validated"),
                income_period.expect("validated"),
                expense_period.expect("validated"),
                tax_withholding_pct.expect("validated"),
                expense_sort_mode.expect("validated"),
                time_horizon_months.expect("validated"),
                target_date.expect("validated"),
                account_id.expect("validated"),
                chart_horizon.expect("validated"),
                show_minimap.expect("validated"),
                minimap_threshold_days.expect("validated"),
                whole,
            )
        }
    };
    let (
        name,
        target_type,
        target_currency,
        target_value,
        target_balance_value,
        target_profit_value,
        income_period,
        expense_period,
        tax_withholding_pct,
        expense_sort_mode,
        time_horizon_months,
        target_date,
        account_id,
        chart_horizon,
        show_minimap,
        minimap_threshold_days,
        whole,
    ) = v;
    // Model validators run only when every field passed (guaranteed: we
    // returned 422 above otherwise).
    let mut verr = Errors::default();
    if target_type == "income" && income_period.is_none() {
        model_value_error(
            &mut verr,
            &whole,
            "income_period is required when target_type is 'income'",
        );
    }
    if target_type == "expenses" && expense_period.is_none() {
        model_value_error(
            &mut verr,
            &whole,
            "expense_period is required when target_type is 'expenses'",
        );
    }
    verr.finish()?;

    let now = utcnow();
    let (final_target_date, horizon) = match target_date {
        Some(td) => {
            if td <= now {
                return Err(ApiError::bad_request("target_date must be in the future"));
            }
            (td, full_months_between(now, td))
        }
        None => (
            add_months(now, time_horizon_months as i32),
            time_horizon_months as i32,
        ),
    };
    let write_uid = resolve_write_user_id(&state.db, user.user.id, account_id).await?;
    let aid32 = account_id.map(|n| i32::try_from(n).unwrap_or(i32::MAX));
    let row: GoalRow = sqlx::query_as(&format!(
        "INSERT INTO reporting.report_goals (user_id, account_id, name, target_type, \
         target_currency, target_value, target_balance_value, target_profit_value, \
         income_period, expense_period, tax_withholding_pct, expense_sort_mode, \
         time_horizon_months, start_date, target_date, is_active, created_at, updated_at, \
         chart_horizon, show_minimap, minimap_threshold_days) \
         VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, \
         TRUE, $16, $16, $17, $18, $19) RETURNING {GOAL_COLUMNS}"
    ))
    .bind(write_uid)
    .bind(aid32)
    .bind(&name)
    .bind(&target_type)
    .bind(&target_currency)
    .bind(target_value)
    .bind(target_balance_value)
    .bind(target_profit_value)
    .bind(income_period)
    .bind(expense_period)
    .bind(tax_withholding_pct.unwrap_or(0.0))
    .bind(expense_sort_mode.unwrap_or_else(|| "amount_asc".to_string()))
    .bind(horizon)
    .bind(now)
    .bind(final_target_date)
    .bind(now)
    .bind(chart_horizon)
    .bind(show_minimap)
    .bind(minimap_threshold_days)
    .fetch_one(&state.db)
    .await?;
    Ok(Json(goal_to_dict(&row, None, None)?))
}

/// An update field: `present` mirrors `key in update_data` (pydantic
/// `exclude_unset`); explicit null stores NULL rather than skipping.
struct Upd<T> {
    present: bool,
    value: Option<T>,
}

fn upd_from<T>(present: bool, v: Option<T>) -> Option<Upd<T>> {
    Some(Upd { present, value: v })
}

fn upd_str(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    name: &str,
    min_len: Option<usize>,
    max_len: Option<usize>,
    pattern: Pattern,
) -> Option<Upd<String>> {
    if !obj.contains_key(name) {
        return upd_from(false, None);
    }
    if obj.get(name) == Some(&Value::Null) {
        return upd_from(true, None);
    }
    v_opt_str(errors, obj, name, min_len, max_len, pattern).map(|v| Upd {
        present: true,
        value: v,
    })
}

fn upd_float(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    name: &str,
    bounds: &[FBound],
) -> Option<Upd<f64>> {
    if !obj.contains_key(name) {
        return upd_from(false, None);
    }
    if obj.get(name) == Some(&Value::Null) {
        return upd_from(true, None);
    }
    v_opt_float(errors, obj, name, bounds).map(|v| Upd {
        present: true,
        value: v,
    })
}

fn upd_int(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    name: &str,
    ge: Option<i64>,
    le: Option<i64>,
) -> Option<Upd<i64>> {
    if !obj.contains_key(name) {
        return upd_from(false, None);
    }
    if obj.get(name) == Some(&Value::Null) {
        return upd_from(true, None);
    }
    v_opt_int(errors, obj, name, ge, le).map(|v| Upd {
        present: true,
        value: v,
    })
}

fn upd_bool(errors: &mut Errors, obj: &Map<String, Value>, name: &str) -> Option<Upd<bool>> {
    if !obj.contains_key(name) {
        return upd_from(false, None);
    }
    if obj.get(name) == Some(&Value::Null) {
        return upd_from(true, None);
    }
    v_opt_bool(errors, obj, name).map(|v| Upd {
        present: true,
        value: v,
    })
}

fn upd_datetime(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    name: &str,
) -> Option<Upd<NaiveDateTime>> {
    if !obj.contains_key(name) {
        return upd_from(false, None);
    }
    if obj.get(name) == Some(&Value::Null) {
        return upd_from(true, None);
    }
    v_opt_datetime(errors, obj, name).map(|v| Upd {
        present: true,
        value: v,
    })
}

fn upd_list_int(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    name: &str,
    min_len: Option<usize>,
    max_len: Option<usize>,
) -> Option<Upd<Vec<i64>>> {
    if !obj.contains_key(name) {
        return upd_from(false, None);
    }
    if obj.get(name) == Some(&Value::Null) {
        return upd_from(true, None);
    }
    v_opt_list_int(errors, obj, name, min_len, max_len).map(|v| Upd {
        present: true,
        value: v,
    })
}

fn upd_recipients(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    name: &str,
) -> Option<Upd<Vec<Recipient>>> {
    if !obj.contains_key(name) {
        return upd_from(false, None);
    }
    if obj.get(name) == Some(&Value::Null) {
        return upd_from(true, None);
    }
    v_opt_recipients(errors, obj, name).map(|v| Upd {
        present: true,
        value: v,
    })
}

/// PUT /api/reports/goals/{goal_id}
#[allow(clippy::too_many_lines)]
async fn update_goal(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, REPORTS_WRITE)?;
    let mut errors = Errors::default();
    let goal_id = path_int(&mut errors, "goal_id", &raw_id);
    let obj = jbody::parse_object(&body, &mut errors);
    let u = match &obj {
        None => {
            errors.finish()?;
            unreachable!("parse_object always errors on None")
        }
        Some(o) => {
            let name = upd_str(&mut errors, o, "name", Some(1), Some(200), None);
            let target_type = upd_str(
                &mut errors,
                o,
                "target_type",
                None,
                None,
                Some((PAT_TARGET_TYPE, is_target_type)),
            );
            let target_currency = upd_str(
                &mut errors,
                o,
                "target_currency",
                None,
                None,
                Some((PAT_CURRENCY, is_currency)),
            );
            let target_value =
                upd_float(&mut errors, o, "target_value", &[FBound::Gt(0.0, json!(0))]);
            let target_balance_value = upd_float(&mut errors, o, "target_balance_value", &[]);
            let target_profit_value = upd_float(&mut errors, o, "target_profit_value", &[]);
            let income_period = upd_str(
                &mut errors,
                o,
                "income_period",
                None,
                None,
                Some((PAT_INCOME_PERIOD, is_income_period)),
            );
            let expense_period = upd_str(
                &mut errors,
                o,
                "expense_period",
                None,
                None,
                Some((PAT_EXPENSE_PERIOD, is_expense_period)),
            );
            let tax_withholding_pct = upd_float(
                &mut errors,
                o,
                "tax_withholding_pct",
                &[FBound::Ge(0.0, json!(0)), FBound::Le(100.0, json!(100))],
            );
            let expense_sort_mode = upd_str(
                &mut errors,
                o,
                "expense_sort_mode",
                None,
                None,
                Some((PAT_SORT_MODE, is_sort_mode)),
            );
            let time_horizon_months =
                upd_int(&mut errors, o, "time_horizon_months", Some(1), Some(120));
            let start_date = upd_datetime(&mut errors, o, "start_date");
            let target_date = upd_datetime(&mut errors, o, "target_date");
            let is_active = upd_bool(&mut errors, o, "is_active");
            let chart_horizon = upd_str(
                &mut errors,
                o,
                "chart_horizon",
                None,
                None,
                Some((PAT_CHART_HORIZON, is_chart_horizon)),
            );
            let show_minimap = upd_bool(&mut errors, o, "show_minimap");
            let minimap_threshold_days =
                upd_int(&mut errors, o, "minimap_threshold_days", Some(1), None);
            errors.finish()?;
            (
                goal_id.expect("validated"),
                name.expect("validated"),
                target_type.expect("validated"),
                target_currency.expect("validated"),
                target_value.expect("validated"),
                target_balance_value.expect("validated"),
                target_profit_value.expect("validated"),
                income_period.expect("validated"),
                expense_period.expect("validated"),
                tax_withholding_pct.expect("validated"),
                expense_sort_mode.expect("validated"),
                time_horizon_months.expect("validated"),
                start_date.expect("validated"),
                target_date.expect("validated"),
                is_active.expect("validated"),
                chart_horizon.expect("validated"),
                show_minimap.expect("validated"),
                minimap_threshold_days.expect("validated"),
            )
        }
    };
    let (
        goal_id,
        name,
        target_type,
        target_currency,
        target_value,
        target_balance_value,
        target_profit_value,
        income_period,
        expense_period,
        tax_withholding_pct,
        expense_sort_mode,
        time_horizon_months,
        start_date,
        target_date,
        is_active,
        chart_horizon,
        show_minimap,
        minimap_threshold_days,
    ) = u;
    let mut goal = get_writable_goal(&state.db, goal_id, &user).await?;
    let now = utcnow();
    // Popped keys (never applied via the generic loop).
    if let Upd {
        present: true,
        value: Some(ns),
    } = start_date
    {
        if ns > now {
            return Err(ApiError::bad_request("start_date cannot be in the future"));
        }
        goal.start_date = ns;
    }
    let mut custom_target: Option<NaiveDateTime> = None;
    if let Upd {
        present: true,
        value: Some(td),
    } = target_date
    {
        if td <= now {
            return Err(ApiError::bad_request("target_date must be in the future"));
        }
        custom_target = Some(td);
    }
    // Generic setattr for the rest (nulls stored as NULL, like SQLAlchemy).
    if name.present {
        goal.name = name.value.unwrap_or_default();
    }
    if target_type.present {
        goal.target_type = target_type.value.unwrap_or_default();
    }
    if target_currency.present {
        goal.target_currency = target_currency.value.unwrap_or_default();
    }
    if target_value.present {
        goal.target_value = target_value.value.unwrap_or_default();
    }
    if target_balance_value.present {
        goal.target_balance_value = target_balance_value.value;
    }
    if target_profit_value.present {
        goal.target_profit_value = target_profit_value.value;
    }
    if income_period.present {
        goal.income_period = income_period.value;
    }
    if expense_period.present {
        goal.expense_period = expense_period.value;
    }
    if tax_withholding_pct.present {
        goal.tax_withholding_pct = tax_withholding_pct.value;
    }
    if expense_sort_mode.present {
        goal.expense_sort_mode = expense_sort_mode.value;
    }
    if time_horizon_months.present {
        // NOT NULL column: explicit null violates the constraint -> 500.
        goal.time_horizon_months = match time_horizon_months.value {
            Some(n) => i32::try_from(n).map_err(|_| ApiError::internal("integer out of range"))?,
            None => return Err(ApiError::internal("null value in non-nullable column")),
        };
    }
    if is_active.present {
        goal.is_active = is_active.value;
    }
    if chart_horizon.present {
        goal.chart_horizon = chart_horizon.value;
    }
    if show_minimap.present {
        goal.show_minimap = show_minimap.value;
    }
    if minimap_threshold_days.present {
        goal.minimap_threshold_days = minimap_threshold_days.value.map(i32col).transpose()?;
    }
    if let Some(td) = custom_target {
        goal.target_date = td;
        goal.time_horizon_months = full_months_between(goal.start_date, td);
    } else if time_horizon_months.present {
        // Key present (even null) with no custom target: relativedelta with
        // months=None raises TypeError -> 500 in Python.
        let months = time_horizon_months
            .value
            .ok_or_else(|| ApiError::internal("relativedelta() got months=None"))?;
        goal.target_date = add_months(goal.start_date, i32::try_from(months).unwrap_or(i32::MAX));
    }
    if goal.start_date >= goal.target_date {
        return Err(ApiError::bad_request(
            "start_date must be before target_date",
        ));
    }
    let row: GoalRow = sqlx::query_as(&format!(
        "UPDATE reporting.report_goals SET name = $1, target_type = $2, target_currency = $3, \
         target_value = $4, target_balance_value = $5, target_profit_value = $6, \
         income_period = $7, expense_period = $8, tax_withholding_pct = $9, \
         expense_sort_mode = $10, time_horizon_months = $11, start_date = $12, \
         target_date = $13, is_active = $14, chart_horizon = $15, show_minimap = $16, \
         minimap_threshold_days = $17, updated_at = $18 WHERE id = $19 RETURNING {GOAL_COLUMNS}"
    ))
    .bind(&goal.name)
    .bind(&goal.target_type)
    .bind(&goal.target_currency)
    .bind(goal.target_value)
    .bind(goal.target_balance_value)
    .bind(goal.target_profit_value)
    .bind(&goal.income_period)
    .bind(&goal.expense_period)
    .bind(goal.tax_withholding_pct)
    .bind(&goal.expense_sort_mode)
    .bind(goal.time_horizon_months)
    .bind(goal.start_date)
    .bind(goal.target_date)
    .bind(goal.is_active)
    .bind(&goal.chart_horizon)
    .bind(goal.show_minimap)
    .bind(goal.minimap_threshold_days)
    .bind(now)
    .bind(goal.id)
    .fetch_one(&state.db)
    .await?;
    let links = load_goal_links(
        &state.db,
        row.user_id,
        std::slice::from_ref(&row),
        &HashMap::new(),
    )
    .await?;
    Ok(Json(goal_to_dict(&row, None, links.get(&row.id))?))
}

/// DELETE /api/reports/goals/{goal_id}
async fn delete_goal(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, REPORTS_DELETE)?;
    let mut errors = Errors::default();
    let goal_id = path_int(&mut errors, "goal_id", &raw_id);
    errors.finish()?;
    let goal = get_writable_goal(&state.db, goal_id.expect("validated"), &user).await?;
    sqlx::query("DELETE FROM reporting.report_goals WHERE id = $1")
        .bind(goal.id)
        .execute(&state.db)
        .await?;
    Ok(Json(
        json!({"detail": "Goal deleted", "deleted_linked_ids": []}),
    ))
}

/// GET /api/reports/schedules
async fn list_schedules(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut errors = Errors::default();
    let map = raw_query_map(query.as_deref());
    let account_id = qacct(&mut errors, &map, "account_id");
    errors.finish()?;
    let account_id = account_id.expect("validated");
    let aid32 = match account_id {
        None => None,
        Some(n) => Some(i32col(n)?),
    };
    let uid = resolve_report_user_id(&state.db, user.user.id, account_id).await?;
    let rows: Vec<ScheduleRow> = sqlx::query_as(&format!(
        "SELECT {SCHEDULE_COLUMNS} FROM reporting.report_schedules \
         WHERE user_id = $1 AND ($2::int IS NULL OR account_id = $2) \
         ORDER BY created_at DESC"
    ))
    .bind(uid)
    .bind(aid32)
    .fetch_all(&state.db)
    .await?;
    let links = load_schedule_links(&state.db, uid, &rows).await?;
    let mut out = Vec::with_capacity(rows.len());
    for s in &rows {
        out.push(schedule_to_dict(
            s,
            schedule_goal_ids(&state.db, s.id).await?,
            links.get(&s.id),
        ));
    }
    Ok(Json(Value::Array(out)))
}

/// POST /api/reports/schedules
#[allow(clippy::too_many_lines)]
async fn create_schedule(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, REPORTS_WRITE)?;
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let v = match &obj {
        None => {
            errors.finish()?;
            unreachable!("parse_object always errors on None")
        }
        Some(o) => {
            let whole = o.clone();
            let name = v_req_str(&mut errors, o, &whole, "name", Some(1), Some(200), None);
            let schedule_type = v_req_str(
                &mut errors,
                o,
                &whole,
                "schedule_type",
                None,
                None,
                Some((PAT_SCHEDULE_TYPE, is_schedule_type)),
            );
            let schedule_days = v_opt_list_int(&mut errors, o, "schedule_days", None, None);
            let quarter_start_month =
                v_opt_int(&mut errors, o, "quarter_start_month", Some(1), Some(12));
            let period_window = v_reqdef_str(
                &mut errors,
                o,
                "period_window",
                "full_prior",
                None,
                None,
                Some((PAT_PERIOD_WINDOW, is_period_window)),
            );
            let lookback_value = v_opt_int(&mut errors, o, "lookback_value", Some(1), None);
            let lookback_unit = v_opt_str(
                &mut errors,
                o,
                "lookback_unit",
                None,
                None,
                Some((PAT_LOOKBACK_UNIT, is_lookback_unit)),
            );
            let force_standard_days =
                v_opt_list_int(&mut errors, o, "force_standard_days", None, None);
            let periodicity = v_opt_str(&mut errors, o, "periodicity", None, None, None);
            let account_id = v_opt_int(&mut errors, o, "account_id", None, None);
            let recipients = v_def_recipients(&mut errors, o, "recipients");
            let ai_provider = v_opt_str(
                &mut errors,
                o,
                "ai_provider",
                None,
                None,
                Some((PAT_AI_PROVIDER, is_ai_provider)),
            );
            let ai_provider_fallback = v_reqdef_bool(&mut errors, o, "ai_provider_fallback", false);
            let generate_ai_summary = v_reqdef_bool(&mut errors, o, "generate_ai_summary", true);
            let goal_ids = v_def_list_int(&mut errors, o, "goal_ids", None, None);
            let is_enabled = v_reqdef_bool(&mut errors, o, "is_enabled", true);
            let show_expense_lookahead =
                v_reqdef_bool(&mut errors, o, "show_expense_lookahead", true);
            let chart_horizon = v_def_str(
                &mut errors,
                o,
                "chart_horizon",
                "auto",
                None,
                None,
                Some((PAT_CHART_HORIZON, is_chart_horizon)),
            );
            let chart_lookahead_multiplier = v_def_float(
                &mut errors,
                o,
                "chart_lookahead_multiplier",
                1.0,
                &[FBound::Ge(0.01, json!(0.01)), FBound::Le(10.0, json!(10.0))],
            );
            let show_minimap = v_def_bool(&mut errors, o, "show_minimap", true);
            let retention_count = v_opt_int(&mut errors, o, "retention_count", Some(1), None);
            let retention_days = v_opt_int(&mut errors, o, "retention_days", Some(1), None);
            errors.finish()?;
            (
                name.expect("validated"),
                schedule_type.expect("validated"),
                schedule_days.expect("validated"),
                quarter_start_month.expect("validated"),
                period_window.expect("validated"),
                lookback_value.expect("validated"),
                lookback_unit.expect("validated"),
                force_standard_days.expect("validated"),
                periodicity.expect("validated"),
                account_id.expect("validated"),
                recipients.expect("validated"),
                ai_provider.expect("validated"),
                ai_provider_fallback.expect("validated"),
                generate_ai_summary.expect("validated"),
                goal_ids.expect("validated"),
                is_enabled.expect("validated"),
                show_expense_lookahead.expect("validated"),
                chart_horizon.expect("validated"),
                chart_lookahead_multiplier.expect("validated"),
                show_minimap.expect("validated"),
                retention_count.expect("validated"),
                retention_days.expect("validated"),
                whole,
            )
        }
    };
    let (
        name,
        schedule_type,
        schedule_days,
        quarter_start_month,
        period_window,
        lookback_value,
        lookback_unit,
        force_standard_days,
        periodicity,
        account_id,
        recipients,
        ai_provider,
        ai_provider_fallback,
        generate_ai_summary,
        goal_ids,
        is_enabled,
        show_expense_lookahead,
        chart_horizon,
        chart_lookahead_multiplier,
        show_minimap,
        retention_count,
        retention_days,
        whole,
    ) = v;
    // Model-validator mutations (run only when every field passed).
    let mut verr = Errors::default();
    let qm = if schedule_type == "quarterly" && quarter_start_month.is_none() {
        Some(1)
    } else {
        quarter_start_month
    };
    let lookback_unit = if period_window == "trailing" {
        if lookback_value.is_none() {
            model_value_error(
                &mut verr,
                &whole,
                "lookback_value is required when period_window is 'trailing'",
            );
        }
        lookback_unit.or(Some("days".to_string()))
    } else {
        lookback_unit
    };
    verr.finish()?;

    let write_uid = resolve_write_user_id(&state.db, user.user.id, account_id).await?;
    let aid32 = account_id.map(|n| i32::try_from(n).unwrap_or(i32::MAX));
    if !goal_ids.is_empty() {
        let goal_ids32: Vec<i32> = goal_ids
            .iter()
            .map(|g| i32::try_from(*g).unwrap_or(i32::MAX))
            .collect();
        let rows: Vec<(i32,)> = sqlx::query_as(
            "SELECT id FROM reporting.report_goals WHERE id = ANY($1) AND user_id = $2",
        )
        .bind(&goal_ids32)
        .bind(write_uid)
        .fetch_all(&state.db)
        .await?;
        let valid: std::collections::HashSet<i32> = rows.into_iter().map(|(g,)| g).collect();
        let invalid: Vec<i64> = goal_ids
            .iter()
            .filter(|g| !valid.contains(&(i32::try_from(**g).unwrap_or(i32::MAX))))
            .copied()
            .collect();
        if !invalid.is_empty() {
            return Err(ApiError::bad_request(format!(
                "Invalid goal IDs: {invalid:?}"
            )));
        }
    }
    let now = utcnow();
    let days_json = match schedule_days {
        Some(ref d) if !d.is_empty() => Some(py_json_int_list(d)),
        _ => None,
    };
    let force_json = match force_standard_days {
        Some(ref f) if !f.is_empty() => Some(py_json_int_list(f)),
        _ => None,
    };
    // Validated 1-12; the bind below still carries the raw i64 so an
    // out-of-range value 500s at the DB exactly like Python.
    let qm32 = qm.map(i32col).transpose()?;
    let lb32 = lookback_value.map(i32col).transpose()?;
    let next_run = next_run_flexible(Some(&schedule_type), days_json.as_deref(), qm32, now)?;
    let label = match periodicity {
        Some(p) => p,
        None => build_periodicity_label(
            &schedule_type,
            days_json.as_deref(),
            qm32,
            &period_window,
            lb32,
            lookback_unit.clone(),
            force_json.as_deref(),
        )?,
    };
    let recipients_json: Vec<Value> = recipients
        .iter()
        .map(|r| json!({"email": r.email, "color_scheme": r.color_scheme}))
        .collect();
    // One transaction: Python commits the schedule row and its goal links
    // together, so a failing link insert rolls the schedule back too.
    let mut tx = state.db.begin().await?;
    let row: ScheduleRow = sqlx::query_as(&format!(
        "INSERT INTO reporting.report_schedules (user_id, account_id, name, periodicity, \
         schedule_type, schedule_days, quarter_start_month, period_window, lookback_value, \
         lookback_unit, force_standard_days, is_enabled, show_expense_lookahead, \
         chart_horizon, chart_lookahead_multiplier, show_minimap, retention_count, \
         retention_days, recipients, ai_provider, generate_ai_summary, next_run_at, \
         created_at, updated_at, ai_provider_fallback) \
         VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, \
         $17, $18, $19, $20, $21, $22, $23, $23, $24) RETURNING {SCHEDULE_COLUMNS}"
    ))
    .bind(write_uid)
    .bind(aid32)
    .bind(&name)
    .bind(&label)
    .bind(&schedule_type)
    .bind(days_json)
    .bind(qm)
    .bind(&period_window)
    .bind(lookback_value)
    .bind(lookback_unit)
    .bind(force_json)
    .bind(is_enabled)
    .bind(show_expense_lookahead)
    .bind(chart_horizon)
    .bind(chart_lookahead_multiplier)
    .bind(show_minimap)
    .bind(retention_count)
    .bind(retention_days)
    .bind(Value::Array(recipients_json))
    .bind(ai_provider)
    .bind(generate_ai_summary)
    .bind(next_run)
    .bind(now)
    .bind(ai_provider_fallback)
    .fetch_one(&mut *tx)
    .await?;
    let gid32: Vec<i32> = goal_ids
        .iter()
        .map(|g| i32::try_from(*g).unwrap_or(i32::MAX))
        .collect();
    for gid in &gid32 {
        sqlx::query(
            "INSERT INTO reporting.report_schedule_goals (schedule_id, goal_id) VALUES ($1, $2)",
        )
        .bind(row.id)
        .bind(gid)
        .execute(&mut *tx)
        .await?;
    }
    tx.commit().await?;
    Ok(Json(schedule_to_dict(&row, gid32, None)))
}

/// PUT /api/reports/schedules/{schedule_id}
#[allow(clippy::too_many_lines)]
async fn update_schedule(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, REPORTS_WRITE)?;
    let mut errors = Errors::default();
    let schedule_id = path_int(&mut errors, "schedule_id", &raw_id);
    let obj = jbody::parse_object(&body, &mut errors);
    let u = match &obj {
        None => {
            errors.finish()?;
            unreachable!("parse_object always errors on None")
        }
        Some(o) => {
            let name = upd_str(&mut errors, o, "name", Some(1), Some(200), None);
            let schedule_type = upd_str(
                &mut errors,
                o,
                "schedule_type",
                None,
                None,
                Some((PAT_SCHEDULE_TYPE, is_schedule_type)),
            );
            let schedule_days = upd_list_int(&mut errors, o, "schedule_days", None, None);
            let quarter_start_month =
                upd_int(&mut errors, o, "quarter_start_month", Some(1), Some(12));
            let period_window = upd_str(
                &mut errors,
                o,
                "period_window",
                None,
                None,
                Some((PAT_PERIOD_WINDOW, is_period_window)),
            );
            let lookback_value = upd_int(&mut errors, o, "lookback_value", Some(1), None);
            let lookback_unit = upd_str(
                &mut errors,
                o,
                "lookback_unit",
                None,
                None,
                Some((PAT_LOOKBACK_UNIT, is_lookback_unit)),
            );
            let force_standard_days =
                upd_list_int(&mut errors, o, "force_standard_days", None, None);
            // Validated but always discarded (periodicity is auto-generated).
            let _periodicity = upd_str(&mut errors, o, "periodicity", None, None, None);
            let account_id = upd_int(&mut errors, o, "account_id", None, None);
            let recipients = upd_recipients(&mut errors, o, "recipients");
            let ai_provider = upd_str(
                &mut errors,
                o,
                "ai_provider",
                None,
                None,
                Some((PAT_AI_PROVIDER, is_ai_provider)),
            );
            let ai_provider_fallback = upd_bool(&mut errors, o, "ai_provider_fallback");
            let generate_ai_summary = upd_bool(&mut errors, o, "generate_ai_summary");
            let goal_ids = upd_list_int(&mut errors, o, "goal_ids", None, None);
            let is_enabled = upd_bool(&mut errors, o, "is_enabled");
            let show_expense_lookahead = upd_bool(&mut errors, o, "show_expense_lookahead");
            let chart_horizon = upd_str(
                &mut errors,
                o,
                "chart_horizon",
                None,
                None,
                Some((PAT_CHART_HORIZON, is_chart_horizon)),
            );
            let chart_lookahead_multiplier = upd_float(
                &mut errors,
                o,
                "chart_lookahead_multiplier",
                &[FBound::Ge(0.01, json!(0.01)), FBound::Le(10.0, json!(10.0))],
            );
            let show_minimap = upd_bool(&mut errors, o, "show_minimap");
            let retention_count = upd_int(&mut errors, o, "retention_count", Some(1), None);
            let retention_days = upd_int(&mut errors, o, "retention_days", Some(1), None);
            errors.finish()?;
            (
                schedule_id.expect("validated"),
                name.expect("validated"),
                schedule_type.expect("validated"),
                schedule_days.expect("validated"),
                quarter_start_month.expect("validated"),
                period_window.expect("validated"),
                lookback_value.expect("validated"),
                lookback_unit.expect("validated"),
                force_standard_days.expect("validated"),
                account_id.expect("validated"),
                recipients.expect("validated"),
                ai_provider.expect("validated"),
                ai_provider_fallback.expect("validated"),
                generate_ai_summary.expect("validated"),
                goal_ids.expect("validated"),
                is_enabled.expect("validated"),
                show_expense_lookahead.expect("validated"),
                chart_horizon.expect("validated"),
                chart_lookahead_multiplier.expect("validated"),
                show_minimap.expect("validated"),
                retention_count.expect("validated"),
                retention_days.expect("validated"),
            )
        }
    };
    let (
        schedule_id,
        name,
        schedule_type,
        schedule_days,
        quarter_start_month,
        period_window,
        lookback_value,
        lookback_unit,
        force_standard_days,
        account_id,
        recipients,
        ai_provider,
        ai_provider_fallback,
        generate_ai_summary,
        goal_ids,
        is_enabled,
        show_expense_lookahead,
        chart_horizon,
        chart_lookahead_multiplier,
        show_minimap,
        retention_count,
        retention_days,
    ) = u;
    let (mut schedule, effective_uid) =
        get_writable_schedule(&state.db, schedule_id, &user).await?;
    if name.present {
        schedule.name = name.value.unwrap_or_default();
    }
    if schedule_type.present {
        schedule.schedule_type = schedule_type.value;
    }
    if schedule_days.present {
        schedule.schedule_days = match schedule_days.value {
            Some(d) if !d.is_empty() => Some(py_json_int_list(&d)),
            _ => None,
        };
    }
    if quarter_start_month.present {
        schedule.quarter_start_month = quarter_start_month.value.map(i32col).transpose()?;
    }
    if period_window.present {
        schedule.period_window = period_window.value;
    }
    if lookback_value.present {
        schedule.lookback_value = lookback_value.value.map(i32col).transpose()?;
    }
    if lookback_unit.present {
        schedule.lookback_unit = lookback_unit.value;
    }
    if force_standard_days.present {
        schedule.force_standard_days = match force_standard_days.value {
            Some(d) if !d.is_empty() => Some(py_json_int_list(&d)),
            _ => None,
        };
    }
    if account_id.present {
        schedule.account_id = account_id.value.map(i32col).transpose()?;
    }
    if recipients.present {
        schedule.recipients = recipients.value.map(|list| {
            Value::Array(
                list.iter()
                    .map(|r| json!({"email": r.email, "color_scheme": r.color_scheme}))
                    .collect(),
            )
        });
    }
    if ai_provider.present {
        schedule.ai_provider = ai_provider.value;
    }
    if generate_ai_summary.present {
        schedule.generate_ai_summary = generate_ai_summary.value;
    }
    if is_enabled.present {
        schedule.is_enabled = is_enabled.value;
    }
    if show_expense_lookahead.present {
        schedule.show_expense_lookahead = show_expense_lookahead.value;
    }
    if chart_horizon.present {
        schedule.chart_horizon = chart_horizon.value;
    }
    if chart_lookahead_multiplier.present {
        schedule.chart_lookahead_multiplier = chart_lookahead_multiplier.value;
    }
    if show_minimap.present {
        schedule.show_minimap = show_minimap.value;
    }
    if retention_count.present {
        schedule.retention_count = retention_count.value.map(i32col).transpose()?;
    }
    if retention_days.present {
        schedule.retention_days = retention_days.value.map(i32col).transpose()?;
    }
    let schedule_fields_present = schedule_type.present
        || schedule_days.present
        || quarter_start_month.present
        || period_window.present
        || lookback_value.present
        || lookback_unit.present
        || force_standard_days.present;
    if schedule_fields_present {
        schedule.periodicity = build_periodicity_label(
            schedule.schedule_type.as_deref().unwrap_or(""),
            schedule.schedule_days.as_deref(),
            schedule.quarter_start_month,
            schedule.period_window.as_deref().unwrap_or("full_prior"),
            schedule.lookback_value,
            schedule.lookback_unit.clone(),
            schedule.force_standard_days.as_deref(),
        )?;
        schedule.next_run_at = Some(next_run_flexible(
            schedule.schedule_type.as_deref(),
            schedule.schedule_days.as_deref(),
            schedule.quarter_start_month,
            utcnow(),
        )?);
    }
    // Goal-link validation happens before anything is written: Python stages
    // the whole update and commits once, so a bad goal id rolls everything
    // back (400 with the schedule untouched).
    let new_goal_ids: Option<Vec<i64>> = match goal_ids {
        Upd {
            present: true,
            value: Some(gids),
        } => {
            if !gids.is_empty() {
                let gids32: Vec<i32> = gids
                    .iter()
                    .map(|g| i32::try_from(*g).unwrap_or(i32::MAX))
                    .collect();
                let rows: Vec<(i32,)> = sqlx::query_as(
                    "SELECT id FROM reporting.report_goals WHERE id = ANY($1) AND user_id = $2",
                )
                .bind(&gids32)
                .bind(effective_uid)
                .fetch_all(&state.db)
                .await?;
                let valid: std::collections::HashSet<i32> =
                    rows.into_iter().map(|(g,)| g).collect();
                let invalid: Vec<i64> = gids
                    .iter()
                    .filter(|g| !valid.contains(&i32col(**g).unwrap_or(i32::MAX)))
                    .copied()
                    .collect();
                if !invalid.is_empty() {
                    return Err(ApiError::bad_request(format!(
                        "Invalid goal IDs: {invalid:?}"
                    )));
                }
            }
            Some(gids)
        }
        // Explicit null leaves links untouched (`if goal_ids is not None`).
        Upd {
            present: true,
            value: None,
        }
        | Upd {
            present: false,
            value: _,
        } => None,
    };
    let now = utcnow();
    // One transaction mirroring the single commit (a failing link insert
    // rolls the schedule row back too).
    let mut tx = state.db.begin().await?;
    let row: ScheduleRow = sqlx::query_as(&format!(
        "UPDATE reporting.report_schedules SET name = $1, schedule_type = $2, \
         schedule_days = $3, quarter_start_month = $4, period_window = $5, \
         lookback_value = $6, lookback_unit = $7, force_standard_days = $8, \
         periodicity = $9, account_id = $10, recipients = $11, ai_provider = $12, \
         generate_ai_summary = $13, is_enabled = $14, show_expense_lookahead = $15, \
         chart_horizon = $16, chart_lookahead_multiplier = $17, show_minimap = $18, \
         retention_count = $19, retention_days = $20, next_run_at = $21, \
         updated_at = $22, ai_provider_fallback = CASE WHEN $23 THEN $24 ELSE ai_provider_fallback END \
         WHERE id = $25 RETURNING {SCHEDULE_COLUMNS}"
    ))
    .bind(&schedule.name)
    .bind(&schedule.schedule_type)
    .bind(&schedule.schedule_days)
    .bind(schedule.quarter_start_month)
    .bind(&schedule.period_window)
    .bind(schedule.lookback_value)
    .bind(&schedule.lookback_unit)
    .bind(&schedule.force_standard_days)
    .bind(&schedule.periodicity)
    .bind(schedule.account_id)
    .bind(&schedule.recipients)
    .bind(&schedule.ai_provider)
    .bind(schedule.generate_ai_summary)
    .bind(schedule.is_enabled)
    .bind(schedule.show_expense_lookahead)
    .bind(&schedule.chart_horizon)
    .bind(schedule.chart_lookahead_multiplier)
    .bind(schedule.show_minimap)
    .bind(schedule.retention_count)
    .bind(schedule.retention_days)
    .bind(schedule.next_run_at)
    .bind(now)
    .bind(ai_provider_fallback.present)
    .bind(ai_provider_fallback.value)
    .bind(schedule.id)
    .fetch_one(&mut *tx)
    .await?;
    let mut out_goal_ids = schedule_goal_ids(&state.db, row.id).await?;
    if let Some(gids) = new_goal_ids {
        sqlx::query("DELETE FROM reporting.report_schedule_goals WHERE schedule_id = $1")
            .bind(row.id)
            .execute(&mut *tx)
            .await?;
        out_goal_ids = Vec::with_capacity(gids.len());
        for gid in &gids {
            let gid32 = i32::try_from(*gid).unwrap_or(i32::MAX);
            sqlx::query(
                "INSERT INTO reporting.report_schedule_goals (schedule_id, goal_id) VALUES ($1, $2)",
            )
            .bind(row.id)
            .bind(gid32)
            .execute(&mut *tx)
            .await?;
            out_goal_ids.push(gid32);
        }
    }
    tx.commit().await?;
    let links = load_schedule_links(&state.db, row.user_id, std::slice::from_ref(&row)).await?;
    Ok(Json(schedule_to_dict(
        &row,
        out_goal_ids,
        links.get(&row.id),
    )))
}

/// DELETE /api/reports/schedules/{schedule_id}
async fn delete_schedule(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, REPORTS_DELETE)?;
    let mut errors = Errors::default();
    let schedule_id = path_int(&mut errors, "schedule_id", &raw_id);
    errors.finish()?;
    let (schedule, _) =
        get_writable_schedule(&state.db, schedule_id.expect("validated"), &user).await?;
    sqlx::query("DELETE FROM reporting.report_schedules WHERE id = $1")
        .bind(schedule.id)
        .execute(&state.db)
        .await?;
    Ok(Json(
        json!({"detail": "Schedule deleted", "deleted_linked_ids": []}),
    ))
}

/// GET /api/reports/history
async fn list_reports(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut errors = Errors::default();
    let map = raw_query_map(query.as_deref());
    let limit = qbounded(&mut errors, &map, "limit", 20, Some(1), Some(100));
    let offset = qbounded(&mut errors, &map, "offset", 0, Some(0), None);
    let schedule_id = qacct(&mut errors, &map, "schedule_id");
    let account_id = qacct(&mut errors, &map, "account_id");
    errors.finish()?;
    let (schedule_id, account_id) = (
        schedule_id.expect("validated"),
        account_id.expect("validated"),
    );
    let sid32 = match schedule_id {
        None => None,
        Some(n) => Some(i32col(n)?),
    };
    let aid32 = match account_id {
        None => None,
        Some(n) => Some(i32col(n)?),
    };
    // A huge schedule/account id matches nothing: count 0, empty page. (The
    // 404 for unknown accounts only applies to the account_id listing filter
    // on goals/schedules; history just filters.)
    let uid = resolve_report_user_id(&state.db, user.user.id, account_id).await?;
    let total: i64 = sqlx::query_scalar(
        "SELECT COUNT(*) FROM reporting.reports \
         WHERE user_id = $1 AND ($2::int IS NULL OR schedule_id = $2) \
         AND ($3::int IS NULL OR account_id = $3)",
    )
    .bind(uid)
    .bind(sid32)
    .bind(aid32)
    .fetch_one(&state.db)
    .await?;
    let rows: Vec<ReportRow> = sqlx::query_as(
        "SELECT r.id, r.user_id, r.account_id, r.schedule_id, s.name AS schedule_name, \
         r.period_start, r.period_end, r.periodicity, r.report_data, r.html_content, \
         r.pdf_content, r.ai_summary, r.ai_provider_used, r.delivery_status, \
         r.delivered_at, r.delivery_recipients, r.generation_status, \
         r.generation_error, r.created_at \
         FROM reporting.reports r LEFT JOIN reporting.report_schedules s \
         ON s.id = r.schedule_id \
         WHERE r.user_id = $1 AND ($2::int IS NULL OR r.schedule_id = $2) \
         AND ($3::int IS NULL OR r.account_id = $3) \
         ORDER BY r.created_at DESC OFFSET $4 LIMIT $5",
    )
    .bind(uid)
    .bind(sid32)
    .bind(aid32)
    .bind(offset)
    .bind(limit)
    .fetch_all(&state.db)
    .await?;
    Ok(Json(json!({
        "total": total,
        "reports": rows.iter().map(|r| report_to_dict(r, false)).collect::<Vec<_>>(),
    })))
}

/// GET /api/reports/{report_id}
async fn get_report(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    let mut errors = Errors::default();
    let report_id = path_int(&mut errors, "report_id", &raw_id);
    errors.finish()?;
    let report =
        get_accessible_report(&state.db, report_id.expect("validated"), user.user.id).await?;
    Ok(Json(report_to_dict(&report, true)))
}

/// DELETE /api/reports/{report_id} (owner-only, unlike the read path).
async fn delete_report(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, REPORTS_DELETE)?;
    let mut errors = Errors::default();
    let report_id = path_int(&mut errors, "report_id", &raw_id);
    errors.finish()?;
    let rid = report_id.expect("validated");
    let rid32 = i32col(rid)?;
    let row: Option<(i32,)> =
        sqlx::query_as("SELECT id FROM reporting.reports WHERE id = $1 AND user_id = $2")
            .bind(rid32)
            .bind(user.user.id)
            .fetch_optional(&state.db)
            .await?;
    if row.is_none() {
        return Err(ApiError::not_found("Report not found"));
    }
    sqlx::query("DELETE FROM reporting.reports WHERE id = $1")
        .bind(rid32)
        .execute(&state.db)
        .await?;
    Ok(Json(json!({"detail": "Report deleted"})))
}

/// POST /api/reports/bulk-delete
async fn bulk_delete_reports(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, REPORTS_DELETE)?;
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let ids = match &obj {
        None => {
            errors.finish()?;
            unreachable!("parse_object always errors on None")
        }
        Some(o) => {
            let whole = o.clone();
            let ids = v_req_list_int(&mut errors, o, &whole, "report_ids", Some(1), Some(100));
            errors.finish()?;
            ids.expect("validated")
        }
    };
    let ids32: Vec<i32> = ids
        .iter()
        .map(|n| i32::try_from(*n).unwrap_or(i32::MAX))
        .collect();
    let result = sqlx::query("DELETE FROM reporting.reports WHERE id = ANY($1) AND user_id = $2")
        .bind(&ids32)
        .bind(user.user.id)
        .execute(&state.db)
        .await?;
    if result.rows_affected() == 0 {
        return Err(ApiError::not_found("No matching reports found"));
    }
    Ok(Json(json!({"deleted": result.rows_affected()})))
}

/// GET /api/reports/{report_id}/pdf
async fn download_report_pdf(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Response> {
    let mut errors = Errors::default();
    let report_id = path_int(&mut errors, "report_id", &raw_id);
    errors.finish()?;
    let report =
        get_accessible_report(&state.db, report_id.expect("validated"), user.user.id).await?;
    let Some(pdf) = report.pdf_content.clone() else {
        return Err(ApiError::not_found("PDF not available for this report"));
    };
    let period_str = report.period_end.format("%Y-%m-%d").to_string();
    let filename = format!("report_{period_str}_{}.pdf", report.periodicity);
    let mut resp = Response::new(axum::body::Body::from(pdf));
    resp.headers_mut().insert(
        axum::http::header::CONTENT_TYPE,
        HeaderValue::from_static("application/pdf"),
    );
    resp.headers_mut().insert(
        axum::http::header::CONTENT_DISPOSITION,
        HeaderValue::from_str(&format!("attachment; filename=\"{filename}\""))
            .unwrap_or_else(|_| HeaderValue::from_static("attachment")),
    );
    Ok(resp)
}

const DEFAULT_EXPENSE_CATEGORIES: [&str; 13] = [
    "Housing",
    "Utilities",
    "Transportation",
    "Food",
    "Insurance",
    "Healthcare",
    "Subscriptions",
    "Entertainment",
    "Education",
    "Debt",
    "Donations",
    "Personal",
    "Other",
];

/// GET /api/reports/expense-categories
async fn get_expense_categories(
    State(state): State<AppState>,
    user: CurrentUser,
) -> ApiResult<Json<Value>> {
    let rows: Vec<(Option<String>,)> =
        sqlx::query_as("SELECT DISTINCT category FROM reporting.expense_items WHERE user_id = $1")
            .bind(user.user.id)
            .fetch_all(&state.db)
            .await?;
    let mut cats: Vec<String> = DEFAULT_EXPENSE_CATEGORIES
        .iter()
        .map(|s| s.to_string())
        .collect();
    for (c,) in rows {
        if let Some(c) = c
            && !cats.contains(&c)
        {
            cats.push(c);
        }
    }
    cats.sort();
    Ok(Json(Value::Array(
        cats.into_iter().map(Value::String).collect(),
    )))
}

/// GET /api/reports/goals/{goal_id}/expenses
async fn list_expense_items(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    let mut errors = Errors::default();
    let goal_id = path_int(&mut errors, "goal_id", &raw_id);
    errors.finish()?;
    let goal = get_accessible_goal(&state.db, goal_id.expect("validated"), user.user.id).await?;
    let items: Vec<ExpenseRow> = sqlx::query_as(&format!(
        "SELECT {EXPENSE_COLUMNS} FROM reporting.expense_items \
         WHERE goal_id = $1 ORDER BY sort_order, created_at"
    ))
    .bind(goal.id)
    .fetch_all(&state.db)
    .await?;
    let now = utcnow();
    let is_btc = goal.target_currency == "BTC";
    let tax_pct = goal.tax_withholding_pct.unwrap_or(0.0);
    let (annual_return_pct, account_balance) =
        user_trading_metrics(&state.db, goal.user_id, is_btc, goal.account_id, now).await?;
    let period = goal
        .expense_period
        .clone()
        .unwrap_or_else(|| "monthly".to_string());
    // F4: projected income is the realized-profit run-rate from the income
    // flow's own history — never account_balance x growth rate, which made
    // income proportional to the balance vintage.
    let period_days = match period.as_str() {
        "weekly" => 7.0,
        "monthly" => 30.0,
        "quarterly" => 91.0,
        "yearly" => 365.0,
        _ => 30.0,
    };
    let total_profit =
        closed_profit_total_30d(&state.db, goal.user_id, is_btc, goal.account_id, now).await?;
    let projected_monthly = realized_profit_run_rate(total_profit, 30.0, period_days);
    let coverage = compute_expense_coverage(
        &items,
        &period,
        projected_monthly,
        tax_pct,
        "custom",
        annual_return_pct,
        Some(account_balance),
        local_today(),
    )?;
    let cov_items = coverage["items"].as_array().cloned().unwrap_or_default();
    let cov_savings = coverage["savings_targets"]
        .as_array()
        .cloned()
        .unwrap_or_default();
    let mut by_id: HashMap<i32, &Value> = HashMap::new();
    for entry in cov_items.iter().chain(cov_savings.iter()) {
        if let Some(id) = entry["id"].as_i64().and_then(|n| i32::try_from(n).ok()) {
            by_id.insert(id, entry);
        }
    }
    let mut enriched = Vec::with_capacity(items.len());
    for item in &items {
        let mut d = expense_item_to_dict(
            item,
            Some(&period),
            annual_return_pct,
            tax_pct,
            local_today(),
        );
        let dmap = d.as_object_mut().unwrap();
        if let Some(wf) = by_id.get(&item.id) {
            let wf = wf.as_object().unwrap();
            // `.get(key, default)` like Python (Map indexing would panic on
            // absence; savings-only keys default per item kind).
            dmap.insert(
                "dynamic_reserved".to_string(),
                wf.get("dynamic_reserved").cloned().unwrap_or(json!(0.0)),
            );
            dmap.insert(
                "income_earmarked".to_string(),
                wf.get("income_earmarked").cloned().unwrap_or(json!(0.0)),
            );
            dmap.insert(
                "dynamic_on_track".to_string(),
                wf.get("dynamic_on_track")
                    .cloned()
                    .unwrap_or(Value::Bool(false)),
            );
            dmap.insert(
                "waterfall_status".to_string(),
                wf.get("status").cloned().unwrap_or(json!("unknown")),
            );
            dmap.insert(
                "waterfall_coverage_pct".to_string(),
                wf.get("coverage_pct").cloned().unwrap_or(json!(0.0)),
            );
            if wf.contains_key("normalized_amount") {
                dmap.insert(
                    "normalized_amount".to_string(),
                    wf["normalized_amount"].clone(),
                );
            }
            if item.item_type == "savings_target" {
                dmap.insert(
                    "capital_gap".to_string(),
                    wf.get("capital_gap")
                        .cloned()
                        .unwrap_or_else(|| dmap["capital_gap"].clone()),
                );
                dmap.insert(
                    "capital_required".to_string(),
                    wf.get("capital_required")
                        .cloned()
                        .unwrap_or_else(|| dmap["capital_required"].clone()),
                );
                dmap.insert(
                    "monthly_contribution".to_string(),
                    wf.get("monthly_contribution")
                        .cloned()
                        .unwrap_or(json!(0.0)),
                );
            }
        }
        enriched.push(Value::Object(dmap.clone()));
    }
    // Explicitly built like Python: only these keys, `.get()` misses as
    // null (no totals/counts/rate internals leak into the summary).
    let mut summary = Map::new();
    summary.insert("shortfall".to_string(), coverage["shortfall"].clone());
    summary.insert(
        "income_after_tax".to_string(),
        coverage["income_after_tax"].clone(),
    );
    summary.insert(
        "total_expenses".to_string(),
        coverage["total_expenses"].clone(),
    );
    for key in [
        "partial_item_name",
        "partial_item_shortfall",
        "next_uncovered_name",
        "next_uncovered_amount",
        "first_gap_savings_name",
        "first_gap_savings_cap_gap",
        "first_gap_savings_capital_required",
        "first_blocked_after_savings_name",
        "first_blocked_after_savings_amount",
    ] {
        summary.insert(
            key.to_string(),
            coverage.get(key).cloned().unwrap_or(Value::Null),
        );
    }
    summary.insert("account_balance".to_string(), json!(account_balance));
    summary.insert("annual_return_pct".to_string(), json!(annual_return_pct));
    summary.insert("tax_pct".to_string(), json!(tax_pct));
    summary.insert("period".to_string(), json!(period));
    Ok(Json(
        json!({"items": enriched, "coverage_summary": Value::Object(summary)}),
    ))
}

fn parse_savings_date(s: &str) -> Option<NaiveDate> {
    NaiveDate::parse_from_str(s, "%Y-%m-%d")
        .or_else(|_| NaiveDate::parse_from_str(s, "%Y%m%d"))
        .ok()
}

/// POST /api/reports/goals/{goal_id}/expenses
#[allow(clippy::too_many_lines)]
async fn create_expense_item(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, REPORTS_WRITE)?;
    let mut errors = Errors::default();
    let goal_id = path_int(&mut errors, "goal_id", &raw_id);
    let obj = jbody::parse_object(&body, &mut errors);
    let v = match &obj {
        None => {
            errors.finish()?;
            unreachable!("parse_object always errors on None")
        }
        Some(o) => {
            let whole = o.clone();
            let category = v_req_str(&mut errors, o, &whole, "category", Some(1), Some(100), None);
            let name = v_req_str(&mut errors, o, &whole, "name", Some(1), Some(200), None);
            let amount =
                v_reqdef_float(&mut errors, o, "amount", 0.0, &[FBound::Ge(0.0, json!(0))]);
            let frequency = v_reqdef_str(
                &mut errors,
                o,
                "frequency",
                "monthly",
                None,
                None,
                Some((PAT_FREQUENCY, is_frequency)),
            );
            let frequency_n = v_opt_int(&mut errors, o, "frequency_n", Some(1), None);
            let frequency_anchor = v_opt_str(&mut errors, o, "frequency_anchor", None, None, None);
            let due_day = v_opt_int(&mut errors, o, "due_day", Some(-1), Some(31));
            let due_month = v_opt_int(&mut errors, o, "due_month", Some(1), Some(12));
            let login_url = v_opt_str(&mut errors, o, "login_url", None, Some(500), None);
            let amount_mode = v_def_str(
                &mut errors,
                o,
                "amount_mode",
                "fixed",
                None,
                None,
                Some((PAT_AMOUNT_MODE, is_amount_mode)),
            );
            let percent_of_income = v_opt_float(
                &mut errors,
                o,
                "percent_of_income",
                &[FBound::Gt(0.0, json!(0)), FBound::Le(100.0, json!(100))],
            );
            let percent_basis = v_opt_str(
                &mut errors,
                o,
                "percent_basis",
                None,
                None,
                Some((PAT_PERCENT_BASIS, is_percent_basis)),
            );
            let item_type = v_def_str(
                &mut errors,
                o,
                "item_type",
                "expense",
                None,
                None,
                Some((PAT_ITEM_TYPE, is_item_type)),
            );
            let savings_target_amount = v_opt_float(
                &mut errors,
                o,
                "savings_target_amount",
                &[FBound::Gt(0.0, json!(0))],
            );
            let savings_target_date =
                v_opt_str(&mut errors, o, "savings_target_date", None, None, None);
            let savings_is_recurring = v_def_bool(&mut errors, o, "savings_is_recurring", false);
            let savings_recurrence_months =
                v_opt_int(&mut errors, o, "savings_recurrence_months", Some(1), None);
            let assumed_growth_rate_pct = v_opt_float(
                &mut errors,
                o,
                "assumed_growth_rate_pct",
                &[FBound::Ge(0.0, json!(0)), FBound::Le(100.0, json!(100))],
            );
            let savings_current_balance = v_opt_float(
                &mut errors,
                o,
                "savings_current_balance",
                &[FBound::Ge(0.0, json!(0))],
            );
            errors.finish()?;
            (
                goal_id.expect("validated"),
                category.expect("validated"),
                name.expect("validated"),
                amount.expect("validated"),
                frequency.expect("validated"),
                frequency_n.expect("validated"),
                frequency_anchor.expect("validated"),
                due_day.expect("validated"),
                due_month.expect("validated"),
                login_url.expect("validated"),
                amount_mode.expect("validated"),
                percent_of_income.expect("validated"),
                percent_basis.expect("validated"),
                item_type.expect("validated"),
                savings_target_amount.expect("validated"),
                savings_target_date.expect("validated"),
                savings_is_recurring.expect("validated"),
                savings_recurrence_months.expect("validated"),
                assumed_growth_rate_pct.expect("validated"),
                savings_current_balance.expect("validated"),
            )
        }
    };
    let (
        goal_id,
        category,
        name,
        amount,
        frequency,
        frequency_n,
        frequency_anchor,
        due_day,
        due_month,
        login_url,
        amount_mode,
        percent_of_income,
        percent_basis,
        item_type,
        savings_target_amount,
        savings_target_date,
        savings_is_recurring,
        savings_recurrence_months,
        assumed_growth_rate_pct,
        savings_current_balance,
    ) = v;
    // Model validators (only when every field passed). The validator is a
    // single function that raises: the FIRST failure wins, the rest never run.
    let whole = obj.clone().unwrap_or_default();
    let mut verr = Errors::default();
    if frequency == "every_n_days" && frequency_n.is_none() {
        model_value_error(
            &mut verr,
            &whole,
            "frequency_n is required when frequency is 'every_n_days'",
        );
    } else if due_day == Some(0) {
        model_value_error(&mut verr, &whole, "due_day must be -1 (last day) or 1-31");
    } else if amount_mode == "percent_of_income" && percent_of_income.is_none() {
        model_value_error(
            &mut verr,
            &whole,
            "percent_of_income is required when amount_mode is 'percent_of_income'",
        );
    } else if item_type == "savings_target" {
        if savings_target_amount.is_none() {
            model_value_error(
                &mut verr,
                &whole,
                "savings_target_amount is required for savings targets",
            );
        } else if savings_target_date.is_none() {
            model_value_error(
                &mut verr,
                &whole,
                "savings_target_date is required for savings targets",
            );
        }
    }
    verr.finish()?;

    let goal = get_writable_goal(&state.db, goal_id, &user).await?;
    if goal.target_type != "expenses" {
        return Err(ApiError::bad_request(
            "Can only add expense items to expenses goals",
        ));
    }
    // `""` is falsy so Python treats it as absent (stores NULL).
    let savings_date = match savings_target_date {
        Some(ref s) if !s.is_empty() => match parse_savings_date(s) {
            Some(d) => Some(d),
            None => {
                return Err(ApiError {
                    status: StatusCode::UNPROCESSABLE_ENTITY,
                    detail: Value::String("savings_target_date must be YYYY-MM-DD".to_string()),
                    bearer_challenge: false,
                    retry_after: None,
                });
            }
        },
        _ => None,
    };
    let now = utcnow();
    // One transaction mirroring the single commit (item insert + target
    // recompute write).
    let mut tx = state.db.begin().await?;
    let item: ExpenseRow = sqlx::query_as(&format!(
        "INSERT INTO reporting.expense_items (goal_id, user_id, category, name, amount, \
         frequency, frequency_n, frequency_anchor, due_day, due_month, login_url, \
         amount_mode, percent_of_income, percent_basis, item_type, savings_target_amount, \
         savings_target_date, savings_is_recurring, savings_recurrence_months, \
         assumed_growth_rate_pct, savings_current_balance, is_active, sort_order, \
         created_at, updated_at) \
         VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, \
         $16, $17, $18, $19, $20, $21, TRUE, 0, $22, $22) RETURNING {EXPENSE_COLUMNS}"
    ))
    .bind(goal.id)
    .bind(goal.user_id)
    .bind(&category)
    .bind(&name)
    .bind(amount)
    .bind(&frequency)
    .bind(frequency_n)
    .bind(frequency_anchor)
    .bind(due_day)
    .bind(due_month)
    .bind(login_url)
    .bind(&amount_mode)
    .bind(percent_of_income)
    .bind(percent_basis)
    .bind(&item_type)
    .bind(savings_target_amount)
    .bind(savings_date)
    .bind(savings_is_recurring)
    .bind(savings_recurrence_months)
    .bind(assumed_growth_rate_pct)
    .bind(savings_current_balance.unwrap_or(0.0))
    .bind(now)
    .fetch_one(&mut *tx)
    .await?;
    recalculate_in_tx(&mut tx, goal.id, goal.expense_period.as_deref()).await?;
    tx.commit().await?;
    let period = goal
        .expense_period
        .clone()
        .unwrap_or_else(|| "monthly".to_string());
    Ok(Json(expense_item_to_dict(
        &item,
        Some(&period),
        0.0,
        0.0,
        local_today(),
    )))
}

/// The sum behind `recalculate_goal_target`: the goal's active fixed-amount items normalised to
/// `expense_period`, rounded to cents. Reads only; the caller decides what to write.
async fn goal_target_from_items(
    conn: &mut sqlx::PgConnection,
    goal_id: i32,
    expense_period: Option<&str>,
) -> Result<f64, ApiError> {
    // ORDER BY id: float addition is order-sensitive and Python sums in id
    // order (see goal_expense_stats).
    let items: Vec<ExpenseRow> = sqlx::query_as(&format!(
        "SELECT {EXPENSE_COLUMNS} FROM reporting.expense_items \
         WHERE goal_id = $1 AND is_active IS TRUE ORDER BY id"
    ))
    .bind(goal_id)
    .fetch_all(&mut *conn)
    .await?;
    let mut total_monthly = 0.0;
    for item in &items {
        if is_fixed_mode(item.amount_mode.as_deref()) {
            total_monthly += normalize_to_monthly(item.amount, &item.frequency, item.frequency_n)
                .map_err(|()| {
                ApiError::internal(format!("Unknown frequency: {}", item.frequency))
            })?;
        }
    }
    let period = expense_period.unwrap_or("monthly");
    let total = normalize_monthly_to_period(total_monthly, period)
        .map_err(|()| ApiError::internal(format!("Unknown period: {period}")))?;
    Ok(py_round(total, 2))
}

async fn recalculate_in_tx(
    tx: &mut sqlx::Transaction<'_, sqlx::Postgres>,
    goal_id: i32,
    expense_period: Option<&str>,
) -> Result<f64, ApiError> {
    let new_target = goal_target_from_items(tx, goal_id, expense_period).await?;
    sqlx::query(
        "UPDATE reporting.report_goals SET target_value = $1, updated_at = $2 WHERE id = $3",
    )
    .bind(new_target)
    .bind(utcnow())
    .bind(goal_id)
    .execute(&mut **tx)
    .await?;
    Ok(new_target)
}

/// PUT /api/reports/goals/{goal_id}/expenses/reorder
async fn reorder_expense_items(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, REPORTS_WRITE)?;
    let mut errors = Errors::default();
    let goal_id = path_int(&mut errors, "goal_id", &raw_id);
    let obj = jbody::parse_object(&body, &mut errors);
    let ids = match &obj {
        None => {
            errors.finish()?;
            unreachable!("parse_object always errors on None")
        }
        Some(o) => {
            let whole = o.clone();
            let ids = v_req_list_int(&mut errors, o, &whole, "item_ids", Some(1), None);
            errors.finish()?;
            (goal_id.expect("validated"), ids.expect("validated"))
        }
    };
    let (goal_id, ids) = ids;
    let goal = get_writable_goal(&state.db, goal_id, &user).await?;
    let rows: Vec<(i32,)> =
        sqlx::query_as("SELECT id FROM reporting.expense_items WHERE goal_id = $1")
            .bind(goal.id)
            .fetch_all(&state.db)
            .await?;
    let known: std::collections::HashSet<i64> = rows.into_iter().map(|(i,)| i64::from(i)).collect();
    let invalid: Vec<i64> = ids.iter().filter(|i| !known.contains(i)).copied().collect();
    if !invalid.is_empty() {
        return Err(ApiError::bad_request(format!(
            "Invalid item IDs: {invalid:?}"
        )));
    }
    let now = utcnow();
    let mut tx = state.db.begin().await?;
    for (idx, item_id) in ids.iter().enumerate() {
        sqlx::query(
            "UPDATE reporting.expense_items SET sort_order = $1, updated_at = $2 WHERE id = $3",
        )
        .bind(i32::try_from(idx).unwrap_or(i32::MAX))
        .bind(now)
        .bind(i32col(*item_id).unwrap_or(i32::MAX))
        .execute(&mut *tx)
        .await?;
    }
    tx.commit().await?;
    Ok(Json(
        json!({"detail": "Expense items reordered", "count": ids.len()}),
    ))
}

/// PUT /api/reports/goals/{goal_id}/expenses/{item_id}
#[allow(clippy::too_many_lines)]
async fn update_expense_item(
    State(state): State<AppState>,
    user: CurrentUser,
    Path((raw_gid, raw_iid)): Path<(String, String)>,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, REPORTS_WRITE)?;
    let mut errors = Errors::default();
    let goal_id = path_int(&mut errors, "goal_id", &raw_gid);
    let item_id = path_int(&mut errors, "item_id", &raw_iid);
    let obj = jbody::parse_object(&body, &mut errors);
    let u = match &obj {
        None => {
            errors.finish()?;
            unreachable!("parse_object always errors on None")
        }
        Some(o) => {
            let category = upd_str(&mut errors, o, "category", Some(1), Some(100), None);
            let name = upd_str(&mut errors, o, "name", Some(1), Some(200), None);
            let amount = upd_float(&mut errors, o, "amount", &[FBound::Ge(0.0, json!(0))]);
            let frequency = upd_str(
                &mut errors,
                o,
                "frequency",
                None,
                None,
                Some((PAT_FREQUENCY, is_frequency)),
            );
            let frequency_n = upd_int(&mut errors, o, "frequency_n", Some(1), None);
            let frequency_anchor = upd_str(&mut errors, o, "frequency_anchor", None, None, None);
            let due_day = upd_int(&mut errors, o, "due_day", Some(-1), Some(31));
            let due_month = upd_int(&mut errors, o, "due_month", Some(1), Some(12));
            let login_url = upd_str(&mut errors, o, "login_url", None, Some(500), None);
            let amount_mode = upd_str(
                &mut errors,
                o,
                "amount_mode",
                None,
                None,
                Some((PAT_AMOUNT_MODE, is_amount_mode)),
            );
            let percent_of_income = upd_float(
                &mut errors,
                o,
                "percent_of_income",
                &[FBound::Gt(0.0, json!(0)), FBound::Le(100.0, json!(100))],
            );
            let percent_basis = upd_str(
                &mut errors,
                o,
                "percent_basis",
                None,
                None,
                Some((PAT_PERCENT_BASIS, is_percent_basis)),
            );
            let is_active = upd_bool(&mut errors, o, "is_active");
            let savings_target_amount = upd_float(
                &mut errors,
                o,
                "savings_target_amount",
                &[FBound::Gt(0.0, json!(0))],
            );
            let savings_target_date =
                upd_str(&mut errors, o, "savings_target_date", None, None, None);
            let savings_is_recurring = upd_bool(&mut errors, o, "savings_is_recurring");
            let savings_recurrence_months =
                upd_int(&mut errors, o, "savings_recurrence_months", Some(1), None);
            let assumed_growth_rate_pct = upd_float(
                &mut errors,
                o,
                "assumed_growth_rate_pct",
                &[FBound::Ge(0.0, json!(0)), FBound::Le(100.0, json!(100))],
            );
            let savings_current_balance = upd_float(
                &mut errors,
                o,
                "savings_current_balance",
                &[FBound::Ge(0.0, json!(0))],
            );
            errors.finish()?;
            (
                goal_id.expect("validated"),
                item_id.expect("validated"),
                category.expect("validated"),
                name.expect("validated"),
                amount.expect("validated"),
                frequency.expect("validated"),
                frequency_n.expect("validated"),
                frequency_anchor.expect("validated"),
                due_day.expect("validated"),
                due_month.expect("validated"),
                login_url.expect("validated"),
                amount_mode.expect("validated"),
                percent_of_income.expect("validated"),
                percent_basis.expect("validated"),
                is_active.expect("validated"),
                savings_target_amount.expect("validated"),
                savings_target_date.expect("validated"),
                savings_is_recurring.expect("validated"),
                savings_recurrence_months.expect("validated"),
                assumed_growth_rate_pct.expect("validated"),
                savings_current_balance.expect("validated"),
            )
        }
    };
    let (
        goal_id,
        item_id,
        category,
        name,
        amount,
        frequency,
        frequency_n,
        frequency_anchor,
        due_day,
        due_month,
        login_url,
        amount_mode,
        percent_of_income,
        percent_basis,
        is_active,
        savings_target_amount,
        savings_target_date,
        savings_is_recurring,
        savings_recurrence_months,
        assumed_growth_rate_pct,
        savings_current_balance,
    ) = u;
    let goal = get_writable_goal(&state.db, goal_id, &user).await?;
    let iid32 = i32col(item_id)?;
    let item: Option<ExpenseRow> = sqlx::query_as(&format!(
        "SELECT {EXPENSE_COLUMNS} FROM reporting.expense_items WHERE id = $1 AND goal_id = $2"
    ))
    .bind(iid32)
    .bind(goal.id)
    .fetch_optional(&state.db)
    .await?;
    let Some(mut item) = item else {
        return Err(ApiError::not_found("Expense item not found"));
    };
    if category.present {
        item.category = category.value.unwrap_or_default();
    }
    if name.present {
        item.name = name.value.unwrap_or_default();
    }
    if amount.present {
        item.amount = amount.value.unwrap_or_default();
    }
    if frequency.present {
        item.frequency = frequency.value.unwrap_or_default();
    }
    if frequency_n.present {
        item.frequency_n = frequency_n.value.map(i32col).transpose()?;
    }
    if frequency_anchor.present {
        item.frequency_anchor = frequency_anchor.value;
    }
    if due_day.present {
        item.due_day = due_day.value.map(i32col).transpose()?;
    }
    if due_month.present {
        item.due_month = due_month.value.map(i32col).transpose()?;
    }
    if login_url.present {
        item.login_url = login_url.value;
    }
    if amount_mode.present {
        item.amount_mode = amount_mode.value;
    }
    if percent_of_income.present {
        item.percent_of_income = percent_of_income.value;
    }
    if percent_basis.present {
        item.percent_basis = percent_basis.value;
    }
    if is_active.present {
        item.is_active = is_active.value;
    }
    if savings_target_amount.present {
        item.savings_target_amount = savings_target_amount.value;
    }
    if savings_target_date.present {
        // `""` is falsy so Python skips parsing and stores the empty string,
        // which the date column rejects -> 500. Mirror that 500 here.
        item.savings_target_date = match savings_target_date.value {
            Some(ref s) if s.is_empty() => {
                return Err(ApiError::internal("invalid input for date column"));
            }
            Some(ref s) => match parse_savings_date(s) {
                Some(d) => Some(d),
                None => {
                    return Err(ApiError {
                        status: StatusCode::UNPROCESSABLE_ENTITY,
                        detail: Value::String("savings_target_date must be YYYY-MM-DD".to_string()),
                        bearer_challenge: false,
                        retry_after: None,
                    });
                }
            },
            None => None,
        };
    }
    if savings_is_recurring.present {
        item.savings_is_recurring = savings_is_recurring.value.unwrap_or(false);
    }
    if savings_recurrence_months.present {
        item.savings_recurrence_months = savings_recurrence_months.value.map(i32col).transpose()?;
    }
    if assumed_growth_rate_pct.present {
        item.assumed_growth_rate_pct = assumed_growth_rate_pct.value;
    }
    if savings_current_balance.present {
        item.savings_current_balance = savings_current_balance.value.unwrap_or(0.0);
    }
    let now = utcnow();
    let mut tx = state.db.begin().await?;
    sqlx::query(
        "UPDATE reporting.expense_items SET category = $1, name = $2, amount = $3, \
         frequency = $4, frequency_n = $5, frequency_anchor = $6, due_day = $7, \
         due_month = $8, login_url = $9, amount_mode = $10, percent_of_income = $11, \
         percent_basis = $12, is_active = $13, savings_target_amount = $14, \
         savings_target_date = $15, savings_is_recurring = $16, \
         savings_recurrence_months = $17, assumed_growth_rate_pct = $18, \
         savings_current_balance = $19, updated_at = $20 WHERE id = $21",
    )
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
    .bind(item.savings_target_amount)
    .bind(item.savings_target_date)
    .bind(item.savings_is_recurring)
    .bind(item.savings_recurrence_months)
    .bind(item.assumed_growth_rate_pct)
    .bind(item.savings_current_balance)
    .bind(now)
    .bind(item.id)
    .execute(&mut *tx)
    .await?;
    recalculate_in_tx(&mut tx, goal.id, goal.expense_period.as_deref()).await?;
    tx.commit().await?;
    let period = goal
        .expense_period
        .clone()
        .unwrap_or_else(|| "monthly".to_string());
    Ok(Json(expense_item_to_dict(
        &item,
        Some(&period),
        0.0,
        0.0,
        local_today(),
    )))
}

/// DELETE /api/reports/goals/{goal_id}/expenses/{item_id}
/// (Note: gated by REPORTS_WRITE, not REPORTS_DELETE, like Python.)
async fn delete_expense_item(
    State(state): State<AppState>,
    user: CurrentUser,
    Path((raw_gid, raw_iid)): Path<(String, String)>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, REPORTS_WRITE)?;
    let mut errors = Errors::default();
    let goal_id = path_int(&mut errors, "goal_id", &raw_gid);
    let item_id = path_int(&mut errors, "item_id", &raw_iid);
    errors.finish()?;
    let (goal_id, item_id) = (goal_id.expect("validated"), item_id.expect("validated"));
    let goal = get_writable_goal(&state.db, goal_id, &user).await?;
    let iid32 = i32col(item_id)?;
    let exists: Option<(i32,)> =
        sqlx::query_as("SELECT id FROM reporting.expense_items WHERE id = $1 AND goal_id = $2")
            .bind(iid32)
            .bind(goal.id)
            .fetch_optional(&state.db)
            .await?;
    if exists.is_none() {
        return Err(ApiError::not_found("Expense item not found"));
    }
    let mut tx = state.db.begin().await?;
    // Python recalculates BEFORE the delete is flushed: AsyncSession runs with
    // autoflush=False and the handler calls recalculate_goal_target() after
    // db.delete() with no intervening flush, so the SELECT still sees the
    // to-be-deleted item. Recalculate first to mirror that (create flushes
    // explicitly, so create/update keep the write-then-recalculate order).
    recalculate_in_tx(&mut tx, goal.id, goal.expense_period.as_deref()).await?;
    sqlx::query("DELETE FROM reporting.expense_items WHERE id = $1")
        .bind(iid32)
        .execute(&mut *tx)
        .await?;
    tx.commit().await?;
    Ok(Json(json!({"detail": "Expense item deleted"})))
}

fn parse_ymd_param(s: &str) -> Option<NaiveDateTime> {
    NaiveDate::parse_from_str(s, "%Y-%m-%d")
        .ok()
        .map(|d| d.and_hms_opt(0, 0, 0).unwrap())
}

/// GET /api/reports/goals/{goal_id}/trend
async fn get_goal_trend(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut errors = Errors::default();
    let goal_id = path_int(&mut errors, "goal_id", &raw_id);
    errors.finish()?;
    let goal = get_accessible_goal(&state.db, goal_id.expect("validated"), user.user.id).await?;
    if goal.target_type == "income" {
        return Err(ApiError::bad_request(
            "Trend charts are not supported for income goals",
        ));
    }
    let map = raw_query_map(query.as_deref());
    // `if from_date:` — empty string means absent.
    let from_raw = map.get("from_date").filter(|s| !s.is_empty());
    let to_raw = map.get("to_date").filter(|s| !s.is_empty());
    let from_date = match from_raw {
        Some(s) => match parse_ymd_param(s) {
            Some(d) => Some(d),
            None => return Err(ApiError::bad_request("Invalid from_date format")),
        },
        None => None,
    };
    let to_date = match to_raw {
        Some(s) => match parse_ymd_param(s) {
            Some(d) => Some(d),
            None => return Err(ApiError::bad_request("Invalid to_date format")),
        },
        None => None,
    };
    let now = utcnow();
    let count: i64 = sqlx::query_scalar(
        "SELECT COUNT(*) FROM reporting.goal_progress_snapshots WHERE goal_id = $1",
    )
    .bind(goal.id)
    .fetch_one(&state.db)
    .await?;
    if count == 0 {
        // Read-only-session mirror (see backfill_goal_snapshots): any row
        // the backfill would insert 500s the request having written nothing.
        if backfill_goal_snapshots(&state.db, &goal, now, false).await? > 0 {
            return Err(ApiError::internal("read-only backfill"));
        }
    }
    let start = from_date.unwrap_or(goal.start_date);
    let end = to_date.unwrap_or_else(|| now.min(goal.target_date));
    let snaps: Vec<SnapshotRow> = sqlx::query_as(
        "SELECT current_value, progress_pct, on_track, snapshot_date \
         FROM reporting.goal_progress_snapshots \
         WHERE goal_id = $1 AND snapshot_date >= $2 AND snapshot_date <= $3 \
         ORDER BY snapshot_date",
    )
    .bind(goal.id)
    .bind(start)
    .bind(end)
    .fetch_all(&state.db)
    .await?;
    let target = goal_target_value(&goal);
    let total_duration = (goal.target_date - goal.start_date).num_seconds() as f64;
    let is_btc = goal.target_currency == "BTC";
    let precision = if is_btc { 8 } else { 2 };
    let is_expense = goal.target_type == "expenses";
    let ideal_start = if goal.target_type == "profit" || is_expense {
        0.0
    } else if let Some(first) = snaps.first() {
        first.current_value
    } else {
        0.0
    };
    let mut points = Vec::with_capacity(snaps.len() + 1);
    for snap in &snaps {
        let elapsed = (snap.snapshot_date - goal.start_date).num_seconds() as f64;
        let fraction = if total_duration > 0.0 {
            elapsed / total_duration
        } else {
            1.0
        };
        let fraction = fraction.clamp(0.0, 1.0);
        let (actual, ideal) = if is_expense {
            (
                py_round(snap.progress_pct, 2),
                py_round(100.0 * fraction, 2),
            )
        } else {
            (
                py_round(snap.current_value, precision),
                py_round(ideal_start + (target - ideal_start) * fraction, precision),
            )
        };
        points.push(json!({
            "date": snap.snapshot_date.format("%Y-%m-%d").to_string(),
            "current_value": actual,
            "ideal_value": ideal,
            "progress_pct": snap.progress_pct,
            "on_track": snap.on_track,
        }));
    }
    let target_date_str = goal.target_date.format("%Y-%m-%d").to_string();
    if let Some(last) = points.last()
        && last["date"] != json!(target_date_str)
    {
        points.push(json!({
            "date": target_date_str,
            "current_value": Value::Null,
            "ideal_value": py_round(if is_expense { 100.0 } else { target }, precision),
            "progress_pct": Value::Null,
            "on_track": Value::Null,
        }));
    }
    Ok(Json(json!({
        "goal": {
            "id": goal.id,
            "name": goal.name,
            "target_type": goal.target_type,
            "target_currency": goal.target_currency,
            "target_value": target,
            "start_date": goal.start_date.format("%Y-%m-%d").to_string(),
            "target_date": target_date_str,
        },
        "ideal_start_value": if is_expense { 0.0 } else { py_round(ideal_start, precision) },
        "ideal_end_value": if is_expense { 100.0 } else { target },
        "data_points": points,
        "chart_settings": {"chart_horizon": goal.chart_horizon.unwrap_or_else(|| "auto".to_string())},
    })))
}

/// POST /api/reports/generate
async fn generate_report(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, REPORTS_WRITE)?;
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let schedule_id = match &obj {
        None => {
            errors.finish()?;
            unreachable!("parse_object always errors on None")
        }
        Some(o) => {
            let whole = o.clone();
            let sid = v_req_int(&mut errors, o, &whole, "schedule_id", None, None);
            errors.finish()?;
            sid.expect("validated")
        }
    };
    let (schedule, _) = get_writable_schedule(&state.db, schedule_id, &user).await?;
    let now = utcnow();
    // Self-heal orphaned pendings first (committed immediately, like Python).
    let orphan_cutoff = now - chrono::TimeDelta::minutes(15);
    sqlx::query(
        "UPDATE reporting.reports SET generation_status = 'failed', \
         generation_error = 'Generation did not finish (the server restarted). Please try again.' \
         WHERE generation_status = 'pending' AND created_at < $1",
    )
    .bind(orphan_cutoff)
    .execute(&state.db)
    .await?;
    // `if schedule.schedule_type:` — empty string takes the legacy path.
    let bounds = match schedule.schedule_type.as_deref() {
        Some(s) if !s.is_empty() => period_bounds_flexible(
            schedule.schedule_type.as_deref(),
            schedule.quarter_start_month,
            schedule.period_window.as_deref(),
            schedule.lookback_value,
            schedule.lookback_unit.as_deref(),
            schedule.force_standard_days.as_deref(),
            now,
        ),
        _ => period_bounds_legacy(&schedule.periodicity, now),
    };
    // send_email defaults true; delivery starts "pending" only when the
    // schedule actually has recipients (Python truthiness on the JSON).
    let has_recipients = match &schedule.recipients {
        None | Some(Value::Null) => false,
        Some(Value::Array(a)) => !a.is_empty(),
        Some(Value::Object(m)) => !m.is_empty(),
        Some(Value::String(s)) => !s.is_empty(),
        Some(Value::Number(n)) => n.as_f64() != Some(0.0),
        Some(Value::Bool(b)) => *b,
    };
    let delivery_status = if has_recipients { "pending" } else { "manual" };
    let row: ReportRow = sqlx::query_as(
        "INSERT INTO reporting.reports (user_id, account_id, schedule_id, period_start, \
         period_end, periodicity, delivery_status, generation_status, created_at) \
         VALUES ($1, $2, $3, $4, $5, $6, $7, 'pending', $8) \
         RETURNING id, user_id, account_id, schedule_id, \
         (SELECT name FROM reporting.report_schedules WHERE id = schedule_id) AS schedule_name, \
         period_start, period_end, periodicity, report_data, html_content, pdf_content, \
         ai_summary, ai_provider_used, delivery_status, delivered_at, delivery_recipients, \
         generation_status, generation_error, created_at",
    )
    .bind(user.user.id)
    .bind(schedule.account_id)
    .bind(schedule.id)
    .bind(bounds.0)
    .bind(bounds.1)
    .bind(&schedule.periodicity)
    .bind(delivery_status)
    .bind(now)
    .fetch_one(&state.db)
    .await?;
    // The heavy generation runs in a fire-and-forget asyncio task in Python
    // (no equivalent here yet); the immediate pending row is the response.
    Ok(Json(report_to_dict(&row, true)))
}

fn goal_target_value(goal: &GoalRow) -> f64 {
    if goal.target_type == "both" {
        goal.target_balance_value.unwrap_or(goal.target_value)
    } else {
        goal.target_value
    }
}

/// `backfill_goal_snapshots`: one snapshot per day from start_date to today.
/// Returns the number created.
///
/// `persist = false` is the differential dry-run: Python backfills through
/// the READ-ONLY session, so the flush of the first inserted row raises and
/// the endpoint 500s having written nothing. The dry run counts the rows
/// that WOULD insert (still running the coverage math, which can 500 first)
/// and the handler converts a nonzero count into the same 500.
async fn backfill_goal_snapshots(
    db: &sqlx::PgPool,
    goal: &GoalRow,
    now: NaiveDateTime,
    persist: bool,
) -> Result<i64, ApiError> {
    if goal.target_type == "income" {
        return Ok(0);
    }
    if goal.target_type == "expenses" {
        return backfill_expense_snapshots(db, goal, now, persist).await;
    }
    let today = now.date().and_hms_opt(0, 0, 0).unwrap();
    let start = goal.start_date.date().and_hms_opt(0, 0, 0).unwrap();
    if start > today {
        return Ok(0);
    }
    #[derive(sqlx::FromRow)]
    struct Snap {
        snapshot_date: NaiveDateTime,
        total_value_usd: f64,
        total_value_btc: f64,
    }
    let snaps: Vec<Snap> = sqlx::query_as(&format!(
        "SELECT s.snapshot_date, s.total_value_usd, s.total_value_btc \
         FROM reporting.account_value_snapshots s \
         JOIN trading.accounts a ON a.id = s.account_id \
         WHERE s.user_id = $1 AND s.snapshot_date >= $2 AND s.snapshot_date <= $3 \
         AND ($4::int IS NULL OR s.account_id = $4) AND a.is_active IS TRUE \
         AND s.id IN ({LATEST_CAPTURE_IDS_IN_RANGE}) \
         ORDER BY s.snapshot_date"
    ))
    .bind(goal.user_id)
    .bind(start)
    .bind(today)
    .bind(goal.account_id)
    .fetch_all(db)
    .await?;
    if snaps.is_empty() {
        return Ok(0);
    }
    let mut daily: HashMap<String, (f64, f64)> = HashMap::new();
    for s in &snaps {
        let key = s
            .snapshot_date
            .date()
            .and_hms_opt(0, 0, 0)
            .unwrap()
            .format("%Y-%m-%dT%H:%M:%S")
            .to_string();
        let e = daily.entry(key).or_insert((0.0, 0.0));
        e.0 += s.total_value_usd;
        e.1 += s.total_value_btc;
    }
    // Cumulative closed-position profit per day (profit/both goals).
    let mut profit_by_date: HashMap<String, (f64, f64)> = HashMap::new();
    if goal.target_type == "profit" || goal.target_type == "both" {
        #[derive(sqlx::FromRow)]
        struct Pos {
            closed_at: Option<NaiveDateTime>,
            profit_usd: Option<f64>,
            profit_quote: Option<f64>,
            product_id: Option<String>,
        }
        let positions: Vec<Pos> = sqlx::query_as(
            "SELECT closed_at, profit_usd, profit_quote, product_id FROM trading.positions \
             WHERE user_id = $1 AND status = 'closed' AND closed_at >= $2 \
             AND closed_at <= $3 AND ($4::int IS NULL OR account_id = $4) \
             ORDER BY closed_at",
        )
        .bind(goal.user_id)
        .bind(start)
        .bind(today + chrono::TimeDelta::days(1))
        .bind(goal.account_id)
        .fetch_all(db)
        .await?;
        let pre: Option<f64> = sqlx::query_scalar(
            "SELECT COALESCE(SUM(profit_usd), 0) FROM trading.positions \
             WHERE user_id = $1 AND status = 'closed' AND closed_at < $2 \
             AND ($3::int IS NULL OR account_id = $3)",
        )
        .bind(goal.user_id)
        .bind(start)
        .bind(goal.account_id)
        .fetch_one(db)
        .await?;
        let mut cum_usd = pre.unwrap_or(0.0);
        let mut cum_btc = 0.0;
        let mut idx = 0;
        let mut day = start;
        while day <= today {
            while idx < positions.len() {
                let pdate = positions[idx]
                    .closed_at
                    .map(|c| c.date().and_hms_opt(0, 0, 0).unwrap());
                match pdate {
                    Some(pd) if pd <= day => {
                        cum_usd += positions[idx].profit_usd.unwrap_or(0.0);
                        if positions[idx]
                            .product_id
                            .as_deref()
                            .unwrap_or("")
                            .ends_with("-BTC")
                        {
                            cum_btc += positions[idx].profit_quote.unwrap_or(0.0);
                        }
                        idx += 1;
                    }
                    _ => break,
                }
            }
            profit_by_date.insert(
                day.format("%Y-%m-%dT%H:%M:%S").to_string(),
                (cum_usd, cum_btc),
            );
            day += chrono::TimeDelta::days(1);
        }
    }
    let existing: Vec<(NaiveDateTime,)> = sqlx::query_as(
        "SELECT snapshot_date FROM reporting.goal_progress_snapshots WHERE goal_id = $1",
    )
    .bind(goal.id)
    .fetch_all(db)
    .await?;
    let existing_keys: std::collections::HashSet<String> = existing
        .iter()
        .map(|(d,)| {
            d.date()
                .and_hms_opt(0, 0, 0)
                .unwrap()
                .format("%Y-%m-%dT%H:%M:%S")
                .to_string()
        })
        .collect();
    let target = goal_target_value(goal);
    let is_btc = goal.target_currency == "BTC";
    let total_duration = (goal.target_date - goal.start_date).num_seconds() as f64;
    let mut count = 0i64;
    let mut last_known = (0.0, 0.0);
    let mut day = start;
    while day <= today {
        let key = day.format("%Y-%m-%dT%H:%M:%S").to_string();
        if existing_keys.contains(&key) {
            if let Some(v) = daily.get(&key) {
                last_known = *v;
            }
            day += chrono::TimeDelta::days(1);
            continue;
        }
        if let Some(v) = daily.get(&key) {
            last_known = *v;
        }
        let current_value = if goal.target_type == "profit" {
            match profit_by_date.get(&key) {
                Some((usd, btc)) => {
                    if is_btc {
                        *btc
                    } else {
                        *usd
                    }
                }
                None => {
                    day += chrono::TimeDelta::days(1);
                    continue;
                }
            }
        } else if is_btc {
            last_known.1
        } else {
            last_known.0
        };
        if current_value == 0.0 && !daily.contains_key(&key) {
            day += chrono::TimeDelta::days(1);
            continue;
        }
        let mut progress = if target > 0.0 {
            current_value / target * 100.0
        } else {
            0.0
        };
        progress = progress.min(100.0);
        let elapsed = (day - goal.start_date).num_seconds() as f64;
        let time_pct = if total_duration > 0.0 {
            elapsed / total_duration * 100.0
        } else {
            100.0
        };
        let on_track = progress >= time_pct;
        if persist {
            sqlx::query(
                "INSERT INTO reporting.goal_progress_snapshots \
                 (goal_id, user_id, snapshot_date, current_value, target_value, progress_pct, on_track) \
                 VALUES ($1, $2, $3, $4, $5, $6, $7)",
            )
            .bind(goal.id)
            .bind(goal.user_id)
            .bind(day)
            .bind(py_round(current_value, if is_btc { 8 } else { 2 }))
            .bind(target)
            .bind(py_round(progress, 2))
            .bind(on_track)
            .execute(db)
            .await?;
        }
        count += 1;
        day += chrono::TimeDelta::days(1);
    }
    Ok(count)
}

async fn backfill_expense_snapshots(
    db: &sqlx::PgPool,
    goal: &GoalRow,
    now: NaiveDateTime,
    persist: bool,
) -> Result<i64, ApiError> {
    use chrono::TimeDelta;
    let today = now.date().and_hms_opt(0, 0, 0).unwrap();
    let start = goal.start_date.date().and_hms_opt(0, 0, 0).unwrap();
    if start > today {
        return Ok(0);
    }
    let expense_period = goal
        .expense_period
        .clone()
        .unwrap_or_else(|| "monthly".to_string());
    let tax_pct = goal.tax_withholding_pct.unwrap_or(0.0);
    let period_days = match expense_period.as_str() {
        "weekly" => 7.0,
        "monthly" => 30.0,
        "quarterly" => 91.0,
        "yearly" => 365.0,
        _ => 30.0,
    };
    let items: Vec<ExpenseRow> = sqlx::query_as(&format!(
        "SELECT {EXPENSE_COLUMNS} FROM reporting.expense_items \
         WHERE goal_id = $1 AND is_active IS TRUE ORDER BY sort_order, created_at"
    ))
    .bind(goal.id)
    .fetch_all(db)
    .await?;
    if items.is_empty() {
        return Ok(0);
    }
    #[derive(sqlx::FromRow)]
    struct PRow {
        closed_at: Option<NaiveDateTime>,
        profit_usd: Option<f64>,
    }
    let positions: Vec<PRow> = sqlx::query_as(
        "SELECT closed_at, profit_usd FROM trading.positions \
         WHERE user_id = $1 AND status = 'closed' AND closed_at >= $2 \
         AND closed_at <= $3 AND ($4::int IS NULL OR account_id = $4) \
         ORDER BY closed_at",
    )
    .bind(goal.user_id)
    .bind(start)
    .bind(today + TimeDelta::days(1))
    .bind(goal.account_id)
    .fetch_all(db)
    .await?;
    let pre: Option<f64> = sqlx::query_scalar(
        "SELECT COALESCE(SUM(profit_usd), 0) FROM trading.positions \
         WHERE user_id = $1 AND status = 'closed' AND closed_at < $2 \
         AND ($3::int IS NULL OR account_id = $3)",
    )
    .bind(goal.user_id)
    .bind(start)
    .bind(goal.account_id)
    .fetch_one(db)
    .await?;
    let mut cumulative = pre.unwrap_or(0.0);
    let mut profit_by_date: HashMap<String, f64> = HashMap::new();
    let mut idx = 0;
    let mut day = start;
    while day <= today {
        while idx < positions.len() {
            let pdate = positions[idx]
                .closed_at
                .map(|c| c.date().and_hms_opt(0, 0, 0).unwrap());
            match pdate {
                Some(pd) if pd <= day => {
                    cumulative += positions[idx].profit_usd.unwrap_or(0.0);
                    idx += 1;
                }
                _ => break,
            }
        }
        profit_by_date.insert(day.format("%Y-%m-%dT%H:%M:%S").to_string(), cumulative);
        day += TimeDelta::days(1);
    }
    let existing: Vec<(NaiveDateTime,)> = sqlx::query_as(
        "SELECT snapshot_date FROM reporting.goal_progress_snapshots WHERE goal_id = $1",
    )
    .bind(goal.id)
    .fetch_all(db)
    .await?;
    let existing_keys: std::collections::HashSet<String> = existing
        .iter()
        .map(|(d,)| {
            d.date()
                .and_hms_opt(0, 0, 0)
                .unwrap()
                .format("%Y-%m-%dT%H:%M:%S")
                .to_string()
        })
        .collect();
    let total_duration = (goal.target_date - goal.start_date).num_seconds() as f64;
    let today_date = today.date();
    let mut count = 0i64;
    let mut current = start;
    while current <= today {
        let key = current.format("%Y-%m-%dT%H:%M:%S").to_string();
        if !existing_keys.contains(&key) {
            let cum = profit_by_date.get(&key).copied().unwrap_or(0.0);
            let days_elapsed = ((current - start).num_days()).max(1) as f64;
            let projected = cum / days_elapsed * period_days;
            let coverage = compute_expense_coverage(
                &items,
                &expense_period,
                projected,
                tax_pct,
                "custom",
                0.0,
                // F5: goal snapshots have no balance context (income
                // fallback), exactly like the Python snapshot services.
                None,
                today_date,
            )?;
            let income_after_tax = coverage["income_after_tax"].as_f64().unwrap_or(0.0);
            let total_expenses = coverage["total_expenses"].as_f64().unwrap_or(0.0);
            let coverage_pct = coverage["coverage_pct"].as_f64().unwrap_or(0.0);
            let elapsed = (current - goal.start_date).num_seconds() as f64;
            let time_pct = if total_duration > 0.0 {
                elapsed / total_duration * 100.0
            } else {
                100.0
            };
            if persist {
                sqlx::query(
                    "INSERT INTO reporting.goal_progress_snapshots \
                     (goal_id, user_id, snapshot_date, current_value, target_value, progress_pct, on_track) \
                     VALUES ($1, $2, $3, $4, $5, $6, $7)",
                )
                .bind(goal.id)
                .bind(goal.user_id)
                .bind(current)
                .bind(py_round(income_after_tax, 2))
                .bind(py_round(total_expenses, 2))
                .bind(py_round(coverage_pct.min(100.0), 2))
                .bind(coverage_pct >= time_pct)
                .execute(db)
                .await?;
            }
            count += 1;
        }
        current += TimeDelta::days(1);
    }
    Ok(count)
}
