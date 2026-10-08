//! Port of app/routers/alert_rules_router.py: full CRUD for user risk-alert
//! rules (GET/POST /api/alert-rules, PATCH/DELETE /api/alert-rules/{rule_id}).

use axum::body::Bytes;
use axum::extract::{Path, State};
use axum::http::StatusCode;
use axum::response::{IntoResponse, Response};
use axum::routing::{get, patch};
use axum::{Json, Router};
use chrono::NaiveDateTime;
use serde_json::{Map, Value, json};

use crate::AppState;
use crate::access::accessible_account_ids;
use crate::auth::{CurrentUser, require_permission};

pub const PREFERENCES_WRITE: &str = "preferences:write";
use crate::error::{ApiError, ApiResult};
use crate::jbody::{self, Errors};
use crate::pytime::opt_iso;

/// Sorted RULE_TYPES from app/services/alert_rules_service.py.
const RULE_TYPES: [&str; 3] = [
    "account_drawdown_pct",
    "bot_inactivity_hours",
    "position_safety_orders_remaining",
];

const MAX_RULES_PER_USER: i64 = 50;

pub fn router() -> Router<AppState> {
    Router::new()
        .route(
            "/api/alert-rules",
            get(list_alert_rules).post(create_alert_rule),
        )
        .route(
            "/api/alert-rules/{rule_id}",
            patch(update_alert_rule).delete(delete_alert_rule),
        )
}

#[derive(sqlx::FromRow)]
struct AlertRuleRow {
    id: i32,
    rule_type: String,
    threshold: f64,
    account_id: Option<i32>,
    enabled: Option<bool>,
    cooldown_minutes: Option<i32>,
    notify_email: Option<bool>,
    last_triggered_at: Option<NaiveDateTime>,
}

fn response(r: &AlertRuleRow) -> Value {
    json!({
        "id": r.id,
        "rule_type": r.rule_type,
        "threshold": r.threshold,
        "account_id": r.account_id,
        "enabled": r.enabled.unwrap_or(false),
        "cooldown_minutes": r.cooldown_minutes.unwrap_or(0),
        "notify_email": r.notify_email.unwrap_or(false),
        "last_triggered_at": opt_iso(&r.last_triggered_at),
    })
}

const RULE_COLUMNS: &str = "id, rule_type, threshold, account_id, enabled, \
     cooldown_minutes, notify_email, last_triggered_at";

/// GET /api/alert-rules (list_alert_rules): own rules ordered by id.
async fn list_alert_rules(
    State(state): State<AppState>,
    user: CurrentUser,
) -> ApiResult<Json<Value>> {
    let rows: Vec<AlertRuleRow> = sqlx::query_as(&format!(
        "SELECT {RULE_COLUMNS} FROM system.alert_rules WHERE user_id = $1 ORDER BY id"
    ))
    .bind(user.user.id)
    .fetch_all(&state.db)
    .await?;
    Ok(Json(Value::Array(rows.iter().map(response).collect())))
}

/// Optional account id (`Optional[int] = None`): absent-or-null -> None.
fn opt_account_id(errors: &mut Errors, obj: &Map<String, Value>) -> Option<Option<i32>> {
    match obj.get("account_id") {
        None | Some(Value::Null) => Some(None),
        Some(v) => match jbody::parse_lax_int(v) {
            Ok(n) => Some(Some(i32::try_from(n).unwrap_or(i32::MAX))),
            Err("int_from_float") => {
                errors.push(
                    json!({"type": "int_from_float", "loc": ["body", "account_id"],
                    "msg": "Input should be a valid integer, got a number with a fractional part",
                    "input": v}),
                );
                None
            }
            Err("int_parsing") => {
                errors.push(json!({"type": "int_parsing", "loc": ["body", "account_id"],
                    "msg": "Input should be a valid integer, unable to parse string as an integer",
                    "input": v}));
                None
            }
            Err(_) => {
                errors.push(json!({"type": "int_type", "loc": ["body", "account_id"],
                    "msg": "Input should be a valid integer", "input": v}));
                None
            }
        },
    }
}

fn valid_rule_type(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    whole: &Map<String, Value>,
) -> Option<String> {
    let v = jbody::req_str(errors, obj, whole, "rule_type")?;
    if RULE_TYPES.contains(&v.as_str()) {
        Some(v)
    } else {
        errors.push(json!({
            "type": "value_error", "loc": ["body", "rule_type"],
            "msg": format!("Value error, Unknown rule_type. Allowed: {}",
                jbody::py_str_list_repr(&RULE_TYPES)),
            "input": v, "ctx": {"error": {}},
        }));
        None
    }
}

/// POST /api/alert-rules (create_alert_rule) -> 201.
async fn create_alert_rule(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Response> {
    require_permission(&user, PREFERENCES_WRITE)?;
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let (rule_type, threshold, account_id, enabled, cooldown, notify) = match &obj {
        None => (None, None, None, None, None, None),
        Some(o) => {
            let whole = o.clone();
            (
                valid_rule_type(&mut errors, o, &whole),
                jbody::req_float(&mut errors, o, &whole, "threshold", Some(0.0), Some(1e9)),
                opt_account_id(&mut errors, o),
                jbody::opt_bool_default(&mut errors, o, "enabled", true),
                jbody::opt_int_default(
                    &mut errors,
                    o,
                    "cooldown_minutes",
                    360,
                    Some(1),
                    Some(525600),
                ),
                jbody::opt_bool_default(&mut errors, o, "notify_email", false),
            )
        }
    };
    errors.finish()?;
    let (rule_type, threshold, account_id, enabled, cooldown, notify) = (
        rule_type.expect("validated"),
        threshold.expect("validated"),
        account_id.expect("validated"),
        enabled.expect("validated"),
        cooldown.expect("validated"),
        notify.expect("validated"),
    );

    let existing: i64 =
        sqlx::query_scalar("SELECT count(*) FROM system.alert_rules WHERE user_id = $1")
            .bind(user.user.id)
            .fetch_one(&state.db)
            .await?;
    if existing >= MAX_RULES_PER_USER {
        return Err(ApiError::bad_request(format!(
            "Alert rule limit reached ({MAX_RULES_PER_USER}). Delete a rule first."
        )));
    }
    if let Some(aid) = account_id
        && !accessible_account_ids(&state.db, user.user.id)
            .await?
            .contains(&aid)
    {
        return Err(ApiError::forbidden("No access to that account"));
    }

    let row: AlertRuleRow = sqlx::query_as(&format!(
        "INSERT INTO system.alert_rules \
         (user_id, account_id, rule_type, threshold, enabled, cooldown_minutes, notify_email) \
         VALUES ($1, $2, $3, $4, $5, $6, $7) RETURNING {RULE_COLUMNS}"
    ))
    .bind(user.user.id)
    .bind(account_id)
    .bind(&rule_type)
    .bind(threshold)
    .bind(enabled)
    .bind(cooldown as i32)
    .bind(notify)
    .fetch_one(&state.db)
    .await?;
    Ok((StatusCode::CREATED, Json(response(&row))).into_response())
}

async fn owned_rule(state: &AppState, user_id: i32, rule_id: i64) -> ApiResult<AlertRuleRow> {
    let Ok(rid) = i32::try_from(rule_id) else {
        return Err(ApiError::not_found("Alert rule not found"));
    };
    let row: Option<AlertRuleRow> = sqlx::query_as(&format!(
        "SELECT {RULE_COLUMNS} FROM system.alert_rules WHERE id = $1 AND user_id = $2"
    ))
    .bind(rid)
    .bind(user_id)
    .fetch_optional(&state.db)
    .await?;
    row.ok_or_else(|| ApiError::not_found("Alert rule not found"))
}

/// PATCH /api/alert-rules/{rule_id} (update_alert_rule).
async fn update_alert_rule(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, PREFERENCES_WRITE)?;
    let mut errors = Errors::default();
    let rule_id = jbody::path_int_param(&mut errors, "rule_id", &raw_id);
    let obj = jbody::parse_object(&body, &mut errors);
    let (threshold, enabled, cooldown, notify) = match &obj {
        None => (None, None, None, None),
        Some(o) => (
            jbody::opt_float_present(&mut errors, o, "threshold", Some(0.0), Some(1e9)),
            jbody::opt_bool_present(&mut errors, o, "enabled"),
            jbody::opt_int_present(&mut errors, o, "cooldown_minutes", Some(1), Some(525600)),
            jbody::opt_bool_present(&mut errors, o, "notify_email"),
        ),
    };
    errors.finish()?;
    let rule_id = rule_id.expect("validated");
    let (threshold, enabled, cooldown, notify) = (
        threshold.expect("validated"),
        enabled.expect("validated"),
        cooldown.expect("validated"),
        notify.expect("validated"),
    );

    // Unreachable through validation (ge=0) but present in Python; kept for parity.
    if threshold.is_some_and(|t| t < 0.0) {
        return Err(ApiError {
            status: StatusCode::UNPROCESSABLE_ENTITY,
            detail: Value::String("threshold must be >= 0".into()),
            bearer_challenge: false,
            retry_after: None,
        });
    }

    let mut rule = owned_rule(&state, user.user.id, rule_id).await?;
    if let Some(t) = threshold {
        rule.threshold = t;
    }
    if let Some(e) = enabled {
        rule.enabled = Some(e);
    }
    if let Some(c) = cooldown {
        rule.cooldown_minutes = Some(i32::try_from(c).unwrap_or(i32::MAX).max(1));
    }
    if let Some(n) = notify {
        rule.notify_email = Some(n);
    }
    let row: AlertRuleRow = sqlx::query_as(&format!(
        "UPDATE system.alert_rules SET threshold = $1, enabled = $2, \
         cooldown_minutes = $3, notify_email = $4 WHERE id = $5 RETURNING {RULE_COLUMNS}"
    ))
    .bind(rule.threshold)
    .bind(rule.enabled)
    .bind(rule.cooldown_minutes)
    .bind(rule.notify_email)
    .bind(rule.id)
    .fetch_one(&state.db)
    .await?;
    Ok(Json(response(&row)))
}

/// DELETE /api/alert-rules/{rule_id} -> 204 with an empty body. FastAPI still
/// stamps `content-type: application/json` on it, so the response is built
/// with that header (verified in parity).
async fn delete_alert_rule(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Response> {
    require_permission(&user, PREFERENCES_WRITE)?;
    let mut errors = Errors::default();
    let rule_id = jbody::path_int_param(&mut errors, "rule_id", &raw_id);
    errors.finish()?;
    let rule = owned_rule(&state, user.user.id, rule_id.expect("validated")).await?;
    sqlx::query("DELETE FROM system.alert_rules WHERE id = $1")
        .bind(rule.id)
        .execute(&state.db)
        .await?;
    Ok(Response::builder()
        .status(StatusCode::NO_CONTENT)
        .header(axum::http::header::CONTENT_TYPE, "application/json")
        .body(axum::body::Body::empty())
        .expect("204 response"))
}
