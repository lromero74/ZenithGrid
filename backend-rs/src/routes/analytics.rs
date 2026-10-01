//! Port of the analytics batch: `app/routers/strategies_router.py`
//! (GET /api/strategies/, GET /api/strategies/{strategy_id}) and the
//! signals/trades feeds in `app/routers/system_router.py` (GET /api/signals,
//! GET /api/trades).
//!
//! Fidelity notes (checked against the Python sources):
//! - The strategy catalog is a generated snapshot of
//!   `StrategyRegistry.list_strategies()` serialized exactly the way
//!   `strategies_router` builds `StrategyResponse` (same keys, same order).
//!   Regenerate with the repo-root command below after any strategy change;
//!   the parity suite compares the Rust snapshot against the live Python
//!   registry, so drift fails loudly instead of shipping stale data.
//!   Regenerate with: `PYTHONPATH=backend <venv>/bin/python /tmp/gen_strat.py`
//!   (see the script in git history for the exact field mapping), then copy
//!   `/tmp/strategies.json` over `strategy_definitions.json`.
//! - Unknown strategy ids 404 with `{"detail": "Not found"}` (the router's
//!   `except ValueError` branch); the lookup is case-sensitive like the
//!   Python dict lookup.
//! - GET /api/signals scopes to the caller's accessible accounts
//!   (owned or shared, via `accessible_account_ids`), then to positions in
//!   those accounts — mirroring `system_router.get_signals`, including the
//!   empty-scope case (ANY('{}') matches nothing, like `Position.id < 0`).
//!   Ordering is `timestamp DESC` with `limit` in 1..=1000 (default 100).
//! - The rest of the batch stays python-side (ledger PYTHON_ONLY):
//!   backtesting needs live exchange candles, performance reads in-process
//!   aggregates, and seasonality needs live Fear & Greed / CoinGecko data.

use std::sync::LazyLock;

use axum::extract::{Path, RawQuery, State};
use axum::http::StatusCode;
use axum::routing::get;
use axum::{Json, Router};
use chrono::NaiveDateTime;
use serde_json::{Value, json};

use crate::AppState;
use crate::access::accessible_account_ids;
use crate::auth::CurrentUser;
use crate::error::{ApiError, ApiResult};
use crate::params::Params;
use crate::pyfmt::py_title;
use crate::pytime::{isoformat, opt_iso};

/// Generated snapshot of `StrategyRegistry.list_strategies()` (see module docs).
static STRATEGIES: LazyLock<Vec<Value>> =
    LazyLock::new(
        || match serde_json::from_str(include_str!("strategy_definitions.json")) {
            Ok(Value::Array(a)) => a,
            _ => panic!("bundled strategy definitions corrupt"),
        },
    );

pub fn router() -> Router<AppState> {
    Router::new()
        .route("/api/strategies/", get(list_strategies))
        .route("/api/strategies/{strategy_id}", get(get_strategy))
        .route("/api/signals", get(list_signals))
        .route("/api/trades", get(list_trades))
}

/// GET /api/strategies/ — every registered strategy definition.
async fn list_strategies(_user: CurrentUser) -> Json<Value> {
    Json(Value::Array(STRATEGIES.clone()))
}

/// GET /api/strategies/{strategy_id} — one definition, 404 when unknown.
async fn get_strategy(
    _user: CurrentUser,
    Path(strategy_id): Path<String>,
) -> ApiResult<Json<Value>> {
    STRATEGIES
        .iter()
        .find(|s| s.get("id").and_then(Value::as_str) == Some(strategy_id.as_str()))
        .cloned()
        .map(Json)
        .ok_or_else(|| ApiError::new(StatusCode::NOT_FOUND, "Not found"))
}

#[derive(sqlx::FromRow)]
struct SignalRow {
    id: i32,
    timestamp: NaiveDateTime,
    signal_type: String,
    // Inner-query scoping guarantees a positioned row; a NULL here would
    // decode-error to a 500, matching Python's response-model validation.
    macd_value: f64,
    macd_signal: f64,
    macd_histogram: f64,
    price: f64,
    action_taken: Option<String>,
    reason: Option<String>,
}

fn signal_json(r: &SignalRow) -> Value {
    json!({
        "id": r.id,
        "timestamp": isoformat(&r.timestamp),
        "signal_type": r.signal_type,
        "macd_value": r.macd_value,
        "macd_signal": r.macd_signal,
        "macd_histogram": r.macd_histogram,
        "price": r.price,
        "action_taken": r.action_taken,
        "reason": r.reason,
    })
}

/// GET /api/signals — recent signals on the caller's accessible accounts.
async fn list_signals(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let limit = p.query_int("limit", 100, Some(1), Some(1000));
    p.finish()?;

    let acc_ids = accessible_account_ids(&state.db, user.user.id).await?;
    let rows: Vec<SignalRow> = sqlx::query_as(
        "SELECT s.id, s.\"timestamp\", s.signal_type, s.macd_value, s.macd_signal, \
         s.macd_histogram, s.price, s.action_taken, s.reason \
         FROM trading.signals s WHERE s.position_id IN ( \
           SELECT p.id FROM trading.positions p WHERE p.account_id = ANY($1)) \
         ORDER BY s.\"timestamp\" DESC LIMIT $2",
    )
    .bind(acc_ids)
    .bind(limit)
    .fetch_all(&state.db)
    .await?;
    Ok(Json(Value::Array(rows.iter().map(signal_json).collect())))
}

/// `TradeResponse` row (`schemas/position.py`, served by
/// `system_router.get_trades`): same columns the per-position trades route
/// reads, so both serialize a row identically.
#[derive(sqlx::FromRow)]
struct TradeRow {
    id: i32,
    position_id: i32,
    timestamp: Option<NaiveDateTime>,
    side: Option<String>,
    quote_amount: Option<f64>,
    base_amount: Option<f64>,
    price: Option<f64>,
    trade_type: Option<String>,
    order_id: Option<String>,
    dca_levels: Option<i32>,
    trigger_reason: Option<String>,
}

fn required<T>(v: Option<T>, what: &str) -> ApiResult<T> {
    v.ok_or_else(|| ApiError::internal(format!("TradeResponse validation: {what} is None")))
}

/// `TradeResponse.trade_type_display` (`schemas/position.py`).
fn trade_type_display(side: &str, trade_type: &str) -> String {
    if side.to_uppercase() == "SELL" {
        if trade_type == "dust" {
            return "Dust Close".to_string();
        }
        if trade_type.to_lowercase().contains("limit") {
            return "Take Profit (Limit)".to_string();
        }
        return "Take Profit".to_string();
    }
    if trade_type == "initial" {
        return "Base Order".to_string();
    }
    if trade_type == "dca" {
        return "Safety Order".to_string();
    }
    if let Some(num) = trade_type.strip_prefix("safety_order_") {
        return format!("Safety Order {num}");
    }
    py_title(&trade_type.replace('_', " "))
}

fn trade_json(t: TradeRow) -> ApiResult<Value> {
    let side = required(t.side, "side")?;
    let trade_type = required(t.trade_type, "trade_type")?;
    let display = trade_type_display(&side, &trade_type);
    Ok(json!({
        "id": t.id,
        "position_id": t.position_id,
        "timestamp": opt_iso(&t.timestamp),
        "side": side,
        "quote_amount": required(t.quote_amount, "quote_amount")?,
        "base_amount": required(t.base_amount, "base_amount")?,
        "price": required(t.price, "price")?,
        "trade_type": trade_type,
        "order_id": t.order_id,
        "dca_levels": required(t.dca_levels, "dca_levels")?,
        "trigger_reason": t.trigger_reason,
        "trade_type_display": display,
    }))
}

/// GET /api/trades — recent trades on the caller's accessible accounts
/// (owned or shared, via `accessible_account_ids`), then to positions in
/// those accounts — mirroring `system_router.get_trades`, including the
/// empty-scope case (ANY('{}') matches nothing, like `Position.id < 0`).
/// Ordering is `timestamp DESC` with `limit` in 1..=1000 (default 100).
async fn list_trades(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let limit = p.query_int("limit", 100, Some(1), Some(1000));
    p.finish()?;

    let acc_ids = accessible_account_ids(&state.db, user.user.id).await?;
    let rows: Vec<TradeRow> = sqlx::query_as(
        "SELECT t.id, t.position_id, t.timestamp, t.side, t.quote_amount, t.base_amount, t.price, \
         t.trade_type, t.order_id, t.dca_levels, t.trigger_reason \
         FROM trading.trades t WHERE t.position_id IN ( \
           SELECT p.id FROM trading.positions p WHERE p.account_id = ANY($1)) \
         ORDER BY t.timestamp DESC LIMIT $2",
    )
    .bind(acc_ids)
    .bind(limit)
    .fetch_all(&state.db)
    .await?;
    let mut out = Vec::with_capacity(rows.len());
    for t in rows {
        out.push(trade_json(t)?);
    }
    Ok(Json(Value::Array(out)))
}
