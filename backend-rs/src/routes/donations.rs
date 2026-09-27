//! Port of app/routers/donations_router.py — GET /api/donations (admin list)
//! and GET /api/donations/goal only. The report/create/confirm/reject/update
//! endpoints in that router are not ported yet.

use axum::extract::{RawQuery, State};
use axum::routing::get;
use axum::{Json, Router};
use chrono::{Datelike, NaiveDate, NaiveDateTime};
use serde_json::{Value, json};

use crate::AppState;
use crate::auth::{CurrentUser, require_permission};
use crate::error::{ApiError, ApiResult};
use crate::params::Params;
use crate::pyfmt::py_round;
use crate::pytime::{opt_iso, utcnow};
use crate::routes::chat::SOCIAL_CHAT;

pub const ADMIN_USERS: &str = "admin:users";

pub fn router() -> Router<AppState> {
    Router::new()
        .route("/api/donations", get(list_donations))
        .route("/api/donations/goal", get(get_donation_goal))
}

#[derive(sqlx::FromRow)]
struct DonationRow {
    id: i32,
    user_id: Option<i32>,
    user_name: Option<String>,
    amount: f64,
    currency: String,
    payment_method: String,
    tx_reference: Option<String>,
    donor_name: Option<String>,
    notes: Option<String>,
    status: String,
    confirmed_by: Option<i32>,
    donation_date: Option<NaiveDateTime>,
    created_at: Option<NaiveDateTime>,
}

/// `month.split("-")` -> (year, month) if both halves parse as ints;
/// mirrors Python's `try: year, mon = month.split("-"); ... except
/// (ValueError, AttributeError): pass` (silently ignoring an unparsable
/// filter rather than erroring).
fn parse_year_month(month: &str) -> Option<(i32, i32)> {
    let parts: Vec<&str> = month.split('-').collect();
    if parts.len() != 2 {
        return None;
    }
    let year = parts[0].trim().parse::<i32>().ok()?;
    let mon = parts[1].trim().parse::<i32>().ok()?;
    Some((year, mon))
}

/// GET /api/donations (list_donations, admin:users)
async fn list_donations(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    require_permission(&user, ADMIN_USERS)?;
    let mut p = Params::new(query.as_deref());
    // Python: `if status:` / `if month:` — an empty string is falsy, same
    // as the query param being absent entirely.
    let status = p.query_opt_str("status").filter(|s| !s.is_empty());
    let month = p.query_opt_str("month").filter(|s| !s.is_empty());
    p.finish()?;

    let year_month = month.as_deref().and_then(parse_year_month);

    let rows: Vec<DonationRow> = sqlx::query_as(
        "SELECT d.id, d.user_id, u.display_name AS user_name, d.amount, d.currency, \
         d.payment_method, d.tx_reference, d.donor_name, d.notes, d.status, d.confirmed_by, \
         d.donation_date, d.created_at \
         FROM reporting.donations d LEFT JOIN auth.users u ON u.id = d.user_id \
         WHERE ($1::text IS NULL OR d.status = $1) \
         AND ($2::int IS NULL OR extract(month FROM d.donation_date)::int = $2) \
         AND ($3::int IS NULL OR extract(year FROM d.donation_date)::int = $3) \
         ORDER BY d.donation_date DESC",
    )
    .bind(status.as_deref())
    .bind(year_month.map(|(_, mon)| mon))
    .bind(year_month.map(|(year, _)| year))
    .fetch_all(&state.db)
    .await?;

    let items: Vec<Value> = rows
        .into_iter()
        .map(|d| {
            // Python: `name_map.get(d.user_id) if d.user_id else None` —
            // falls back to "User {id}" only when the id is set but the
            // lookup came back empty (can't happen with the LEFT JOIN
            // above unless the row itself has no display_name).
            let user_name = d
                .user_id
                .map(|uid| d.user_name.clone().unwrap_or_else(|| format!("User {uid}")));
            json!({
                "id": d.id,
                "user_id": d.user_id,
                "user_name": user_name,
                "amount": d.amount,
                "currency": d.currency,
                "payment_method": d.payment_method,
                "tx_reference": d.tx_reference,
                "donor_name": d.donor_name,
                "notes": d.notes,
                "status": d.status,
                "confirmed_by": d.confirmed_by,
                "donation_date": opt_iso(&d.donation_date),
                "created_at": opt_iso(&d.created_at),
            })
        })
        .collect();

    Ok(Json(Value::Array(items)))
}

/// GET /api/donations/goal (get_donation_goal, social:chat): current
/// quarter's confirmed-donation progress against the configured target.
async fn get_donation_goal(
    State(state): State<AppState>,
    user: CurrentUser,
) -> ApiResult<Json<Value>> {
    require_permission(&user, SOCIAL_CHAT)?;

    let now = utcnow();
    let year = now.year();
    let month = now.month() as i32; // 1-12
    let quarter = (month - 1) / 3 + 1; // 1-4
    let start_month = ((quarter - 1) * 3 + 1) as u32;
    let quarter_start = NaiveDate::from_ymd_opt(year, start_month, 1)
        .expect("valid quarter start")
        .and_hms_opt(0, 0, 0)
        .expect("midnight");
    let quarter_end = if quarter < 4 {
        NaiveDate::from_ymd_opt(year, start_month + 3, 1)
    } else {
        NaiveDate::from_ymd_opt(year + 1, 1, 1)
    }
    .expect("valid quarter end")
    .and_hms_opt(0, 0, 0)
    .expect("midnight");

    // Python: `float(setting.value) if setting else 300.0` — a row whose
    // value is NULL or unparsable is `float(None)`/`float("x")`, an
    // unhandled TypeError/ValueError that main.py turns into a 500.
    let setting_row: Option<(Option<String>,)> =
        sqlx::query_as("SELECT value FROM system.settings WHERE key = 'donation_goal_quarterly'")
            .fetch_optional(&state.db)
            .await?;
    let target: f64 = match setting_row {
        None => 300.0,
        Some((None,)) => return Err(ApiError::internal("float(None) failed")),
        Some((Some(v),)) => v
            .parse::<f64>()
            .map_err(|_| ApiError::internal(format!("float({v:?}) failed")))?,
    };

    let (sum, count): (Option<f64>, i64) = sqlx::query_as(
        "SELECT coalesce(sum(amount), 0), count(*) FROM reporting.donations \
         WHERE status = 'confirmed' AND donation_date >= $1 AND donation_date < $2",
    )
    .bind(quarter_start)
    .bind(quarter_end)
    .fetch_one(&state.db)
    .await?;
    let current = sum.unwrap_or(0.0);

    let percentage = if target > 0.0 {
        py_round(current / target * 100.0, 1).min(100.0)
    } else {
        0.0
    };

    Ok(Json(json!({
        "target": target,
        "current": py_round(current, 2),
        "percentage": percentage,
        "quarter": format!("{year} Q{quarter}"),
        "donation_count": count,
    })))
}
