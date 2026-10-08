//! Port of app/routers/templates.py: bot-template CRUD (GET/POST
//! /api/templates, GET/PUT/DELETE /api/templates/{template_id}) plus
//! POST /api/templates/seed-defaults.

use axum::body::Bytes;
use axum::extract::{Path, State};
use axum::http::StatusCode;
use axum::response::{IntoResponse, Response};
use axum::routing::get;
use axum::{Json, Router};
use chrono::NaiveDateTime;
use serde_json::{Map, Value, json};

use crate::AppState;
use crate::auth::{CurrentUser, require_permission};
use crate::error::{ApiError, ApiResult};
use crate::jbody::{self, Errors};
use crate::pytime::{opt_iso, utcnow};

pub const TEMPLATES_WRITE: &str = "templates:write";
pub const TEMPLATES_DELETE: &str = "templates:delete";

/// Strategy ids in app/strategies (StrategyRegistry._strategies).
const KNOWN_STRATEGIES: [&str; 8] = [
    "ai_team",
    "dsl_trading",
    "grid_trading",
    "indicator_based",
    "market_making",
    "spatial_arbitrage",
    "statistical_arbitrage",
    "triangular_arbitrage",
];

pub fn router() -> Router<AppState> {
    Router::new()
        .route("/api/templates", get(list_templates).post(create_template))
        .route(
            "/api/templates/seed-defaults",
            axum::routing::post(seed_default_templates),
        )
        .route(
            "/api/templates/{template_id}",
            get(get_template)
                .put(update_template)
                .delete(delete_template),
        )
}

#[derive(sqlx::FromRow)]
struct TemplateRow {
    id: i32,
    name: String,
    description: Option<String>,
    strategy_type: String,
    strategy_config: Value,
    product_ids: Option<Value>,
    split_budget_across_pairs: Option<bool>,
    is_default: Option<bool>,
    #[allow(dead_code)]
    user_id: Option<i32>,
    created_at: Option<NaiveDateTime>,
    updated_at: Option<NaiveDateTime>,
}

const TEMPLATE_COLUMNS: &str = "id, name, description, strategy_type, strategy_config, \
     product_ids, split_budget_across_pairs, is_default, user_id, created_at, updated_at";

fn response(t: &TemplateRow) -> Value {
    json!({
        "id": t.id,
        "name": t.name,
        "description": t.description,
        "strategy_type": t.strategy_type,
        "strategy_config": t.strategy_config,
        "product_ids": t.product_ids.clone().unwrap_or(Value::Null),
        "split_budget_across_pairs": t.split_budget_across_pairs.unwrap_or(false),
        "is_default": t.is_default.unwrap_or(false),
        "created_at": opt_iso(&t.created_at),
        "updated_at": opt_iso(&t.updated_at),
    })
}

fn is_unique_violation(e: &sqlx::Error) -> bool {
    matches!(e, sqlx::Error::Database(d) if d.code().as_deref() == Some("23505"))
}

/// Construction-time defaults each strategy merges into the config
/// (`validate_config` mutates the passed dict; probed from the registry and
/// bundled so stored configs match Python key-for-key).
static STRATEGY_DEFAULTS: std::sync::LazyLock<Map<String, Value>> =
    std::sync::LazyLock::new(|| {
        match serde_json::from_str(include_str!("template_strategy_defaults.json")) {
            Ok(Value::Object(m)) => m,
            _ => panic!("bundled strategy defaults corrupt"),
        }
    });

/// `StrategyRegistry.get_strategy` side effect: defaults filled in for
/// missing keys, caller-supplied keys untouched (shallow `setdefault`).
fn with_strategy_defaults(strategy_type: &str, config: Map<String, Value>) -> Map<String, Value> {
    match STRATEGY_DEFAULTS.get(strategy_type) {
        Some(Value::Object(defaults)) => {
            let mut merged = defaults.clone();
            for (k, v) in config {
                merged.insert(k, v);
            }
            merged
        }
        _ => config,
    }
}

fn as_f64(v: &Value) -> Option<f64> {
    match v {
        Value::Number(n) => n.as_f64(),
        Value::Bool(b) => Some(f64::from(*b as u8)),
        _ => None,
    }
}

/// Mirror of `StrategyRegistry.get_strategy` outcome for template validation:
/// unknown ids are rejected by the caller; among the known strategies only
/// `grid_trading.validate_config` raises `ValueError` for JSON-typed configs
/// (manual-range, grid-level, and investment checks). Everything else accepts
/// any dict at construction time.
fn strategy_config_valid(strategy_type: &str, config: &Map<String, Value>) -> ApiResult<()> {
    if strategy_type != "grid_trading" || config.is_empty() {
        return Ok(());
    }
    let invalid = |msg: &str| ApiError::bad_request(msg);
    let manual = match config.get("range_mode") {
        None => true,
        Some(Value::String(s)) => s == "manual",
        Some(_) => false,
    };
    if manual {
        let upper = config.get("upper_limit");
        let lower = config.get("lower_limit");
        match (upper, lower) {
            (Some(u), Some(l)) if !u.is_null() && !l.is_null() => {
                match (as_f64(u), as_f64(l)) {
                    (Some(fu), Some(fl)) => {
                        if fu <= fl {
                            return Err(invalid("bad manual range"));
                        }
                    }
                    _ => {
                        // Python compares same-type values (`str <= str`) and
                        // raises TypeError (500) on mixed/other types.
                        let both_str = matches!((u, l), (Value::String(_), Value::String(_)));
                        if !both_str {
                            return Err(ApiError::internal("non-numeric grid range"));
                        }
                        if u.as_str() <= l.as_str() {
                            return Err(invalid("bad manual range"));
                        }
                    }
                }
            }
            _ => return Err(invalid("missing manual range")),
        }
    }
    let levels = match config.get("num_grid_levels") {
        None => 20.0,
        Some(v) => as_f64(v).ok_or_else(|| ApiError::internal("non-numeric grid levels"))?,
    };
    if levels < 5.0 {
        return Err(invalid("bad grid levels"));
    }
    let investment = match config.get("total_investment_quote") {
        None => 0.0,
        Some(v) => as_f64(v).ok_or_else(|| ApiError::internal("non-numeric grid investment"))?,
    };
    if investment <= 0.0 {
        return Err(invalid("bad grid investment"));
    }
    Ok(())
}

fn check_strategy(strategy_type: &str, config: &Map<String, Value>) -> ApiResult<()> {
    if !KNOWN_STRATEGIES.contains(&strategy_type) {
        return Err(ApiError::bad_request(format!(
            "Unknown strategy: {strategy_type}"
        )));
    }
    strategy_config_valid(strategy_type, config).map_err(|e| {
        if e.status == StatusCode::BAD_REQUEST {
            ApiError::bad_request("Invalid strategy configuration")
        } else {
            e
        }
    })
}

/// POST /api/templates (create_template) -> 201. Bots are never started here;
/// templates only store configuration.
async fn create_template(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Response> {
    require_permission(&user, TEMPLATES_WRITE)?;
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let (name, description, strategy_type, strategy_config, product_ids, split) = match &obj {
        None => (None, None, None, None, None, None),
        Some(o) => {
            let whole = o.clone();
            (
                jbody::req_str(&mut errors, o, &whole, "name"),
                jbody::opt_str(&mut errors, o, "description"),
                jbody::req_str(&mut errors, o, &whole, "strategy_type"),
                jbody::req_dict(&mut errors, o, &whole, "strategy_config"),
                jbody::opt_list_of_str(&mut errors, o, "product_ids"),
                jbody::opt_bool_default(&mut errors, o, "split_budget_across_pairs", false),
            )
        }
    };
    errors.finish()?;
    let (name, description, strategy_type, strategy_config, product_ids, split) = (
        name.expect("validated"),
        description.expect("validated"),
        strategy_type.expect("validated"),
        strategy_config.expect("validated"),
        product_ids.expect("validated"),
        split.expect("validated"),
    );

    check_strategy(&strategy_type, &strategy_config)?;

    let clash: Option<i32> = sqlx::query_scalar(
        "SELECT id FROM trading.bot_templates WHERE name = $1 \
         AND (user_id = $2 OR is_default IS TRUE)",
    )
    .bind(&name)
    .bind(user.user.id)
    .fetch_optional(&state.db)
    .await?;
    if clash.is_some() {
        return Err(ApiError::bad_request(format!(
            "Template with name '{name}' already exists"
        )));
    }

    let pair_list = product_ids.unwrap_or_default();
    let now = utcnow();
    // get_strategy fills strategy defaults into the stored config.
    let strategy_config = with_strategy_defaults(&strategy_type, strategy_config);
    let row: TemplateRow = sqlx::query_as(&format!(
        "INSERT INTO trading.bot_templates (user_id, name, description, strategy_type, \
         strategy_config, product_ids, split_budget_across_pairs, is_default, \
         created_at, updated_at) VALUES ($1, $2, $3, $4, $5, $6, $7, FALSE, $8, $8) \
         RETURNING {TEMPLATE_COLUMNS}"
    ))
    .bind(user.user.id)
    .bind(&name)
    .bind(description.as_deref())
    .bind(&strategy_type)
    .bind(Value::Object(strategy_config))
    .bind(Value::Array(
        pair_list.iter().map(|s| Value::String(s.clone())).collect(),
    ))
    .bind(split)
    .bind(now)
    .fetch_one(&state.db)
    .await
    .map_err(|e| {
        if is_unique_violation(&e) {
            ApiError::bad_request("Template could not be created")
        } else {
            ApiError::from(e)
        }
    })?;

    for pid in &pair_list {
        if pid.is_empty() {
            continue;
        }
        sqlx::query(
            "INSERT INTO trading.bot_template_products (template_id, product_id) VALUES ($1, $2)",
        )
        .bind(row.id)
        .bind(pid)
        .execute(&state.db)
        .await?;
    }

    Ok((StatusCode::CREATED, Json(response(&row))).into_response())
}

/// GET /api/templates (list_templates): defaults first, then newest.
async fn list_templates(
    State(state): State<AppState>,
    user: CurrentUser,
) -> ApiResult<Json<Value>> {
    let rows: Vec<TemplateRow> = sqlx::query_as(&format!(
        "SELECT {TEMPLATE_COLUMNS} FROM trading.bot_templates \
         WHERE is_default IS TRUE OR user_id = $1 \
         ORDER BY is_default DESC, created_at DESC"
    ))
    .bind(user.user.id)
    .fetch_all(&state.db)
    .await?;
    Ok(Json(Value::Array(rows.iter().map(response).collect())))
}

async fn visible_template(
    state: &AppState,
    user: &CurrentUser,
    template_id: i64,
    for_write: bool,
) -> ApiResult<TemplateRow> {
    let Ok(tid) = i32::try_from(template_id) else {
        return Err(ApiError::not_found("Template not found"));
    };
    // Superusers can read/write any template; others are scoped to their own
    // (writes) or their own plus defaults (reads).
    // Reads stay scoped to defaults-plus-own for everyone (Python's
    // get_template has no superuser branch); only writes lift the scope.
    let row: Option<TemplateRow> = if for_write && user.is_superuser() {
        sqlx::query_as(&format!(
            "SELECT {TEMPLATE_COLUMNS} FROM trading.bot_templates WHERE id = $1"
        ))
        .bind(tid)
        .fetch_optional(&state.db)
        .await?
    } else if for_write {
        sqlx::query_as(&format!(
            "SELECT {TEMPLATE_COLUMNS} FROM trading.bot_templates WHERE id = $1 AND user_id = $2"
        ))
        .bind(tid)
        .bind(user.user.id)
        .fetch_optional(&state.db)
        .await?
    } else {
        sqlx::query_as(&format!(
            "SELECT {TEMPLATE_COLUMNS} FROM trading.bot_templates \
             WHERE id = $1 AND (is_default IS TRUE OR user_id = $2)"
        ))
        .bind(tid)
        .bind(user.user.id)
        .fetch_optional(&state.db)
        .await?
    };
    row.ok_or_else(|| ApiError::not_found("Template not found"))
}

/// GET /api/templates/{template_id}.
async fn get_template(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    let mut errors = Errors::default();
    let template_id = jbody::path_int_param(&mut errors, "template_id", &raw_id);
    errors.finish()?;
    let row = visible_template(&state, &user, template_id.expect("validated"), false).await?;
    Ok(Json(response(&row)))
}

/// PUT /api/templates/{template_id} (update_template).
async fn update_template(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, TEMPLATES_WRITE)?;
    let mut errors = Errors::default();
    let template_id = jbody::path_int_param(&mut errors, "template_id", &raw_id);
    let obj = jbody::parse_object(&body, &mut errors);
    let (name, description, strategy_config, product_ids, split) = match &obj {
        None => (None, None, None, None, None),
        Some(o) => (
            jbody::opt_str(&mut errors, o, "name"),
            jbody::opt_str(&mut errors, o, "description"),
            jbody::opt_dict(&mut errors, o, "strategy_config"),
            jbody::opt_list_of_str(&mut errors, o, "product_ids"),
            jbody::opt_bool_present(&mut errors, o, "split_budget_across_pairs"),
        ),
    };
    errors.finish()?;
    let (name, description, strategy_config, product_ids, split) = (
        name.expect("validated"),
        description.expect("validated"),
        strategy_config.expect("validated"),
        product_ids.expect("validated"),
        split.expect("validated"),
    );

    let mut row = visible_template(&state, &user, template_id.expect("validated"), true).await?;
    if row.is_default.unwrap_or(false) && !user.is_superuser() {
        return Err(ApiError::forbidden("Cannot edit default templates"));
    }

    if let Some(new_name) = name {
        let clash: Option<i32> = sqlx::query_scalar(
            "SELECT id FROM trading.bot_templates WHERE name = $1 AND id != $2 \
             AND (user_id = $3 OR is_default IS TRUE)",
        )
        .bind(&new_name)
        .bind(row.id)
        .bind(user.user.id)
        .fetch_optional(&state.db)
        .await?;
        if clash.is_some() {
            return Err(ApiError::bad_request(format!(
                "Template with name '{new_name}' already exists"
            )));
        }
        row.name = new_name;
    }
    if let Some(desc) = description {
        row.description = Some(desc);
    }
    if let Some(cfg) = strategy_config {
        check_strategy(&row.strategy_type, &cfg)?;
        row.strategy_config = Value::Object(with_strategy_defaults(&row.strategy_type, cfg));
    }
    if let Some(pids) = product_ids.as_ref() {
        row.product_ids = Some(Value::Array(
            pids.iter().map(|s| Value::String(s.clone())).collect(),
        ));
    }
    if let Some(s) = split {
        row.split_budget_across_pairs = Some(s);
    }
    row.updated_at = Some(utcnow());

    let updated: TemplateRow = sqlx::query_as(&format!(
        "UPDATE trading.bot_templates SET name = $1, description = $2, strategy_config = $3, \
         product_ids = $4, split_budget_across_pairs = $5, updated_at = $6 \
         WHERE id = $7 RETURNING {TEMPLATE_COLUMNS}"
    ))
    .bind(&row.name)
    .bind(row.description.as_deref())
    .bind(&row.strategy_config)
    .bind(row.product_ids.clone().unwrap_or(Value::Null))
    .bind(row.split_budget_across_pairs.unwrap_or(false))
    .bind(row.updated_at)
    .bind(row.id)
    .fetch_one(&state.db)
    .await
    .map_err(|e| {
        if is_unique_violation(&e) {
            ApiError::bad_request("Template could not be updated")
        } else {
            ApiError::from(e)
        }
    })?;

    if let Some(pids) = product_ids {
        sqlx::query("DELETE FROM trading.bot_template_products WHERE template_id = $1")
            .bind(row.id)
            .execute(&state.db)
            .await?;
        for pid in &pids {
            if pid.is_empty() {
                continue;
            }
            sqlx::query(
                "INSERT INTO trading.bot_template_products (template_id, product_id) \
                 VALUES ($1, $2)",
            )
            .bind(row.id)
            .bind(pid)
            .execute(&state.db)
            .await?;
        }
    }

    Ok(Json(response(&updated)))
}

/// DELETE /api/templates/{template_id}.
async fn delete_template(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, TEMPLATES_DELETE)?;
    let mut errors = Errors::default();
    let template_id = jbody::path_int_param(&mut errors, "template_id", &raw_id);
    errors.finish()?;
    let row = visible_template(&state, &user, template_id.expect("validated"), true).await?;
    if row.is_default.unwrap_or(false) && !user.is_superuser() {
        return Err(ApiError::forbidden("Cannot delete default templates"));
    }
    sqlx::query("DELETE FROM trading.bot_template_products WHERE template_id = $1")
        .bind(row.id)
        .execute(&state.db)
        .await?;
    sqlx::query("DELETE FROM trading.bot_templates WHERE id = $1")
        .bind(row.id)
        .execute(&state.db)
        .await?;
    Ok(Json(
        json!({"message": format!("Template '{}' deleted successfully", row.name)}),
    ))
}

struct DefaultTemplate {
    name: &'static str,
    description: &'static str,
    strategy_type: &'static str,
    strategy_config: Value,
}

/// The four presets from templates.seed_default_templates (insert-only-missing).
fn default_templates() -> Vec<DefaultTemplate> {
    vec![
        DefaultTemplate {
            name: "Conservative DCA",
            description: "Low-risk DCA strategy with small orders and tight profit targets",
            strategy_type: "conditional_dca",
            strategy_config: json!({
                "base_order_type": "percentage",
                "base_order_percentage": 2.0,
                "safety_order_type": "percentage_of_base",
                "safety_order_percentage": 50.0,
                "max_safety_orders": 3,
                "price_deviation": 2.0,
                "volatility_multiplier": 0.5,
                "safety_order_step_scale": 1.0,
                "safety_order_volume_scale": 1.0,
                "take_profit_percentage": 1.5,
                "take_profit_mode": "fixed",
                "trailing_deviation": 0.5,
                "stop_loss_enabled": true,
                "stop_loss_percentage": -5.0,
                "base_order_conditions": [],
                "safety_order_conditions": [],
                "take_profit_conditions": [],
                "take_profit_order_type": "market",
            }),
        },
        DefaultTemplate {
            name: "Balanced DCA",
            description: "Medium-risk DCA strategy with balanced risk/reward",
            strategy_type: "conditional_dca",
            strategy_config: json!({
                "base_order_type": "percentage",
                "base_order_percentage": 5.0,
                "safety_order_type": "percentage_of_base",
                "safety_order_percentage": 100.0,
                "max_safety_orders": 4,
                "price_deviation": 3.0,
                "volatility_multiplier": 0.5,
                "safety_order_step_scale": 1.2,
                "safety_order_volume_scale": 1.5,
                "take_profit_percentage": 2.0,
                "take_profit_mode": "fixed",
                "trailing_deviation": 0.5,
                "stop_loss_enabled": true,
                "stop_loss_percentage": -10.0,
                "base_order_conditions": [],
                "safety_order_conditions": [],
                "take_profit_conditions": [],
                "take_profit_order_type": "market",
            }),
        },
        DefaultTemplate {
            name: "Aggressive DCA",
            description: "High-risk DCA strategy with large orders and aggressive averaging down",
            strategy_type: "conditional_dca",
            strategy_config: json!({
                "base_order_type": "percentage",
                "base_order_percentage": 10.0,
                "safety_order_type": "percentage_of_base",
                "safety_order_percentage": 150.0,
                "max_safety_orders": 5,
                "price_deviation": 5.0,
                "volatility_multiplier": 0.5,
                "safety_order_step_scale": 1.5,
                "safety_order_volume_scale": 2.0,
                "take_profit_percentage": 3.0,
                "take_profit_mode": "fixed",
                "trailing_deviation": 1.0,
                "stop_loss_enabled": false,
                "stop_loss_percentage": -20.0,
                "base_order_conditions": [],
                "safety_order_conditions": [],
                "take_profit_conditions": [],
                "take_profit_order_type": "market",
            }),
        },
        DefaultTemplate {
            name: "Speculative Catalyst Hunter",
            description: concat!(
                "HIGH RISK — hunts for 2x-in-a-day catalyst setups on ",
                "microcap and midcap pairs. Historical win rate under 20%; ",
                "typical losers close near −12% (tight stop loss). Requires ",
                "a Speculative Allocation to be set on the account under ",
                "Settings → Speculative Bucket before the bot can open ",
                "positions. All speculative bots on an account share that ",
                "cost-basis cap — winners do not expand headroom."
            ),
            strategy_type: "indicator_based",
            strategy_config: json!({
                "ai_risk_preset": "speculative",
                "base_order_conditions": [
                    {"type": "ai_buy", "operator": "equal", "value": 1},
                ],
                "safety_order_conditions": [],
                "take_profit_conditions": [],
                "take_profit_order_type": "market",
                "base_order_type": "percentage",
                "base_order_percentage": 1.0,
            }),
        },
    ]
}

/// POST /api/templates/seed-defaults: insert-only-missing presets.
async fn seed_default_templates(
    State(state): State<AppState>,
    user: CurrentUser,
) -> ApiResult<Json<Value>> {
    require_permission(&user, TEMPLATES_WRITE)?;
    let existing: Vec<(i32, String)> =
        sqlx::query_as("SELECT id, name FROM trading.bot_templates WHERE is_default IS TRUE")
            .fetch_all(&state.db)
            .await?;
    let existing_names: Vec<&str> = existing.iter().map(|(_, n)| n.as_str()).collect();
    let mut created: Vec<&str> = Vec::new();
    let now = utcnow();
    for t in default_templates() {
        if existing_names.contains(&t.name) {
            continue;
        }
        sqlx::query(
            "INSERT INTO trading.bot_templates (user_id, name, description, strategy_type, \
             strategy_config, product_ids, split_budget_across_pairs, is_default, \
             created_at, updated_at) VALUES (NULL, $1, $2, $3, $4, '[]', FALSE, TRUE, $5, $5)",
        )
        .bind(t.name)
        .bind(t.description)
        .bind(t.strategy_type)
        .bind(&t.strategy_config)
        .bind(now)
        .execute(&state.db)
        .await?;
        created.push(t.name);
    }
    if created.is_empty() {
        return Ok(Json(json!({
            "message": "Default templates already exist",
            "count": existing.len(),
        })));
    }
    Ok(Json(json!({
        "message": "Default templates created successfully",
        "templates": created,
    })))
}
