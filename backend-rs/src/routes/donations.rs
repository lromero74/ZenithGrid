//! Port of app/routers/donations_router.py — the full donations surface:
//! GET /api/donations (admin list), GET/PUT /api/donations/goal,
//! POST /api/donations/report (self-report, social:chat + 5/day limit),
//! POST /api/donations (admin create), and PUT
//! /api/donations/{donation_id}/confirm|reject (admin).
//!
//! Fidelity notes (checked against the Python source):
//! - The report limiter mirrors the module-level `_report_timestamps` dict:
//!   process-local sliding window, monotonic clock, 5 per 86400 s per user,
//!   429 `"Too many donation reports. Please try again later."` with no
//!   `Retry-After` header (plain `HTTPException`, unlike the MFA limiter).
//! - Like the admin routes, the gate runs after path validation but before
//!   body validation; body validation runs before the report rate check
//!   (FastAPI validates the body before the endpoint function executes).
//! - `donor_name` falls back with Python `or` semantics: an empty string
//!   falls back to the reporter's display name, not just a missing key.
//! - `updated_at` has `onupdate=utcnow` on both models, so confirm/reject/
//!   goal-update stamp it exactly like the ORM does.
//! - Body ints bound for INTEGER columns: Python stores the unbounded int and
//!   PostgreSQL rejects out-of-range values (500) — huge path ids 500 at the
//!   integer-column bind, exactly like asyncpg's int4 overflow (reports.rs
//!   `i32col` convention).

use std::collections::HashMap;
use std::sync::{LazyLock, Mutex};
use std::time::{Duration, Instant};

use axum::body::Bytes;
use axum::extract::{Path, RawQuery, State};
use axum::http::StatusCode;
use axum::routing::{get, post, put};
use axum::{Json, Router};
use chrono::{Datelike, NaiveDate, NaiveDateTime};
use serde_json::{Map, Value, json};

use crate::AppState;
use crate::auth::{CurrentUser, require_permission};
use crate::error::{ApiError, ApiResult};
use crate::jbody::{self, Errors};
use crate::params::{Params, parse_py_datetime};
use crate::pyfmt::{py_repr_float, py_round};
use crate::pytime::{opt_iso, utcnow};
use crate::routes::chat::SOCIAL_CHAT;

pub const ADMIN_USERS: &str = "admin:users";

pub fn router() -> Router<AppState> {
    Router::new()
        .route("/api/donations", get(list_donations).post(add_donation))
        .route(
            "/api/donations/goal",
            get(get_donation_goal).put(update_goal),
        )
        .route("/api/donations/report", post(report_donation))
        .route(
            "/api/donations/{donation_id}/confirm",
            put(confirm_donation),
        )
        .route("/api/donations/{donation_id}/reject", put(reject_donation))
}

// ── Report rate limiting ─────────────────────────────────────────────

/// Mirrors `_report_timestamps: dict[int, list[float]]` with
/// `_REPORT_RATE_MAX = 5` per `_REPORT_RATE_WINDOW = 86400` s, measured on
/// the monotonic clock (`time.monotonic`).
static REPORT_BUCKETS: LazyLock<Mutex<HashMap<i32, Vec<Instant>>>> =
    LazyLock::new(|| Mutex::new(HashMap::new()));

const REPORT_RATE_MAX: usize = 5;
const REPORT_RATE_WINDOW: Duration = Duration::from_secs(86400);

fn check_report_rate(user_id: i32) -> ApiResult<()> {
    let now = Instant::now();
    let mut buckets = REPORT_BUCKETS.lock().expect("report-rate buckets");
    let attempts = buckets.entry(user_id).or_default();
    attempts.retain(|t| now.duration_since(*t) < REPORT_RATE_WINDOW);
    if attempts.len() >= REPORT_RATE_MAX {
        return Err(ApiError::too_many_requests(
            "Too many donation reports. Please try again later.",
        ));
    }
    attempts.push(now);
    Ok(())
}

// ── Shared body validation ───────────────────────────────────────────

/// Required float with an exclusive lower bound (`amount`/`target`: `gt=0`
/// renders `{"gt": 0.0}` in ctx, `"greater than 0"` in msg — the same shape
/// system.rs uses for `ManualTransferCreate.amount`, probed against pydantic).
fn req_float_gt(errors: &mut Errors, obj: &Map<String, Value>, name: &str) -> Option<f64> {
    let v = match obj.get(name) {
        None => {
            errors.push(json!({"type": "missing", "loc": ["body", name],
                "msg": "Field required", "input": obj}));
            return None;
        }
        Some(v) => v,
    };
    let f = match jbody::parse_lax_float(v) {
        Err("float_type") => {
            errors.push(json!({"type": "float_type", "loc": ["body", name],
                "msg": "Input should be a valid number", "input": v}));
            return None;
        }
        Err(_) => {
            errors.push(json!({"type": "float_parsing", "loc": ["body", name],
                "msg": "Input should be a valid number, unable to parse string as a number",
                "input": v}));
            return None;
        }
        Ok(f) => f,
    };
    if f <= 0.0 {
        errors.push(json!({"type": "greater_than", "loc": ["body", name],
            "msg": "Input should be greater than 0",
            "input": v, "ctx": {"gt": 0.0}}));
        return None;
    }
    Some(f)
}

/// Numeric Unix timestamp the way pydantic reads one: values past ±2e10 are
/// milliseconds, and out-of-range values fail with the `datetime_parsing`
/// "after 9999 / before 0000" errors (probed against `DonationCreate`).
fn number_ts_to_naive(mut v: f64) -> Result<NaiveDateTime, &'static str> {
    if v.abs() > 2e10 {
        v /= 1000.0;
    }
    let floor = v.floor();
    let mut secs = floor.clamp(i64::MIN as f64, i64::MAX as f64) as i64;
    let mut micros = ((v - floor) * 1_000_000.0).round() as i64;
    if micros >= 1_000_000 {
        secs = secs.saturating_add(1);
        micros -= 1_000_000;
    }
    let err = if v >= 0.0 {
        "dates after 9999 are not supported as unix timestamps"
    } else {
        "dates before 0000 are not supported as unix timestamps"
    };
    let Some(dt) = chrono::DateTime::from_timestamp(secs, micros as u32 * 1000) else {
        return Err(err);
    };
    let naive = dt.naive_utc();
    if naive.year() > 9999 || naive.year() < 1 {
        return Err(err);
    }
    Ok(naive)
}

/// Optional body datetime (`donation_date: datetime | None`): absent-or-null
/// is None. Strings parse like pydantic's date parser
/// (`datetime_from_date_parsing`); numbers parse as Unix timestamps with the
/// `datetime_parsing` shape; bools, lists, and dicts are `datetime_type`
/// (all three probed against `DonationCreate`).
fn opt_datetime(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    name: &str,
) -> Option<Option<NaiveDateTime>> {
    match obj.get(name) {
        None | Some(Value::Null) => Some(None),
        Some(Value::String(s)) => match parse_py_datetime(s) {
            Ok(dt) => Some(Some(dt)),
            Err(e) => {
                errors.push(json!({"type": "datetime_from_date_parsing",
                    "loc": ["body", name],
                    "msg": format!("Input should be a valid datetime or date, {e}"),
                    "input": s, "ctx": {"error": e}}));
                None
            }
        },
        Some(Value::Number(n)) => {
            let f = n.as_f64().unwrap_or(f64::NAN);
            match number_ts_to_naive(f) {
                Ok(dt) => Some(Some(dt)),
                Err(e) => {
                    errors.push(json!({"type": "datetime_parsing",
                        "loc": ["body", name],
                        "msg": format!("Input should be a valid datetime, {e}"),
                        "input": n, "ctx": {"error": e}}));
                    None
                }
            }
        }
        Some(v) => {
            errors.push(json!({"type": "datetime_type", "loc": ["body", name],
                "msg": "Input should be a valid datetime",
                "input": v}));
            None
        }
    }
}

/// Path errors collected up front (admin.rs convention).
fn take_param_errors(p: Params) -> Vec<Value> {
    match p.finish() {
        Ok(()) => Vec::new(),
        Err(e) => match e.detail {
            Value::Array(a) => a,
            other => vec![other],
        },
    }
}

/// Combined 422 from pre-collected path items plus body errors (path first).
fn finish_merged(path_items: Vec<Value>, errors: Errors) -> ApiResult<()> {
    let mut items = path_items;
    if let Err(e) = errors.finish()
        && let Value::Array(mut a) = e.detail
    {
        items.append(&mut a);
    }
    if items.is_empty() {
        Ok(())
    } else {
        Err(ApiError {
            status: StatusCode::UNPROCESSABLE_ENTITY,
            detail: Value::Array(items),
            bearer_challenge: false,
            retry_after: None,
        })
    }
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

/// POST /api/donations/report (report_donation, social:chat): user
/// self-reports a donation (status=pending until an admin confirms).
async fn report_donation(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, SOCIAL_CHAT)?;
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    // A missing/unparseable body short-circuits to its single error —
    // FastAPI never validates fields against it.
    let Some(ref o) = obj else {
        return match errors.finish() {
            Err(e) => Err(e),
            Ok(()) => Err(ApiError::internal("body error")),
        };
    };
    let amount = req_float_gt(&mut errors, o, "amount");
    let currency = jbody::default_str(&mut errors, o, "currency", "USD", Some(10));
    let payment_method =
        jbody::req_str_constrained(&mut errors, o, o, "payment_method", None, Some(50), None);
    let tx_reference = jbody::opt_str(&mut errors, o, "tx_reference");
    let donor_name = jbody::opt_str(&mut errors, o, "donor_name");
    errors.finish()?;
    let (amount, currency, payment_method, tx_reference, donor_name) = (
        amount.expect("validated"),
        currency.expect("validated"),
        payment_method.expect("validated"),
        tx_reference.expect("validated"),
        donor_name.expect("validated"),
    );
    check_report_rate(user.user.id)?;

    // Python: `data.donor_name or current_user.display_name` — an empty
    // string falls back too, not just a missing key.
    let donor = donor_name
        .filter(|s| !s.is_empty())
        .or(user.user.display_name.clone());
    let now = utcnow();
    let id: (i32,) = sqlx::query_as(
        "INSERT INTO reporting.donations \
         (user_id, amount, currency, payment_method, tx_reference, donor_name, status, donation_date) \
         VALUES ($1, $2, $3, $4, $5, $6, 'pending', $7) RETURNING id",
    )
    .bind(user.user.id)
    .bind(amount)
    .bind(&currency)
    .bind(&payment_method)
    .bind(&tx_reference)
    .bind(&donor)
    .bind(now)
    .fetch_one(&state.db)
    .await?;

    Ok(Json(json!({
        "id": id.0,
        "status": "pending",
        "message": "Thank you! Your donation will be confirmed by an admin.",
    })))
}

/// POST /api/donations (add_donation, admin:users): admin manually adds a
/// confirmed donation.
async fn add_donation(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, ADMIN_USERS)?;
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let Some(ref o) = obj else {
        return match errors.finish() {
            Err(e) => Err(e),
            Ok(()) => Err(ApiError::internal("body error")),
        };
    };
    let amount = req_float_gt(&mut errors, o, "amount");
    let currency = jbody::default_str(&mut errors, o, "currency", "USD", Some(10));
    let payment_method =
        jbody::req_str_constrained(&mut errors, o, o, "payment_method", None, Some(50), None);
    let tx_reference = jbody::opt_str(&mut errors, o, "tx_reference");
    let donor_name = jbody::opt_str(&mut errors, o, "donor_name");
    let notes = jbody::opt_str(&mut errors, o, "notes");
    let donation_date = opt_datetime(&mut errors, o, "donation_date");
    errors.finish()?;
    let (amount, currency, payment_method, tx_reference, donor_name, notes, donation_date) = (
        amount.expect("validated"),
        currency.expect("validated"),
        payment_method.expect("validated"),
        tx_reference.expect("validated"),
        donor_name.expect("validated"),
        notes.expect("validated"),
        donation_date.expect("validated"),
    );

    let id: (i32,) = sqlx::query_as(
        "INSERT INTO reporting.donations \
         (amount, currency, payment_method, tx_reference, donor_name, notes, \
          status, confirmed_by, donation_date) \
         VALUES ($1, $2, $3, $4, $5, $6, 'confirmed', $7, $8) RETURNING id",
    )
    .bind(amount)
    .bind(&currency)
    .bind(&payment_method)
    .bind(&tx_reference)
    .bind(&donor_name)
    .bind(&notes)
    .bind(user.user.id)
    .bind(donation_date.unwrap_or_else(utcnow))
    .fetch_one(&state.db)
    .await?;

    Ok(Json(json!({"id": id.0, "status": "confirmed"})))
}

/// PUT /api/donations/{donation_id}/confirm (admin:users).
async fn confirm_donation(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(None);
    let id = p.path_int("donation_id", &raw_id);
    let path_items = take_param_errors(p);
    if path_items.is_empty() {
        require_permission(&user, ADMIN_USERS)?;
    }
    finish_merged(path_items, Errors::default())?;
    // Out-of-i32 ids 500 at the integer-column bind (asyncpg int4 overflow
    // in Python) — never saturate (reports.rs `i32col` convention).
    let donation_id = i32::try_from(id.expect("validated"))
        .map_err(|_| ApiError::internal("integer out of range"))?;

    let row: Option<(String,)> =
        sqlx::query_as("SELECT status FROM reporting.donations WHERE id = $1")
            .bind(donation_id)
            .fetch_optional(&state.db)
            .await?;
    let Some((status,)) = row else {
        return Err(ApiError::not_found("Donation not found"));
    };
    if status != "pending" {
        return Err(ApiError::bad_request(format!(
            "Cannot confirm a donation with status '{status}'"
        )));
    }

    sqlx::query(
        "UPDATE reporting.donations SET status = 'confirmed', confirmed_by = $1, updated_at = $2 \
         WHERE id = $3",
    )
    .bind(user.user.id)
    .bind(utcnow())
    .bind(donation_id)
    .execute(&state.db)
    .await?;

    Ok(Json(json!({"id": donation_id, "status": "confirmed"})))
}

/// PUT /api/donations/{donation_id}/reject (admin:users): only confirmed
/// donations block rejection, so re-rejecting a rejected row succeeds.
async fn reject_donation(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(None);
    let id = p.path_int("donation_id", &raw_id);
    let path_items = take_param_errors(p);
    if path_items.is_empty() {
        require_permission(&user, ADMIN_USERS)?;
    }
    finish_merged(path_items, Errors::default())?;
    // Out-of-i32 ids 500 at the integer-column bind (asyncpg int4 overflow
    // in Python) — never saturate (reports.rs `i32col` convention).
    let donation_id = i32::try_from(id.expect("validated"))
        .map_err(|_| ApiError::internal("integer out of range"))?;

    let row: Option<(String,)> =
        sqlx::query_as("SELECT status FROM reporting.donations WHERE id = $1")
            .bind(donation_id)
            .fetch_optional(&state.db)
            .await?;
    let Some((status,)) = row else {
        return Err(ApiError::not_found("Donation not found"));
    };
    if status == "confirmed" {
        return Err(ApiError::bad_request(
            "Cannot reject an already confirmed donation",
        ));
    }

    sqlx::query(
        "UPDATE reporting.donations SET status = 'rejected', updated_at = $1 WHERE id = $2",
    )
    .bind(utcnow())
    .bind(donation_id)
    .execute(&state.db)
    .await?;

    Ok(Json(json!({"id": donation_id, "status": "rejected"})))
}

/// PUT /api/donations/goal (update_goal, admin:users — unlike GET, which is
/// only social:chat): upsert the quarterly target.
async fn update_goal(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, ADMIN_USERS)?;
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let Some(ref o) = obj else {
        return match errors.finish() {
            Err(e) => Err(e),
            Ok(()) => Err(ApiError::internal("body error")),
        };
    };
    let target = req_float_gt(&mut errors, o, "target");
    errors.finish()?;
    let target = target.expect("validated");

    // Python stores `str(data.target)` — the float repr, not a cast.
    let value = py_repr_float(target);
    let now = utcnow();
    let existing: Option<(i32,)> =
        sqlx::query_as("SELECT id FROM system.settings WHERE key = 'donation_goal_quarterly'")
            .fetch_optional(&state.db)
            .await?;
    match existing {
        Some((id,)) => {
            sqlx::query("UPDATE system.settings SET value = $1, updated_at = $2 WHERE id = $3")
                .bind(&value)
                .bind(now)
                .bind(id)
                .execute(&state.db)
                .await?;
        }
        None => {
            sqlx::query(
                "INSERT INTO system.settings (key, value, value_type, description) \
                 VALUES ('donation_goal_quarterly', $1, 'float', 'Monthly donation goal in USD')",
            )
            .bind(&value)
            .execute(&state.db)
            .await?;
        }
    }

    Ok(Json(json!({"target": target})))
}
