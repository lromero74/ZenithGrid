//! Port of app/routers/automation_router.py CRUD (GET/POST /api/automation/rules,
//! PUT/DELETE /api/automation/rules/{rule_id}). POST /rules/{rule_id}/test is
//! NOT ported: it evaluates the rule against a live exchange client.

use std::collections::HashMap;

use axum::body::Bytes;
use axum::extract::{Path, RawQuery, State};
use axum::routing::{get, put};
use axum::{Json, Router};
use chrono::NaiveDateTime;
use serde_json::{Value, json};

use crate::AppState;
use crate::access::manager_account_ids;
use crate::auth::{CurrentUser, require_permission};
use crate::error::{ApiError, ApiResult};
use crate::jbody::{self, Errors};
use crate::pytime::opt_iso;

pub const BOTS_WRITE: &str = "bots:write";

const VALID_TRIGGER_TYPES: [&str; 4] = [
    "price_threshold",
    "holding_threshold",
    "period_check",
    "profitability_threshold",
];
const VALID_ACTION_TYPES: [&str; 6] = [
    "cancel_open_orders",
    "sell_all_positions",
    "stop_trading",
    "stop_strategies",
    "send_notification",
    "start_bot",
];

pub fn router() -> Router<AppState> {
    Router::new()
        .route("/api/automation/rules", get(list_rules).post(create_rule))
        .route(
            "/api/automation/rules/{rule_id}",
            put(update_rule).delete(delete_rule),
        )
}

#[derive(sqlx::FromRow)]
struct AutomationRuleRow {
    id: i32,
    account_id: i32,
    name: String,
    description: Option<String>,
    trigger_type: String,
    trigger_config: Value,
    action_type: String,
    action_config: Option<Value>,
    enabled: Option<bool>,
    last_fired_at: Option<NaiveDateTime>,
    fire_count: Option<i32>,
}

fn response(r: &AutomationRuleRow) -> Value {
    json!({
        "id": r.id,
        "name": r.name,
        "description": r.description,
        "account_id": r.account_id,
        "trigger_type": r.trigger_type,
        "trigger_config": r.trigger_config,
        "action_type": r.action_type,
        "action_config": r.action_config,
        "enabled": r.enabled.unwrap_or(false),
        "last_fired_at": opt_iso(&r.last_fired_at),
        "fire_count": r.fire_count.unwrap_or(0),
    })
}

const RULE_COLUMNS: &str = "id, account_id, name, description, trigger_type, \
     trigger_config, action_type, action_config, enabled, last_fired_at, fire_count";

/// Raw query pairs (last value wins, Starlette-decoded). Unknown keys are
/// ignored by the handlers, matching FastAPI.
fn raw_query_map(raw: Option<&str>) -> HashMap<String, String> {
    let mut map = HashMap::new();
    if let Some(q) = raw {
        for (k, v) in crate::params::form_urlencoded_pairs(q) {
            map.insert(k, v);
        }
    }
    map
}

/// GET /api/automation/rules (list_rules): own rules, newest first, optional
/// manager-gated account filter.
async fn list_rules(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut errors = Errors::default();
    let map = raw_query_map(query.as_deref());
    let account_id = jbody::query_int_param(&map, &mut errors, "account_id");
    // Unknown query keys are ignored, matching FastAPI.
    errors.finish()?;
    let account_id = account_id.map(|n| i32::try_from(n).unwrap_or(i32::MAX));

    let mgr_ids = manager_account_ids(&state.db, user.user.id).await?;
    if let Some(aid) = account_id
        && !mgr_ids.contains(&aid)
    {
        return Err(ApiError::forbidden("Not authorized for this account"));
    }

    let rows: Vec<AutomationRuleRow> = if let Some(aid) = account_id {
        sqlx::query_as(&format!(
            "SELECT {RULE_COLUMNS} FROM trading.automation_rules \
             WHERE user_id = $1 AND account_id = $2 ORDER BY created_at DESC"
        ))
        .bind(user.user.id)
        .bind(aid)
        .fetch_all(&state.db)
        .await?
    } else {
        sqlx::query_as(&format!(
            "SELECT {RULE_COLUMNS} FROM trading.automation_rules \
             WHERE user_id = $1 ORDER BY created_at DESC"
        ))
        .bind(user.user.id)
        .fetch_all(&state.db)
        .await?
    };
    Ok(Json(Value::Array(rows.iter().map(response).collect())))
}

fn check_trigger_type(value: &str) -> Result<(), ApiError> {
    if VALID_TRIGGER_TYPES.contains(&value) {
        Ok(())
    } else {
        Err(ApiError::bad_request(format!(
            "Invalid trigger type: {value}"
        )))
    }
}

/// POST /api/automation/rules (create_rule) -> 200.
async fn create_rule(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, BOTS_WRITE)?;
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let (name, account_id, trigger_type, trigger_config, action_type, description, action_config) =
        match &obj {
            None => (None, None, None, None, None, None, None),
            Some(o) => {
                let whole = o.clone();
                (
                    jbody::req_str(&mut errors, o, &whole, "name"),
                    jbody::req_int(&mut errors, o, &whole, "account_id", None, None),
                    jbody::req_str(&mut errors, o, &whole, "trigger_type"),
                    jbody::req_dict(&mut errors, o, &whole, "trigger_config"),
                    jbody::req_str(&mut errors, o, &whole, "action_type"),
                    jbody::opt_str(&mut errors, o, "description"),
                    jbody::opt_dict(&mut errors, o, "action_config"),
                )
            }
        };
    errors.finish()?;
    let (name, account_id, trigger_type, trigger_config, action_type, description, action_config) = (
        name.expect("validated"),
        account_id.expect("validated"),
        trigger_type.expect("validated"),
        trigger_config.expect("validated"),
        action_type.expect("validated"),
        description.expect("validated"),
        action_config.expect("validated"),
    );
    if !VALID_TRIGGER_TYPES.contains(&trigger_type.as_str()) {
        return Err(ApiError::bad_request(format!(
            "Invalid trigger type: {trigger_type}"
        )));
    }
    if !VALID_ACTION_TYPES.contains(&action_type.as_str()) {
        return Err(ApiError::bad_request(format!(
            "Invalid action type: {action_type}"
        )));
    }
    let account_id = i32::try_from(account_id).unwrap_or(i32::MAX);
    if !manager_account_ids(&state.db, user.user.id)
        .await?
        .contains(&account_id)
    {
        return Err(ApiError::forbidden("Not authorized for this account"));
    }

    let row: AutomationRuleRow = sqlx::query_as(&format!(
        "INSERT INTO trading.automation_rules \
         (user_id, account_id, name, description, trigger_type, trigger_config, \
          action_type, action_config, enabled) \
         VALUES ($1, $2, $3, $4, $5, $6, $7, $8, TRUE) RETURNING {RULE_COLUMNS}"
    ))
    .bind(user.user.id)
    .bind(account_id)
    .bind(&name)
    .bind(description.as_deref())
    .bind(&trigger_type)
    .bind(Value::Object(trigger_config))
    .bind(&action_type)
    .bind(action_config.map(Value::Object))
    .fetch_one(&state.db)
    .await?;
    Ok(Json(response(&row)))
}

async fn owned_rule(state: &AppState, user_id: i32, rule_id: i64) -> ApiResult<AutomationRuleRow> {
    let Ok(rid) = i32::try_from(rule_id) else {
        return Err(ApiError::not_found("Rule not found"));
    };
    let row: Option<AutomationRuleRow> = sqlx::query_as(&format!(
        "SELECT {RULE_COLUMNS} FROM trading.automation_rules WHERE id = $1 AND user_id = $2"
    ))
    .bind(rid)
    .bind(user_id)
    .fetch_optional(&state.db)
    .await?;
    row.ok_or_else(|| ApiError::not_found("Rule not found"))
}

/// PUT /api/automation/rules/{rule_id} (update_rule).
async fn update_rule(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, BOTS_WRITE)?;
    let mut errors = Errors::default();
    let rule_id = jbody::path_int_param(&mut errors, "rule_id", &raw_id);
    let obj = jbody::parse_object(&body, &mut errors);
    let (name, description, trigger_type, trigger_config, action_type, action_config, enabled) =
        match &obj {
            None => (None, None, None, None, None, None, None),
            Some(o) => (
                jbody::opt_str(&mut errors, o, "name"),
                jbody::opt_str(&mut errors, o, "description"),
                jbody::opt_str(&mut errors, o, "trigger_type"),
                jbody::opt_dict(&mut errors, o, "trigger_config"),
                jbody::opt_str(&mut errors, o, "action_type"),
                jbody::opt_dict(&mut errors, o, "action_config"),
                jbody::opt_bool_present(&mut errors, o, "enabled"),
            ),
        };
    errors.finish()?;
    let rule_id = rule_id.expect("validated");
    let (name, description, trigger_type, trigger_config, action_type, action_config, enabled) = (
        name.expect("validated"),
        description.expect("validated"),
        trigger_type.expect("validated"),
        trigger_config.expect("validated"),
        action_type.expect("validated"),
        action_config.expect("validated"),
        enabled.expect("validated"),
    );
    if let Some(ref t) = trigger_type {
        check_trigger_type(t)?;
    }
    if let Some(ref a) = action_type
        && !VALID_ACTION_TYPES.contains(&a.as_str())
    {
        return Err(ApiError::bad_request(format!("Invalid action type: {a}")));
    }

    let mut rule = owned_rule(&state, user.user.id, rule_id).await?;
    if let Some(v) = name {
        rule.name = v;
    }
    if let Some(v) = description {
        rule.description = Some(v);
    }
    if let Some(v) = trigger_type {
        rule.trigger_type = v;
    }
    if let Some(v) = trigger_config {
        rule.trigger_config = Value::Object(v);
    }
    if let Some(v) = action_type {
        rule.action_type = v;
    }
    if let Some(v) = action_config {
        rule.action_config = Some(Value::Object(v));
    }
    if let Some(v) = enabled {
        rule.enabled = Some(v);
    }
    let row: AutomationRuleRow = sqlx::query_as(&format!(
        "UPDATE trading.automation_rules SET name = $1, description = $2, \
         trigger_type = $3, trigger_config = $4, action_type = $5, action_config = $6, \
         enabled = $7 WHERE id = $8 RETURNING {RULE_COLUMNS}"
    ))
    .bind(&rule.name)
    .bind(rule.description.as_deref())
    .bind(&rule.trigger_type)
    .bind(&rule.trigger_config)
    .bind(&rule.action_type)
    .bind(&rule.action_config)
    .bind(rule.enabled)
    .bind(rule.id)
    .fetch_one(&state.db)
    .await?;
    Ok(Json(response(&row)))
}

/// DELETE /api/automation/rules/{rule_id} -> 200 {"status": "deleted"}.
async fn delete_rule(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, BOTS_WRITE)?;
    let mut errors = Errors::default();
    let rule_id = jbody::path_int_param(&mut errors, "rule_id", &raw_id);
    errors.finish()?;
    let rule = owned_rule(&state, user.user.id, rule_id.expect("validated")).await?;
    sqlx::query("DELETE FROM trading.automation_rules WHERE id = $1")
        .bind(rule.id)
        .execute(&state.db)
        .await?;
    Ok(Json(json!({"status": "deleted"})))
}
