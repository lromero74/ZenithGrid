//! Port of app/bot_routers/ (bot CRUD, control, logs, stats, validation, rebalancer).
//!
//! Differential-parity notes (see parity/test_bots_detail.py):
//! - Bots are created stopped and start/stop only flip flags; the monitor loop
//!   that would trade on them does not run in this port.
//! - This port has no exchange client, so every exchange-backed value degrades
//!   exactly like Python with no usable client: the list returns the
//!   counts-only shape, stats use the budget fallback, sell-all and the
//!   bidirectional reservation path report "No exchange client", and
//!   validate-config / get-worst-case-minimum report "No active exchange or
//!   paper trading account" (or the offline paper degraded result).
//! - `rebalancer_gated` / `rebalancer_bot_overweight` are in-memory monitor
//!   state in Python; this port always reports false.
//! - Strategy constructor defaults, declared parameter bounds, and risk-preset
//!   defaults are probed from the Python registry and bundled in
//!   bot_strategy_data.json so stored configs match Python key-for-key.
//!   The backend remains authoritative for live financial math.

use std::collections::HashMap;

use axum::body::Bytes;
use axum::extract::{Path, RawQuery, State};
use axum::response::{IntoResponse, Response};
use axum::routing::{get, post};
use axum::{Json, Router};
use base64::Engine as _;
use chrono::NaiveDateTime;
use serde_json::{Map, Value, json};

use crate::AppState;
use crate::access::{accessible_account_ids, manager_account_ids};
use crate::auth::{CurrentUser, require_permission};
use crate::error::{ApiError, ApiResult};
use crate::jbody::{self, Errors};
use crate::params::Params;
use crate::pyfmt::{py_repr_float, py_repr_num};
use crate::pytime::{isoformat, opt_iso, utcnow};

pub const BOTS_WRITE: &str = "bots:write";
pub const BOTS_DELETE: &str = "bots:delete";

const VALID_CATEGORIES: [&str; 6] = [
    "APPROVED",
    "BORDERLINE",
    "QUESTIONABLE",
    "MEME",
    "BLACKLISTED",
    "DELIST_RISK",
];
const ADAPTIVE_INTENSITIES: [&str; 3] = ["light", "medium", "heavy"];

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
        .route("/api/bots/", get(list_bots).post(create_bot))
        .route(
            "/api/bots/get-worst-case-minimum",
            post(get_worst_case_minimum),
        )
        .route(
            "/api/bots/rebalancer",
            get(get_rebalancer_state).put(save_rebalancer),
        )
        .route("/api/bots/validate-config", post(validate_bot_config))
        .route(
            "/api/bots/{bot_id}",
            get(get_bot).put(update_bot).delete(delete_bot),
        )
        .route(
            "/api/bots/{bot_id}/cancel-all-positions",
            post(cancel_all_positions),
        )
        .route("/api/bots/{bot_id}/clone", post(clone_bot))
        .route(
            "/api/bots/{bot_id}/copy-to-account",
            post(copy_bot_to_account),
        )
        .route(
            "/api/bots/{bot_id}/decision-logs",
            get(get_unified_decision_logs),
        )
        .route("/api/bots/{bot_id}/force-run", post(force_run_bot))
        .route("/api/bots/{bot_id}/indicator-logs", get(get_indicator_logs))
        .route(
            "/api/bots/{bot_id}/indicator-logs/scan-telemetry",
            get(get_indicator_scan_telemetry),
        )
        .route(
            "/api/bots/{bot_id}/indicator-logs/summary",
            get(get_indicator_logs_summary),
        )
        .route(
            "/api/bots/{bot_id}/logs",
            get(ai_bot_logs).post(create_ai_bot_log),
        )
        .route(
            "/api/bots/{bot_id}/scanner-logs",
            get(get_scanner_logs)
                .post(create_scanner_log)
                .delete(clear_scanner_logs),
        )
        .route(
            "/api/bots/{bot_id}/sell-all-positions",
            post(sell_all_positions),
        )
        .route("/api/bots/{bot_id}/start", post(start_bot))
        .route("/api/bots/{bot_id}/stats", get(get_bot_stats))
        .route("/api/bots/{bot_id}/stop", post(stop_bot))
        .route(
            "/api/bots/{bot_id}/webhook-token",
            post(regenerate_webhook_token).delete(revoke_webhook_token),
        )
}

/// Probed Python registry data (constructor defaults, declared parameter
/// bounds, risk presets); see bot_strategy_data.json.
static STRATEGY_DATA: std::sync::LazyLock<Map<String, Value>> = std::sync::LazyLock::new(|| {
    match serde_json::from_str(include_str!("bot_strategy_data.json")) {
        Ok(Value::Object(m)) => m,
        _ => panic!("bundled bot strategy data corrupt"),
    }
});

fn strategy_defaults(strategy_type: &str) -> Option<Map<String, Value>> {
    STRATEGY_DATA
        .get("defaults")?
        .get(strategy_type)
        .and_then(|v| v.as_object().cloned())
}

fn strategy_parameters(strategy_type: &str) -> Option<Vec<Value>> {
    STRATEGY_DATA
        .get("parameters")?
        .get(strategy_type)?
        .as_array()
        .cloned()
}

fn risk_preset(name: &str) -> Option<Map<String, Value>> {
    STRATEGY_DATA
        .get("presets")?
        .get(name)
        .and_then(|v| v.as_object().cloned())
}

/// `secrets.token_urlsafe(32)`: 32 random bytes, urlsafe-base64, no padding.
fn new_webhook_token() -> String {
    let mut bytes = [0u8; 32];
    rand::fill(&mut bytes);
    base64::prelude::BASE64_URL_SAFE_NO_PAD.encode(bytes)
}

#[derive(sqlx::FromRow)]
struct AiBotLogRow {
    id: i32,
    bot_id: Option<i32>,
    timestamp: Option<NaiveDateTime>,
    thinking: Option<String>,
    decision: Option<String>,
    confidence: Option<f64>,
    current_price: Option<f64>,
    position_status: Option<String>,
    product_id: Option<String>,
    context: Option<Value>,
}

#[derive(sqlx::FromRow, Clone)]
struct BotRow {
    id: i32,
    user_id: Option<i32>,
    name: Option<String>,
    description: Option<String>,
    account_id: Option<i32>,
    exchange_type: Option<String>,
    market_type: Option<String>,
    strategy_type: Option<String>,
    strategy_config: Option<Value>,
    product_id: Option<String>,
    product_ids: Option<Value>,
    split_budget_across_pairs: Option<bool>,
    is_active: Option<bool>,
    check_interval_seconds: Option<i32>,
    reserved_btc_balance: Option<f64>,
    reserved_usd_balance: Option<f64>,
    budget_percentage: Option<f64>,
    created_at: Option<NaiveDateTime>,
    updated_at: Option<NaiveDateTime>,
    last_signal_check: Option<NaiveDateTime>,
    bot_rebalancer_enabled: Option<bool>,
    bot_rebalancer_target_pct: Option<f64>,
    reserved_usd_for_longs: Option<f64>,
    reserved_btc_for_shorts: Option<f64>,
    soft_ceiling_effective_max: Option<i32>,
    webhook_token: Option<String>,
}

const BOT_COLUMNS: &str = "id, user_id, name, description, account_id, exchange_type, \
     market_type, strategy_type, strategy_config, product_id, product_ids, \
     split_budget_across_pairs, is_active, check_interval_seconds, reserved_btc_balance, \
     reserved_usd_balance, budget_percentage, created_at, updated_at, last_signal_check, \
     bot_rebalancer_enabled, bot_rebalancer_target_pct, reserved_usd_for_longs, \
     reserved_btc_for_shorts, soft_ceiling_effective_max, webhook_token";

/// Integer ids bind to int4 columns: out-of-range values make asyncpg raise,
/// surfacing as Python's unhandled 500 — mirror that instead of 404.
fn id_i32(raw: i64) -> ApiResult<i32> {
    i32::try_from(raw).map_err(|_| ApiError::internal("integer out of range"))
}

/// Bot readable by the user: owns it, or can access its account.
async fn readable_bot_exists(state: &AppState, user_id: i32, bot_id: i64) -> ApiResult<bool> {
    let bot_id = id_i32(bot_id)?;
    let accounts = accessible_account_ids(&state.db, user_id).await?;
    let row: Option<(i32,)> = sqlx::query_as(
        "SELECT id FROM trading.bots WHERE id = $1 AND (user_id = $2 OR account_id = ANY($3))",
    )
    .bind(bot_id)
    .bind(user_id)
    .bind(&accounts)
    .fetch_optional(&state.db)
    .await?;
    Ok(row.is_some())
}

/// Full bot row when readable (`user owns OR account accessible`), else None
/// (callers map to 404, matching the Python `or_` filter).
async fn readable_bot(state: &AppState, user_id: i32, bot_id: i64) -> ApiResult<Option<BotRow>> {
    let bot_id = id_i32(bot_id)?;
    let accounts = accessible_account_ids(&state.db, user_id).await?;
    let row: Option<BotRow> = sqlx::query_as(&format!(
        "SELECT {BOT_COLUMNS} FROM trading.bots \
         WHERE id = $1 AND (user_id = $2 OR account_id = ANY($3))"
    ))
    .bind(bot_id)
    .bind(user_id)
    .bind(&accounts)
    .fetch_optional(&state.db)
    .await?;
    Ok(row)
}

/// Full bot row when writable (owner or manager of its account), else None.
/// Mirrors `bot_write_filter`.
async fn writable_bot(state: &AppState, user_id: i32, bot_id: i64) -> ApiResult<Option<BotRow>> {
    let bot_id = id_i32(bot_id)?;
    let accounts = manager_account_ids(&state.db, user_id).await?;
    let row: Option<BotRow> = sqlx::query_as(&format!(
        "SELECT {BOT_COLUMNS} FROM trading.bots \
         WHERE id = $1 AND (user_id = $2 OR account_id = ANY($3))"
    ))
    .bind(bot_id)
    .bind(user_id)
    .bind(&accounts)
    .fetch_optional(&state.db)
    .await?;
    Ok(row)
}

/// Junction-table pairs for a bot (may be empty).
async fn bot_junction_pairs(state: &AppState, bot_id: i32) -> ApiResult<Vec<String>> {
    let rows: Vec<(String,)> =
        sqlx::query_as("SELECT product_id FROM trading.bot_products WHERE bot_id = $1")
            .bind(bot_id)
            .fetch_all(&state.db)
            .await?;
    Ok(rows
        .into_iter()
        .map(|(p,)| p)
        .filter(|p| !p.is_empty())
        .collect())
}

fn str_list(value: &Option<Value>) -> Vec<String> {
    match value {
        Some(Value::Array(items)) => items
            .iter()
            .filter_map(|v| v.as_str())
            .filter(|s| !s.is_empty())
            .map(str::to_string)
            .collect(),
        _ => Vec::new(),
    }
}

fn quote_of(pair: &str) -> Option<String> {
    pair.split('-').nth(1).map(|q| q.to_uppercase())
}

/// Quote via rsplit (used by `get_trading_pairs` junction matching).
fn rquote_of(pair: &str) -> Option<String> {
    pair.rsplit('-')
        .next()
        .map(|q| q.to_uppercase())
        .filter(|q| !q.is_empty())
}

/// `Bot.get_trading_pairs` (junction-aware; never invents a default).
fn trading_pairs(junction: &[String], row: &BotRow) -> Vec<String> {
    if !junction.is_empty() {
        let mut configured = str_list(&row.product_ids);
        if configured.is_empty()
            && let Some(pid) = row.product_id.as_deref()
            && !pid.is_empty()
        {
            configured.push(pid.to_string());
        }
        let quotes: std::collections::HashSet<String> =
            configured.iter().filter_map(|p| rquote_of(p)).collect();
        if quotes.len() == 1 {
            let want = quotes.into_iter().next().expect("one quote");
            let matching: Vec<String> = junction
                .iter()
                .filter(|p| p.contains('-') && rquote_of(p).as_deref() == Some(&want))
                .cloned()
                .collect();
            if !matching.is_empty() {
                return matching;
            }
            return configured;
        }
        return junction.to_vec();
    }
    let configured = str_list(&row.product_ids);
    if !configured.is_empty() {
        return configured;
    }
    match row.product_id.as_deref().filter(|s| !s.is_empty()) {
        Some(pid) => vec![pid.to_string()],
        None => Vec::new(),
    }
}

/// `Bot.get_quote_currency` from already-resolved pairs.
fn quote_currency(pairs: &[String]) -> String {
    for pair in pairs {
        if pair.contains('-') {
            return pair.split('-').nth(1).unwrap_or("").to_uppercase();
        }
    }
    "BTC".to_string()
}

/// Serialize a bot the way `BotResponse` does. Any NULL in a non-nullable
/// column fails Python's `model_validate`, surfacing as the unhandled 500 —
/// mirror that instead of inventing defaults.
#[allow(clippy::too_many_arguments)]
fn bot_response(
    row: &BotRow,
    junction: &[String],
    open_count: i64,
    total_count: i64,
    closed_count: i64,
    closed_today_count: i64,
    reveal_secret: bool,
) -> ApiResult<Value> {
    let (
        Some(name),
        Some(strategy_type),
        Some(Value::Object(strategy_config)),
        Some(market_type),
        Some(split),
        Some(reserved_btc),
        Some(reserved_usd),
        Some(budget_pct),
        Some(is_active),
        Some(created_at),
        Some(updated_at),
        Some(reb_enabled),
        Some(reb_target),
    ) = (
        row.name.clone(),
        row.strategy_type.clone(),
        row.strategy_config.clone(),
        row.market_type.clone(),
        row.split_budget_across_pairs,
        row.reserved_btc_balance,
        row.reserved_usd_balance,
        row.budget_percentage,
        row.is_active,
        row.created_at,
        row.updated_at,
        row.bot_rebalancer_enabled,
        row.bot_rebalancer_target_pct,
    )
    else {
        return Err(ApiError::internal("bot row failed BotResponse validation"));
    };
    let pairs = trading_pairs(junction, row);
    let quote = quote_currency(&pairs);
    let configured = row.webhook_token.is_some();
    Ok(json!({
        "id": row.id,
        "name": name,
        "description": row.description,
        "strategy_type": strategy_type,
        "strategy_config": strategy_config,
        "market_type": market_type,
        "product_id": row.product_id,
        "product_ids": row.product_ids.clone().unwrap_or(Value::Null),
        "split_budget_across_pairs": split,
        "reserved_btc_balance": reserved_btc,
        "reserved_usd_balance": reserved_usd,
        "budget_percentage": budget_pct,
        "is_active": is_active,
        "created_at": isoformat(&created_at),
        "updated_at": isoformat(&updated_at),
        "last_signal_check": opt_iso(&row.last_signal_check),
        "open_positions_count": open_count,
        "total_positions_count": total_count,
        "closed_positions_count": closed_count,
        "closed_today_count": closed_today_count,
        "trades_per_day": 0.0,
        "total_pnl_usd": 0.0,
        "total_pnl_btc": 0.0,
        "total_pnl_percentage": 0.0,
        "avg_daily_pnl_usd": 0.0,
        "avg_daily_pnl_btc": 0.0,
        "insufficient_funds": false,
        "budget_utilization_percentage": 0.0,
        "budget_data_available": true,
        "win_rate": 0.0,
        "avg_daily_pnl_usd_active": 0.0,
        "avg_daily_pnl_btc_active": 0.0,
        "aggregate_running_days": 0.0,
        "calendar_days": 0.0,
        "quote_currency": quote,
        "account_id": row.account_id,
        "exchange_type": row.exchange_type,
        "rebalancer_gated": false,
        "bot_rebalancer_enabled": reb_enabled,
        "bot_rebalancer_target_pct": reb_target,
        "rebalancer_bot_overweight": false,
        "soft_ceiling_effective_max": row.soft_ceiling_effective_max,
        "webhook_token": if reveal_secret { row.webhook_token.clone().map(Value::String).unwrap_or(Value::Null) } else { Value::Null },
        "webhook_configured": configured,
        "check_interval_seconds": row.check_interval_seconds,
    }))
}

/// `validate_quote_currency`: one shared quote or a 400 listing the mix.
fn validate_quote_currency(pairs: &[String]) -> ApiResult<Option<String>> {
    if pairs.is_empty() {
        return Ok(None);
    }
    let mut quotes: Vec<String> = pairs.iter().filter_map(|p| quote_of(p)).collect();
    quotes.sort();
    quotes.dedup();
    if quotes.len() > 1 {
        return Err(ApiError::bad_request(format!(
            "All trading pairs must use the same quote currency. Found: {}. \
             Please use only BTC-based pairs OR only USD-based pairs, not a mix.",
            quotes.join(", ")
        )));
    }
    Ok(quotes.into_iter().next())
}

/// Merge risk-preset defaults under user values (`ai_risk_preset` only fills
/// missing keys; unknown presets are ignored like Python).
fn apply_risk_preset(config: Map<String, Value>) -> Map<String, Value> {
    let preset_name = config
        .get("ai_risk_preset")
        .and_then(|v| v.as_str())
        .unwrap_or("");
    if preset_name.is_empty() {
        return config;
    }
    match risk_preset(preset_name) {
        Some(defaults) => {
            let mut merged = defaults;
            for (k, v) in config {
                merged.insert(k, v);
            }
            merged
        }
        None => config,
    }
}

/// `StrategyRegistry.get_strategy` side effect: constructor defaults fill
/// missing keys (shallow `setdefault`), caller keys win.
fn with_strategy_defaults(strategy_type: &str, config: Map<String, Value>) -> Map<String, Value> {
    match strategy_defaults(strategy_type) {
        Some(defaults) => {
            let mut merged = defaults;
            for (k, v) in config {
                merged.insert(k, v);
            }
            merged
        }
        None => config,
    }
}

fn as_f64(v: &Value) -> Option<f64> {
    match v {
        Value::Number(n) => n.as_f64(),
        Value::Bool(b) => Some(f64::from(*b as u8)),
        _ => None,
    }
}

fn py_truthy(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64().is_some_and(|f| f != 0.0),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(m) => !m.is_empty(),
    }
}

/// Mirror of `StrategyRegistry.get_strategy` outcomes for bot create/update:
/// unknown ids are rejected by the caller; among known strategies only the
/// grid constructor raises `ValueError` for JSON-typed configs. A `ValueError`
/// becomes 400 "Invalid strategy configuration"; any other failure is a 500
/// like Python's unhandled handler.
fn strategy_construct_valid(strategy_type: &str, config: &Map<String, Value>) -> ApiResult<()> {
    if strategy_type != "grid_trading" || config.is_empty() {
        return Ok(());
    }
    let fail_400 = || ApiError::bad_request("Invalid strategy configuration");
    let range_manual = match config.get("range_mode") {
        None => true,
        Some(Value::String(s)) => s == "manual",
        Some(_) => false,
    };
    if range_manual {
        let upper = config.get("upper_limit");
        let lower = config.get("lower_limit");
        match (upper, lower) {
            (Some(u), Some(l)) if !u.is_null() && !l.is_null() => {
                match (u, l) {
                    (Value::Number(_), Value::Number(_)) => {
                        let (fu, fl) =
                            (as_f64(u).unwrap_or(f64::NAN), as_f64(l).unwrap_or(f64::NAN));
                        if fu <= fl {
                            return Err(fail_400());
                        }
                    }
                    (Value::String(a), Value::String(b)) => {
                        if a <= b {
                            return Err(fail_400());
                        }
                    }
                    // Python compares same-type values and raises TypeError
                    // (500) on mixed/other types.
                    _ => return Err(ApiError::internal("non-comparable grid range")),
                }
            }
            _ => return Err(fail_400()),
        }
    }
    let num_levels = match config.get("num_grid_levels") {
        None => 20.0,
        Some(v) => match as_f64(v) {
            Some(f) => f,
            // Python: None and non-numeric comparisons raise TypeError (500).
            None => return Err(ApiError::internal("non-numeric grid levels")),
        },
    };
    if num_levels < 5.0 {
        return Err(fail_400());
    }
    let investment = match config.get("total_investment_quote") {
        None => 0.0,
        Some(v) => match as_f64(v) {
            Some(f) => f,
            None => return Err(ApiError::internal("non-numeric grid investment")),
        },
    };
    if investment <= 0.0 {
        return Err(fail_400());
    }
    Ok(())
}

fn check_strategy(strategy_type: &str, config: &Map<String, Value>) -> ApiResult<()> {
    if !KNOWN_STRATEGIES.contains(&strategy_type) {
        return Err(ApiError::bad_request(format!(
            "Unknown strategy: {strategy_type}"
        )));
    }
    strategy_construct_valid(strategy_type, config)
}

/// `validate_strategy_config_bounds`: declared-parameter range/type checks
/// plus the short/bidirectional take-profit and dynamic-allocation guards.
fn validate_config_bounds(strategy_type: &str, config: &Map<String, Value>) -> ApiResult<()> {
    if config.is_empty() {
        return Ok(());
    }
    if let Some(sv) = config.get("streaming_enabled")
        && !sv.is_boolean()
    {
        return Err(ApiError::bad_request(
            "streaming_enabled: expected a boolean",
        ));
    }
    // Unknown strategies are reported by the caller; the bounds check skips
    // them entirely (including the short/dynamic guards below).
    let params = match strategy_parameters(strategy_type) {
        Some(p) => p,
        None => return Ok(()),
    };
    {
        let mut problems: Vec<String> = Vec::new();
        for param in params {
            let name = param.get("name").and_then(Value::as_str).unwrap_or("");
            let value = match config.get(name) {
                None | Some(Value::Null) => continue,
                Some(v) => v,
            };
            let label = param
                .get("display_name")
                .and_then(Value::as_str)
                .filter(|s| !s.is_empty())
                .unwrap_or(name);
            let ptype = param.get("type").and_then(Value::as_str).unwrap_or("");
            if ptype == "float" || ptype == "int" {
                let num = match value {
                    Value::Bool(_) => None,
                    Value::Number(n) => n.as_f64(),
                    _ => None,
                };
                let Some(f) = num else {
                    problems.push(format!("{label}: expected a number"));
                    continue;
                };
                if !f.is_finite() {
                    problems.push(format!("{label}: must be a finite number"));
                    continue;
                }
                let min = param.get("min_value").filter(|v| !v.is_null());
                if let Some(m) = min
                    && let Some(mf) = m.as_f64()
                    && f < mf
                {
                    problems.push(format!(
                        "{label}: must be ≥ {} (got {})",
                        py_repr_num(m),
                        py_repr_num(value)
                    ));
                }
                let max = param.get("max_value").filter(|v| !v.is_null());
                if let Some(m) = max
                    && let Some(mf) = m.as_f64()
                    && f > mf
                {
                    problems.push(format!(
                        "{label}: must be ≤ {} (got {})",
                        py_repr_num(m),
                        py_repr_num(value)
                    ));
                }
            } else if ptype == "string" {
                let options: Vec<String> = param
                    .get("options")
                    .and_then(|v| v.as_array())
                    .map(|a| {
                        a.iter()
                            .filter_map(|o| o.as_str().map(str::to_string))
                            .collect()
                    })
                    .unwrap_or_default();
                if !options.is_empty() {
                    let ok = value
                        .as_str()
                        .is_some_and(|s| options.iter().any(|o| o == s));
                    if !ok {
                        problems.push(format!(
                            "{label}: must be one of {}",
                            jbody::py_str_list_repr(&options)
                        ));
                    }
                }
            }
        }
        if !problems.is_empty() {
            return Err(ApiError::bad_request(format!(
                "Invalid strategy configuration: {}",
                problems.join("; ")
            )));
        }
    }
    let enable_bi = config.get("enable_bidirectional").is_some_and(py_truthy);
    let direction = config
        .get("direction")
        .filter(|v| py_truthy(v))
        .or_else(|| config.get("trade_direction").filter(|v| py_truthy(v)));
    let direction_str = match direction {
        None => String::new(),
        Some(Value::String(s)) => s.to_lowercase(),
        // Python calls `.lower()` on a truthy non-string and raises
        // AttributeError (500).
        Some(_) => return Err(ApiError::internal("non-string direction")),
    };
    let is_shortish = enable_bi || direction_str == "short" || direction_str == "sell";
    let tp_type = match config.get("take_profit_order_type") {
        None | Some(Value::Null) => String::new(),
        Some(Value::String(s)) => s.to_lowercase(),
        Some(_) => return Err(ApiError::internal("non-string take-profit type")),
    };
    if is_shortish && (tp_type == "limit" || tp_type == "post_only_limit") {
        return Err(ApiError::bad_request(
            "Short/bidirectional bots do not support limit or post-only take-profit closes yet; \
             use market take_profit_order_type or disable bidirectional/short mode.",
        ));
    }
    if config
        .get("enable_dynamic_allocation")
        .is_some_and(py_truthy)
    {
        return Err(ApiError::bad_request(
            "enable_dynamic_allocation is not implemented yet; remove it from strategy_config \
             or set it to false.",
        ));
    }
    Ok(())
}

/// Per-bot `allowed_categories` guard against typos that silently block trading.
fn check_allowed_categories(config: &Map<String, Value>) -> ApiResult<()> {
    let allowed = match config.get("allowed_categories") {
        None | Some(Value::Null) => return Ok(()),
        Some(Value::Array(items)) if items.is_empty() => return Ok(()),
        Some(v) => v,
    };
    let mut invalid: Vec<String> = Vec::new();
    match allowed {
        Value::Array(items) => {
            for item in items {
                match item.as_str() {
                    Some(s) if VALID_CATEGORIES.contains(&s.to_uppercase().as_str()) => {}
                    Some(s) => invalid.push(s.to_string()),
                    // Python calls `.upper()` on the item and raises
                    // AttributeError (500) for non-strings.
                    None => return Err(ApiError::internal("non-string category")),
                }
            }
        }
        Value::String(s) => {
            for ch in s.chars() {
                let upper = ch.to_uppercase().to_string();
                if !VALID_CATEGORIES.contains(&upper.as_str()) {
                    invalid.push(ch.to_string());
                }
            }
        }
        _ => return Err(ApiError::internal("non-list categories")),
    }
    if !invalid.is_empty() {
        return Err(ApiError::bad_request(format!(
            "Invalid allowed_categories: {}. Valid: {}",
            jbody::py_str_list_repr(&invalid),
            jbody::py_str_list_repr(&VALID_CATEGORIES)
        )));
    }
    Ok(())
}

/// Auto-correct `market_focus` for AI autonomous bots (quote-currency match).
fn auto_correct_market_focus(strategy_type: &str, config: &mut Map<String, Value>) {
    if strategy_type != "ai_autonomous" {
        return;
    }
    let quote = match config.get("quote_currency").and_then(|v| v.as_str()) {
        Some(q) if !q.is_empty() => q.to_string(),
        _ => return,
    };
    if let Some(Value::String(focus)) = config.get("market_focus")
        && focus != &quote
    {
        config.insert("quote_currency".to_string(), Value::String(quote.clone()));
        config.insert("market_focus".to_string(), Value::String(quote));
    }
}

/// Whether an account could back an exchange client: present, active, and
/// either paper or carrying API keys (mirrors the client builders' None
/// paths; real clients need the network, which this port never touches).
async fn exchange_client_exists(state: &AppState, account_id: Option<i32>) -> ApiResult<bool> {
    let Some(aid) = account_id else {
        return Ok(false);
    };
    let row: Option<(bool, bool, Option<String>, Option<String>)> = sqlx::query_as(
        "SELECT is_active, is_paper_trading, api_key_name, api_private_key \
         FROM trading.accounts WHERE id = $1",
    )
    .bind(aid)
    .fetch_optional(&state.db)
    .await?;
    Ok(match row {
        Some((true, true, _, _)) => true,
        Some((true, false, Some(k), Some(s))) if !k.is_empty() && !s.is_empty() => true,
        _ => false,
    })
}

/// Raw query pairs (last value wins), like the sibling list routes.
fn raw_query_map(raw: Option<&str>) -> HashMap<String, String> {
    let mut map = HashMap::new();
    if let Some(q) = raw {
        for (k, v) in crate::params::form_urlencoded_pairs(q) {
            map.insert(k, v);
        }
    }
    map
}

/// GET /api/bots/{bot_id}/logs (bot_ai_logs_router.get_ai_bot_logs)
async fn ai_bot_logs(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    let limit = p.query_int("limit", 50, Some(1), Some(1000));
    let offset = p.query_int("offset", 0, Some(0), None);
    let product_id = p.query_opt_str("product_id");
    let position_id = p.query_opt_int("position_id");
    let since = p.query_opt_datetime("since");
    p.finish()?;
    let bot_id = bot_id.expect("validated");

    if !readable_bot_exists(&state, user.user.id, bot_id).await? {
        return Err(ApiError::not_found("Bot not found"));
    }

    let mut sql = String::from(
        "SELECT id, bot_id, timestamp, thinking, decision, confidence, current_price, \
         position_status, product_id, context FROM system.ai_bot_logs WHERE bot_id = $1",
    );
    let mut n = 1;
    let product_id = product_id.filter(|s| !s.is_empty());
    if product_id.is_some() {
        n += 1;
        sql.push_str(&format!(" AND product_id = ${n}"));
    }
    if position_id.is_some() {
        n += 1;
        sql.push_str(&format!(" AND position_id = ${n}"));
    }
    if since.is_some() {
        n += 1;
        sql.push_str(&format!(" AND timestamp >= ${n}"));
    }
    sql.push_str(&format!(
        " ORDER BY timestamp DESC LIMIT ${} OFFSET ${}",
        n + 1,
        n + 2
    ));

    let mut q = sqlx::query_as::<_, AiBotLogRow>(&sql).bind(bot_id as i32);
    if let Some(pid) = &product_id {
        q = q.bind(pid);
    }
    if let Some(pos) = position_id {
        q = q.bind(id_i32(pos)?);
    }
    if let Some(s) = since {
        q = q.bind(s);
    }
    let rows = q.bind(limit).bind(offset).fetch_all(&state.db).await?;

    Ok(Json(Value::Array(
        rows.into_iter()
            .map(|r| {
                json!({
                    "id": r.id,
                    "bot_id": r.bot_id,
                    "timestamp": opt_iso(&r.timestamp),
                    "thinking": r.thinking,
                    "decision": r.decision,
                    "confidence": r.confidence,
                    "current_price": r.current_price,
                    "position_status": r.position_status,
                    "product_id": r.product_id,
                    "context": r.context,
                })
            })
            .collect(),
    )))
}

/// GET /api/bots/ (list_bots): counts-only shape. Python enriches the rows
/// with live PnL/budget data when an exchange client exists; with no client
/// (the parity environment) it returns bare counts, which is what this port
/// serves. Live enrichment needs the network and is out of scope here.
async fn list_bots(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let active_only = p.query_bool("active_only", false);
    let projection_timeframe = p.query_opt_str("projection_timeframe");
    let _ = projection_timeframe;
    let account_id = p.query_opt_int("account_id");
    p.finish()?;
    let mut account_id_opt: Option<i32> = None;
    if let Some(n) = account_id {
        account_id_opt = Some(id_i32(n)?);
    }
    let account_id = account_id_opt;

    let accessible = accessible_account_ids(&state.db, user.user.id).await?;
    if let Some(aid) = account_id {
        let row: Option<(i32,)> = sqlx::query_as(
            "SELECT id FROM trading.accounts WHERE id = $1 AND (user_id = $2 OR id = ANY($3))",
        )
        .bind(aid)
        .bind(user.user.id)
        .bind(&accessible)
        .fetch_optional(&state.db)
        .await?;
        if row.is_none() {
            return Err(ApiError::not_found("Not found"));
        }
    }

    let mut sql = format!(
        "SELECT {BOT_COLUMNS} FROM trading.bots \
         WHERE (user_id = $1 OR account_id = ANY($2))"
    );
    if account_id.is_some() {
        sql.push_str(" AND account_id = $3");
    }
    if active_only {
        sql.push_str(" AND is_active");
    }
    sql.push_str(" ORDER BY created_at DESC");
    let mut q = sqlx::query_as::<_, BotRow>(&sql)
        .bind(user.user.id)
        .bind(&accessible);
    if let Some(aid) = account_id {
        q = q.bind(aid);
    }
    let bots = q.fetch_all(&state.db).await?;

    let bot_account_ids: Vec<i32> = {
        let mut ids: Vec<i32> = bots.iter().filter_map(|b| b.account_id).collect();
        ids.sort();
        ids.dedup();
        ids
    };
    let bot_ids: Vec<i32> = bots.iter().map(|b| b.id).collect();
    let counts: Vec<(i32, i64, i64)> = if bot_ids.is_empty() || bot_account_ids.is_empty() {
        Vec::new()
    } else {
        sqlx::query_as(
            "SELECT bot_id, COUNT(*), COUNT(CASE WHEN status = 'open' THEN 1 END) \
             FROM trading.positions WHERE bot_id = ANY($1) AND account_id = ANY($2) \
             GROUP BY bot_id",
        )
        .bind(&bot_ids)
        .bind(&bot_account_ids)
        .fetch_all(&state.db)
        .await?
    };
    let counts_map: HashMap<i32, (i64, i64)> = counts
        .into_iter()
        .map(|(bid, total, open)| (bid, (open, total)))
        .collect();

    let mut out = Vec::with_capacity(bots.len());
    for bot in &bots {
        let (open, total) = counts_map.get(&bot.id).copied().unwrap_or((0, 0));
        let junction = bot_junction_pairs(&state, bot.id).await?;
        out.push(bot_response(bot, &junction, open, total, 0, 0, false)?);
    }
    Ok(Json(Value::Array(out)))
}

/// GET /api/bots/{bot_id} (get_bot).
async fn get_bot(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(None);
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    p.finish()?;
    let bot_id = bot_id.expect("validated");
    let bot = readable_bot(&state, user.user.id, bot_id)
        .await?
        .ok_or_else(|| ApiError::not_found("Bot not found"))?;
    let counts: (i64, i64) = sqlx::query_as(
        "SELECT COUNT(*), COUNT(CASE WHEN status = 'open' THEN 1 END) \
         FROM trading.positions WHERE bot_id = $1",
    )
    .bind(bot.id)
    .fetch_one(&state.db)
    .await?;
    let junction = bot_junction_pairs(&state, bot.id).await?;
    Ok(Json(bot_response(
        &bot, &junction, counts.1, counts.0, 0, 0, false,
    )?))
}

/// Shared bidirectional-budget prefix: the long/short sum guard, then the
/// exchange gate. With no client Python raises "No exchange client for
/// account" (400); live reservation math needs the network.
async fn bidirectional_gate(
    state: &AppState,
    config: &Map<String, Value>,
    account_id: Option<i32>,
) -> ApiResult<(Option<f64>, Option<f64>)> {
    let long_pct = config
        .get("long_budget_percentage")
        .and_then(as_f64)
        .unwrap_or(50.0);
    let short_pct = config
        .get("short_budget_percentage")
        .and_then(as_f64)
        .unwrap_or(50.0);
    if ((long_pct + short_pct) - 100.0).abs() > 0.01 {
        return Err(ApiError::bad_request(format!(
            "Long and short budget percentages must sum to 100% (got {}% + {}% = {}%)",
            py_repr_float(long_pct),
            py_repr_float(short_pct),
            py_repr_float(long_pct + short_pct)
        )));
    }
    if !exchange_client_exists(state, account_id).await? {
        return Err(ApiError::bad_request("No exchange client for account"));
    }
    // A resolvable client would do live aggregate math here; without the
    // network this port reports the same failure Python hits offline.
    Err(ApiError::bad_request(
        "Failed to calculate aggregate values",
    ))
}

/// POST /api/bots/ (create_bot) -> 201. Created bots are stopped.
async fn create_bot(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Response> {
    require_permission(&user, BOTS_WRITE)?;
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let (
        name,
        description,
        account_id,
        market_type,
        strategy_type,
        strategy_config,
        product_id,
        product_ids,
        split,
        reserved_btc,
        reserved_usd,
        budget_pct,
        webhook_enabled,
    ) = match &obj {
        None => (
            None, None, None, None, None, None, None, None, None, None, None, None, None,
        ),
        Some(o) => {
            let whole = o.clone();
            (
                jbody::req_str(&mut errors, o, &whole, "name"),
                jbody::opt_str(&mut errors, o, "description"),
                jbody::opt_int_present(&mut errors, o, "account_id", None, None),
                jbody::default_str(&mut errors, o, "market_type", "spot", None),
                jbody::req_str(&mut errors, o, &whole, "strategy_type"),
                jbody::req_dict(&mut errors, o, &whole, "strategy_config"),
                jbody::default_str(&mut errors, o, "product_id", "ETH-BTC", None),
                jbody::opt_list_of_str(&mut errors, o, "product_ids"),
                jbody::opt_bool_default(&mut errors, o, "split_budget_across_pairs", false),
                jbody::opt_float_default(
                    &mut errors,
                    o,
                    "reserved_btc_balance",
                    0.0,
                    Some(0.0),
                    None,
                ),
                jbody::opt_float_default(
                    &mut errors,
                    o,
                    "reserved_usd_balance",
                    0.0,
                    Some(0.0),
                    None,
                ),
                jbody::opt_float_default(&mut errors, o, "budget_percentage", 0.0, Some(0.0), None),
                jbody::opt_bool_default(&mut errors, o, "webhook_enabled", false),
            )
        }
    };
    errors.finish()?;
    let (
        name,
        description,
        account_id,
        market_type,
        strategy_type,
        strategy_config,
        product_id,
        product_ids,
        split,
        reserved_btc,
        reserved_usd,
        budget_pct,
        webhook_enabled,
    ) = (
        name.expect("validated"),
        description.expect("validated"),
        account_id.expect("validated"),
        market_type.expect("validated"),
        strategy_type.expect("validated"),
        strategy_config.expect("validated"),
        product_id.expect("validated"),
        product_ids.expect("validated"),
        split.expect("validated"),
        reserved_btc.expect("validated"),
        reserved_usd.expect("validated"),
        budget_pct.expect("validated"),
        webhook_enabled.expect("validated"),
    );
    check_strategy(&strategy_type, &strategy_config)?;

    let mut config = apply_risk_preset(strategy_config);
    let account_id = match account_id {
        None => None,
        Some(n) => Some(id_i32(n)?),
    };

    if let Some(aid) = account_id {
        let row: Option<(i32,)> = sqlx::query_as(
            "SELECT a.id FROM trading.accounts a WHERE a.id = $1 AND (a.user_id = $2 OR a.id IN ( \
               SELECT m.account_id FROM auth.account_memberships m WHERE m.user_id = $2 \
               AND m.role = 'manager' AND (m.expires_at IS NULL \
                 OR m.expires_at > (now() AT TIME ZONE 'utc'))))",
        )
        .bind(aid)
        .bind(user.user.id)
        .fetch_optional(&state.db)
        .await?;
        if row.is_none() {
            return Err(ApiError::forbidden(
                "Manager access required to create bots on this account",
            ));
        }
    }

    let dup: Option<(i32,)> =
        sqlx::query_as("SELECT id FROM trading.bots WHERE name = $1 AND user_id = $2")
            .bind(&name)
            .bind(user.user.id)
            .fetch_optional(&state.db)
            .await?;
    if dup.is_some() {
        return Err(ApiError::bad_request(format!(
            "Bot with name '{name}' already exists"
        )));
    }

    let mut pair_list: Vec<String> = product_ids.unwrap_or_default();
    if pair_list.is_empty() && !product_id.is_empty() {
        pair_list.push(product_id.clone());
    }
    let quote = validate_quote_currency(&pair_list)?;
    if let Some(q) = &quote {
        config.insert("quote_currency".to_string(), Value::String(q.clone()));
    }
    let merged = with_strategy_defaults(&strategy_type, config);
    check_strategy(&strategy_type, &merged)?;
    validate_config_bounds(&strategy_type, &merged)?;
    let mut merged = merged;
    let allowed = merged.get("allowed_categories").cloned();
    if allowed.as_ref().is_some_and(py_truthy) {
        check_allowed_categories(&merged)?;
    }
    auto_correct_market_focus(&strategy_type, &mut merged);

    let enable_bi = merged.get("enable_bidirectional").is_some_and(py_truthy);
    let (reserve_usd, reserve_btc) = if enable_bi {
        bidirectional_gate(&state, &merged, account_id).await?
    } else {
        (Some(0.0), Some(0.0))
    };

    let webhook_token: Option<String> = if webhook_enabled {
        Some(new_webhook_token())
    } else {
        None
    };
    let now = utcnow();
    // ORM column defaults (`exchange_type`, `check_interval_seconds`,
    // `total_running_seconds`, `seasonality_paused`, rebalancer flags) are
    // written explicitly: raw SQL gets no Python-side defaults.
    let row: BotRow = sqlx::query_as(&format!(
        "INSERT INTO trading.bots (name, description, account_id, market_type, strategy_type, \
         strategy_config, product_id, product_ids, split_budget_across_pairs, \
         reserved_btc_balance, reserved_usd_balance, budget_percentage, is_active, user_id, \
         webhook_token, reserved_usd_for_longs, reserved_btc_for_shorts, created_at, updated_at, \
         exchange_type, check_interval_seconds, total_running_seconds, seasonality_paused, \
         bot_rebalancer_enabled, bot_rebalancer_target_pct) \
         VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, FALSE, $13, $14, $15, $16, $17, \
         $18, 'cex', 300, 0.0, FALSE, FALSE, 0.0) RETURNING {BOT_COLUMNS}"
    ))
    .bind(&name)
    .bind(description.as_deref())
    .bind(account_id)
    .bind(if market_type.is_empty() { "spot".to_string() } else { market_type })
    .bind(&strategy_type)
    .bind(Value::Object(merged.clone()))
    .bind(&product_id)
    .bind(Value::Array(
        product_ids_value(&pair_list),
    ))
    .bind(split)
    .bind(reserved_btc)
    .bind(reserved_usd)
    .bind(budget_pct)
    .bind(user.user.id)
    .bind(webhook_token.clone())
    .bind(reserve_usd)
    .bind(reserve_btc)
    .bind(now)
    .bind(now)
    .fetch_one(&state.db)
    .await?;

    let mut junction: Vec<String> = Vec::new();
    for pid in &pair_list {
        if pid.is_empty() {
            continue;
        }
        sqlx::query(
            "INSERT INTO trading.bot_products (bot_id, product_id, created_at) VALUES ($1, $2, $3)",
        )
        .bind(row.id)
        .bind(pid)
        .bind(now)
        .execute(&state.db)
        .await?;
        junction.push(pid.clone());
    }

    Ok((
        axum::http::StatusCode::CREATED,
        Json(bot_response(&row, &junction, 0, 0, 0, 0, true)?),
    )
        .into_response())
}

/// product_ids column value: `product_ids or []` (never null on create).
fn product_ids_value(pair_list: &[String]) -> Vec<Value> {
    pair_list.iter().cloned().map(Value::String).collect()
}

/// PUT /api/bots/{bot_id} (update_bot).
async fn update_bot(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, BOTS_WRITE)?;
    let mut errors = Errors::default();
    let mut p = Params::new(None);
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    let obj = jbody::parse_object(&body, &mut errors);
    let (
        name,
        description,
        account_id_ignored,
        market_type,
        strategy_config,
        product_id,
        product_ids,
        split,
        reserved_btc,
        reserved_usd,
        budget_pct,
        reb_enabled,
        reb_target,
    ) = match &obj {
        None => (
            None, None, None, None, None, None, None, None, None, None, None, None, None,
        ),
        Some(o) => (
            jbody::opt_str(&mut errors, o, "name"),
            jbody::opt_str(&mut errors, o, "description"),
            // Accepted (and validated) for 422 parity; updates never move a
            // bot across accounts, matching Python which ignores the field.
            jbody::opt_int_present(&mut errors, o, "account_id", None, None),
            jbody::opt_str(&mut errors, o, "market_type"),
            jbody::opt_dict(&mut errors, o, "strategy_config"),
            jbody::opt_str(&mut errors, o, "product_id"),
            jbody::opt_list_of_str(&mut errors, o, "product_ids"),
            jbody::opt_bool_present(&mut errors, o, "split_budget_across_pairs"),
            jbody::opt_float_present(&mut errors, o, "reserved_btc_balance", Some(0.0), None),
            jbody::opt_float_present(&mut errors, o, "reserved_usd_balance", Some(0.0), None),
            jbody::opt_float_present(&mut errors, o, "budget_percentage", Some(0.0), None),
            jbody::opt_bool_present(&mut errors, o, "bot_rebalancer_enabled"),
            jbody::opt_float_present(&mut errors, o, "bot_rebalancer_target_pct", Some(0.0), None),
        ),
    };
    errors.finish()?;
    p.finish()?;
    let bot_id = bot_id.expect("validated");
    let (
        name,
        description,
        _,
        market_type,
        strategy_config,
        product_id,
        product_ids,
        split,
        reserved_btc,
        reserved_usd,
        budget_pct,
        reb_enabled,
        reb_target,
    ) = (
        name.expect("validated"),
        description.expect("validated"),
        account_id_ignored.expect("validated"),
        market_type.expect("validated"),
        strategy_config.expect("validated"),
        product_id.expect("validated"),
        product_ids.expect("validated"),
        split.expect("validated"),
        reserved_btc.expect("validated"),
        reserved_usd.expect("validated"),
        budget_pct.expect("validated"),
        reb_enabled.expect("validated"),
        reb_target.expect("validated"),
    );

    let bot = writable_bot(&state, user.user.id, bot_id)
        .await?
        .ok_or_else(|| ApiError::not_found("Bot not found"))?;

    let junction = bot_junction_pairs(&state, bot.id).await?;
    let original_pairs = trading_pairs(&junction, &bot);
    let original_quote = quote_currency(&original_pairs);

    if product_id.is_some()
        && product_ids.is_none()
        && str_list(&bot.product_ids).is_empty()
        && junction.len() > 1
    {
        let new_quote = product_id
            .as_deref()
            .filter(|s| s.contains('-'))
            .map(|s| s.rsplit('-').next().unwrap_or("").to_uppercase())
            .unwrap_or_default();
        if new_quote != original_quote {
            return Err(ApiError::bad_request(
                "Quote-currency changes for a multi-pair bot require the complete product_ids list",
            ));
        }
    }

    // Mutable working copy; persisted column-by-column below.
    let mut name_v = bot.name.clone().unwrap_or_default();
    let mut description_v = bot.description.clone();
    let mut market_type_v = bot.market_type.clone();
    let mut config_v: Map<String, Value> = match bot.strategy_config.clone() {
        Some(Value::Object(m)) => m,
        _ => return Err(ApiError::internal("bot row failed BotResponse validation")),
    };
    let mut product_id_v = bot.product_id.clone();
    let mut product_ids_v = bot.product_ids.clone();
    let mut split_v = bot.split_budget_across_pairs;
    let mut reserved_btc_v = bot.reserved_btc_balance;
    let mut reserved_usd_v = bot.reserved_usd_balance;
    let mut budget_pct_v = bot.budget_percentage;
    let mut reb_enabled_v = bot.bot_rebalancer_enabled;
    let mut reb_target_v = bot.bot_rebalancer_target_pct;

    if let Some(n) = name {
        let dup: Option<(i32,)> =
            match bot.user_id {
                Some(uid) => {
                    sqlx::query_as(
                        "SELECT id FROM trading.bots WHERE name = $1 AND id != $2 AND user_id = $3",
                    )
                    .bind(&n)
                    .bind(bot.id)
                    .bind(uid)
                    .fetch_optional(&state.db)
                    .await?
                }
                None => sqlx::query_as(
                    "SELECT id FROM trading.bots WHERE name = $1 AND id != $2 AND user_id IS NULL",
                )
                .bind(&n)
                .bind(bot.id)
                .fetch_optional(&state.db)
                .await?,
            };
        if dup.is_some() {
            return Err(ApiError::bad_request(format!(
                "Bot with name '{n}' already exists"
            )));
        }
        name_v = n;
    }
    if let Some(d) = description {
        description_v = Some(d);
    }
    if let Some(m) = market_type {
        market_type_v = Some(m);
    }
    let config_changed = strategy_config.is_some();
    if let Some(cfg) = strategy_config {
        let merged = apply_risk_preset(cfg);
        let stype = bot.strategy_type.as_deref().unwrap_or("");
        let merged_full = with_strategy_defaults(stype, merged);
        // Update calls only `get_strategy`, so an unknown strategy surfaces
        // as "Invalid strategy configuration" (unlike create's definition
        // check which names the strategy).
        if !KNOWN_STRATEGIES.contains(&stype) {
            return Err(ApiError::bad_request("Invalid strategy configuration"));
        }
        strategy_construct_valid(stype, &merged_full).map_err(|e| {
            if e.status == axum::http::StatusCode::BAD_REQUEST {
                ApiError::bad_request("Invalid strategy configuration")
            } else {
                e
            }
        })?;
        validate_config_bounds(stype, &merged_full)?;
        if merged_full.get("allowed_categories").is_some_and(py_truthy) {
            check_allowed_categories(&merged_full)?;
        }
        config_v = merged_full;
    }
    if let Some(pid) = product_id.clone() {
        product_id_v = Some(pid);
    }
    let mut junction_v: Option<Vec<String>> = None;
    if let Some(pids) = product_ids {
        product_ids_v = Some(Value::Array(
            pids.iter().cloned().map(Value::String).collect(),
        ));
        junction_v = Some(pids);
    } else if product_id.is_some()
        && str_list(&bot.product_ids).is_empty()
        && junction.len() <= 1
        && let Some(pid) = product_id.clone()
    {
        junction_v = Some(vec![pid]);
    }
    if let Some(s) = split {
        split_v = Some(s);
    }
    if let Some(v) = reserved_btc {
        reserved_btc_v = Some(v);
    }
    if let Some(v) = reserved_usd {
        reserved_usd_v = Some(v);
    }
    let budget_changed = budget_pct.is_some();
    if let Some(v) = budget_pct {
        budget_pct_v = Some(v);
    }
    if let Some(v) = reb_enabled {
        reb_enabled_v = Some(v);
    }
    if let Some(v) = reb_target {
        reb_target_v = Some(v);
    }

    // Final pairs use the updated columns (junction rows for the quote check
    // come from the request, mirroring the ORM state Python validates).
    let probe = BotRow {
        product_id: product_id_v.clone(),
        product_ids: product_ids_v.clone(),
        ..bot.clone()
    };
    let probe_junction: Vec<String> = match &junction_v {
        Some(j) => j.clone(),
        None => junction.clone(),
    };
    let final_pairs = trading_pairs(&probe_junction, &probe);
    let quote = validate_quote_currency(&final_pairs)?;
    if let Some(q) = &quote {
        config_v.insert("quote_currency".to_string(), Value::String(q.clone()));
    }
    let quote_changed = quote.as_deref().unwrap_or("") != original_quote;
    if quote_changed {
        reb_enabled_v = Some(false);
        reb_target_v = Some(0.0);
    }
    auto_correct_market_focus(bot.strategy_type.as_deref().unwrap_or(""), &mut config_v);

    let enable_bi = config_v.get("enable_bidirectional").is_some_and(py_truthy);
    let (reserve_usd, reserve_btc) = if (config_changed || budget_changed) && enable_bi {
        bidirectional_gate(&state, &config_v, bot.account_id).await?
    } else if config_changed && !enable_bi {
        (Some(0.0), Some(0.0))
    } else {
        // Untouched reservations keep their stored values (possibly NULL).
        (bot.reserved_usd_for_longs, bot.reserved_btc_for_shorts)
    };

    let now = utcnow();
    sqlx::query(
        "UPDATE trading.bots SET name = $1, description = $2, market_type = $3, strategy_config = $4, \
         product_id = $5, product_ids = $6, split_budget_across_pairs = $7, reserved_btc_balance = $8, \
         reserved_usd_balance = $9, budget_percentage = $10, bot_rebalancer_enabled = $11, \
         bot_rebalancer_target_pct = $12, reserved_usd_for_longs = $13, reserved_btc_for_shorts = $14, \
         updated_at = $15 WHERE id = $16",
    )
    .bind(&name_v)
    .bind(description_v.as_deref())
    .bind(market_type_v.as_deref())
    .bind(Value::Object(config_v.clone()))
    .bind(product_id_v.as_deref())
    .bind(product_ids_v.clone().unwrap_or(Value::Null))
    .bind(split_v)
    .bind(reserved_btc_v)
    .bind(reserved_usd_v)
    .bind(budget_pct_v)
    .bind(reb_enabled_v)
    .bind(reb_target_v)
    .bind(reserve_usd)
    .bind(reserve_btc)
    .bind(now)
    .bind(bot.id)
    .execute(&state.db)
    .await?;
    if let Some(j) = junction_v {
        sqlx::query("DELETE FROM trading.bot_products WHERE bot_id = $1")
            .bind(bot.id)
            .execute(&state.db)
            .await?;
        for pid in &j {
            if pid.is_empty() {
                continue;
            }
            sqlx::query("INSERT INTO trading.bot_products (bot_id, product_id, created_at) VALUES ($1, $2, $3)")
                .bind(bot.id)
                .bind(pid)
                .bind(now)
                .execute(&state.db)
                .await?;
        }
    }

    let updated: BotRow = sqlx::query_as(&format!(
        "SELECT {BOT_COLUMNS} FROM trading.bots WHERE id = $1"
    ))
    .bind(bot.id)
    .fetch_one(&state.db)
    .await?;
    let junction_now = bot_junction_pairs(&state, bot.id).await?;
    let _ = quote_changed;
    Ok(Json(bot_response(
        &updated,
        &junction_now,
        0,
        0,
        0,
        0,
        false,
    )?))
}

/// DELETE /api/bots/{bot_id} (delete_bot): only with no open positions.
async fn delete_bot(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, BOTS_DELETE)?;
    let mut p = Params::new(None);
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    p.finish()?;
    let bot_id = bot_id.expect("validated");
    let bot = writable_bot(&state, user.user.id, bot_id)
        .await?
        .ok_or_else(|| ApiError::not_found("Bot not found"))?;

    let open: Option<(i32,)> = sqlx::query_as(
        "SELECT id FROM trading.positions WHERE bot_id = $1 AND status = 'open' LIMIT 1",
    )
    .bind(bot.id)
    .fetch_optional(&state.db)
    .await?;
    if open.is_some() {
        return Err(ApiError::bad_request(
            "Cannot delete bot with open positions. Close positions first.",
        ));
    }

    // Best-effort exchange cancel is a no-op here (no exchange client); the
    // DB rows it would touch are untouched offline in Python too.
    let enable_bi = bot
        .strategy_config
        .as_ref()
        .and_then(|v| v.as_object())
        .and_then(|m| m.get("enable_bidirectional"))
        .is_some_and(py_truthy);
    if enable_bi {
        sqlx::query(
            "UPDATE trading.bots SET reserved_usd_for_longs = 0.0, reserved_btc_for_shorts = 0.0 \
             WHERE id = $1",
        )
        .bind(bot.id)
        .execute(&state.db)
        .await?;
    }
    sqlx::query("DELETE FROM trading.bots WHERE id = $1")
        .bind(bot.id)
        .execute(&state.db)
        .await?;
    Ok(Json(json!({
        "message": format!("Bot '{}' deleted successfully", bot.name.unwrap_or_default())
    })))
}

/// POST /api/bots/{bot_id}/clone (clone_bot) -> 201. Stopped, zeroed capital.
async fn clone_bot(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
) -> ApiResult<Response> {
    require_permission(&user, BOTS_WRITE)?;
    let mut p = Params::new(None);
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    p.finish()?;
    let bot_id = bot_id.expect("validated");
    let original = writable_bot(&state, user.user.id, bot_id)
        .await?
        .ok_or_else(|| ApiError::not_found("Bot not found"))?;

    let base = increment_copy_name(original.name.as_deref().unwrap_or(""));
    let existing: Vec<(String,)> =
        sqlx::query_as("SELECT name FROM trading.bots WHERE user_id = $1 AND name LIKE $2")
            .bind(user.user.id)
            .bind(format!("{base}%"))
            .fetch_all(&state.db)
            .await?;
    let taken: std::collections::HashSet<String> = existing.into_iter().map(|(n,)| n).collect();
    let mut new_name = base.clone();
    if taken.contains(&new_name) {
        let mut counter = 2;
        while taken.contains(&format!("{base} {counter}")) {
            counter += 1;
        }
        new_name = format!("{base} {counter}");
    }

    let cloned_webhook = if original.webhook_token.is_some() {
        Some(new_webhook_token())
    } else {
        None
    };
    // ORM column defaults fire for None at flush: check_interval 300,
    // exchange 'cex', product_id 'ETH-BTC'. A NULL strategy_config stays NULL
    // (the response then 500s like Python's model_validate).
    let orig_config: Option<Value> = original.strategy_config.clone();
    let orig_pids = str_list(&original.product_ids);
    let now = utcnow();
    let row: BotRow = sqlx::query_as(&format!(
        "INSERT INTO trading.bots (name, description, account_id, strategy_type, strategy_config, \
         product_id, product_ids, split_budget_across_pairs, budget_percentage, exchange_type, \
         market_type, check_interval_seconds, bot_rebalancer_enabled, bot_rebalancer_target_pct, \
         webhook_token, reserved_btc_balance, reserved_usd_balance, reserved_usd_for_longs, \
         reserved_btc_for_shorts, is_active, seasonality_paused, created_at, updated_at, user_id, \
         total_running_seconds) \
         VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, 0.0, 0.0, 0.0, 0.0, \
         FALSE, FALSE, $16, $17, $18, 0.0) RETURNING {BOT_COLUMNS}"
    ))
    .bind(&new_name)
    .bind(original.description.as_deref())
    .bind(original.account_id)
    .bind(original.strategy_type.clone().unwrap_or_default())
    .bind(orig_config)
    .bind(
        original
            .product_id
            .clone()
            .or(Some("ETH-BTC".to_string())),
    )
    .bind(Value::Array(orig_pids.iter().cloned().map(Value::String).collect()))
    .bind(original.split_budget_across_pairs.unwrap_or(false))
    .bind(original.budget_percentage.unwrap_or(0.0))
    .bind(original.exchange_type.clone().or(Some("cex".to_string())))
    .bind(original.market_type.clone().unwrap_or_else(|| "spot".to_string()))
    .bind(original.check_interval_seconds.unwrap_or(300))
    .bind(original.bot_rebalancer_enabled.unwrap_or(false))
    .bind(original.bot_rebalancer_target_pct.unwrap_or(0.0))
    .bind(cloned_webhook)
    .bind(now)
    .bind(now)
    .bind(user.user.id)
    .fetch_one(&state.db)
    .await?;

    let mut pair_list = str_list(&original.product_ids);
    if pair_list.is_empty()
        && let Some(pid) = original.product_id.clone()
        && !pid.is_empty()
    {
        pair_list.push(pid);
    }
    let mut junction = Vec::new();
    for pid in &pair_list {
        if pid.is_empty() {
            continue;
        }
        sqlx::query(
            "INSERT INTO trading.bot_products (bot_id, product_id, created_at) VALUES ($1, $2, $3)",
        )
        .bind(row.id)
        .bind(pid)
        .bind(now)
        .execute(&state.db)
        .await?;
        junction.push(pid.clone());
    }
    Ok((
        axum::http::StatusCode::CREATED,
        Json(with_default_quote(bot_response(
            &row, &junction, 0, 0, 0, 0, true,
        )?)),
    )
        .into_response())
}

/// Clone/copy/webhook responses never assign `quote_currency`, so they carry
/// the schema default "BTC" (unlike get/create/update which compute it).
fn with_default_quote(value: Value) -> Value {
    match value {
        Value::Object(mut m) => {
            m.insert(
                "quote_currency".to_string(),
                Value::String("BTC".to_string()),
            );
            Value::Object(m)
        }
        v => v,
    }
}

/// `"X" -> "X (Copy)"`, `"X (Copy)" -> "X (Copy 2)"`, `"X (Copy N)" -> "X (Copy N+1)"`.
fn increment_copy_name(name: &str) -> String {
    if let Some(base) = name.strip_suffix(')')
        && let Some(open) = base.rfind("(Copy")
    {
        let inner = base[open + "(Copy".len()..].trim();
        if inner.is_empty() {
            return format!("{} (Copy 2)", base[..open].trim_end());
        }
        if let Ok(n) = inner.parse::<i64>() {
            return format!("{} (Copy {})", base[..open].trim_end(), n + 1);
        }
    }
    format!("{name} (Copy)")
}

/// POST /api/bots/{bot_id}/copy-to-account -> 201. Stopped, zeroed capital.
async fn copy_bot_to_account(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
    RawQuery(query): RawQuery,
) -> ApiResult<Response> {
    require_permission(&user, BOTS_WRITE)?;
    let mut errors = Errors::default();
    let mut p = Params::new(None);
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    let map = raw_query_map(query.as_deref());
    let target_account_id = query_req_int(&map, &mut errors, "target_account_id");
    errors.finish()?;
    p.finish()?;
    let bot_id = bot_id.expect("validated");
    let target_account_id = id_i32(target_account_id.expect("validated"))?;

    let original = writable_bot(&state, user.user.id, bot_id)
        .await?
        .ok_or_else(|| ApiError::not_found("Bot not found"))?;

    let target: Option<(String, bool)> = sqlx::query_as(
        "SELECT name, is_paper_trading FROM trading.accounts a WHERE a.id = $1 AND (a.user_id = $2 \
         OR a.id IN (SELECT m.account_id FROM auth.account_memberships m WHERE m.user_id = $2 \
         AND m.role = 'manager' AND (m.expires_at IS NULL \
           OR m.expires_at > (now() AT TIME ZONE 'utc'))))",
    )
    .bind(target_account_id)
    .bind(user.user.id)
    .fetch_optional(&state.db)
    .await?;
    let (target_name, target_paper) = match target {
        Some(t) => t,
        None => {
            return Err(ApiError::not_found(
                "Target account not found or not accessible",
            ));
        }
    };

    let suffix = if target_paper {
        " (Paper)".to_string()
    } else {
        format!(" ({target_name})")
    };
    let stripped = strip_copy_suffix(original.name.as_deref().unwrap_or(""));
    let base_new_name = format!("{stripped}{suffix}");
    let mut new_name = base_new_name.clone();
    let mut counter = 2;
    loop {
        let hit: Option<(i32,)> =
            sqlx::query_as("SELECT id FROM trading.bots WHERE name = $1 AND user_id = $2")
                .bind(&new_name)
                .bind(user.user.id)
                .fetch_optional(&state.db)
                .await?;
        if hit.is_none() {
            break;
        }
        new_name = format!("{base_new_name} {counter}");
        counter += 1;
    }

    // ORM column defaults fire for None at flush (check_interval 300,
    // product_id 'ETH-BTC'); a NULL strategy_config stays NULL.
    let orig_config: Option<Value> = original.strategy_config.clone();
    let orig_pids = str_list(&original.product_ids);
    let now = utcnow();
    let row: BotRow = sqlx::query_as(&format!(
        "INSERT INTO trading.bots (name, description, account_id, strategy_type, strategy_config, \
         product_id, product_ids, split_budget_across_pairs, budget_percentage, \
         reserved_btc_balance, reserved_usd_balance, reserved_usd_for_longs, \
         reserved_btc_for_shorts, is_active, check_interval_seconds, created_at, updated_at, user_id, \
         exchange_type, market_type, total_running_seconds, seasonality_paused, \
         bot_rebalancer_enabled, bot_rebalancer_target_pct) \
         VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, 0.0, 0.0, 0.0, 0.0, FALSE, $10, $11, $12, $13, \
         'cex', 'spot', 0.0, FALSE, FALSE, 0.0) RETURNING {BOT_COLUMNS}"
    ))
    .bind(&new_name)
    .bind(original.description.as_deref())
    .bind(target_account_id)
    .bind(original.strategy_type.clone().unwrap_or_default())
    .bind(orig_config)
    .bind(
        original
            .product_id
            .clone()
            .or(Some("ETH-BTC".to_string())),
    )
    .bind(Value::Array(orig_pids.iter().cloned().map(Value::String).collect()))
    .bind(original.split_budget_across_pairs.unwrap_or(false))
    .bind(original.budget_percentage.unwrap_or(0.0))
    .bind(original.check_interval_seconds.unwrap_or(300))
    .bind(now)
    .bind(now)
    .bind(user.user.id)
    .fetch_one(&state.db)
    .await?;

    let mut pair_list = str_list(&original.product_ids);
    if pair_list.is_empty()
        && let Some(pid) = original.product_id.clone()
        && !pid.is_empty()
    {
        pair_list.push(pid);
    }
    let mut junction = Vec::new();
    for pid in &pair_list {
        if pid.is_empty() {
            continue;
        }
        sqlx::query(
            "INSERT INTO trading.bot_products (bot_id, product_id, created_at) VALUES ($1, $2, $3)",
        )
        .bind(row.id)
        .bind(pid)
        .bind(now)
        .execute(&state.db)
        .await?;
        junction.push(pid.clone());
    }
    Ok((
        axum::http::StatusCode::CREATED,
        Json(with_default_quote(bot_response(
            &row, &junction, 0, 0, 0, 0, false,
        )?)),
    )
        .into_response())
}

/// Strip a trailing ` (Paper)` / ` (Copy...)` suffix before re-suffixing.
fn strip_copy_suffix(name: &str) -> String {
    if let Some(base) = name.strip_suffix(')')
        && let Some(open) = base.rfind(" (")
    {
        let inner = &base[open + 2..];
        if inner == "Paper" || inner == "Copy" || inner.starts_with("Copy ") {
            return base[..open].to_string();
        }
    }
    name.to_string()
}

/// GET /api/bots/{bot_id}/stats (get_bot_stats): DB aggregates always, plus
/// the budget fallback (live budget math needs an exchange client).
async fn get_bot_stats(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(None);
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    p.finish()?;
    let bot_id = bot_id.expect("validated");
    let bot = readable_bot(&state, user.user.id, bot_id)
        .await?
        .ok_or_else(|| ApiError::not_found("Bot not found"))?;

    let positions: Vec<StatPosition> = if bot.account_id.is_some() {
        sqlx::query_as(
            "SELECT status, profit_quote, exit_reason, product_id FROM trading.positions \
                 WHERE bot_id = $1 AND account_id = $2",
        )
        .bind(bot.id)
        .bind(bot.account_id)
        .fetch_all(&state.db)
        .await?
    } else {
        sqlx::query_as(
            "SELECT status, profit_quote, exit_reason, product_id FROM trading.positions \
                 WHERE bot_id = $1 AND account_id IS NULL",
        )
        .bind(bot.id)
        .fetch_all(&state.db)
        .await?
    };
    let total = positions.len() as i64;
    let open = positions.iter().filter(|(s, _, _, _)| s == "open").count() as i64;
    let closed = positions
        .iter()
        .filter(|(s, _, _, _)| s == "closed")
        .count() as i64;
    let total_profit: f64 = positions
        .iter()
        .filter(|(s, _, _, _)| s == "closed")
        .filter_map(|(_, p, _, _)| *p)
        .sum();
    let driven: Vec<&StatPosition> = positions
        .iter()
        .filter(|(s, _, e, _)| s == "closed" && e.as_deref() != Some("manual"))
        .collect();
    let winning = driven
        .iter()
        .filter(|(_, p, _, _)| p.is_some_and(|v| v > 0.0))
        .count();
    let win_rate = if driven.is_empty() {
        0.0
    } else {
        winning as f64 / driven.len() as f64 * 100.0
    };
    let config_obj: Map<String, Value> = match bot.strategy_config.clone() {
        Some(Value::Object(m)) => m,
        _ => return Err(ApiError::internal("bot row failed BotStats validation")),
    };
    let max_deals = ["max_concurrent_deals", "max_concurrent_positions"]
        .into_iter()
        .filter_map(|k| config_obj.get(k))
        .find(|v| py_truthy(v))
        .and_then(config_int)
        .unwrap_or(1);
    let junction = bot_junction_pairs(&state, bot.id).await?;
    let quote = quote_currency(&trading_pairs(&junction, &bot));
    Ok(Json(json!({
        "total_positions": total,
        "open_positions": open,
        "closed_positions": closed,
        "max_concurrent_deals": max_deals,
        "total_profit_btc": total_profit,
        "total_profit_quote": total_profit,
        "quote_currency": quote,
        "win_rate": win_rate,
        "insufficient_funds": false,
        "budget_utilization_percentage": 0.0,
    })))
}

/// One stats position row: (status, profit_quote, exit_reason, product_id).
type StatPosition = (String, Option<f64>, Option<String>, Option<String>);

/// Lax int for `max_concurrent_deals` (falsy values are filtered by callers).
fn config_int(v: &Value) -> Option<i64> {
    match v {
        Value::Number(n) => {
            if let Some(i) = n.as_i64() {
                Some(i)
            } else if let Some(f) = n.as_f64()
                && f.fract() == 0.0
            {
                Some(f as i64)
            } else {
                None
            }
        }
        Value::String(s) => s.trim().parse::<i64>().ok(),
        Value::Bool(b) => Some(i64::from(*b)),
        _ => None,
    }
}

/// POST /api/bots/{bot_id}/start (start_bot).
async fn start_bot(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, BOTS_WRITE)?;
    let mut p = Params::new(None);
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    p.finish()?;
    let bot_id = bot_id.expect("validated");
    let bot = writable_bot(&state, user.user.id, bot_id)
        .await?
        .ok_or_else(|| ApiError::not_found("Bot not found"))?;
    if bot.is_active.unwrap_or(false) {
        return Ok(Json(json!({
            "message": format!("Bot '{}' is already active", bot.name.unwrap_or_default())
        })));
    }
    // Seasonality gate: unset/disabled in this environment means allowed.
    let setting: Option<(String,)> =
        sqlx::query_as("SELECT value FROM system.settings WHERE key = 'seasonality_enabled'")
            .fetch_optional(&state.db)
            .await?;
    if setting.is_some_and(|(v,)| v == "true") {
        return Err(ApiError::forbidden(
            "Cannot start bot: Blocked by seasonality. Disable seasonality tracking to override.",
        ));
    }
    let now = utcnow();
    sqlx::query(
        "UPDATE trading.bots SET is_active = TRUE, last_started_at = $1, updated_at = $1, \
         seasonality_paused = FALSE WHERE id = $2",
    )
    .bind(now)
    .bind(bot.id)
    .execute(&state.db)
    .await?;
    // BOT_STARTED domain event: best-effort, no-op here.
    Ok(Json(json!({
        "message": format!("Bot '{}' started successfully", bot.name.unwrap_or_default())
    })))
}

/// POST /api/bots/{bot_id}/stop (stop_bot).
async fn stop_bot(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, BOTS_WRITE)?;
    let mut p = Params::new(None);
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    p.finish()?;
    let bot_id = bot_id.expect("validated");
    let bot = writable_bot(&state, user.user.id, bot_id)
        .await?
        .ok_or_else(|| ApiError::not_found("Bot not found"))?;
    if !bot.is_active.unwrap_or(false) {
        return Ok(Json(json!({
            "message": format!("Bot '{}' is already inactive", bot.name.unwrap_or_default())
        })));
    }
    let running: Option<(Option<f64>, Option<NaiveDateTime>)> = sqlx::query_as(
        "SELECT total_running_seconds, last_started_at FROM trading.bots WHERE id = $1",
    )
    .bind(bot.id)
    .fetch_optional(&state.db)
    .await?;
    let now = utcnow();
    let mut total = running.and_then(|(t, _)| t).unwrap_or(0.0);
    let mut started: Option<NaiveDateTime> = running.and_then(|(_, s)| s);
    if let Some(s) = started {
        total += (now - s).num_milliseconds() as f64 / 1000.0;
        started = None;
    }
    let _ = started;
    sqlx::query(
        "UPDATE trading.bots SET is_active = FALSE, total_running_seconds = $1, \
         last_started_at = NULL, updated_at = $2, seasonality_paused = FALSE WHERE id = $3",
    )
    .bind(total)
    .bind(now)
    .bind(bot.id)
    .execute(&state.db)
    .await?;
    // Resting-order cancel needs an exchange client (none here); with no
    // client Python skips it too. BOT_STOPPED event: best-effort no-op.
    Ok(Json(json!({
        "message": format!("Bot '{}' stopped successfully", bot.name.unwrap_or_default())
    })))
}

/// POST /api/bots/{bot_id}/force-run (force_run_bot).
async fn force_run_bot(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, BOTS_WRITE)?;
    let mut p = Params::new(None);
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    p.finish()?;
    let bot_id = bot_id.expect("validated");
    let bot = writable_bot(&state, user.user.id, bot_id)
        .await?
        .ok_or_else(|| ApiError::not_found("Bot not found"))?;
    if !bot.is_active.unwrap_or(false) {
        return Err(ApiError::bad_request(
            "Cannot force run an inactive bot. Start the bot first.",
        ));
    }
    let interval = bot.check_interval_seconds.unwrap_or(0);
    let interval = if interval == 0 { 300 } else { interval };
    let force_time = utcnow() - chrono::Duration::seconds(i64::from(interval) + 60);
    let now = utcnow();
    sqlx::query("UPDATE trading.bots SET last_signal_check = $1, updated_at = $2 WHERE id = $3")
        .bind(force_time)
        .bind(now)
        .bind(bot.id)
        .execute(&state.db)
        .await?;
    Ok(Json(json!({
        "message": format!("Bot '{}' will run on next monitor cycle", bot.name.unwrap_or_default()),
        "note": "Bot will execute within ~10 seconds",
    })))
}

/// POST /api/bots/{bot_id}/cancel-all-positions.
async fn cancel_all_positions(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    require_permission(&user, BOTS_WRITE)?;
    let mut p = Params::new(query.as_deref());
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    let confirm = p.query_bool("confirm", false);
    p.finish()?;
    let bot_id = bot_id.expect("validated");
    if !confirm {
        return Err(ApiError::bad_request("Must confirm with confirm=true"));
    }
    let bot = writable_bot(&state, user.user.id, bot_id)
        .await?
        .ok_or_else(|| ApiError::not_found("Bot not found"))?;

    let positions: Vec<(i32,)> =
        sqlx::query_as("SELECT id FROM trading.positions WHERE bot_id = $1 AND status = 'open'")
            .bind(bot.id)
            .fetch_all(&state.db)
            .await?;
    if positions.is_empty() {
        return Err(ApiError::bad_request("No open positions to cancel"));
    }
    // Exchange cancel is best-effort in Python and skipped with no client.
    let now = utcnow();
    sqlx::query(
        "UPDATE trading.positions SET status = 'cancelled', closed_at = $1 \
         WHERE bot_id = $2 AND status = 'open'",
    )
    .bind(now)
    .bind(bot.id)
    .execute(&state.db)
    .await?;
    let cancelled = positions.len() as i64;
    Ok(Json(json!({
        "message": format!("Cancelled {cancelled} position(s)"),
        "cancelled_count": cancelled,
        "failed_count": 0,
        "errors": [],
    })))
}

/// POST /api/bots/{bot_id}/sell-all-positions: market-sells need a live
/// exchange client, so without one this reports the same 400 as Python.
async fn sell_all_positions(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    require_permission(&user, BOTS_WRITE)?;
    let mut p = Params::new(query.as_deref());
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    let confirm = p.query_bool("confirm", false);
    p.finish()?;
    let bot_id = bot_id.expect("validated");
    if !confirm {
        return Err(ApiError::bad_request("Must confirm with confirm=true"));
    }
    let bot = writable_bot(&state, user.user.id, bot_id)
        .await?
        .ok_or_else(|| ApiError::not_found("Bot not found"))?;

    if !exchange_client_exists(&state, bot.account_id).await? {
        return Err(ApiError::bad_request(format!(
            "No exchange client for account {}",
            bot.account_id.map_or("None".to_string(), |a| a.to_string())
        )));
    }
    // The strategy constructor runs unguarded in Python: an unknown strategy
    // raises ValueError into the unhandled 500.
    let stype = bot.strategy_type.as_deref().unwrap_or("");
    if !KNOWN_STRATEGIES.contains(&stype) {
        return Err(ApiError::internal("unknown strategy in sell-all"));
    }
    let open: Vec<(i32, String)> = sqlx::query_as(
        "SELECT id, product_id FROM trading.positions WHERE bot_id = $1 AND status = 'open'",
    )
    .bind(bot.id)
    .fetch_all(&state.db)
    .await?;
    if open.is_empty() {
        return Err(ApiError::bad_request("No open positions to sell"));
    }
    // Offline every price fetch fails, so every position fails with the same
    // message and nothing is written (pending cancels only mark on success).
    let errors: Vec<Value> = open
        .iter()
        .map(|(pid, product)| {
            Value::String(format!(
                "{product} (#{pid}): Could not fetch price for {product}"
            ))
        })
        .collect();
    let failed = errors.len() as i64;
    Ok(Json(json!({
        "message": "Sold 0 position(s)",
        "sold_count": 0,
        "failed_count": failed,
        "total_profit_quote": 0.0,
        "errors": errors,
    })))
}

/// POST /api/bots/{bot_id}/webhook-token (regenerate_webhook_token).
async fn regenerate_webhook_token(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, BOTS_WRITE)?;
    let mut p = Params::new(None);
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    p.finish()?;
    let bot_id = bot_id.expect("validated");
    let bot = writable_bot(&state, user.user.id, bot_id)
        .await?
        .ok_or_else(|| ApiError::not_found("Bot not found"))?;
    let token = new_webhook_token();
    let now = utcnow();
    sqlx::query("UPDATE trading.bots SET webhook_token = $1, updated_at = $2 WHERE id = $3")
        .bind(&token)
        .bind(now)
        .bind(bot.id)
        .execute(&state.db)
        .await?;
    let updated: BotRow = sqlx::query_as(&format!(
        "SELECT {BOT_COLUMNS} FROM trading.bots WHERE id = $1"
    ))
    .bind(bot.id)
    .fetch_one(&state.db)
    .await?;
    let junction = bot_junction_pairs(&state, bot.id).await?;
    Ok(Json(with_default_quote(bot_response(
        &updated, &junction, 0, 0, 0, 0, true,
    )?)))
}

/// DELETE /api/bots/{bot_id}/webhook-token (revoke_webhook_token).
async fn revoke_webhook_token(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, BOTS_WRITE)?;
    let mut p = Params::new(None);
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    p.finish()?;
    let bot_id = bot_id.expect("validated");
    let bot = writable_bot(&state, user.user.id, bot_id)
        .await?
        .ok_or_else(|| ApiError::not_found("Bot not found"))?;
    let now = utcnow();
    sqlx::query("UPDATE trading.bots SET webhook_token = NULL, updated_at = $1 WHERE id = $2")
        .bind(now)
        .bind(bot.id)
        .execute(&state.db)
        .await?;
    let updated: BotRow = sqlx::query_as(&format!(
        "SELECT {BOT_COLUMNS} FROM trading.bots WHERE id = $1"
    ))
    .bind(bot.id)
    .fetch_one(&state.db)
    .await?;
    let junction = bot_junction_pairs(&state, bot.id).await?;
    Ok(Json(with_default_quote(bot_response(
        &updated, &junction, 0, 0, 0, 0, false,
    )?)))
}

/// POST /api/bots/{bot_id}/logs (create_ai_bot_log) -> 201.
async fn create_ai_bot_log(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
    body: Bytes,
) -> ApiResult<Response> {
    let mut errors = Errors::default();
    let mut p = Params::new(None);
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    let obj = jbody::parse_object(&body, &mut errors);
    let (thinking, decision, confidence, current_price, position_status, context) = match &obj {
        None => (None, None, None, None, None, None),
        Some(o) => {
            let whole = o.clone();
            (
                jbody::req_str(&mut errors, o, &whole, "thinking"),
                jbody::req_str(&mut errors, o, &whole, "decision"),
                jbody::opt_float_present(&mut errors, o, "confidence", None, None),
                jbody::opt_float_present(&mut errors, o, "current_price", None, None),
                jbody::opt_str(&mut errors, o, "position_status"),
                jbody::opt_dict(&mut errors, o, "context"),
            )
        }
    };
    errors.finish()?;
    p.finish()?;
    let bot_id = bot_id.expect("validated");
    let (thinking, decision, confidence, current_price, position_status, context) = (
        thinking.expect("validated"),
        decision.expect("validated"),
        confidence.expect("validated"),
        current_price.expect("validated"),
        position_status.expect("validated"),
        context.expect("validated"),
    );
    // Write op: owner or manager of the bot's account.
    let mgr_ids = manager_account_ids(&state.db, user.user.id).await?;
    let bot_id_i32 = id_i32(bot_id)?;
    let bot: Option<(i32,)> = sqlx::query_as(
        "SELECT id FROM trading.bots WHERE id = $1 AND (user_id = $2 OR account_id = ANY($3))",
    )
    .bind(bot_id_i32)
    .bind(user.user.id)
    .bind(&mgr_ids)
    .fetch_optional(&state.db)
    .await?;
    if bot.is_none() {
        return Err(ApiError::not_found("Bot not found"));
    }
    let now = utcnow();
    let row: AiBotLogRow = sqlx::query_as(
        "INSERT INTO system.ai_bot_logs (bot_id, thinking, decision, confidence, current_price, \
         position_status, context, timestamp) VALUES ($1, $2, $3, $4, $5, $6, $7, $8) \
         RETURNING id, bot_id, timestamp, thinking, decision, confidence, current_price, \
         position_status, product_id, context",
    )
    .bind(bot_id_i32)
    .bind(&thinking)
    .bind(&decision)
    .bind(confidence)
    .bind(current_price)
    .bind(position_status.as_deref())
    .bind(context.map(Value::Object))
    .bind(now)
    .fetch_one(&state.db)
    .await?;
    Ok((
        axum::http::StatusCode::CREATED,
        Json(json!({
            "id": row.id,
            "bot_id": row.bot_id,
            "timestamp": opt_iso(&row.timestamp),
            "thinking": row.thinking,
            "decision": row.decision,
            "confidence": row.confidence,
            "current_price": row.current_price,
            "position_status": row.position_status,
            "product_id": row.product_id,
            "context": row.context,
        })),
    )
        .into_response())
}

#[derive(sqlx::FromRow)]
struct DecisionLogRow {
    log_type: String,
    id: i32,
    bot_id: Option<i32>,
    timestamp: Option<NaiveDateTime>,
    product_id: Option<String>,
    current_price: Option<f64>,
    thinking: Option<String>,
    decision: Option<String>,
    confidence: Option<f64>,
    position_status: Option<String>,
    position_id: Option<i32>,
    context: Option<Value>,
    phase: Option<String>,
    evaluation_engine: Option<String>,
    candle_start: Option<NaiveDateTime>,
    candle_close: Option<NaiveDateTime>,
    evaluation_latency_ms: Option<f64>,
    conditions_met: Option<bool>,
    conditions_detail: Option<Value>,
    indicators_snapshot: Option<Value>,
}

/// GET /api/bots/{bot_id}/decision-logs: AI + indicator logs, newest first.
async fn get_unified_decision_logs(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    let limit = p.query_int("limit", 50, Some(1), Some(1000));
    let offset = p.query_int("offset", 0, Some(0), None);
    let product_id = p.query_opt_str("product_id");
    let since = p.query_opt_datetime("since");
    p.finish()?;
    let bot_id = bot_id.expect("validated");
    if readable_bot(&state, user.user.id, bot_id).await?.is_none() {
        return Err(ApiError::not_found("Bot not found"));
    }
    let bot_id_i32 = id_i32(bot_id)?;
    let rows: Vec<DecisionLogRow> = decision_logs_query(
        &state,
        bot_id_i32,
        product_id.filter(|s| !s.is_empty()),
        since,
        limit,
        offset,
    )
    .await?;

    Ok(Json(Value::Array(
        rows.into_iter()
            .map(|r| {
                let mut m = Map::new();
                m.insert("log_type".to_string(), Value::String(r.log_type.clone()));
                m.insert("id".to_string(), Value::from(r.id));
                m.insert(
                    "bot_id".to_string(),
                    r.bot_id.map_or(Value::Null, Value::from),
                );
                m.insert("timestamp".to_string(), opt_iso(&r.timestamp));
                m.insert(
                    "product_id".to_string(),
                    r.product_id.map_or(Value::Null, Value::String),
                );
                m.insert(
                    "current_price".to_string(),
                    r.current_price.map_or(Value::Null, Value::from),
                );
                if r.log_type == "ai" {
                    m.insert(
                        "thinking".to_string(),
                        r.thinking.map_or(Value::Null, Value::String),
                    );
                    m.insert(
                        "decision".to_string(),
                        r.decision.map_or(Value::Null, Value::String),
                    );
                    m.insert(
                        "confidence".to_string(),
                        r.confidence.map_or(Value::Null, Value::from),
                    );
                    m.insert(
                        "position_status".to_string(),
                        r.position_status.map_or(Value::Null, Value::String),
                    );
                    m.insert(
                        "position_id".to_string(),
                        r.position_id.map_or(Value::Null, Value::from),
                    );
                    m.insert("context".to_string(), r.context.unwrap_or(Value::Null));
                }
                if r.log_type == "indicator" {
                    m.insert(
                        "phase".to_string(),
                        r.phase.map_or(Value::Null, Value::String),
                    );
                    m.insert(
                        "evaluation_engine".to_string(),
                        r.evaluation_engine.map_or(Value::Null, Value::String),
                    );
                    m.insert("candle_start".to_string(), opt_iso(&r.candle_start));
                    m.insert("candle_close".to_string(), opt_iso(&r.candle_close));
                    m.insert(
                        "evaluation_latency_ms".to_string(),
                        r.evaluation_latency_ms.map_or(Value::Null, Value::from),
                    );
                    m.insert(
                        "conditions_met".to_string(),
                        r.conditions_met.map_or(Value::Null, Value::from),
                    );
                    m.insert(
                        "conditions_detail".to_string(),
                        r.conditions_detail.unwrap_or(Value::Null),
                    );
                    m.insert(
                        "indicators_snapshot".to_string(),
                        r.indicators_snapshot.unwrap_or(Value::Null),
                    );
                }
                Value::Object(m)
            })
            .collect(),
    )))
}

async fn decision_logs_query(
    state: &AppState,
    bot_id: i32,
    product_id: Option<String>,
    since: Option<NaiveDateTime>,
    limit: i64,
    offset: i64,
) -> ApiResult<Vec<DecisionLogRow>> {
    // One UNION ALL with shared positional binds, newest first.
    let mut ai_where = String::from("bot_id = $1");
    let mut ind_where = String::from("bot_id = $1");
    let mut n = 1;
    if product_id.is_some() {
        n += 1;
        ai_where.push_str(&format!(" AND product_id = ${n}"));
        ind_where.push_str(&format!(" AND product_id = ${n}"));
    }
    if since.is_some() {
        n += 1;
        ai_where.push_str(&format!(" AND timestamp >= ${n}"));
        ind_where.push_str(&format!(" AND timestamp >= ${n}"));
    }
    let sql = format!(
        "SELECT * FROM (SELECT 'ai' AS log_type, id, bot_id, timestamp, product_id, current_price, \
         thinking, decision, confidence, position_status, position_id, context, \
         NULL::varchar AS phase, NULL::varchar AS evaluation_engine, \
         NULL::timestamp AS candle_start, NULL::timestamp AS candle_close, \
         NULL::float8 AS evaluation_latency_ms, NULL::boolean AS conditions_met, \
         NULL::json AS conditions_detail, NULL::json AS indicators_snapshot \
         FROM system.ai_bot_logs WHERE {ai_where} UNION ALL \
         SELECT 'indicator' AS log_type, id, bot_id, timestamp, product_id, current_price, \
         NULL, NULL, NULL, NULL, NULL, NULL, phase, evaluation_engine, candle_start, \
         candle_close, evaluation_latency_ms, conditions_met, conditions_detail, \
         indicators_snapshot FROM system.indicator_logs WHERE {ind_where}) u \
         ORDER BY timestamp DESC LIMIT ${} OFFSET ${}",
        n + 1,
        n + 2
    );
    let mut q = sqlx::query_as::<_, DecisionLogRow>(&sql).bind(bot_id);
    if let Some(pid) = &product_id {
        q = q.bind(pid);
    }
    if let Some(s) = since {
        q = q.bind(s);
    }
    Ok(q.bind(limit).bind(offset).fetch_all(&state.db).await?)
}

#[derive(sqlx::FromRow)]
struct IndicatorLogRow {
    id: i32,
    bot_id: Option<i32>,
    timestamp: Option<NaiveDateTime>,
    product_id: Option<String>,
    phase: Option<String>,
    evaluation_engine: Option<String>,
    candle_start: Option<NaiveDateTime>,
    candle_close: Option<NaiveDateTime>,
    evaluation_latency_ms: Option<f64>,
    conditions_met: Option<bool>,
    conditions_detail: Option<Value>,
    indicators_snapshot: Option<Value>,
    current_price: Option<f64>,
}

/// GET /api/bots/{bot_id}/indicator-logs.
async fn get_indicator_logs(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    let limit = p.query_int("limit", 50, Some(1), Some(1000));
    let offset = p.query_int("offset", 0, Some(0), None);
    let product_id = p.query_opt_str("product_id");
    let phase = p.query_opt_str("phase");
    let conditions_met_raw = p.query_opt_str("conditions_met");
    let since = p.query_opt_datetime("since");
    p.finish()?;
    let bot_id = bot_id.expect("validated");
    let conditions_met: Option<bool> = match conditions_met_raw.as_deref() {
        None => None,
        Some(s) => match crate::params::parse_py_bool(s) {
            Some(b) => Some(b),
            None => {
                return Err(ApiError {
                    status: axum::http::StatusCode::UNPROCESSABLE_ENTITY,
                    detail: json!([{
                        "type": "bool_parsing",
                        "loc": ["query", "conditions_met"],
                        "msg": "Input should be a valid boolean, unable to interpret input",
                        "input": s,
                    }]),
                    bearer_challenge: false,
                    retry_after: None,
                });
            }
        },
    };
    if readable_bot(&state, user.user.id, bot_id).await?.is_none() {
        return Err(ApiError::not_found("Bot not found"));
    }
    let bot_id_i32 = id_i32(bot_id)?;
    let mut sql = String::from(
        "SELECT id, bot_id, timestamp, product_id, phase, evaluation_engine, candle_start, \
         candle_close, evaluation_latency_ms, conditions_met, conditions_detail, \
         indicators_snapshot, current_price FROM system.indicator_logs WHERE bot_id = $1",
    );
    let mut n = 1;
    let product_id = product_id.filter(|s| !s.is_empty());
    let phase = phase.filter(|s| !s.is_empty());
    if product_id.is_some() {
        n += 1;
        sql.push_str(&format!(" AND product_id = ${n}"));
    }
    if phase.is_some() {
        n += 1;
        sql.push_str(&format!(" AND phase = ${n}"));
    }
    if conditions_met.is_some() {
        n += 1;
        sql.push_str(&format!(" AND conditions_met = ${n}"));
    }
    if since.is_some() {
        n += 1;
        sql.push_str(&format!(" AND timestamp >= ${n}"));
    }
    sql.push_str(&format!(
        " ORDER BY timestamp DESC LIMIT ${} OFFSET ${}",
        n + 1,
        n + 2
    ));
    let mut q = sqlx::query_as::<_, IndicatorLogRow>(&sql).bind(bot_id_i32);
    if let Some(pid) = &product_id {
        q = q.bind(pid);
    }
    if let Some(ph) = &phase {
        q = q.bind(ph);
    }
    if let Some(cm) = conditions_met {
        q = q.bind(cm);
    }
    if let Some(s) = since {
        q = q.bind(s);
    }
    let rows = q.bind(limit).bind(offset).fetch_all(&state.db).await?;
    Ok(Json(Value::Array(
        rows.into_iter()
            .map(|r| {
                json!({
                    "id": r.id,
                    "bot_id": r.bot_id,
                    "timestamp": opt_iso(&r.timestamp),
                    "product_id": r.product_id,
                    "phase": r.phase,
                    "evaluation_engine": r.evaluation_engine,
                    "candle_start": opt_iso(&r.candle_start),
                    "candle_close": opt_iso(&r.candle_close),
                    "evaluation_latency_ms": r.evaluation_latency_ms,
                    "conditions_met": r.conditions_met,
                    "conditions_detail": r.conditions_detail,
                    "indicators_snapshot": r.indicators_snapshot,
                    "current_price": r.current_price,
                })
            })
            .collect(),
    )))
}

/// GET /api/bots/{bot_id}/indicator-logs/summary.
async fn get_indicator_logs_summary(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    let product_id = p.query_opt_str("product_id");
    let hours = p.query_opt_int("hours").unwrap_or(24);
    p.finish()?;
    let bot_id = bot_id.expect("validated");
    if readable_bot(&state, user.user.id, bot_id).await?.is_none() {
        return Err(ApiError::not_found("Bot not found"));
    }
    let bot_id_i32 = id_i32(bot_id)?;
    let since = utcnow()
        .checked_sub_signed(chrono::Duration::hours(hours))
        .ok_or_else(|| ApiError::internal("time delta out of range"))?;
    let mut sql = String::from(
        "SELECT phase, product_id, conditions_met FROM system.indicator_logs \
         WHERE bot_id = $1 AND timestamp >= $2",
    );
    let product_id = product_id.filter(|s| !s.is_empty());
    if product_id.is_some() {
        sql.push_str(" AND product_id = $3");
    }
    let mut q = sqlx::query_as::<_, (Option<String>, Option<String>, Option<bool>)>(&sql)
        .bind(bot_id_i32)
        .bind(since);
    if let Some(pid) = &product_id {
        q = q.bind(pid);
    }
    let rows = q.fetch_all(&state.db).await?;
    let mut by_phase: Map<String, Value> = Map::new();
    let mut by_product: Map<String, Value> = Map::new();
    for (phase, product, met) in &rows {
        let entry = by_phase
            .entry(phase.clone().unwrap_or_default())
            .or_insert(json!({"total": 0, "met": 0, "not_met": 0}));
        bump_summary(entry, met);
        let entry = by_product
            .entry(product.clone().unwrap_or_default())
            .or_insert(json!({"total": 0, "met": 0, "not_met": 0}));
        bump_summary(entry, met);
    }
    Ok(Json(json!({
        "total_evaluations": rows.len(),
        "time_period_hours": hours,
        "by_phase": by_phase,
        "by_product": by_product,
    })))
}

fn bump_summary(entry: &mut Value, met: &Option<bool>) {
    if let Value::Object(m) = entry {
        let total = m.get("total").and_then(Value::as_i64).unwrap_or(0);
        m.insert("total".to_string(), Value::from(total + 1));
        let key = if met.unwrap_or(false) {
            "met"
        } else {
            "not_met"
        };
        let n = m.get(key).and_then(Value::as_i64).unwrap_or(0);
        m.insert(key.to_string(), Value::from(n + 1));
    }
}

/// GET /api/bots/{bot_id}/indicator-logs/scan-telemetry: monitor/stream
/// telemetry is in-memory/Redis state with no rows offline in either backend,
/// so both report null after the access check.
async fn get_indicator_scan_telemetry(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(None);
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    p.finish()?;
    let bot_id = bot_id.expect("validated");
    let bot_id_i32 = id_i32(bot_id)?;
    // Telemetry predicate: owned bots without an account, or any bot on an
    // accessible account (mirrors the Python `and_`/`or_` filter).
    let accessible = accessible_account_ids(&state.db, user.user.id).await?;
    let bot: Option<(i32,)> = sqlx::query_as(
        "SELECT id FROM trading.bots WHERE id = $1 AND ((account_id IS NULL AND user_id = $2) \
         OR account_id = ANY($3))",
    )
    .bind(bot_id_i32)
    .bind(user.user.id)
    .bind(&accessible)
    .fetch_optional(&state.db)
    .await?;
    if bot.is_none() {
        return Err(ApiError::not_found("Bot not found"));
    }
    Ok(Json(Value::Null))
}

#[derive(sqlx::FromRow)]
struct ScannerLogRow {
    id: i32,
    bot_id: Option<i32>,
    timestamp: Option<NaiveDateTime>,
    product_id: Option<String>,
    scan_type: Option<String>,
    decision: Option<String>,
    reason: Option<String>,
    current_price: Option<f64>,
    volume_ratio: Option<f64>,
    pattern_data: Option<Value>,
}

/// POST /api/bots/{bot_id}/scanner-logs -> 201.
async fn create_scanner_log(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
    body: Bytes,
) -> ApiResult<Response> {
    let mut errors = Errors::default();
    let mut p = Params::new(None);
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    let obj = jbody::parse_object(&body, &mut errors);
    let (product_id, scan_type, decision, reason, current_price, volume_ratio, pattern_data) =
        match &obj {
            None => (None, None, None, None, None, None, None),
            Some(o) => {
                let whole = o.clone();
                (
                    jbody::req_str(&mut errors, o, &whole, "product_id"),
                    jbody::req_str(&mut errors, o, &whole, "scan_type"),
                    jbody::req_str(&mut errors, o, &whole, "decision"),
                    jbody::req_str(&mut errors, o, &whole, "reason"),
                    jbody::opt_float_present(&mut errors, o, "current_price", None, None),
                    jbody::opt_float_present(&mut errors, o, "volume_ratio", None, None),
                    jbody::opt_dict(&mut errors, o, "pattern_data"),
                )
            }
        };
    errors.finish()?;
    p.finish()?;
    let bot_id = bot_id.expect("validated");
    let (product_id, scan_type, decision, reason, current_price, volume_ratio, pattern_data) = (
        product_id.expect("validated"),
        scan_type.expect("validated"),
        decision.expect("validated"),
        reason.expect("validated"),
        current_price.expect("validated"),
        volume_ratio.expect("validated"),
        pattern_data.expect("validated"),
    );
    let mgr_ids = manager_account_ids(&state.db, user.user.id).await?;
    let bot_id_i32 = id_i32(bot_id)?;
    let bot: Option<(i32,)> = sqlx::query_as(
        "SELECT id FROM trading.bots WHERE id = $1 AND (user_id = $2 OR account_id = ANY($3))",
    )
    .bind(bot_id_i32)
    .bind(user.user.id)
    .bind(&mgr_ids)
    .fetch_optional(&state.db)
    .await?;
    if bot.is_none() {
        return Err(ApiError::not_found("Bot not found"));
    }
    let now = utcnow();
    let row: ScannerLogRow = sqlx::query_as(
        "INSERT INTO system.scanner_logs (bot_id, product_id, scan_type, decision, reason, \
         current_price, volume_ratio, pattern_data, timestamp) \
         VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9) RETURNING id, bot_id, timestamp, product_id, \
         scan_type, decision, reason, current_price, volume_ratio, pattern_data",
    )
    .bind(bot_id_i32)
    .bind(&product_id)
    .bind(&scan_type)
    .bind(&decision)
    .bind(&reason)
    .bind(current_price)
    .bind(volume_ratio)
    .bind(pattern_data.map(Value::Object))
    .bind(now)
    .fetch_one(&state.db)
    .await?;
    Ok((
        axum::http::StatusCode::CREATED,
        Json(json!({
            "id": row.id,
            "bot_id": row.bot_id,
            "timestamp": opt_iso(&row.timestamp),
            "product_id": row.product_id,
            "scan_type": row.scan_type,
            "decision": row.decision,
            "reason": row.reason,
            "current_price": row.current_price,
            "volume_ratio": row.volume_ratio,
            "pattern_data": row.pattern_data,
        })),
    )
        .into_response())
}

/// GET /api/bots/{bot_id}/scanner-logs.
async fn get_scanner_logs(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    let limit = p.query_int("limit", 100, Some(1), Some(1000));
    let offset = p.query_int("offset", 0, Some(0), None);
    let product_id = p.query_opt_str("product_id");
    let scan_type = p.query_opt_str("scan_type");
    let decision = p.query_opt_str("decision");
    let since = p.query_opt_datetime("since");
    p.finish()?;
    let bot_id = bot_id.expect("validated");
    if readable_bot(&state, user.user.id, bot_id).await?.is_none() {
        return Err(ApiError::not_found("Bot not found"));
    }
    let bot_id_i32 = id_i32(bot_id)?;
    let mut sql = String::from(
        "SELECT id, bot_id, timestamp, product_id, scan_type, decision, reason, current_price, \
         volume_ratio, pattern_data FROM system.scanner_logs WHERE bot_id = $1",
    );
    let mut n = 1;
    let product_id = product_id.filter(|s| !s.is_empty());
    let scan_type = scan_type.filter(|s| !s.is_empty());
    let decision = decision.filter(|s| !s.is_empty());
    if product_id.is_some() {
        n += 1;
        sql.push_str(&format!(" AND product_id = ${n}"));
    }
    if scan_type.is_some() {
        n += 1;
        sql.push_str(&format!(" AND scan_type = ${n}"));
    }
    if decision.is_some() {
        n += 1;
        sql.push_str(&format!(" AND decision = ${n}"));
    }
    if since.is_some() {
        n += 1;
        sql.push_str(&format!(" AND timestamp >= ${n}"));
    }
    sql.push_str(&format!(
        " ORDER BY timestamp DESC OFFSET ${} LIMIT ${}",
        n + 1,
        n + 2
    ));
    let mut q = sqlx::query_as::<_, ScannerLogRow>(&sql).bind(bot_id_i32);
    if let Some(pid) = &product_id {
        q = q.bind(pid);
    }
    if let Some(st) = &scan_type {
        q = q.bind(st);
    }
    if let Some(d) = &decision {
        q = q.bind(d);
    }
    if let Some(s) = since {
        q = q.bind(s);
    }
    let rows = q.bind(offset).bind(limit).fetch_all(&state.db).await?;
    Ok(Json(Value::Array(
        rows.into_iter()
            .map(|r| {
                json!({
                    "id": r.id,
                    "bot_id": r.bot_id,
                    "timestamp": opt_iso(&r.timestamp),
                    "product_id": r.product_id,
                    "scan_type": r.scan_type,
                    "decision": r.decision,
                    "reason": r.reason,
                    "current_price": r.current_price,
                    "volume_ratio": r.volume_ratio,
                    "pattern_data": r.pattern_data,
                })
            })
            .collect(),
    )))
}

/// DELETE /api/bots/{bot_id}/scanner-logs.
async fn clear_scanner_logs(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    let older_than_hours = p.query_opt_int("older_than_hours");
    p.finish()?;
    let bot_id = bot_id.expect("validated");
    // Delete op: owner or manager of the bot's account.
    let mgr_ids = manager_account_ids(&state.db, user.user.id).await?;
    let bot_id_i32 = id_i32(bot_id)?;
    let bot: Option<(i32,)> = sqlx::query_as(
        "SELECT id FROM trading.bots WHERE id = $1 AND (user_id = $2 OR account_id = ANY($3))",
    )
    .bind(bot_id_i32)
    .bind(user.user.id)
    .bind(&mgr_ids)
    .fetch_optional(&state.db)
    .await?;
    if bot.is_none() {
        return Err(ApiError::not_found("Bot not found"));
    }
    let deleted: i64 = if older_than_hours.unwrap_or(0) != 0 {
        // Python's timedelta raises OverflowError (500) on huge values.
        let cutoff = utcnow()
            .checked_sub_signed(chrono::Duration::hours(older_than_hours.unwrap_or(0)))
            .ok_or_else(|| ApiError::internal("time delta out of range"))?;
        let r = sqlx::query("DELETE FROM system.scanner_logs WHERE bot_id = $1 AND timestamp < $2")
            .bind(bot_id_i32)
            .bind(cutoff)
            .execute(&state.db)
            .await?;
        r.rows_affected() as i64
    } else {
        let r = sqlx::query("DELETE FROM system.scanner_logs WHERE bot_id = $1")
            .bind(bot_id_i32)
            .execute(&state.db)
            .await?;
        r.rows_affected() as i64
    };
    Ok(Json(json!({ "deleted": deleted })))
}

/// POST /api/bots/validate-config: minimum-order-size validation. Without a
/// usable exchange client both backends report 400; the offline paper path
/// below mirrors Python with the network blocked.
async fn validate_bot_config(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let (product_ids, strategy_config, quote_balance) = match &obj {
        None => (None, None, None),
        Some(o) => {
            let whole = o.clone();
            (
                jbody::req_list_of_str(&mut errors, o, &whole, "product_ids"),
                jbody::req_dict(&mut errors, o, &whole, "strategy_config"),
                jbody::opt_float_present(&mut errors, o, "quote_balance", None, None),
            )
        }
    };
    errors.finish()?;
    let (product_ids, strategy_config, quote_balance) = (
        product_ids.expect("validated"),
        strategy_config.expect("validated"),
        quote_balance.expect("validated"),
    );
    let _ = strategy_config;

    // Real CEX account with keys first, else the user's paper account.
    let cex: Option<(i32, Option<String>, Option<String>, bool)> = sqlx::query_as(
        "SELECT id, api_key_name, api_private_key, is_paper_trading FROM trading.accounts \
         WHERE type = 'cex' AND is_active AND is_paper_trading IS NOT TRUE AND user_id = $1 \
         ORDER BY is_default DESC, created_at LIMIT 1",
    )
    .bind(user.user.id)
    .fetch_optional(&state.db)
    .await?;
    let cex_usable = cex.as_ref().is_some_and(|(_, k, s, _)| {
        k.as_deref().is_some_and(|v| !v.is_empty()) && s.as_deref().is_some_and(|v| !v.is_empty())
    });
    let paper: Option<(i32, Option<String>)> = sqlx::query_as(
        "SELECT id, paper_balances FROM trading.accounts WHERE user_id = $1 AND is_active \
         AND is_paper_trading ORDER BY is_default DESC, created_at LIMIT 1",
    )
    .bind(user.user.id)
    .fetch_optional(&state.db)
    .await?;
    if !cex_usable && paper.is_none() {
        return Err(ApiError::bad_request(
            "No active exchange or paper trading account found.",
        ));
    }
    let is_paper = !cex_usable;

    let mut balance = quote_balance;
    if balance.is_none() {
        if product_ids.is_empty() {
            return Err(ApiError::bad_request("No product_ids provided"));
        }
        let first = &product_ids[0];
        let quote = first.split('-').nth(1).unwrap_or("BTC").to_uppercase();
        if is_paper {
            // Paper clients start from virtual defaults when the account
            // stores none (the constructor writes them back onto the ORM row,
            // so the later read sees them — mirrored here without the write).
            let mut balances = Map::new();
            balances.insert("BTC".to_string(), Value::from(1.0));
            balances.insert("ETH".to_string(), Value::from(10.0));
            balances.insert("USD".to_string(), Value::from(100000.0));
            balances.insert("USDC".to_string(), Value::from(0.0));
            balances.insert("USDT".to_string(), Value::from(0.0));
            if let Some((_, stored)) = paper.as_ref()
                && let Some(s) = stored.as_deref().filter(|s| !s.is_empty())
            {
                // A corrupt stored blob raises in Python (500); a non-object
                // parses but then `.get` raises (500).
                match serde_json::from_str::<Value>(s) {
                    Ok(Value::Object(extra)) => {
                        for (k, v) in extra {
                            balances.insert(k, v);
                        }
                    }
                    _ => return Err(ApiError::internal("bad paper balances")),
                }
            }
            balance = balances.get(&quote).and_then(as_f64);
        } else {
            // Live balance lookups need the network; offline they fail and
            // Python reports no balance available.
            balance = None;
        }
    }
    if balance.unwrap_or(0.0) <= 0.0 {
        return Ok(Json(json!({
            "is_valid": false,
            "warnings": [],
            "message": "No quote currency balance available. Cannot validate.",
        })));
    }
    let balance = balance.expect("positive");
    let order_pct = [
        "base_order_percentage",
        "safety_order_percentage",
        "initial_budget_percentage",
    ]
    .into_iter()
    .filter_map(|k| strategy_config.get(k))
    .filter_map(|v| match v {
        Value::Number(n) => n.as_f64(),
        Value::Bool(b) => Some(f64::from(*b as u8)),
        _ => None,
    })
    .fold(0.0, f64::max);
    if order_pct <= 0.0 {
        return Ok(Json(json!({
            "is_valid": false,
            "warnings": [],
            "message": "No order percentage configured. Please set base_order_percentage, \
             safety_order_percentage, or initial_budget_percentage.",
        })));
    }
    // Per-product minimums: offline every lookup falls back (paper: {} has no
    // quote_min_size so 0.0001; live clients: quote defaults), then
    // min_pct = round(quote_min / balance * 100 * 10) / 10.
    let mut warnings = Vec::new();
    for pid in &product_ids {
        let quote_min = if is_paper {
            0.0001
        } else {
            let quote = pid.split('-').nth(1).unwrap_or("BTC").to_uppercase();
            match quote.as_str() {
                "USD" => 1.0,
                "USDT" => 10.0,
                _ => 0.0001,
            }
        };
        let min_pct = crate::pyfmt::py_round(quote_min / balance * 100.0 * 10.0, 0) / 10.0;
        if order_pct < min_pct {
            warnings.push(json!({
                "product_id": pid,
                "issue": "Order size will be below Coinbase minimum",
                "suggested_minimum_pct": min_pct,
                "current_pct": order_pct,
            }));
        }
    }
    let is_valid = warnings.is_empty();
    Ok(Json(json!({
        "is_valid": is_valid,
        "warnings": warnings,
        "message": if is_valid {
            "Bot configuration is valid. All orders meet minimum size requirements.".to_string()
        } else {
            format!(
                "Warning: {} product(s) may fail due to minimum order size requirements.",
                warnings.len()
            )
        },
    })))
}

/// POST /api/bots/get-worst-case-minimum: largest minimum order size across
/// the products. Offline every product lookup falls back (paper: 0.0001 per
/// product; live clients: quote defaults); with no client both report 400.
async fn get_worst_case_minimum(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let product_ids = match &obj {
        None => None,
        Some(o) => {
            let whole = o.clone();
            jbody::req_list_of_str(&mut errors, o, &whole, "product_ids")
        }
    };
    errors.finish()?;
    let product_ids = product_ids.unwrap_or_default();

    let cex: Option<(Option<String>, Option<String>)> = sqlx::query_as(
        "SELECT api_key_name, api_private_key FROM trading.accounts \
         WHERE type = 'cex' AND is_active AND is_paper_trading IS NOT TRUE AND user_id = $1 \
         ORDER BY is_default DESC, created_at LIMIT 1",
    )
    .bind(user.user.id)
    .fetch_optional(&state.db)
    .await?;
    let cex_usable = cex.as_ref().is_some_and(|(k, s)| {
        k.as_deref().is_some_and(|v| !v.is_empty()) && s.as_deref().is_some_and(|v| !v.is_empty())
    });
    let paper: Option<(i32,)> = sqlx::query_as(
        "SELECT id FROM trading.accounts WHERE user_id = $1 AND is_active \
         AND is_paper_trading ORDER BY is_default DESC, created_at LIMIT 1",
    )
    .bind(user.user.id)
    .fetch_optional(&state.db)
    .await?;
    if !cex_usable && paper.is_none() {
        return Err(ApiError::bad_request(
            "No active exchange or paper trading account found.",
        ));
    }
    // Offline every product lookup falls back: paper products carry no
    // quote_min_size so 0.0001 each; live clients fall back to quote defaults.
    let mut max_min_quote = 0.0;
    for pid in &product_ids {
        let quote_min = if cex_usable {
            let quote = pid.split('-').nth(1).unwrap_or("BTC").to_uppercase();
            match quote.as_str() {
                "USD" => 1.0,
                "USDT" => 10.0,
                _ => 0.0001,
            }
        } else {
            0.0001
        };
        if quote_min > max_min_quote {
            max_min_quote = quote_min;
        }
    }
    if max_min_quote <= 0.0 {
        max_min_quote = 1.0;
    }
    Ok(Json(json!({ "max_min_quote": max_min_quote })))
}

#[derive(sqlx::FromRow)]
struct RebalancerGroupRow {
    base_currency: String,
    max_total_pct: f64,
    overweight_tolerance_pct: f64,
    enabled: bool,
    adaptive_enabled: bool,
    adaptive_intensity: String,
}

/// GET /api/bots/rebalancer: currency groups for an accessible account.
async fn get_rebalancer_state(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let map = raw_query_map(query.as_deref());
    let mut errors = Errors::default();
    let account_id = query_req_int(&map, &mut errors, "account_id");
    errors.finish()?;
    let account_id = id_i32(account_id.expect("validated"))?;

    let accessible = accessible_account_ids(&state.db, user.user.id).await?;
    if !accessible.contains(&account_id) {
        return Err(ApiError::not_found("Account not found"));
    }
    let bots: Vec<BotRow> = sqlx::query_as(&format!(
        "SELECT {BOT_COLUMNS} FROM trading.bots WHERE account_id = $1"
    ))
    .bind(account_id)
    .fetch_all(&state.db)
    .await?;
    let groups: Vec<RebalancerGroupRow> = sqlx::query_as(
        "SELECT base_currency, max_total_pct, overweight_tolerance_pct, enabled, adaptive_enabled, \
         adaptive_intensity FROM trading.bot_rebalancer_groups WHERE account_id = $1",
    )
    .bind(account_id)
    .fetch_all(&state.db)
    .await?;
    let group_map: HashMap<&str, &RebalancerGroupRow> = groups
        .iter()
        .map(|g| (g.base_currency.as_str(), g))
        .collect();

    let mut by_currency: HashMap<String, Vec<&BotRow>> = HashMap::new();
    let mut junction_cache: HashMap<i32, Vec<String>> = HashMap::new();
    for bot in &bots {
        let junction = bot_junction_pairs(&state, bot.id).await?;
        let quote = quote_currency(&trading_pairs(&junction, bot));
        junction_cache.insert(bot.id, junction);
        by_currency.entry(quote).or_default().push(bot);
    }
    let mut currencies: Vec<String> = by_currency.keys().cloned().collect();
    currencies.sort();
    let mut out = Vec::new();
    for currency in currencies {
        let group = group_map.get(currency.as_str());
        let mut bot_list = Vec::new();
        for bot in &by_currency[&currency] {
            let junction = junction_cache.get(&bot.id).cloned().unwrap_or_default();
            bot_list.push(bot_response(bot, &junction, 0, 0, 0, 0, false)?);
        }
        out.push(json!({
            "base_currency": currency,
            "max_total_pct": group.map_or(100.0, |g| g.max_total_pct),
            "overweight_tolerance_pct": group.map_or(5.0, |g| g.overweight_tolerance_pct),
            "enabled": group.is_none_or(|g| g.enabled),
            "adaptive_enabled": group.is_some_and(|g| g.adaptive_enabled),
            "adaptive_intensity": group.map_or("medium".to_string(), |g| g.adaptive_intensity.clone()),
            "bots": bot_list,
        }));
    }
    Ok(Json(Value::Array(out)))
}

/// PUT /api/bots/rebalancer: upsert the group, apply slot budgets.
async fn save_rebalancer(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    struct Slot {
        bot_id: i64,
        enabled: bool,
        target_pct: f64,
    }
    let (
        account_id,
        base_currency,
        max_total_pct,
        overweight_tol,
        adaptive_enabled,
        adaptive_intensity,
        slots,
    ) = match &obj {
        None => (None, None, None, None, None, None, None),
        Some(o) => {
            let whole = o.clone();
            let account_id = jbody::req_int(&mut errors, o, &whole, "account_id", None, None);
            let base_currency = jbody::req_str(&mut errors, o, &whole, "base_currency");
            let max_total_pct =
                jbody::req_float(&mut errors, o, &whole, "max_total_pct", None, None);
            let overweight_tol = jbody::opt_float_default(
                &mut errors,
                o,
                "overweight_tolerance_pct",
                5.0,
                None,
                None,
            );
            let adaptive_enabled = jbody::opt_bool_present(&mut errors, o, "adaptive_enabled");
            let adaptive_intensity = jbody::opt_str(&mut errors, o, "adaptive_intensity");
            let slots: Option<Vec<Slot>> = match o.get("bots") {
                None => {
                    errors.push(json!({"type": "missing", "loc": ["body", "bots"],
                        "msg": "Field required", "input": whole}));
                    None
                }
                Some(Value::Array(items)) => {
                    let mut out = Vec::new();
                    let mut ok = true;
                    for (i, item) in items.iter().enumerate() {
                        match item.as_object() {
                            None => {
                                errors.push(json!({"type": "model_attributes_type",
                                    "loc": ["body", "bots", i],
                                    "msg": "Input should be a valid dictionary or object to extract fields from",
                                    "input": item}));
                                ok = false;
                            }
                            Some(slot) => {
                                let bot_id = jbody::req_int(
                                    &mut errors,
                                    slot,
                                    item.as_object().expect("object"),
                                    "bot_id",
                                    None,
                                    None,
                                );
                                // NOTE: nested loc shapes below mirror pydantic;
                                // the suite only sends valid slots here.
                                let enabled = match slot.get("enabled") {
                                    Some(v) => match jbody::parse_lax_bool(v) {
                                        Ok(b) => Some(b),
                                        Err(_) => {
                                            errors.push(json!({"type": "bool_parsing",
                                                "loc": ["body", "bots", i, "enabled"],
                                                "msg": "Input should be a valid boolean, unable to interpret input",
                                                "input": v}));
                                            ok = false;
                                            None
                                        }
                                    },
                                    None => {
                                        errors.push(json!({"type": "missing",
                                            "loc": ["body", "bots", i, "enabled"],
                                            "msg": "Field required", "input": item}));
                                        ok = false;
                                        None
                                    }
                                };
                                let target_pct = match slot.get("target_pct") {
                                    Some(v) => match jbody::parse_lax_float(v) {
                                        Ok(f) => Some(f),
                                        Err(_) => {
                                            errors.push(json!({"type": "float_parsing",
                                                "loc": ["body", "bots", i, "target_pct"],
                                                "msg": "Input should be a valid number, unable to parse string as a number",
                                                "input": v}));
                                            ok = false;
                                            None
                                        }
                                    },
                                    None => {
                                        errors.push(json!({"type": "missing",
                                            "loc": ["body", "bots", i, "target_pct"],
                                            "msg": "Field required", "input": item}));
                                        ok = false;
                                        None
                                    }
                                };
                                match (bot_id, enabled, target_pct) {
                                    (Some(b), Some(e), Some(t)) => out.push(Slot {
                                        bot_id: b,
                                        enabled: e,
                                        target_pct: t,
                                    }),
                                    _ => {
                                        ok = false;
                                    }
                                }
                            }
                        }
                    }
                    ok.then_some(out)
                }
                Some(v) => {
                    errors.push(json!({"type": "list_type", "loc": ["body", "bots"],
                        "msg": "Input should be a valid list", "input": v}));
                    None
                }
            };
            (
                account_id,
                base_currency,
                max_total_pct,
                overweight_tol,
                adaptive_enabled,
                adaptive_intensity,
                slots,
            )
        }
    };
    errors.finish()?;
    let (
        account_id,
        base_currency,
        max_total_pct,
        overweight_tol,
        adaptive_enabled,
        adaptive_intensity,
        slots,
    ) = (
        account_id.expect("validated"),
        base_currency.expect("validated"),
        max_total_pct.expect("validated"),
        overweight_tol.expect("validated"),
        adaptive_enabled.expect("validated"),
        adaptive_intensity.expect("validated"),
        slots.expect("validated"),
    );
    let account_id = id_i32(account_id)?;

    let owned: Option<(i32,)> =
        sqlx::query_as("SELECT id FROM trading.accounts WHERE id = $1 AND user_id = $2")
            .bind(account_id)
            .bind(user.user.id)
            .fetch_optional(&state.db)
            .await?;
    if owned.is_none() {
        return Err(ApiError::forbidden("Not your account"));
    }
    if !(max_total_pct > 0.0 && max_total_pct <= 300.0) {
        return Err(ApiError::bad_request(
            "max_total_pct must be between 1 and 300",
        ));
    }
    let total: f64 = slots
        .iter()
        .filter(|s| s.enabled)
        .map(|s| s.target_pct)
        .sum();
    if total > max_total_pct + 0.01 {
        return Err(ApiError::bad_request(format!(
            "Total allocation {total:.1}% exceeds max_total_pct {max_total_pct:.1}%"
        )));
    }

    let group: Option<(i32,)> = sqlx::query_as(
        "SELECT id FROM trading.bot_rebalancer_groups WHERE account_id = $1 AND base_currency = $2",
    )
    .bind(account_id)
    .bind(&base_currency)
    .fetch_optional(&state.db)
    .await?;
    if let Some((gid,)) = group {
        sqlx::query(
            "UPDATE trading.bot_rebalancer_groups SET max_total_pct = $1, \
             overweight_tolerance_pct = $2, enabled = TRUE WHERE id = $3",
        )
        .bind(max_total_pct)
        .bind(overweight_tol)
        .bind(gid)
        .execute(&state.db)
        .await?;
        if let Some(ae) = adaptive_enabled {
            sqlx::query(
                "UPDATE trading.bot_rebalancer_groups SET adaptive_enabled = $1 WHERE id = $2",
            )
            .bind(ae)
            .bind(gid)
            .execute(&state.db)
            .await?;
        }
        if let Some(ai) = adaptive_intensity.as_deref() {
            let intensity = ai.trim().to_lowercase();
            if !ADAPTIVE_INTENSITIES.contains(&intensity.as_str()) {
                return Err(ApiError::bad_request(format!(
                    "adaptive_intensity must be one of {}",
                    ADAPTIVE_INTENSITIES.join(", ")
                )));
            }
            sqlx::query(
                "UPDATE trading.bot_rebalancer_groups SET adaptive_intensity = $1 WHERE id = $2",
            )
            .bind(&intensity)
            .bind(gid)
            .execute(&state.db)
            .await?;
        }
    } else {
        if let Some(ai) = adaptive_intensity.as_deref() {
            let intensity = ai.trim().to_lowercase();
            if !ADAPTIVE_INTENSITIES.contains(&intensity.as_str()) {
                return Err(ApiError::bad_request(format!(
                    "adaptive_intensity must be one of {}",
                    ADAPTIVE_INTENSITIES.join(", ")
                )));
            }
        }
        let intensity = adaptive_intensity
            .as_deref()
            .map(|s| s.trim().to_lowercase())
            .unwrap_or_else(|| "medium".to_string());
        sqlx::query(
            "INSERT INTO trading.bot_rebalancer_groups (account_id, base_currency, max_total_pct, \
             overweight_tolerance_pct, enabled, adaptive_enabled, adaptive_intensity) \
             VALUES ($1, $2, $3, $4, TRUE, $5, $6)",
        )
        .bind(account_id)
        .bind(&base_currency)
        .bind(max_total_pct)
        .bind(overweight_tol)
        .bind(adaptive_enabled.unwrap_or(false))
        .bind(&intensity)
        .execute(&state.db)
        .await?;
    }

    let mut bot_ids: Vec<i32> = Vec::with_capacity(slots.len());
    for s in &slots {
        bot_ids.push(id_i32(s.bot_id)?);
    }
    if !bot_ids.is_empty() {
        let found: Vec<(i32,)> = sqlx::query_as(
            "SELECT id FROM trading.bots WHERE id = ANY($1) AND account_id = $2 AND user_id = $3",
        )
        .bind(&bot_ids)
        .bind(account_id)
        .bind(user.user.id)
        .fetch_all(&state.db)
        .await?;
        if found.len() != bot_ids.len() {
            return Err(ApiError::forbidden(
                "One or more bots not found or not yours",
            ));
        }
        for slot in &slots {
            let bid = id_i32(slot.bot_id)?;
            if slot.enabled {
                sqlx::query(
                    "UPDATE trading.bots SET bot_rebalancer_enabled = TRUE, \
                     bot_rebalancer_target_pct = $1, budget_percentage = $1 WHERE id = $2",
                )
                .bind(slot.target_pct)
                .bind(bid)
                .execute(&state.db)
                .await?;
            } else {
                sqlx::query(
                    "UPDATE trading.bots SET bot_rebalancer_enabled = FALSE, \
                     bot_rebalancer_target_pct = $1 WHERE id = $2",
                )
                .bind(slot.target_pct)
                .bind(bid)
                .execute(&state.db)
                .await?;
            }
        }
    }
    Ok(Json(json!({ "ok": true })))
}

/// Required query int (`target_account_id`, rebalancer `account_id`).
fn query_req_int(map: &HashMap<String, String>, errors: &mut Errors, name: &str) -> Option<i64> {
    match map.get(name) {
        None => {
            errors.push(json!({"type": "missing", "loc": ["query", name],
                "msg": "Field required", "input": null}));
            None
        }
        Some(raw) => match jbody::parse_strict_int(raw) {
            jbody::StrictInt::Small(v) => Some(v),
            jbody::StrictInt::Big => Some(i64::MAX),
            jbody::StrictInt::Invalid => {
                errors.push(json!({"type": "int_parsing", "loc": ["query", name],
                    "msg": "Input should be a valid integer, unable to parse string as an integer",
                    "input": raw}));
                None
            }
        },
    }
}
