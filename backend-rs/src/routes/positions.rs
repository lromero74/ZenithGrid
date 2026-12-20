//! Port of app/position_routers/ (query, actions, limit orders, manual ops,
//! panic sell). Exchange-backed values degrade exactly like Python with no
//! client: this port never touches the network, so any point that needs a
//! live exchange returns the same None-client 503 Python returns (or the
//! generic 500 on paths only reachable with a client).

use std::cmp::Ordering;
use std::collections::{HashMap, HashSet};
use std::sync::{Mutex, OnceLock};
use std::time::Duration;

use axum::body::Bytes;
use axum::extract::{Path, RawQuery, State};
use axum::http::{HeaderMap, HeaderValue, StatusCode, header};
use axum::response::{IntoResponse, Response};
use axum::routing::{get, patch, post, put};
use axum::{Json, Router};
use chrono::{Datelike, Months, NaiveDate, NaiveDateTime};
use serde_json::{Map, Value, json};

use crate::AppState;
use crate::access::wealth_account_ids;
use crate::access::{accessible_account_ids, exchange_client_exists, manager_account_ids};
use crate::auth::{CurrentUser, require_permission};
use crate::blacklist::{BlacklistRow, category_from_reason, normalize_exchange, resolve};
use crate::engine::pnl::{
    DEFAULT_TAKER_FEE_RATE, fee_adjusted_tp_floor, position_exit_fee_rate, resolve_take_profit_mode,
};
use crate::engine::sizing::compute_resize_budget;
use crate::error::{ApiError, ApiResult};
use crate::jbody::{self, Errors};
use crate::params::PyInt;
use crate::params::{Params, form_urlencoded_pairs, parse_py_datetime, parse_py_int};
use crate::portfolio_cache;
use crate::pyfmt::{py_repr_float, py_round, py_str, py_title, trade_type_display};
use crate::pytime::{isoformat, opt_iso, utcnow};
use crate::stream::checkpoint::{CandleCheckpointStore, Namespace};
use crate::stream::models::ClosedCandle;

pub const POSITIONS_WRITE: &str = "positions:write";

/// GET /api/positions/blacklisted/by-account ->
/// `position_blacklisted_router.get_blacklisted_positions_by_account`: ids of
/// the account's open non-short positions whose effective blacklist row (for
/// the account OWNER, account exchange) is a true blacklist. Strictly scoped
/// by `positions.account_id`.
async fn get_blacklisted_by_account(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let account_id = p.query_req_int("account_id");
    p.finish()?;
    let account_id = i32::try_from(account_id.expect("validated"))
        .map_err(|_| ApiError::not_found("Account not found"))?;
    let accessible = accessible_account_ids(&state.db, user.user.id).await?;
    if !accessible.contains(&account_id) {
        return Err(ApiError::not_found("Account not found"));
    }
    let account: (Option<i32>, Option<String>) =
        sqlx::query_as("SELECT user_id, exchange FROM trading.accounts WHERE id = $1")
            .bind(account_id)
            .fetch_optional(&state.db)
            .await?
            .ok_or_else(|| ApiError::not_found("Account not found"))?;
    let rows: Vec<(i32, Option<String>)> = sqlx::query_as(
        "SELECT id, product_id FROM trading.positions \
         WHERE account_id = $1 AND status = 'open' AND direction <> 'short' ORDER BY id",
    )
    .bind(account_id)
    .fetch_all(&state.db)
    .await?;
    let base = |pid: &Option<String>| {
        pid.as_deref()
            .unwrap_or_default()
            .split('-')
            .next()
            .unwrap_or_default()
            .to_uppercase()
    };
    if rows.is_empty() {
        return Ok(Json(json!({"position_ids": []})));
    }
    let symbols: Vec<String> = rows
        .iter()
        .map(|(_, pid)| base(pid))
        .collect::<HashSet<_>>()
        .into_iter()
        .collect();
    let blacklist_rows: Vec<BlacklistRow> = sqlx::query_as(
        "SELECT id, user_id, symbol, reason, exchange FROM trading.blacklisted_coins \
         WHERE symbol = ANY($1) AND (user_id IS NULL OR user_id = $2)",
    )
    .bind(&symbols)
    .bind(account.0)
    .fetch_all(&state.db)
    .await?;
    let exchange = normalize_exchange(account.1.as_deref());
    let resolved = resolve(&blacklist_rows, &exchange);
    let ids: Vec<i32> = rows
        .iter()
        .filter(|(_, pid)| {
            resolved
                .get(base(pid).as_str())
                .is_some_and(|r| category_from_reason(r.reason.as_deref()) == "BLACKLISTED")
        })
        .map(|(id, _)| *id)
        .collect();
    Ok(Json(json!({"position_ids": ids})))
}

/// One trades row: (timestamp, side, quote_amount, base_amount, trade_type).
type ExitProgressTrade = (
    Option<NaiveDateTime>,
    Option<String>,
    Option<f64>,
    Option<f64>,
    Option<String>,
);

/// One ladder pending_orders row:
/// (limit_price, base_amount, filled_base_amount, status, created_at, id).
type LadderRow = (
    f64,
    Option<f64>,
    Option<f64>,
    Option<String>,
    NaiveDateTime,
    i32,
);

/// GET /api/positions/exit-progress/by-account ->
/// `position_exit_progress_router.get_positions_exit_progress`: sale-in-progress
/// per open position of one account ({position_id: ExitProgress}).
/// Positions with partial_sell chunks since the last buy plus any resting
/// limit ladder (its steps ride in `ladder_steps`); positions without
/// progress are omitted. Scoped strictly by account_id (never user_id).
async fn get_exit_progress_by_account(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let account_id = p.query_req_int("account_id");
    p.finish()?;
    let account_id = i32::try_from(account_id.expect("validated"))
        .map_err(|_| ApiError::not_found("Account not found"))?;
    let accessible = accessible_account_ids(&state.db, user.user.id).await?;
    if !accessible.contains(&account_id) {
        return Err(ApiError::not_found("Account not found"));
    }
    let positions: Vec<(i32, Option<f64>)> = sqlx::query_as(
        "SELECT id, total_base_acquired FROM trading.positions \
         WHERE account_id = $1 AND status = 'open'",
    )
    .bind(account_id)
    .fetch_all(&state.db)
    .await?;
    let mut out = Map::new();
    for (pid, total_base) in positions {
        let remaining = total_base.unwrap_or(0.0);
        let trades: Vec<ExitProgressTrade> = sqlx::query_as(
            "SELECT timestamp, side, quote_amount, base_amount, trade_type \
             FROM trading.trades WHERE position_id = $1 ORDER BY timestamp",
        )
        .bind(pid)
        .fetch_all(&state.db)
        .await?;
        let mut progress = progress_from_trades(&trades, remaining)?;
        let steps = ladder_steps(&state, pid).await?;
        if progress.is_none() && !steps.is_empty() {
            // Ladder resting, nothing sold yet: still a sale in progress.
            let placed_at = steps[0]["created_at"].as_str().unwrap_or_default();
            progress = Some(json!({
                "sold_base": 0.0,
                "chunks": 0,
                "avg_price": 0.0,
                "remaining_base": remaining,
                "started_at": placed_at,
                "last_chunk_at": placed_at,
                "is_dust_remainder": false,
            }));
        }
        let Some(mut body) = progress else { continue };
        body["ladder_steps"] = Value::Array(steps);
        out.insert(pid.to_string(), body);
    }
    Ok(Json(Value::Object(out)))
}

/// Latest ladder generation for a position, hidden when every step was
/// abandoned (all cancelled with zero fills); sorted by price. Mirrors
/// `trading_engine.ladder_exit.get_ladder_steps`.
async fn ladder_steps(state: &AppState, position_id: i32) -> ApiResult<Vec<Value>> {
    let rows: Vec<LadderRow> = sqlx::query_as(
        "SELECT limit_price, base_amount, filled_base_amount, status, created_at, id \
         FROM trading.pending_orders WHERE position_id = $1 AND trade_type LIKE 'ladder_step%' \
         ORDER BY created_at DESC, id DESC",
    )
    .bind(position_id)
    .fetch_all(&state.db)
    .await?;
    Ok(render_ladder_steps(&rows))
}

/// Pure sale-in-progress math over timestamp-ordered trades. Mirrors
/// `get_exit_progress` with `min_base=None` (is_dust_remainder False).
/// (timestamp, side, quote_amount, base_amount, trade_type).
fn progress_from_trades(trades: &[ExitProgressTrade], remaining: f64) -> ApiResult<Option<Value>> {
    let mut last_buy: Option<NaiveDateTime> = None;
    for (ts, side, _, _, _) in trades {
        if side.as_deref() == Some("buy") {
            let t = ts.ok_or_else(|| ApiError::internal("null trade timestamp"))?;
            if last_buy.is_none_or(|b| t > b) {
                last_buy = Some(t);
            }
        }
    }
    let mut sold = 0.0;
    let mut quote = 0.0;
    let mut chunks = 0;
    let mut started_at: Option<NaiveDateTime> = None;
    let mut last_chunk_at: Option<NaiveDateTime> = None;
    for (ts, _, q, b, tt) in trades {
        if tt.as_deref() != Some("partial_sell") {
            continue;
        }
        if last_buy.is_some_and(|lb| ts.is_none_or(|t| t <= lb)) {
            continue;
        }
        sold += b.unwrap_or(0.0);
        quote += q.unwrap_or(0.0);
        chunks += 1;
        if let Some(t) = ts {
            if started_at.is_none() {
                started_at = Some(*t);
            }
            last_chunk_at = Some(*t);
        }
    }
    if chunks == 0 {
        return Ok(None);
    }
    // A counted chunk without a timestamp fails validation in Python (500).
    let started_at = started_at.ok_or_else(|| ApiError::internal("null chunk timestamp"))?;
    let last_chunk_at = last_chunk_at.ok_or_else(|| ApiError::internal("null chunk timestamp"))?;
    Ok(Some(json!({
        "sold_base": sold,
        "chunks": chunks,
        "avg_price": if sold > 0.0 { quote / sold } else { 0.0 },
        "remaining_base": remaining,
        "started_at": isoformat(&started_at),
        "last_chunk_at": isoformat(&last_chunk_at),
        "is_dust_remainder": false,
    })))
}

/// Pure ladder shaping: latest generation only, abandoned generations hidden,
/// sorted by price. Input rows are (price, base, filled, status, created_at, id).
fn render_ladder_steps(rows: &[LadderRow]) -> Vec<Value> {
    if rows.is_empty() {
        return vec![];
    }
    let latest = rows[0].4;
    let mut batch: Vec<Value> = rows
        .iter()
        .filter(|r| r.4 == latest)
        .map(|(price, base, filled, status, _, _)| {
            let st = match status.as_deref() {
                Some("filled") => "filled",
                Some(s)
                    if ["canceled", "cancelled", "expired", "failed", "orphaned"].contains(&s) =>
                {
                    "cancelled"
                }
                _ => "placed",
            };
            // NOTE: no created_at — LadderStep has no such field and
            // pydantic v2 drops it on validation.
            json!({
                "price": price,
                "base_size": base.unwrap_or(0.0),
                "filled_base": filled.unwrap_or(0.0),
                "status": st,
            })
        })
        .collect();
    if batch
        .iter()
        .all(|s| s["status"] == "cancelled" && s["filled_base"].as_f64().unwrap_or(-1.0) == 0.0)
    {
        return vec![];
    }
    batch.sort_by(|a, b| {
        a["price"]
            .as_f64()
            .unwrap_or(0.0)
            .partial_cmp(&b["price"].as_f64().unwrap_or(0.0))
            .unwrap_or(Ordering::Equal)
    });
    batch
}

pub fn router() -> Router<AppState> {
    Router::new()
        .route("/api/positions/", get(get_positions))
        .route(
            "/api/positions/exit-progress/by-account",
            get(get_exit_progress_by_account),
        )
        .route("/api/positions/ai-opinions", get(get_ai_opinions))
        .route(
            "/api/positions/blacklisted/by-account",
            get(get_blacklisted_by_account),
        )
        .route("/api/positions/completed/stats", get(get_completed_stats))
        .route("/api/positions/page-summary", get(get_page_summary))
        .route(
            "/api/positions/soft-block-config",
            put(set_soft_block_config_endpoint),
        )
        .route("/api/positions/panic-sell", post(panic_sell))
        .route(
            "/api/positions/panic-sell-send-mfa",
            post(panic_sell_send_mfa),
        )
        .route(
            "/api/positions/panic-sell-status/{task_id}",
            get(get_panic_sell_status),
        )
        .route("/api/positions/pnl-timeseries", get(get_pnl_timeseries))
        .route("/api/positions/realized-pnl", get(get_realized_pnl))
        .route(
            "/api/positions/resize-all-budgets",
            post(resize_all_budgets),
        )
        .route("/api/positions/{position_id}", get(get_position))
        .route("/api/positions/{position_id}/add-funds", post(add_funds))
        .route("/api/positions/{position_id}/ai-logs", get(get_ai_logs))
        .route(
            "/api/positions/{position_id}/ai-opinion",
            get(get_ai_opinion),
        )
        .route("/api/positions/{position_id}/cancel", post(cancel_position))
        .route(
            "/api/positions/{position_id}/cancel-limit-close",
            post(cancel_limit_close),
        )
        .route(
            "/api/positions/{position_id}/execution-mode",
            post(set_execution_mode),
        )
        .route(
            "/api/positions/{position_id}/force-close",
            post(force_close),
        )
        .route(
            "/api/positions/{position_id}/limit-close",
            post(limit_close),
        )
        .route("/api/positions/{position_id}/notes", patch(update_notes))
        .route(
            "/api/positions/{position_id}/resize-budget",
            post(resize_budget),
        )
        .route(
            "/api/positions/{position_id}/settings",
            patch(update_settings),
        )
        .route(
            "/api/positions/{position_id}/slippage-check",
            get(slippage_check),
        )
        .route("/api/positions/{position_id}/ticker", get(get_ticker))
        .route("/api/positions/{position_id}/trades", get(get_trades))
        .route(
            "/api/positions/{position_id}/update-limit-close",
            post(update_limit_close),
        )
}

fn id_i32(raw: i64) -> ApiResult<i32> {
    i32::try_from(raw).map_err(|_| ApiError::internal("integer out of range"))
}

/// PUT /api/positions/soft-block-config ->
/// `position_query_router.set_soft_block_config_endpoint`: upsert the
/// account's soft-block config (owner or manager member, no extra
/// permission). Like the ORM, `updated_at` moves only when a value actually
/// changes; a no-op write leaves the row untouched.
async fn set_soft_block_config_endpoint(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let account_id = p.query_req_int("account_id");
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let (enabled, n) = match &obj {
        None => (None, None),
        Some(o) => (
            jbody::opt_bool_present(&mut errors, o, "enabled"),
            jbody::opt_int_present(&mut errors, o, "n", None, None),
        ),
    };
    errors.finish()?;
    p.finish()?;
    let (account_id, enabled, n) = (
        account_id.expect("validated"),
        enabled.expect("validated"),
        n.expect("validated"),
    );
    let enabled = enabled.unwrap_or(false);
    let n = n.unwrap_or(0);
    let account_id = id_i32(account_id)?;
    // Order matters: Python checks manager scope (403) BEFORE the n<0
    // validation (422), so unauthorized callers never learn validation
    // behavior. A 422-first order would also leak into the auth path.
    let writable = manager_account_ids(&state.db, user.user.id).await?;
    if !writable.contains(&account_id) {
        return Err(ApiError::forbidden("Not authorized for this account"));
    }
    if n < 0 {
        return Err(ApiError::new(
            StatusCode::UNPROCESSABLE_ENTITY,
            "n must be >= 0",
        ));
    }
    // The column is INT4: out-of-range counts fail like any other overflow.
    let n = i32::try_from(n).map_err(|_| ApiError::internal("integer out of range"))?;
    let row: Option<(bool, i32)> =
        sqlx::query_as("SELECT enabled, n FROM trading.soft_block_config WHERE account_id = $1")
            .bind(account_id)
            .fetch_optional(&state.db)
            .await?;
    match row {
        None => {
            sqlx::query(
                "INSERT INTO trading.soft_block_config (account_id, enabled, n, updated_at) \
                 VALUES ($1, $2, $3, (now() AT TIME ZONE 'utc'))",
            )
            .bind(account_id)
            .bind(enabled)
            .bind(n)
            .execute(&state.db)
            .await?;
        }
        Some((cur_enabled, cur_n)) if cur_enabled != enabled || cur_n != n => {
            sqlx::query(
                "UPDATE trading.soft_block_config SET enabled = $1, n = $2, \
                 updated_at = (now() AT TIME ZONE 'utc') WHERE account_id = $3",
            )
            .bind(enabled)
            .bind(n)
            .bind(account_id)
            .execute(&state.db)
            .await?;
        }
        Some(_) => {}
    }
    Ok(Json(json!({
        "account_id": account_id,
        "enabled": enabled,
        "n": n,
    })))
}

/// Writable position (owned + manager membership), or 404.
async fn writable_position(
    state: &AppState,
    user_id: i32,
    position_id: i64,
) -> ApiResult<PositionRow> {
    let ids = manager_account_ids(&state.db, user_id).await?;
    if ids.is_empty() {
        return Err(ApiError::not_found("Position not found"));
    }
    let pid = id_i32(position_id)?;
    let row: Option<PositionRow> = sqlx::query_as(&format!(
        "SELECT {} FROM trading.positions p WHERE p.id = $1 AND p.account_id = ANY($2)",
        POSITION_COLUMNS
    ))
    .bind(pid)
    .bind(&ids)
    .fetch_optional(&state.db)
    .await?;
    row.ok_or_else(|| ApiError::not_found("Position not found"))
}

/// Readable position (any accessible account), or 404.
async fn readable_position(
    state: &AppState,
    user_id: i32,
    position_id: i64,
) -> ApiResult<PositionRow> {
    let ids = accessible_account_ids(&state.db, user_id).await?;
    if ids.is_empty() {
        return Err(ApiError::not_found("Position not found"));
    }
    let pid = id_i32(position_id)?;
    let row: Option<PositionRow> = sqlx::query_as(&format!(
        "SELECT {} FROM trading.positions p WHERE p.id = $1 AND p.account_id = ANY($2)",
        POSITION_COLUMNS
    ))
    .bind(pid)
    .bind(&ids)
    .fetch_optional(&state.db)
    .await?;
    row.ok_or_else(|| ApiError::not_found("Position not found"))
}

const POSITION_COLUMNS: &str = "p.id, p.bot_id, p.account_id, p.user_attempt_number, p.user_deal_number, \
     p.product_id, p.status, p.opened_at, p.closed_at, p.direction, p.strategy_config_snapshot, \
     p.initial_quote_balance, p.max_quote_allowed, p.total_quote_spent, p.total_base_acquired, \
     p.average_buy_price, p.short_average_sell_price, p.short_total_sold_base, p.short_total_sold_quote, \
     p.sell_price, p.total_quote_received, p.profit_quote, p.profit_percentage, \
     p.entry_fees_quote, p.exit_fees_quote, p.btc_usd_price_at_open, p.btc_usd_price_at_close, \
     p.profit_usd, p.last_error_message, p.last_error_timestamp, p.notes, p.exit_reason, p.exit_source, \
     p.exit_trigger_reason, p.exit_process_role, p.exit_hostname, p.exit_order_id, p.closing_via_limit, p.tp_condition_armed, \
     p.limit_close_order_id, p.execution_override, p.safety_order_plan::json AS safety_order_plan, \
     (SELECT count(t.id) FROM trading.trades t WHERE t.position_id = p.id) AS trade_count, \
     (SELECT coalesce(sum(t.dca_levels), 0) FROM trading.trades t \
        WHERE t.position_id = p.id AND t.trade_type = 'dca') AS safety_orders_deployed, \
     (SELECT t.price FROM trading.trades t WHERE t.position_id = p.id AND t.side = 'buy' \
        ORDER BY t.timestamp ASC, t.id ASC LIMIT 1) AS first_buy_price, \
     (SELECT t.price FROM trading.trades t WHERE t.position_id = p.id AND t.side = 'buy' \
        ORDER BY t.timestamp DESC, t.id DESC LIMIT 1) AS last_buy_price, \
     (SELECT t.quote_amount FROM trading.trades t WHERE t.position_id = p.id AND t.side = 'buy' \
        ORDER BY t.timestamp ASC, t.id ASC LIMIT 1) AS first_buy_quote_amount, \
     (SELECT count(po.id) FROM trading.pending_orders po WHERE po.position_id = p.id \
        AND po.status IN ('pending', 'partially_filled')) AS pending_order_count";

const LIST_SAFE_STRATEGY_CONFIG_KEYS: [&str; 13] = [
    "take_profit_percentage",
    "take_profit_percent",
    "min_profit_percentage",
    "price_deviation",
    "safety_order_step_scale",
    "max_safety_orders",
    "grace_safety_orders",
    "dca_target_reference",
    "base_order_size",
    "trailing_take_profit",
    "trailing_tp_deviation",
    "stop_loss_enabled",
    "stop_loss_percentage",
];

#[derive(sqlx::FromRow)]
struct PositionRow {
    id: i32,
    bot_id: Option<i32>,
    account_id: Option<i32>,
    user_attempt_number: Option<i32>,
    user_deal_number: Option<i32>,
    product_id: Option<String>,
    status: Option<String>,
    opened_at: Option<NaiveDateTime>,
    closed_at: Option<NaiveDateTime>,
    direction: Option<String>,
    strategy_config_snapshot: Option<Value>,
    initial_quote_balance: Option<f64>,
    max_quote_allowed: Option<f64>,
    total_quote_spent: Option<f64>,
    total_base_acquired: Option<f64>,
    average_buy_price: Option<f64>,
    short_average_sell_price: Option<f64>,
    short_total_sold_base: Option<f64>,
    short_total_sold_quote: Option<f64>,
    sell_price: Option<f64>,
    total_quote_received: Option<f64>,
    profit_quote: Option<f64>,
    profit_percentage: Option<f64>,
    entry_fees_quote: f64,
    exit_fees_quote: f64,
    btc_usd_price_at_open: Option<f64>,
    btc_usd_price_at_close: Option<f64>,
    profit_usd: Option<f64>,
    last_error_message: Option<String>,
    last_error_timestamp: Option<NaiveDateTime>,
    notes: Option<String>,
    exit_reason: Option<String>,
    exit_source: Option<String>,
    exit_trigger_reason: Option<String>,
    exit_process_role: Option<String>,
    exit_hostname: Option<String>,
    exit_order_id: Option<String>,
    closing_via_limit: Option<bool>,
    tp_condition_armed: Option<bool>,
    limit_close_order_id: Option<String>,
    execution_override: Option<String>,
    safety_order_plan: Option<Value>,
    // enrichment subqueries
    trade_count: i64,
    safety_orders_deployed: Option<i64>,
    first_buy_price: Option<f64>,
    last_buy_price: Option<f64>,
    first_buy_quote_amount: Option<f64>,
    pending_order_count: i64,
}

#[derive(sqlx::FromRow, Clone)]
struct PendingOrderRow {
    position_id: i32,
    order_id: String,
    side: String,
    limit_price: f64,
    base_amount: Option<f64>,
    trade_type: String,
    status: String,
    filled_base_amount: Option<f64>,
    remaining_base_amount: Option<f64>,
    is_post_only: Option<bool>,
}

const PENDING_COLUMNS: &str = "position_id, order_id, side, limit_price, base_amount, trade_type, status, \
     filled_base_amount, remaining_base_amount, is_post_only";

fn required<T>(v: Option<T>, what: &str) -> ApiResult<T> {
    v.ok_or_else(|| ApiError::internal(format!("PositionResponse validation: {what} is None")))
}

/// PendingOrderSummary.from_pending
fn pending_summary(po: &PendingOrderRow) -> Value {
    let tt = po.trade_type.to_lowercase();
    let order_kind = if tt == "limit_close" || tt == "sell" {
        "Exit".to_string()
    } else if tt == "initial" {
        "Entry".to_string()
    } else if tt.starts_with("safety_order_") {
        format!("Safety #{}", tt.rsplit('_').next().unwrap_or_default())
    } else if tt == "dca" || tt == "safety" {
        "Safety".to_string()
    } else {
        let raw = if po.trade_type.is_empty() {
            "order"
        } else {
            &po.trade_type
        };
        py_title(&raw.replace('_', " "))
    };
    let side = po.side.to_uppercase();
    let filled = po.filled_base_amount.unwrap_or(0.0);
    let remaining = po
        .remaining_base_amount
        .unwrap_or_else(|| po.base_amount.unwrap_or(0.0) - filled)
        .max(0.0);
    let total = filled + remaining;
    let fill_pct = if total > 0.0 {
        filled / total * 100.0
    } else {
        0.0
    };
    json!({
        "order_kind": order_kind,
        "side": side,
        "resting_side": if side == "BUY" { "bid" } else { "ask" },
        "status": if po.status.is_empty() { "pending" } else { &po.status },
        "is_post_only": po.is_post_only.unwrap_or(false),
        "limit_price": po.limit_price,
        "filled_base": filled,
        "remaining_base": remaining,
        "fill_pct": py_round(fill_pct, 2),
    })
}

/// Port of position_atr.DEFAULT_TIMEFRAME (same default as candle_requirements).
const ATR_DEFAULT_TIMEFRAME: &str = "FIVE_MINUTE";
/// Port of safety_order_spacing.ATR_PERIOD.
const ATR_PERIOD: usize = 14;
/// Port of position_atr.ATR_HISTORY_CAPACITY.
const ATR_HISTORY_CAPACITY: usize = 100;
/// Port of position_atr.ATR_LOAD_TIMEOUT_SECONDS: a stalled Redis must not
/// stall the positions list.
const ATR_LOAD_TIMEOUT: Duration = Duration::from_millis(500);

/// Port of position_routers.helpers.live_strategy_config: the config the
/// engine reads for a deal (the bot's live config, else the snapshot).
fn live_config<'a>(
    snapshot: Option<&'a Value>,
    bot_config: Option<&'a Value>,
) -> Option<&'a Value> {
    bot_config
        .filter(|v| crate::engine::pyconfig::truthy(v))
        .or_else(|| snapshot.filter(|v| crate::engine::pyconfig::truthy(v)))
}

/// Port of position_atr.atr_timeframe: the bot's own candle timeframe.
/// Python's `or` falls back on any falsy value; truthy scalars stringify
/// into the history key exactly like its f-string does.
fn atr_timeframe(config: Option<&Value>) -> String {
    match config
        .and_then(Value::as_object)
        .and_then(|m| m.get("timeframe"))
    {
        Some(Value::String(s)) if !s.is_empty() => s.clone(),
        Some(Value::Number(n)) if !n.as_f64().is_some_and(|f| f == 0.0) => n.to_string(),
        Some(Value::Bool(true)) => "True".to_string(),
        _ => ATR_DEFAULT_TIMEFRAME.to_string(),
    }
}

/// JSON number (or numeric string, like Python float()) or None.
fn json_float(v: &Value) -> Option<f64> {
    match v {
        Value::Number(n) => n.as_f64(),
        Value::Bool(b) => Some(f64::from(*b as u8)),
        Value::String(s) => s.trim().parse::<f64>().ok(),
        _ => None,
    }
}

/// Port of pnl_service.tp_min_profit_price: price at which the take-profit
/// gate's net-of-fees floor clears (long only; None = not computable).
fn tp_min_profit_price(
    direction: Option<&str>,
    spent: f64,
    base: f64,
    entry_fee: f64,
    target_pct: Option<f64>,
) -> Option<f64> {
    if direction != Some("long") || target_pct.is_none() {
        return None;
    }
    if !matches!(spent.partial_cmp(&0.0), Some(Ordering::Greater))
        || !matches!(base.partial_cmp(&0.0), Some(Ordering::Greater))
    {
        return None;
    }
    // tp_min_profit_price returns None for shorts before any fee math, so the
    // short-side fallback denominator never observes here (0.0).
    let fee_rate = position_exit_fee_rate(spent, 0.0, entry_fee, DEFAULT_TAKER_FEE_RATE);
    if !(0.0..1.0).contains(&fee_rate) {
        return None;
    }
    let floor_pct = fee_adjusted_tp_floor(fee_rate, target_pct.unwrap_or_default());
    Some(spent * (1.0 + floor_pct / 100.0) / base)
}

/// Port of position_routers.helpers.compute_tp_min_profit_price: net-of-fees
/// take-profit threshold price for an open long, or None.
fn compute_tp_min_profit_price(
    direction: Option<&str>,
    spent: f64,
    base: f64,
    entry_fee: f64,
    snapshot: Option<&Value>,
    bot_config: Option<&Value>,
) -> Option<f64> {
    let config = live_config(snapshot, bot_config);
    let mut target = config
        .and_then(Value::as_object)
        .and_then(|m| m.get("take_profit_percentage"))
        .and_then(json_float);
    if target.is_none() && resolve_take_profit_mode(config.and_then(Value::as_object)) == "minimum"
    {
        target = Some(3.0); // the gate's own default for minimum mode
    }
    tp_min_profit_price(direction, spent, base, entry_fee, target)
}

/// Port of position_atr.atr_14_from_candles: ATR(14) from chronological
/// stream candles, None when too few. Decimal prices round-trip through
/// their decimal text so each leg is the same nearest double Python's
/// float() computes.
fn atr_14_from_candles(candles: &[ClosedCandle]) -> Option<f64> {
    let n = candles.len();
    if n < ATR_PERIOD + 1 {
        return None;
    }
    let num = |d: &rust_decimal::Decimal| d.to_string().parse::<f64>().ok();
    let mut atr = 0.0;
    let mut count = 0;
    for w in candles.windows(2) {
        let (high, low, prev_close) = (num(&w[1].high)?, num(&w[1].low)?, num(&w[0].close)?);
        let tr = (high - low)
            .max((high - prev_close).abs())
            .max((low - prev_close).abs());
        count += 1;
        if count <= ATR_PERIOD {
            atr += tr;
        } else {
            atr = (atr * (ATR_PERIOD as f64 - 1.0) + tr) / ATR_PERIOD as f64;
        }
        if count == ATR_PERIOD {
            atr /= ATR_PERIOD as f64;
        }
    }
    if !atr.is_finite() || atr < 0.0 {
        return None;
    }
    Some(atr)
}

/// Port of position_atr.load_atr_14_map: ATR(14) per unique
/// (product_id, timeframe) from Redis stream history; no network. Fail-soft
/// exactly like Python: any per-pair failure is None, and a stalled Redis
/// resolves every pair to None.
async fn load_atr_14_map(
    redis_url: &str,
    pairs: &[(String, String)],
) -> HashMap<(String, String), Option<f64>> {
    let mut unique: Vec<(String, String)> = pairs.to_vec();
    unique.sort();
    unique.dedup();
    if unique.is_empty() {
        return HashMap::new();
    }
    let all_none = || unique.iter().cloned().map(|k| (k, None)).collect();
    let load = async {
        let client = redis::Client::open(redis_url).ok()?;
        let conn = client.get_multiplexed_async_connection().await.ok()?;
        let mut store = CandleCheckpointStore::new(conn, 3600, Namespace::python()).ok()?;
        let mut out = HashMap::with_capacity(unique.len());
        for (product_id, timeframe) in &unique {
            let atr = store
                .load_history(product_id, timeframe, ATR_HISTORY_CAPACITY)
                .await
                .ok()
                .and_then(|history| atr_14_from_candles(&history));
            out.insert((product_id.clone(), timeframe.clone()), atr);
        }
        Some(out)
    };
    match tokio::time::timeout(ATR_LOAD_TIMEOUT, load).await {
        Ok(Some(map)) => map,
        _ => all_none(),
    }
}

/// GET /api/positions/
async fn get_positions(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Response> {
    let mut p = Params::new(query.as_deref());
    let status = p.query_opt_str("status");
    let limit = p.query_int("limit", 500, Some(1), Some(1000));
    let offset = p.query_int("offset", 0, Some(0), None);
    let account_id = p.query_opt_int("account_id");
    p.finish()?;

    let mut headers = HeaderMap::new();
    headers.insert(
        header::CACHE_CONTROL,
        HeaderValue::from_static("no-cache, no-store, must-revalidate"),
    );
    headers.insert(header::PRAGMA, HeaderValue::from_static("no-cache"));
    headers.insert(header::EXPIRES, HeaderValue::from_static("0"));

    let Some(scope_ids) = wealth_account_ids(&state.db, user.user.id, account_id).await? else {
        return Err(ApiError::forbidden(
            "Access to this account is not permitted",
        ));
    };
    let empty = || Ok((headers.clone(), Json(json!([]))).into_response());
    if scope_ids.is_empty() {
        return empty();
    }

    let status_filter = status.clone().filter(|s| !s.is_empty());
    let order = if status_filter.as_deref() == Some("closed") {
        "closed_at"
    } else {
        "opened_at"
    };
    let sql = format!(
        "SELECT p.id, p.bot_id, p.account_id, p.user_attempt_number, p.user_deal_number, p.product_id, \
           p.status, p.opened_at, p.closed_at, p.direction, p.strategy_config_snapshot, p.initial_quote_balance, \
           p.max_quote_allowed, p.total_quote_spent, p.total_base_acquired, p.average_buy_price, \
           p.short_average_sell_price, p.short_total_sold_base, p.short_total_sold_quote, \
           p.sell_price, p.total_quote_received, p.profit_quote, p.profit_percentage, p.entry_fees_quote, \
           p.exit_fees_quote, p.btc_usd_price_at_open, p.btc_usd_price_at_close, p.profit_usd, \
           p.last_error_message, p.last_error_timestamp, p.notes, p.exit_reason, p.exit_source, \
           p.exit_trigger_reason, p.exit_process_role, p.exit_hostname, p.exit_order_id, \
           p.closing_via_limit, p.tp_condition_armed, p.limit_close_order_id, p.execution_override, \
           p.safety_order_plan::json AS safety_order_plan, \
           (SELECT count(t.id) FROM trading.trades t WHERE t.position_id = p.id) AS trade_count, \
           (SELECT coalesce(sum(t.dca_levels), 0) FROM trading.trades t \
              WHERE t.position_id = p.id AND t.trade_type = 'dca') AS safety_orders_deployed, \
           (SELECT t.price FROM trading.trades t WHERE t.position_id = p.id AND t.side = 'buy' \
              ORDER BY t.timestamp ASC, t.id ASC LIMIT 1) AS first_buy_price, \
           (SELECT t.price FROM trading.trades t WHERE t.position_id = p.id AND t.side = 'buy' \
              ORDER BY t.timestamp DESC, t.id DESC LIMIT 1) AS last_buy_price, \
           (SELECT t.quote_amount FROM trading.trades t WHERE t.position_id = p.id AND t.side = 'buy' \
              ORDER BY t.timestamp ASC, t.id ASC LIMIT 1) AS first_buy_quote_amount, \
           (SELECT count(po.id) FROM trading.pending_orders po WHERE po.position_id = p.id \
              AND po.status IN ('pending', 'partially_filled')) AS pending_order_count \
         FROM trading.positions p WHERE p.account_id = ANY($1) {} \
         ORDER BY p.{order} DESC OFFSET {} LIMIT {}",
        if status_filter.is_some() {
            "AND p.status = $2"
        } else {
            ""
        },
        offset,
        limit,
    );
    let mut q = sqlx::query_as::<_, PositionRow>(&sql).bind(&scope_ids);
    if let Some(s) = &status_filter {
        q = q.bind(s);
    }
    let positions = q.fetch_all(&state.db).await?;
    if positions.is_empty() {
        return empty();
    }

    // Blacklist: global rows + this user's overrides.
    let symbols: Vec<String> = positions
        .iter()
        .filter_map(|p| p.product_id.as_deref())
        .map(|pid| pid.split('-').next().unwrap_or_default().to_string())
        .collect::<HashSet<_>>()
        .into_iter()
        .collect();
    // One authoritative resolution (blacklist.rs == coin_category_filter.py):
    // per account exchange, user override > stamped > global, newest wins.
    let blacklist_rows: Vec<BlacklistRow> = sqlx::query_as(
        "SELECT id, user_id, symbol, reason, exchange FROM trading.blacklisted_coins \
         WHERE symbol = ANY($1) AND (user_id IS NULL OR user_id = $2)",
    )
    .bind(&symbols)
    .bind(user.user.id)
    .fetch_all(&state.db)
    .await?;
    let account_ids: Vec<i32> = positions.iter().filter_map(|p| p.account_id).collect();
    let exchange_rows: Vec<(i32, Option<String>)> =
        sqlx::query_as("SELECT id, exchange FROM trading.accounts WHERE id = ANY($1)")
            .bind(&account_ids)
            .fetch_all(&state.db)
            .await?;
    let exchange_by_account: HashMap<i32, String> = exchange_rows
        .into_iter()
        .map(|(id, e)| (id, normalize_exchange(e.as_deref())))
        .collect();
    let mut blacklist_by_exchange: HashMap<String, HashMap<&str, &BlacklistRow>> = HashMap::new();
    for exchange in exchange_by_account
        .values()
        .cloned()
        .chain(["coinbase".to_string()])
    {
        let resolved = resolve(&blacklist_rows, &exchange);
        blacklist_by_exchange.entry(exchange).or_insert(resolved);
    }

    let ids: Vec<i32> = positions.iter().map(|p| p.id).collect();
    let pending: Vec<PendingOrderRow> = sqlx::query_as(&format!(
        "SELECT {PENDING_COLUMNS} FROM trading.pending_orders \
         WHERE position_id = ANY($1) AND status IN ('pending', 'partially_filled') \
         ORDER BY id"
    ))
    .bind(&ids)
    .fetch_all(&state.db)
    .await?;
    let mut pending_by_pos: HashMap<i32, Vec<PendingOrderRow>> = HashMap::new();
    for po in pending {
        pending_by_pos.entry(po.position_id).or_default().push(po);
    }

    let limit_ids: Vec<String> = positions
        .iter()
        .filter(|p| p.closing_via_limit.unwrap_or(false))
        .filter_map(|p| p.limit_close_order_id.clone().filter(|s| !s.is_empty()))
        .collect();
    let mut limit_orders: HashMap<String, PendingOrderRow> = HashMap::new();
    if !limit_ids.is_empty() {
        let rows: Vec<PendingOrderRow> = sqlx::query_as(&format!(
            "SELECT {PENDING_COLUMNS} FROM trading.pending_orders WHERE order_id = ANY($1)"
        ))
        .bind(&limit_ids)
        .fetch_all(&state.db)
        .await?;
        for row in rows {
            limit_orders.insert(row.order_id.clone(), row);
        }
    }

    let bot_ids: Vec<i32> = positions
        .iter()
        .filter(|p| p.status.as_deref() == Some("open"))
        .filter(|p| {
            !p.strategy_config_snapshot
                .as_ref()
                .is_some_and(crate::engine::pyconfig::truthy)
        })
        .filter_map(|p| p.bot_id)
        .collect();
    let mut bot_configs: HashMap<i32, Option<Value>> = HashMap::new();
    if !bot_ids.is_empty() {
        let rows: Vec<(i32, Option<Value>)> =
            sqlx::query_as("SELECT id, strategy_config FROM trading.bots WHERE id = ANY($1)")
                .bind(&bot_ids)
                .fetch_all(&state.db)
                .await?;
        bot_configs.extend(rows);
    }

    // ATR(14) on each open Coinbase deal's own timeframe (None when not
    // computable), exactly like Python's _load_atr_by_position.
    let atr_pair_by_pos: HashMap<i32, (String, String)> = positions
        .iter()
        .filter(|p| p.status.as_deref() == Some("open"))
        .filter(|p| {
            p.account_id
                .and_then(|id| exchange_by_account.get(&id))
                .map(String::as_str)
                .unwrap_or("coinbase")
                == "coinbase"
        })
        .filter_map(|p| {
            let bot_config = p
                .bot_id
                .and_then(|id| bot_configs.get(&id))
                .and_then(|c| c.as_ref());
            Some((
                p.id,
                (
                    p.product_id.clone()?,
                    atr_timeframe(live_config(p.strategy_config_snapshot.as_ref(), bot_config)),
                ),
            ))
        })
        .collect();
    let atr_pairs: Vec<(String, String)> = atr_pair_by_pos.values().cloned().collect();
    let atr_by_pair = load_atr_14_map(&state.settings.redis_url, &atr_pairs).await;

    let open_list = status.as_deref() == Some("open");
    let mut out = Vec::with_capacity(positions.len());
    for pos in positions {
        let product_id = required(pos.product_id, "product_id")?;
        let mut snapshot = pos.strategy_config_snapshot;
        let bot_config = pos
            .bot_id
            .and_then(|id| bot_configs.get(&id))
            .and_then(|c| c.as_ref());
        let computed_max_budget = if pos.status.as_deref() == Some("open") {
            let computed =
                compute_resize_budget(snapshot.as_ref(), bot_config, pos.first_buy_quote_amount)
                    .map_err(|e| ApiError::internal(e.0))?;
            (computed > 0.0).then_some(computed)
        } else {
            None
        };
        // Net-of-fees take-profit threshold (open longs only) and ATR(14) on
        // the deal's own timeframe (open Coinbase deals only), or None.
        let tp_min_profit_price = if pos.status.as_deref() == Some("open") {
            compute_tp_min_profit_price(
                pos.direction.as_deref(),
                pos.total_quote_spent.unwrap_or(0.0),
                pos.total_base_acquired.unwrap_or(0.0),
                pos.entry_fees_quote,
                snapshot.as_ref(),
                bot_config,
            )
        } else {
            None
        };
        let atr_14 = atr_pair_by_pos
            .get(&pos.id)
            .and_then(|pair| atr_by_pair.get(pair).copied())
            .flatten();
        if open_list && let Some(Value::Object(map)) = &mut snapshot {
            map.retain(|k, _| LIST_SAFE_STRATEGY_CONFIG_KEYS.contains(&k.as_str()));
        }
        let exchange = pos
            .account_id
            .and_then(|id| exchange_by_account.get(&id))
            .map(String::as_str)
            .unwrap_or("coinbase");
        let base_symbol = product_id.split('-').next().unwrap_or_default();
        let blacklisted = blacklist_by_exchange
            .get(exchange)
            .and_then(|m| m.get(base_symbol));
        let limit_order_details = if pos.closing_via_limit.unwrap_or(false) {
            pos.limit_close_order_id
                .as_deref()
                .filter(|s| !s.is_empty())
                .and_then(|id| limit_orders.get(id))
                .map(|lo| {
                    let base = lo.base_amount.unwrap_or(0.0);
                    // remaining 0.0 = fully filled; only None means "not reported".
                    let remaining = lo.remaining_base_amount.unwrap_or(base);
                    let filled = base - remaining;
                    LimitOrderDetails {
                        limit_price: lo.limit_price,
                        remaining_amount: remaining,
                        filled_amount: filled,
                        fill_percentage: if base > 0.0 {
                            filled / base * 100.0
                        } else {
                            0.0
                        },
                        fills: [],
                        status: lo.status.clone(),
                    }
                })
        } else {
            None
        };
        // Fields the open-positions list never reads are nulled (Python
        // OPEN_LIST_UNUSED_OPTIONAL_FIELDS: account_id, user_attempt_number,
        // sell_price, total_quote_received, profit_quote,
        // btc_usd_price_at_close, profit_usd, limit_close_order_id).
        let hide = |v| if open_list { None } else { v };
        out.push(PositionOut {
            id: pos.id,
            bot_id: pos.bot_id,
            account_id: hide(pos.account_id),
            user_attempt_number: hide(pos.user_attempt_number),
            user_deal_number: pos.user_deal_number,
            status: required(pos.status, "status")?,
            opened_at: opt_iso(&Some(required(pos.opened_at, "opened_at")?)),
            closed_at: opt_iso(&pos.closed_at),
            strategy_config_snapshot: snapshot,
            initial_quote_balance: required(pos.initial_quote_balance, "initial_quote_balance")?,
            max_quote_allowed: required(pos.max_quote_allowed, "max_quote_allowed")?,
            total_quote_spent: required(pos.total_quote_spent, "total_quote_spent")?,
            total_base_acquired: required(pos.total_base_acquired, "total_base_acquired")?,
            average_buy_price: required(pos.average_buy_price, "average_buy_price")?,
            short_average_sell_price: pos.short_average_sell_price,
            short_total_sold_base: pos.short_total_sold_base,
            short_total_sold_quote: pos.short_total_sold_quote,
            sell_price: if open_list { None } else { pos.sell_price },
            total_quote_received: if open_list {
                None
            } else {
                pos.total_quote_received
            },
            profit_quote: if open_list { None } else { pos.profit_quote },
            profit_percentage: pos.profit_percentage,
            entry_fees_quote: pos.entry_fees_quote,
            exit_fees_quote: pos.exit_fees_quote,
            btc_usd_price_at_open: pos.btc_usd_price_at_open,
            btc_usd_price_at_close: if open_list {
                None
            } else {
                pos.btc_usd_price_at_close
            },
            profit_usd: if open_list { None } else { pos.profit_usd },
            trade_count: pos.trade_count,
            safety_orders_deployed: pos.safety_orders_deployed.unwrap_or(0),
            pending_orders_count: pos.pending_order_count,
            first_buy_price: pos.first_buy_price,
            last_buy_price: pos.last_buy_price,
            last_error_message: pos.last_error_message,
            last_error_timestamp: opt_iso(&pos.last_error_timestamp),
            notes: pos.notes,
            exit_reason: pos.exit_reason,
            exit_source: pos.exit_source,
            exit_trigger_reason: pos.exit_trigger_reason,
            exit_process_role: pos.exit_process_role,
            exit_hostname: pos.exit_hostname,
            exit_order_id: pos.exit_order_id,
            closing_via_limit: required(pos.closing_via_limit, "closing_via_limit")?,
            tp_condition_armed: pos.tp_condition_armed,
            tp_min_profit_price,
            atr_14,
            limit_close_order_id: if open_list {
                None
            } else {
                pos.limit_close_order_id
            },
            limit_order_details,
            execution_override: pos.execution_override,
            safety_order_plan: pos.safety_order_plan,
            live_orders: pending_by_pos
                .get(&pos.id)
                .map(|v| v.iter().map(pending_summary).collect())
                .unwrap_or_default(),
            is_blacklisted: blacklisted.is_some(),
            blacklist_reason: blacklisted.and_then(|r| r.reason.clone()),
            coin_category: blacklisted.map(|r| category_from_reason(r.reason.as_deref())),
            computed_max_budget,
            product_id,
        });
    }
    Ok((headers, Json(out)).into_response())
}

#[derive(serde::Serialize)]
struct LimitOrderDetails {
    limit_price: f64,
    remaining_amount: f64,
    filled_amount: f64,
    fill_percentage: f64,
    fills: [(); 0],
    status: String,
}

/// PositionResponse, serialized straight to bytes (no intermediate Value
/// tree: the unfiltered list is ~2.6 MB of JSON).
#[derive(serde::Serialize)]
struct PositionOut {
    id: i32,
    bot_id: Option<i32>,
    account_id: Option<i32>,
    user_attempt_number: Option<i32>,
    user_deal_number: Option<i32>,
    product_id: String,
    status: String,
    opened_at: Value,
    closed_at: Value,
    strategy_config_snapshot: Option<Value>,
    initial_quote_balance: f64,
    max_quote_allowed: f64,
    total_quote_spent: f64,
    total_base_acquired: f64,
    average_buy_price: f64,
    short_average_sell_price: Option<f64>,
    short_total_sold_base: Option<f64>,
    short_total_sold_quote: Option<f64>,
    sell_price: Option<f64>,
    total_quote_received: Option<f64>,
    profit_quote: Option<f64>,
    profit_percentage: Option<f64>,
    entry_fees_quote: f64,
    exit_fees_quote: f64,
    btc_usd_price_at_open: Option<f64>,
    btc_usd_price_at_close: Option<f64>,
    profit_usd: Option<f64>,
    trade_count: i64,
    safety_orders_deployed: i64,
    pending_orders_count: i64,
    first_buy_price: Option<f64>,
    last_buy_price: Option<f64>,
    last_error_message: Option<String>,
    last_error_timestamp: Value,
    notes: Option<String>,
    exit_reason: Option<String>,
    exit_source: Option<String>,
    exit_trigger_reason: Option<String>,
    exit_process_role: Option<String>,
    exit_hostname: Option<String>,
    exit_order_id: Option<String>,
    closing_via_limit: bool,
    tp_condition_armed: Option<bool>,
    tp_min_profit_price: Option<f64>,
    atr_14: Option<f64>,
    limit_close_order_id: Option<String>,
    limit_order_details: Option<LimitOrderDetails>,
    execution_override: Option<String>,
    safety_order_plan: Option<Value>,
    live_orders: Vec<Value>,
    is_blacklisted: bool,
    blacklist_reason: Option<String>,
    coin_category: Option<&'static str>,
    computed_max_budget: Option<f64>,
}

/// GET /api/positions/{position_id} (position_query_router.get_position).
async fn get_position(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<PositionOut>> {
    let mut p = Params::new(None);
    let position_id = p.path_int("position_id", &raw_id);
    p.finish()?;
    let position_id = position_id.expect("validated");
    let pos = readable_position(&state, user.user.id, position_id).await?;

    // Net-of-fees take-profit threshold + ATR(14), mirroring the detail
    // branch of position_query_router.get_position (the bot row loads
    // directly here, unlike the list's snapshot-less bots map).
    let bot_config: Option<Value> = match pos.bot_id {
        Some(bot_id) => {
            sqlx::query_scalar("SELECT strategy_config FROM trading.bots WHERE id = $1")
                .bind(bot_id)
                .fetch_optional(&state.db)
                .await?
                .flatten()
        }
        None => None,
    };
    // Missing account row (or position without account) skips ATR; a present
    // row with NULL exchange resolves to coinbase, exactly like Python.
    let account_row: Option<Option<String>> = match pos.account_id {
        Some(account_id) => {
            sqlx::query_scalar("SELECT exchange FROM trading.accounts WHERE id = $1")
                .bind(account_id)
                .fetch_optional(&state.db)
                .await?
        }
        None => None,
    };
    let is_open = pos.status.as_deref() == Some("open");
    let tp_min_profit_price = if is_open {
        compute_tp_min_profit_price(
            pos.direction.as_deref(),
            pos.total_quote_spent.unwrap_or(0.0),
            pos.total_base_acquired.unwrap_or(0.0),
            pos.entry_fees_quote,
            pos.strategy_config_snapshot.as_ref(),
            bot_config.as_ref(),
        )
    } else {
        None
    };
    let atr_14 = if is_open
        && account_row
            .as_ref()
            .is_some_and(|ex| normalize_exchange(ex.as_deref()) == "coinbase")
    {
        let pair = (
            pos.product_id.clone().unwrap_or_default(),
            atr_timeframe(live_config(
                pos.strategy_config_snapshot.as_ref(),
                bot_config.as_ref(),
            )),
        );
        load_atr_14_map(&state.settings.redis_url, std::slice::from_ref(&pair))
            .await
            .get(&pair)
            .copied()
            .flatten()
    } else {
        None
    };

    let product_id = required(pos.product_id, "product_id")?;
    let base_symbol = product_id.split('-').next().unwrap_or_default().to_string();
    // Only the global entry or THIS user's override — never another user's.
    let blacklisted: Option<(Option<String>,)> = sqlx::query_as(
        "SELECT reason FROM trading.blacklisted_coins WHERE symbol = $1 \
         AND (user_id IS NULL OR user_id = $2) LIMIT 1",
    )
    .bind(&base_symbol)
    .bind(user.user.id)
    .fetch_optional(&state.db)
    .await?;
    let (first, last) = (pos.first_buy_price, pos.last_buy_price);

    Ok(Json(PositionOut {
        id: pos.id,
        bot_id: pos.bot_id,
        account_id: pos.account_id,
        user_attempt_number: pos.user_attempt_number,
        user_deal_number: pos.user_deal_number,
        status: required(pos.status, "status")?,
        opened_at: opt_iso(&Some(required(pos.opened_at, "opened_at")?)),
        closed_at: opt_iso(&pos.closed_at),
        strategy_config_snapshot: pos.strategy_config_snapshot,
        initial_quote_balance: required(pos.initial_quote_balance, "initial_quote_balance")?,
        max_quote_allowed: required(pos.max_quote_allowed, "max_quote_allowed")?,
        total_quote_spent: required(pos.total_quote_spent, "total_quote_spent")?,
        total_base_acquired: required(pos.total_base_acquired, "total_base_acquired")?,
        average_buy_price: required(pos.average_buy_price, "average_buy_price")?,
        short_average_sell_price: pos.short_average_sell_price,
        short_total_sold_base: pos.short_total_sold_base,
        short_total_sold_quote: pos.short_total_sold_quote,
        sell_price: pos.sell_price,
        total_quote_received: pos.total_quote_received,
        profit_quote: pos.profit_quote,
        profit_percentage: pos.profit_percentage,
        entry_fees_quote: pos.entry_fees_quote,
        exit_fees_quote: pos.exit_fees_quote,
        btc_usd_price_at_open: pos.btc_usd_price_at_open,
        btc_usd_price_at_close: pos.btc_usd_price_at_close,
        profit_usd: pos.profit_usd,
        trade_count: pos.trade_count,
        safety_orders_deployed: pos.safety_orders_deployed.unwrap_or(0),
        pending_orders_count: pos.pending_order_count,
        first_buy_price: if first.is_some() { first } else { None },
        last_buy_price: if first.is_some() { last } else { None },
        last_error_message: pos.last_error_message,
        last_error_timestamp: opt_iso(&pos.last_error_timestamp),
        notes: pos.notes,
        exit_reason: pos.exit_reason,
        exit_source: pos.exit_source,
        exit_trigger_reason: pos.exit_trigger_reason,
        exit_process_role: pos.exit_process_role,
        exit_hostname: pos.exit_hostname,
        exit_order_id: pos.exit_order_id,
        closing_via_limit: required(pos.closing_via_limit, "closing_via_limit")?,
        tp_condition_armed: pos.tp_condition_armed,
        tp_min_profit_price,
        atr_14,
        limit_close_order_id: pos.limit_close_order_id,
        limit_order_details: None,
        execution_override: pos.execution_override,
        safety_order_plan: pos.safety_order_plan,
        live_orders: Vec::new(),
        is_blacklisted: blacklisted.is_some(),
        blacklist_reason: blacklisted.and_then(|(r,)| r),
        coin_category: None,
        computed_max_budget: None,
        product_id,
    }))
}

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

/// GET /api/positions/{position_id}/trades.
async fn get_trades(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(None);
    let position_id = p.path_int("position_id", &raw_id);
    p.finish()?;
    let position_id = position_id.expect("validated");
    let pos = readable_position(&state, user.user.id, position_id).await?;

    let trades: Vec<TradeRow> = sqlx::query_as(
        "SELECT id, position_id, timestamp, side, quote_amount, base_amount, price, \
         trade_type, order_id, dca_levels, trigger_reason FROM trading.trades \
         WHERE position_id = $1 ORDER BY timestamp",
    )
    .bind(pos.id)
    .fetch_all(&state.db)
    .await?;
    let mut out = Vec::with_capacity(trades.len());
    for t in trades {
        let side = required(t.side, "side")?;
        let trade_type = required(t.trade_type, "trade_type")?;
        let display = trade_type_display(&side, &trade_type);
        out.push(json!({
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
        }));
    }
    Ok(Json(Value::Array(out)))
}

#[derive(sqlx::FromRow)]
struct AiLogRow {
    id: i32,
    bot_id: Option<i32>,
    position_id: Option<i32>,
    timestamp: Option<NaiveDateTime>,
    thinking: Option<String>,
    decision: Option<String>,
    confidence: Option<f64>,
    current_price: Option<f64>,
    position_status: Option<String>,
    product_id: Option<String>,
    context: Option<Value>,
}

const AI_LOG_COLUMNS: &str = "id, bot_id, position_id, timestamp, thinking, decision, confidence, \
     current_price, position_status, product_id, context";

fn ai_log_json(t: &AiLogRow) -> ApiResult<Value> {
    Ok(json!({
        "id": t.id,
        "bot_id": required(t.bot_id, "bot_id")?,
        "position_id": t.position_id,
        "timestamp": opt_iso(&t.timestamp),
        "thinking": required(t.thinking.clone(), "thinking")?,
        "decision": required(t.decision.clone(), "decision")?,
        "confidence": t.confidence,
        "current_price": t.current_price,
        "position_status": t.position_status,
        "product_id": t.product_id,
        "context": t.context.clone().unwrap_or(Value::Null),
    }))
}

/// GET /api/positions/{position_id}/ai-logs.
async fn get_ai_logs(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let position_id = p.path_int("position_id", &raw_id);
    let include_before_open = p.query_bool("include_before_open", true);
    p.finish()?;
    let position_id = position_id.expect("validated");
    let pos = readable_position(&state, user.user.id, position_id).await?;

    let opened = pos.opened_at;
    let logs: Vec<AiLogRow> = if include_before_open && let Some(opened) = opened {
        let before = opened - chrono::Duration::seconds(30);
        let after = match pos.closed_at {
            Some(closed) => closed + chrono::Duration::seconds(30),
            None => utcnow() + chrono::Duration::days(365),
        };
        sqlx::query_as(&format!(
            "SELECT {AI_LOG_COLUMNS} FROM system.ai_bot_logs WHERE position_id = $1 OR \
             (bot_id = $2 AND product_id = $3 AND timestamp >= $4 AND timestamp <= $5 \
              AND position_id IS NULL) ORDER BY timestamp"
        ))
        .bind(pos.id)
        .bind(pos.bot_id)
        .bind(pos.product_id.clone())
        .bind(before)
        .bind(after)
        .fetch_all(&state.db)
        .await?
    } else {
        sqlx::query_as(&format!(
            "SELECT {AI_LOG_COLUMNS} FROM system.ai_bot_logs WHERE position_id = $1 ORDER BY timestamp"
        ))
        .bind(pos.id)
        .fetch_all(&state.db)
        .await?
    };
    let mut out = Vec::with_capacity(logs.len());
    for log in &logs {
        out.push(ai_log_json(log)?);
    }
    Ok(Json(Value::Array(out)))
}

#[derive(sqlx::FromRow)]
struct OpinionRow {
    id: i32,
    position_id: Option<i32>,
    bot_id: Option<i32>,
    product_id: Option<String>,
    is_sell_check: Option<bool>,
    signal: Option<String>,
    confidence: Option<i32>,
    reasoning: Option<String>,
    ai_model: Option<String>,
    tool_calls: Option<Value>,
    created_at: Option<NaiveDateTime>,
    outcome: Option<String>,
    realized_pnl_pct: Option<f64>,
    closed_at: Option<NaiveDateTime>,
}

const OPINION_COLUMNS: &str = "id, position_id, bot_id, product_id, is_sell_check, signal, confidence, \
     reasoning, ai_model, tool_calls, created_at, outcome, realized_pnl_pct, closed_at";

fn opinion_json(o: &OpinionRow) -> ApiResult<Value> {
    Ok(json!({
        "id": o.id,
        "position_id": o.position_id,
        "bot_id": o.bot_id,
        "product_id": required(o.product_id.clone(), "product_id")?,
        "is_sell_check": required(o.is_sell_check, "is_sell_check")?,
        "signal": required(o.signal.clone(), "signal")?,
        "confidence": required(o.confidence, "confidence")?,
        "reasoning": o.reasoning,
        "ai_model": o.ai_model,
        "tool_calls": o.tool_calls.clone().unwrap_or(Value::Null),
        "created_at": opt_iso(&o.created_at),
        "outcome": o.outcome,
        "realized_pnl_pct": o.realized_pnl_pct,
        "closed_at": opt_iso(&o.closed_at),
    }))
}

/// GET /api/positions/{position_id}/ai-opinion (null when none logged).
async fn get_ai_opinion(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(None);
    let position_id = p.path_int("position_id", &raw_id);
    p.finish()?;
    let position_id = position_id.expect("validated");
    let pos = readable_position(&state, user.user.id, position_id).await?;

    let opinion: Option<OpinionRow> = sqlx::query_as(&format!(
        "SELECT {OPINION_COLUMNS} FROM trading.ai_opinion_log WHERE position_id = $1 \
         ORDER BY created_at DESC LIMIT 1"
    ))
    .bind(pos.id)
    .fetch_optional(&state.db)
    .await?;
    match opinion {
        None => Ok(Json(Value::Null)),
        Some(o) => Ok(Json(opinion_json(&o)?)),
    }
}

/// GET /api/positions/ai-opinions?position_ids=.. (latest per position).
async fn get_ai_opinions(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    // FastAPI `List[int] = Query(..., min_length=1, max_length=200)`: repeated
    // params in order; per-item int errors carry the index.
    let raw_items: Vec<String> = form_urlencoded_pairs(query.as_deref().unwrap_or_default())
        .into_iter()
        .filter(|(k, _)| k == "position_ids")
        .map(|(_, v)| v)
        .collect();
    if raw_items.is_empty() {
        return Err(ApiError {
            status: axum::http::StatusCode::UNPROCESSABLE_ENTITY,
            detail: json!([{"type": "missing", "loc": ["query", "position_ids"],
                            "msg": "Field required", "input": Value::Null}]),
            bearer_challenge: false,
            retry_after: None,
        });
    }
    let mut ids: Vec<i64> = Vec::with_capacity(raw_items.len());
    let mut item_errors: Vec<Value> = Vec::new();
    for (i, raw) in raw_items.iter().enumerate() {
        match parse_py_int(raw) {
            Some(PyInt::Small(n)) => ids.push(n),
            Some(PyInt::Big { .. }) => ids.push(i64::MAX),
            None => item_errors.push(json!({"type": "int_parsing",
                "loc": ["query", "position_ids", i],
                "msg": "Input should be a valid integer, unable to parse string as an integer",
                "input": raw})),
        }
    }
    if !item_errors.is_empty() {
        return Err(ApiError {
            status: axum::http::StatusCode::UNPROCESSABLE_ENTITY,
            detail: Value::Array(item_errors),
            bearer_challenge: false,
            retry_after: None,
        });
    }
    if ids.len() > 200 {
        return Err(ApiError {
            status: axum::http::StatusCode::UNPROCESSABLE_ENTITY,
            detail: json!([{"type": "too_long", "loc": ["query", "position_ids"],
                            "msg": format!("List should have at most 200 items after validation, \
                                            not {}", raw_items.len()),
                            "input": raw_items,
                            "ctx": {"actual_length": raw_items.len(),
                                    "field_type": "List", "max_length": 200}}]),
            bearer_challenge: false,
            retry_after: None,
        });
    }
    // De-duplicate, first occurrence wins.
    let mut seen = HashSet::new();
    let deduped: Vec<i64> = ids.into_iter().filter(|id| seen.insert(*id)).collect();

    let accessible = accessible_account_ids(&state.db, user.user.id).await?;
    if accessible.is_empty() {
        return Ok(Json(json!({})));
    }
    let wanted: Vec<i32> = deduped
        .iter()
        .filter_map(|id| i32::try_from(*id).ok())
        .collect();
    let authorized: Vec<(i32,)> = sqlx::query_as(
        "SELECT id FROM trading.positions WHERE id = ANY($1) AND account_id = ANY($2)",
    )
    .bind(&wanted)
    .bind(&accessible)
    .fetch_all(&state.db)
    .await?;
    if authorized.is_empty() {
        return Ok(Json(json!({})));
    }
    let auth_ids: Vec<i32> = authorized.into_iter().map(|(id,)| id).collect();
    let opinions: Vec<OpinionRow> = sqlx::query_as(&format!(
        "SELECT {OPINION_COLUMNS} FROM trading.ai_opinion_log WHERE position_id = ANY($1) \
         ORDER BY position_id, created_at DESC"
    ))
    .bind(&auth_ids)
    .fetch_all(&state.db)
    .await?;
    let mut latest: HashMap<i32, &OpinionRow> = HashMap::new();
    for o in &opinions {
        if let Some(pid) = o.position_id
            && !latest.contains_key(&pid)
        {
            latest.insert(pid, o);
        }
    }
    let mut out = Map::new();
    for pid in auth_ids {
        match latest.get(&pid) {
            Some(o) => {
                out.insert(pid.to_string(), opinion_json(o)?);
            }
            None => {
                out.insert(pid.to_string(), Value::Null);
            }
        }
    }
    Ok(Json(Value::Object(out)))
}

/// `wealth_account_ids` with the caller's PermissionError -> 403 mapping.
async fn wealth_scope(
    state: &AppState,
    user_id: i32,
    account_id: Option<i64>,
) -> ApiResult<Vec<i32>> {
    match wealth_account_ids(&state.db, user_id, account_id).await? {
        Some(ids) => Ok(ids),
        None => Err(ApiError::forbidden(
            "Access to this account is not permitted",
        )),
    }
}

const FALLBACK_BTC_USD_PRICE: f64 = 100_000.0;

/// `pnl_service.resolve_btc_usd_price` (close, then open, then fallback).
fn resolve_btc_usd_price(close: Option<f64>, open: Option<f64>) -> f64 {
    if close.unwrap_or(0.0) > 0.0 {
        return close.expect("checked");
    }
    if open.unwrap_or(0.0) > 0.0 {
        return open.expect("checked");
    }
    FALLBACK_BTC_USD_PRICE
}

/// BTC-denominated profit for one closed position.
fn profit_btc(
    product_id: &str,
    profit_usd: f64,
    profit_quote: Option<f64>,
    btc_close: Option<f64>,
    btc_open: Option<f64>,
) -> f64 {
    if product_id.contains("-BTC") {
        profit_quote.unwrap_or(0.0)
    } else {
        let price = resolve_btc_usd_price(btc_close, btc_open);
        if price > 0.0 { profit_usd / price } else { 0.0 }
    }
}

#[derive(sqlx::FromRow)]
struct ClosedPnlRow {
    bot_id: Option<i32>,
    product_id: Option<String>,
    closed_at: Option<NaiveDateTime>,
    profit_usd: Option<f64>,
    profit_quote: Option<f64>,
    btc_usd_price_at_open: Option<f64>,
    btc_usd_price_at_close: Option<f64>,
}

/// GET /api/positions/pnl-timeseries.
async fn get_pnl_timeseries(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let account_id = p.query_opt_int("account_id");
    // Python treats an empty range_key exactly like an absent one.
    let range_key = p.query_opt_str("range_key").filter(|s| !s.is_empty());
    p.finish()?;

    let user_account_ids = accessible_account_ids(&state.db, user.user.id).await?;
    if user_account_ids.is_empty() {
        return Ok(Json(
            json!({"summary": [], "by_day": [], "by_pair": [], "active_trades": 0,
                   "most_profitable_bot": Value::Null,
                   "range_stats": empty_range_stats(range_key.as_deref())}),
        ));
    }
    let pinned: Option<i32> = match account_id {
        Some(a) => Some(id_i32(a)?),
        None => None,
    };
    let mut sql = String::from(
        "SELECT bot_id, product_id, closed_at, profit_usd, profit_quote, \
         btc_usd_price_at_open, btc_usd_price_at_close FROM trading.positions \
         WHERE status = 'closed' AND closed_at IS NOT NULL AND profit_usd IS NOT NULL \
         AND account_id = ANY($1)",
    );
    if pinned.is_some() {
        sql.push_str(" AND account_id = $2");
    }
    sql.push_str(" ORDER BY closed_at");
    let mut q = sqlx::query_as::<_, ClosedPnlRow>(&sql).bind(&user_account_ids);
    if let Some(a) = pinned {
        q = q.bind(a);
    }
    let positions = q.fetch_all(&state.db).await?;
    if positions.is_empty() {
        return Ok(Json(json!({"summary": [], "by_day": [], "by_pair": [],
                   "range_stats": empty_range_stats(range_key.as_deref())})));
    }

    let bot_ids: Vec<i32> = positions.iter().filter_map(|r| r.bot_id).collect();
    let mut bot_names: HashMap<i32, String> = HashMap::new();
    if !bot_ids.is_empty() {
        let rows: Vec<(i32, Option<String>)> =
            sqlx::query_as("SELECT id, name FROM trading.bots WHERE id = ANY($1)")
                .bind(&bot_ids)
                .fetch_all(&state.db)
                .await?;
        for (id, name) in rows {
            bot_names.insert(id, name.unwrap_or_default());
        }
    }

    let mut cumulative_usd = 0.0;
    let mut cumulative_btc = 0.0;
    let mut summary = Vec::new();
    let mut daily_usd: HashMap<String, f64> = HashMap::new();
    let mut daily_btc: HashMap<String, f64> = HashMap::new();
    let mut pair_usd: HashMap<String, f64> = HashMap::new();
    let mut pair_btc: HashMap<String, f64> = HashMap::new();
    for pos in &positions {
        let product_id = required(pos.product_id.clone(), "product_id")?;
        let closed_at = required(pos.closed_at, "closed_at")?;
        let profit_usd = pos.profit_usd.unwrap_or(0.0);
        let btc = profit_btc(
            &product_id,
            profit_usd,
            pos.profit_quote,
            pos.btc_usd_price_at_close,
            pos.btc_usd_price_at_open,
        );
        cumulative_usd += profit_usd;
        cumulative_btc += btc;
        let bot_name = pos
            .bot_id
            .and_then(|id| bot_names.get(&id))
            .cloned()
            .unwrap_or_else(|| "Unknown".to_string());
        summary.push(json!({
            "timestamp": isoformat(&closed_at),
            "date": closed_at.format("%Y-%m-%d").to_string(),
            "cumulative_pnl_usd": py_round(cumulative_usd, 2),
            "cumulative_pnl_btc": py_round(cumulative_btc, 8),
            "profit_usd": py_round(profit_usd, 2),
            "profit_btc": py_round(btc, 8),
            "product_id": product_id,
            "bot_id": pos.bot_id,
            "bot_name": bot_name,
        }));
        let day = closed_at.format("%Y-%m-%d").to_string();
        *daily_usd.entry(day.clone()).or_insert(0.0) += profit_usd;
        *daily_btc.entry(day).or_insert(0.0) += btc;
        *pair_usd.entry(product_id.clone()).or_insert(0.0) += profit_usd;
        *pair_btc.entry(product_id).or_insert(0.0) += btc;
    }

    let mut days: Vec<&String> = daily_usd.keys().chain(daily_btc.keys()).collect();
    days.sort();
    days.dedup();
    let mut by_day = Vec::new();
    let mut cum_usd = 0.0;
    let mut cum_btc = 0.0;
    for day in days {
        let du = daily_usd.get(day).copied().unwrap_or(0.0);
        let db = daily_btc.get(day).copied().unwrap_or(0.0);
        cum_usd += du;
        cum_btc += db;
        by_day.push(json!({
            "date": day,
            "daily_pnl_usd": py_round(du, 2),
            "daily_pnl_btc": py_round(db, 8),
            "cumulative_pnl_usd": py_round(cum_usd, 2),
            "cumulative_pnl_btc": py_round(cum_btc, 8),
        }));
    }

    let mut pairs: Vec<&String> = pair_usd.keys().chain(pair_btc.keys()).collect();
    pairs.sort();
    pairs.dedup();
    let mut by_pair: Vec<Value> = pairs
        .into_iter()
        .map(|pair| {
            json!({
                "pair": pair,
                "total_pnl_usd": py_round(pair_usd.get(pair).copied().unwrap_or(0.0), 2),
                "total_pnl_btc": py_round(pair_btc.get(pair).copied().unwrap_or(0.0), 8),
            })
        })
        .collect();
    // Python sorts USD-descending (stable: ties keep alphabetical order).
    by_pair.sort_by(|a, b| {
        b["total_pnl_usd"]
            .as_f64()
            .unwrap_or(0.0)
            .partial_cmp(&a["total_pnl_usd"].as_f64().unwrap_or(0.0))
            .unwrap_or(std::cmp::Ordering::Equal)
    });

    let mut active_sql = String::from(
        "SELECT count(id) FROM trading.positions WHERE status = 'open' AND account_id = ANY($1)",
    );
    if pinned.is_some() {
        active_sql.push_str(" AND account_id = $2");
    }
    let mut aq = sqlx::query_as::<_, (i64,)>(&active_sql).bind(&user_account_ids);
    if let Some(a) = pinned {
        aq = aq.bind(a);
    }
    let active_trades: i64 = aq.fetch_one(&state.db).await?.0;

    let mut bot_totals: HashMap<i32, (f64, f64)> = HashMap::new();
    for pos in &positions {
        if let Some(bot_id) = pos.bot_id {
            let product_id = required(pos.product_id.clone(), "product_id")?;
            let profit_usd = pos.profit_usd.unwrap_or(0.0);
            let btc = profit_btc(
                &product_id,
                profit_usd,
                pos.profit_quote,
                pos.btc_usd_price_at_close,
                pos.btc_usd_price_at_open,
            );
            let e = bot_totals.entry(bot_id).or_insert((0.0, 0.0));
            e.0 += profit_usd;
            e.1 += btc;
        }
    }
    // Python max(): first bot with the highest USD total wins ties.
    let mut top: Option<(i32, f64, f64)> = None;
    for pos in &positions {
        if let Some(bot_id) = pos.bot_id
            && let Some((usd, btc)) = bot_totals.get(&bot_id)
            && top.is_none_or(|(_, best, _)| *usd > best)
        {
            top = Some((bot_id, *usd, *btc));
        }
    }
    let most_profitable_bot = match top {
        Some((bot_id, usd, btc)) => match bot_names.get(&bot_id) {
            Some(name) => json!({
                "bot_id": bot_id,
                "bot_name": name,
                "total_pnl_usd": py_round(usd, 2),
                "total_pnl_btc": py_round(btc, 8),
            }),
            None => Value::Null,
        },
        None => Value::Null,
    };

    let range_stats = build_range_stats(&summary, range_key.as_deref());
    Ok(Json(json!({
        "summary": summary,
        "by_day": by_day,
        "by_pair": by_pair,
        "active_trades": active_trades,
        "most_profitable_bot": most_profitable_bot,
        "range_stats": range_stats,
    })))
}

/// Mirrors `pnl_service.pnl_range_cutoff`: None means all time; an
/// unknown key also falls back to all time rather than failing.
fn pnl_range_cutoff(range_key: Option<&str>, now: NaiveDateTime) -> Option<NaiveDateTime> {
    match range_key {
        Some("7d") => Some(now - chrono::Duration::days(7)),
        Some("14d") => Some(now - chrono::Duration::days(14)),
        Some("30d") => Some(now - chrono::Duration::days(30)),
        Some("3m") => now.checked_sub_months(Months::new(3)),
        Some("6m") => now.checked_sub_months(Months::new(6)),
        Some("1y") => now.checked_sub_months(Months::new(12)),
        _ => None,
    }
}

/// Mirrors `pnl_service.empty_range_stats`.
fn empty_range_stats(range_key: Option<&str>) -> Value {
    json!({
        "range": range_key.unwrap_or("all"),
        "total_pnl_usd": 0.0,
        "total_pnl_btc": 0.0,
        "closed_trades": 0,
        "by_pair": [],
        "most_profitable_bot": Value::Null,
    })
}

/// Mirrors `pnl_service.build_range_stats`: range-scoped aggregates over
/// the summary rows (whose profit fields are the rounded per-position
/// values — the same rows Python aggregates, so the range view cannot
/// disagree with the series it summarizes). A row counts when its close
/// date's UTC midnight is at or after the cutoff.
fn build_range_stats(summary: &[Value], range_key: Option<&str>) -> Value {
    let cutoff = pnl_range_cutoff(range_key, utcnow());
    let mut closed_trades: i64 = 0;
    let mut total_usd = 0.0f64;
    let mut total_btc = 0.0f64;
    let mut pair_order: Vec<String> = Vec::new();
    let mut pair_totals: HashMap<String, (f64, f64)> = HashMap::new();
    let mut bot_order: Vec<i64> = Vec::new();
    let mut bot_totals: HashMap<i64, (String, f64, f64)> = HashMap::new();
    for item in summary {
        if let Some(cutoff) = cutoff {
            let day = item["date"]
                .as_str()
                .and_then(|d| NaiveDate::parse_from_str(d, "%Y-%m-%d").ok())
                .and_then(|d| d.and_hms_opt(0, 0, 0));
            if let Some(day) = day
                && day < cutoff
            {
                continue;
            }
        }
        closed_trades += 1;
        let profit_usd = item["profit_usd"].as_f64().unwrap_or(0.0);
        let profit_btc = item["profit_btc"].as_f64().unwrap_or(0.0);
        total_usd += profit_usd;
        total_btc += profit_btc;
        if let Some(pair) = item["product_id"].as_str().filter(|s| !s.is_empty()) {
            if let std::collections::hash_map::Entry::Vacant(e) =
                pair_totals.entry(pair.to_string())
            {
                pair_order.push(pair.to_string());
                e.insert((0.0, 0.0));
            }
            let e = pair_totals.get_mut(pair).unwrap();
            e.0 += profit_usd;
            e.1 += profit_btc;
        }
        if let Some(bot_id) = item["bot_id"].as_i64().filter(|&id| id != 0) {
            if let std::collections::hash_map::Entry::Vacant(e) = bot_totals.entry(bot_id) {
                bot_order.push(bot_id);
                e.insert((
                    item["bot_name"].as_str().unwrap_or("Unknown").to_string(),
                    0.0,
                    0.0,
                ));
            }
            let e = bot_totals.get_mut(&bot_id).unwrap();
            e.1 += profit_usd;
            e.2 += profit_btc;
        }
    }
    // Python sorts on the unrounded totals (stable: ties keep first-seen
    // order) and rounds only for output.
    let mut pairs: Vec<(String, f64, f64)> = pair_order
        .into_iter()
        .map(|pair| {
            let (usd, btc) = pair_totals[&pair];
            (pair, usd, btc)
        })
        .collect();
    pairs.sort_by(|a, b| b.1.partial_cmp(&a.1).unwrap_or(std::cmp::Ordering::Equal));
    let by_pair: Vec<Value> = pairs
        .into_iter()
        .map(|(pair, usd, btc)| {
            json!({"pair": pair, "total_pnl_usd": py_round(usd, 2),
                   "total_pnl_btc": py_round(btc, 8)})
        })
        .collect();
    let most_profitable_bot = if bot_order.is_empty() {
        Value::Null
    } else {
        let mut bots: Vec<(i64, String, f64, f64)> = bot_order
            .into_iter()
            .map(|id| {
                let (name, usd, btc) = &bot_totals[&id];
                (id, name.clone(), *usd, *btc)
            })
            .collect();
        bots.sort_by(|a, b| b.2.partial_cmp(&a.2).unwrap_or(std::cmp::Ordering::Equal));
        let (bot_id, bot_name, usd, btc) = bots.into_iter().next().unwrap();
        json!({"bot_id": bot_id, "bot_name": bot_name,
               "total_pnl_usd": py_round(usd, 2), "total_pnl_btc": py_round(btc, 8)})
    };
    json!({
        "range": range_key.unwrap_or("all"),
        "total_pnl_usd": py_round(total_usd, 2),
        "total_pnl_btc": py_round(total_btc, 8),
        "closed_trades": closed_trades,
        "by_pair": by_pair,
        "most_profitable_bot": most_profitable_bot,
    })
}

fn empty_stats() -> Value {
    json!({
        "total_profit_btc": 0.0,
        "total_profit_usd": 0.0,
        "win_rate": 0.0,
        "total_trades": 0,
        "winning_trades": 0,
        "losing_trades": 0,
        "average_profit_usd": 0.0,
    })
}

/// Shared by GET /completed/stats and GET /page-summary.
async fn completed_stats_for(state: &AppState, scope_ids: &[i32]) -> ApiResult<Value> {
    if scope_ids.is_empty() {
        return Ok(empty_stats());
    }
    let row: (i64, f64, i64, i64, f64) = sqlx::query_as(
        "SELECT count(p.id), coalesce(sum(p.profit_usd), 0.0), \
         count(CASE WHEN p.profit_usd > 0 THEN 1 END), \
         count(CASE WHEN p.profit_usd < 0 THEN 1 END), \
         coalesce(sum(CASE WHEN p.product_id LIKE '%-BTC' THEN p.profit_quote \
           ELSE (CASE WHEN p.btc_usd_price_at_close > 0 \
             THEN p.profit_usd / p.btc_usd_price_at_close ELSE 0.0 END) END), 0.0) \
         FROM trading.positions p WHERE p.status = 'closed' AND p.account_id = ANY($1) \
         AND (p.exit_reason IS NULL OR p.exit_reason != 'manual')",
    )
    .bind(scope_ids)
    .fetch_one(&state.db)
    .await?;
    let (total, usd, winning, losing, btc) = row;
    if total == 0 {
        return Ok(empty_stats());
    }
    Ok(json!({
        "total_profit_btc": py_round(btc, 8),
        "total_profit_usd": py_round(usd, 2),
        "win_rate": py_round(winning as f64 / total as f64 * 100.0, 2),
        "total_trades": total,
        "winning_trades": winning,
        "losing_trades": losing,
        "average_profit_usd": py_round(usd / total as f64, 2),
    }))
}

/// GET /api/positions/completed/stats.
async fn get_completed_stats(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let account_id = p.query_opt_int("account_id");
    p.finish()?;
    let scope_ids = wealth_scope(&state, user.user.id, account_id).await?;
    Ok(Json(completed_stats_for(&state, &scope_ids).await?))
}

/// Assemble the three page-summary panels in Python's key order.
fn page_summary_body(completed_stats: Value, realized_pnl: Value, balances: Value) -> Value {
    json!({
        "completed_stats": completed_stats,
        "realized_pnl": realized_pnl,
        "balances": balances,
    })
}

/// GET /api/positions/page-summary — port of `get_positions_summary`.
///
/// `account_id` is required (422 when missing/non-int) and must be in the
/// caller's accessible accounts (owner or active member) or the route is a
/// 404 BEFORE the cache is consulted. The cache key carries both user and
/// account. Python runs the panels as direct calls with `account_id` set and
/// no other query values: completed stats and realized P&L use the pinned
/// wealth scope (403 when not permitted); balances read THIS account's
/// client via `balances_for` (same account-client mapping as
/// GET /api/account/balances). Any panel error propagates and nothing is
/// cached; only a full success is cached for 20s.
async fn get_page_summary(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let account_id = p.query_req_int("account_id");
    p.finish()?;
    let account_id = account_id.expect("validated");
    let accessible = accessible_account_ids(&state.db, user.user.id).await?;
    let account_id = match i32::try_from(account_id) {
        Ok(id) if accessible.contains(&id) => id,
        _ => return Err(ApiError::not_found("Account not found")),
    };
    let cache = portfolio_cache::global();
    let key = portfolio_cache::positions_summary_key(user.user.id, account_id);
    if let Some(cached) = cache.get_body(&key) {
        return Ok(Json(cached));
    }
    let scope_ids = wealth_scope(&state, user.user.id, Some(i64::from(account_id))).await?;
    let completed_stats = completed_stats_for(&state, &scope_ids).await?;
    let realized_pnl = realized_pnl_for(&state, &scope_ids).await?;
    let balances =
        crate::routes::accounts::balances_for(&state, user.user.id, Some(account_id)).await?;
    let summary = page_summary_body(completed_stats, realized_pnl, balances);
    cache.set_body(
        &key,
        summary.clone(),
        portfolio_cache::POSITIONS_SUMMARY_TTL,
    );
    Ok(Json(summary))
}

const REALIZED_PERIODS: [&str; 11] = [
    "daily",
    "yesterday",
    "last_week",
    "last_month",
    "last_quarter",
    "last_year",
    "wtd",
    "mtd",
    "qtd",
    "ytd",
    "alltime",
];

fn midnight(d: chrono::NaiveDate) -> NaiveDateTime {
    d.and_hms_micro_opt(0, 0, 0, 0).expect("midnight")
}

/// Pre-computed period bounds from `utcnow()`, mirroring get_realized_pnl.
fn realized_bounds(
    now: NaiveDateTime,
) -> Vec<(String, Option<NaiveDateTime>, Option<NaiveDateTime>)> {
    let today = midnight(now.date());
    let yesterday = today - chrono::Duration::days(1);
    let end_yesterday = today - chrono::Duration::microseconds(1);
    let monday_offset = now.date().weekday().num_days_from_monday() as i64;
    let this_week = midnight(now.date() - chrono::Duration::days(monday_offset));
    let last_week = this_week - chrono::Duration::days(7);
    let end_last_week = this_week - chrono::Duration::microseconds(1);
    let first_month =
        midnight(chrono::NaiveDate::from_ymd_opt(now.year(), now.month(), 1).expect("month"));
    let prev_month_end = (first_month - chrono::Duration::days(1)).date();
    let start_last_month = midnight(
        chrono::NaiveDate::from_ymd_opt(prev_month_end.year(), prev_month_end.month(), 1)
            .expect("month"),
    );
    let end_last_month = prev_month_end
        .and_hms_micro_opt(23, 59, 59, 999_999)
        .expect("eom");
    let quarter = (now.month() - 1) / 3 + 1;
    let start_q_month = (quarter - 1) * 3 + 1;
    let start_quarter =
        midnight(chrono::NaiveDate::from_ymd_opt(now.year(), start_q_month, 1).expect("quarter"));
    let prev_q = if quarter > 1 { quarter - 1 } else { 4 };
    let prev_q_year = if quarter > 1 {
        now.year()
    } else {
        now.year() - 1
    };
    let start_last_quarter = midnight(
        chrono::NaiveDate::from_ymd_opt(prev_q_year, (prev_q - 1) * 3 + 1, 1).expect("quarter"),
    );
    let end_last_quarter = start_quarter - chrono::Duration::microseconds(1);
    let start_last_year =
        midnight(chrono::NaiveDate::from_ymd_opt(now.year() - 1, 1, 1).expect("year"));
    let end_last_year = chrono::NaiveDate::from_ymd_opt(now.year() - 1, 12, 31)
        .expect("year")
        .and_hms_micro_opt(23, 59, 59, 999_999)
        .expect("eoy");
    let start_year = midnight(chrono::NaiveDate::from_ymd_opt(now.year(), 1, 1).expect("year"));
    vec![
        ("daily".to_string(), Some(today), None),
        (
            "yesterday".to_string(),
            Some(yesterday),
            Some(end_yesterday),
        ),
        (
            "last_week".to_string(),
            Some(last_week),
            Some(end_last_week),
        ),
        (
            "last_month".to_string(),
            Some(start_last_month),
            Some(end_last_month),
        ),
        (
            "last_quarter".to_string(),
            Some(start_last_quarter),
            Some(end_last_quarter),
        ),
        (
            "last_year".to_string(),
            Some(start_last_year),
            Some(end_last_year),
        ),
        ("wtd".to_string(), Some(this_week), None),
        ("mtd".to_string(), Some(first_month), None),
        ("qtd".to_string(), Some(start_quarter), None),
        ("ytd".to_string(), Some(start_year), None),
        ("alltime".to_string(), None, None),
    ]
}

/// Shared by GET /realized-pnl and GET /page-summary.
async fn realized_pnl_for(state: &AppState, scope_ids: &[i32]) -> ApiResult<Value> {
    let mut resp = Map::new();
    if scope_ids.is_empty() {
        for period in REALIZED_PERIODS {
            resp.insert(format!("{period}_profit_btc"), json!(0.0));
            resp.insert(format!("{period}_profit_usd"), json!(0.0));
            resp.insert(format!("{period}_profit_by_quote"), json!({}));
        }
        return Ok(Value::Object(resp));
    }
    let bounds = realized_bounds(utcnow());
    let usd_value = "coalesce(p.profit_usd, 0.0)";
    let quote_value = "coalesce(p.profit_quote, CASE WHEN \
        (p.product_id LIKE '%-USD' OR p.product_id LIKE '%-USDC' OR p.product_id LIKE '%-USDT') \
        THEN coalesce(p.profit_usd, 0.0) ELSE 0.0 END, 0.0)";
    let mut select = String::from("p.product_id");
    // $1 is scope_ids; bounds take $2+ in placeholder order.
    let mut binds: Vec<Option<NaiveDateTime>> = Vec::new();
    let mut next_param: i32 = 2;
    for (name, start, end) in &bounds {
        match (start, end) {
            (None, _) => {
                select.push_str(&format!(
                    ", coalesce(sum({usd_value}), 0.0) AS {name}_usd, \
                     coalesce(sum({quote_value}), 0.0) AS {name}_quote"
                ));
            }
            (Some(_), None) => {
                select.push_str(&format!(
                    ", coalesce(sum(CASE WHEN p.closed_at >= ${next_param} THEN {usd_value} \
                     ELSE 0.0 END), 0.0) AS {name}_usd, \
                     coalesce(sum(CASE WHEN p.closed_at >= ${next_param} THEN {quote_value} \
                     ELSE 0.0 END), 0.0) AS {name}_quote"
                ));
                binds.push(*start);
                next_param += 1;
            }
            (Some(_), Some(_)) => {
                select.push_str(&format!(
                    ", coalesce(sum(CASE WHEN p.closed_at BETWEEN ${next_param} AND ${e} \
                     THEN {usd_value} ELSE 0.0 END), 0.0) AS {name}_usd, \
                     coalesce(sum(CASE WHEN p.closed_at BETWEEN ${next_param} AND ${e} \
                     THEN {quote_value} ELSE 0.0 END), 0.0) AS {name}_quote",
                    e = next_param + 1
                ));
                binds.push(*start);
                binds.push(*end);
                next_param += 2;
            }
        }
    }
    let sql = format!(
        "SELECT {select} FROM trading.positions p WHERE p.status = 'closed' \
         AND p.closed_at IS NOT NULL AND p.account_id = ANY($1) GROUP BY p.product_id"
    );
    let mut q = sqlx::query(&sql).bind(scope_ids);
    for bound in &binds {
        q = q.bind(bound);
    }
    let rows = q.fetch_all(&state.db).await?;
    // Decode positionally: product_id + 2 floats per period.
    use sqlx::Row;
    let mut usd_map: HashMap<String, f64> = HashMap::new();
    let mut quote_map: HashMap<String, HashMap<String, f64>> = HashMap::new();
    for period in REALIZED_PERIODS {
        usd_map.insert(period.to_string(), 0.0);
        quote_map.insert(period.to_string(), HashMap::new());
    }
    for row in &rows {
        let product: Option<String> = row.try_get("product_id").unwrap_or(None);
        let product_id = required(product, "product_id")?;
        let quote_currency = product_id.split('-').nth(1).unwrap_or("BTC").to_string();
        for period in REALIZED_PERIODS {
            let usd: f64 = row.try_get(format!("{period}_usd").as_str()).unwrap_or(0.0);
            let quote: f64 = row
                .try_get(format!("{period}_quote").as_str())
                .unwrap_or(0.0);
            *usd_map.get_mut(period).expect("period") += usd;
            if quote != 0.0 {
                *quote_map
                    .get_mut(period)
                    .expect("period")
                    .entry(quote_currency.clone())
                    .or_insert(0.0) += quote;
            }
        }
    }
    for period in REALIZED_PERIODS {
        let by_quote = quote_map.get(period).expect("period");
        resp.insert(
            format!("{period}_profit_usd"),
            json!(py_round(usd_map.get(period).copied().unwrap_or(0.0), 2)),
        );
        resp.insert(
            format!("{period}_profit_btc"),
            json!(py_round(by_quote.get("BTC").copied().unwrap_or(0.0), 8)),
        );
        let mut quotes = Map::new();
        for (cur, total) in by_quote {
            quotes.insert(cur.clone(), json!(py_round(*total, 8)));
        }
        resp.insert(format!("{period}_profit_by_quote"), Value::Object(quotes));
    }
    Ok(Value::Object(resp))
}

/// GET /api/positions/realized-pnl.
async fn get_realized_pnl(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let account_id = p.query_opt_int("account_id");
    let by_pair = p.query_bool("by_pair", false);
    p.finish()?;
    let scope_ids = wealth_scope(&state, user.user.id, account_id).await?;
    if by_pair {
        let account_id = match account_id {
            Some(id) => id,
            None => {
                return Err(ApiError::bad_request(
                    "account_id is required with by_pair=1",
                ));
            }
        };
        return Ok(Json(
            crate::soft_block::realized_by_pair(&state, account_id).await?,
        ));
    }
    Ok(Json(realized_pnl_for(&state, &scope_ids).await?))
}

/// POST /api/positions/{position_id}/cancel (leave balances as-is).
async fn cancel_position(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, POSITIONS_WRITE)?;
    let mut p = Params::new(None);
    let position_id = p.path_int("position_id", &raw_id);
    p.finish()?;
    let position_id = position_id.expect("validated");
    let pos = writable_position(&state, user.user.id, position_id).await?;
    if pos.status.as_deref() != Some("open") {
        return Err(ApiError::bad_request("Position is not open"));
    }
    // Resting-order cancel is best-effort against the live exchange; without
    // a client there is nothing to cancel, exactly like Python's skip.
    let now = utcnow();
    sqlx::query("UPDATE trading.positions SET status = 'cancelled', closed_at = $2 WHERE id = $1")
        .bind(pos.id)
        .bind(now)
        .execute(&state.db)
        .await?;
    Ok(Json(
        json!({"outcome": "cancelled", "message": format!("Position {position_id} cancelled successfully")}),
    ))
}

/// POST /api/positions/{position_id}/force-close.
async fn force_close(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    require_permission(&user, POSITIONS_WRITE)?;
    let mut p = Params::new(query.as_deref());
    let position_id = p.path_int("position_id", &raw_id);
    let skip_slippage_guard = p.query_bool("skip_slippage_guard", false);
    p.finish()?;
    let position_id = position_id.expect("validated");
    let pos = writable_position(&state, user.user.id, position_id).await?;
    if pos.status.as_deref() != Some("open") {
        return Err(ApiError::bad_request("Position is not open"));
    }
    let bot_id = match pos.bot_id {
        Some(id) => id,
        None => return Err(ApiError::not_found("Bot not found for this position")),
    };
    let bot: Option<(i32,)> = sqlx::query_as("SELECT id FROM trading.bots WHERE id = $1")
        .bind(bot_id)
        .fetch_optional(&state.db)
        .await?;
    if bot.is_none() {
        return Err(ApiError::not_found("Bot not found for this position"));
    }
    if !exchange_client_exists(&state.db, pos.account_id).await? {
        return Err(ApiError::service_unavailable(
            "Could not create exchange client for this position's account.",
        ));
    }
    // Slippage guard, price read, and the sell engine all need the live
    // exchange; unreachable from this port.
    let _ = skip_slippage_guard;
    Err(ApiError::internal(
        "force-close needs a live exchange client",
    ))
}

/// First-buy quote amount for budget math (position trades already filtered).
async fn first_buy_quote(state: &AppState, pos: &PositionRow) -> ApiResult<Option<f64>> {
    let row: Option<(Option<f64>,)> = sqlx::query_as(
        "SELECT t.quote_amount FROM trading.trades t \
         JOIN trading.positions p ON p.id = t.position_id \
         WHERE p.id = $1 AND p.account_id = $2 AND t.side = 'buy' \
         ORDER BY t.timestamp ASC, t.id ASC LIMIT 1",
    )
    .bind(pos.id)
    .bind(pos.account_id)
    .fetch_optional(&state.db)
    .await?;
    Ok(row.and_then(|(q,)| q))
}

async fn bot_config(state: &AppState, pos: &PositionRow) -> ApiResult<Option<Value>> {
    let Some(id) = pos.bot_id else {
        return Ok(None);
    };
    let row: Option<(Option<Value>,)> = sqlx::query_as(
        "SELECT strategy_config FROM trading.bots WHERE id = $1 AND account_id = $2",
    )
    .bind(id)
    .bind(pos.account_id)
    .fetch_optional(&state.db)
    .await?;
    Ok(row.and_then(|(c,)| c))
}

/// Preview cap for max + grace safety orders. Mirrors the Python
/// `bot_validation_service.SO_PREVIEW_MAX_COUNT` (parity test pins it).
const EDIT_DEAL_SO_CEILING_MAX: i64 = 100;

const SPLIT_PERCENTAGE_KEYS: [&str; 3] = [
    "base_order_percentage",
    "safety_order_percentage",
    "max_btc_usage_percentage",
];

/// Config the engine uses for a position with no snapshot
/// (`build_effective_strategy_config(bot, None)` without its `user_id`):
/// split-budget bots have their percentage keys divided by max_concurrent_deals.
fn seed_effective_config(bot: Option<&Map<String, Value>>, split: bool) -> Map<String, Value> {
    let Some(bot) = bot else {
        return Map::new();
    };
    let mut config = bot.clone();
    let auto = config
        .get("auto_calculate_order_sizes")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    if split && !auto {
        let mcd = config
            .get("max_concurrent_deals")
            .and_then(Value::as_f64)
            .map(|f| f as i64)
            .filter(|v| *v != 0)
            .unwrap_or(1)
            .max(1) as f64;
        for key in SPLIT_PERCENTAGE_KEYS {
            if let Some(v) = config.get(key).and_then(Value::as_f64) {
                config.insert(key.to_string(), json!(v / mcd));
            }
        }
    }
    config
}

/// Add `add` grace orders on top of `grace`; the ceiling is max + new grace.
/// Err carries the ceiling when it exceeds the preview maximum.
fn grace_ceiling(max: i64, grace: i64, add: i64) -> Result<(i64, i64), i64> {
    let new_grace = grace + add;
    let ceiling = max + new_grace;
    if ceiling > EDIT_DEAL_SO_CEILING_MAX {
        Err(ceiling)
    } else {
        Ok((new_grace, ceiling))
    }
}

/// Bot strategy config plus its split-budget flag (for seeding an empty snapshot).
async fn bot_seed(
    state: &AppState,
    pos: &PositionRow,
) -> ApiResult<Option<(Map<String, Value>, bool)>> {
    match pos.bot_id {
        None => Ok(None),
        Some(id) => {
            let row: Option<(Option<Value>, Option<bool>)> = sqlx::query_as(
                "SELECT strategy_config, split_budget_across_pairs FROM trading.bots \
                 WHERE id = $1 AND account_id = $2",
            )
            .bind(id)
            .bind(pos.account_id)
            .fetch_optional(&state.db)
            .await?;
            Ok(row.map(|(c, split)| {
                let map = c.and_then(|v| v.as_object().cloned()).unwrap_or_default();
                (map, split.unwrap_or(false))
            }))
        }
    }
}

/// PATCH /api/positions/{position_id}/settings (deal editing).
async fn update_settings(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, POSITIONS_WRITE)?;
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let (tp, max_so, ttp, ttp_dev, sl_en, sl_pct, add_grace) = match &obj {
        None => (None, None, None, None, None, None, None),
        Some(o) => (
            jbody::opt_float_present(&mut errors, o, "take_profit_percentage", None, None),
            jbody::opt_int_present(&mut errors, o, "max_safety_orders", None, None),
            jbody::opt_bool_present(&mut errors, o, "trailing_take_profit"),
            jbody::opt_float_present(&mut errors, o, "trailing_tp_deviation", None, None),
            jbody::opt_bool_present(&mut errors, o, "stop_loss_enabled"),
            jbody::opt_float_present(&mut errors, o, "stop_loss_percentage", None, None),
            jbody::opt_int_present(&mut errors, o, "add_grace_orders", Some(1), None),
        ),
    };
    errors.finish()?;
    let (tp, max_so, ttp, ttp_dev, sl_en, sl_pct, add_grace) = (
        tp.expect("validated"),
        max_so.expect("validated"),
        ttp.expect("validated"),
        ttp_dev.expect("validated"),
        sl_en.expect("validated"),
        sl_pct.expect("validated"),
        add_grace.expect("validated"),
    );
    if add_grace.is_some() && max_so.is_some() {
        return Err(ApiError::bad_request(
            "ambiguous: add_grace_orders cannot be combined with a changed max_safety_orders",
        ));
    }
    let mut p = Params::new(None);
    let position_id = p.path_int("position_id", &raw_id);
    p.finish()?;
    let position_id = position_id.expect("validated");
    let pos = writable_position(&state, user.user.id, position_id).await?;
    if pos.status.as_deref() != Some("open") {
        return Err(ApiError::bad_request(
            "Can only update settings for open positions",
        ));
    }

    let snapshot = pos
        .strategy_config_snapshot
        .as_ref()
        .and_then(Value::as_object)
        .cloned()
        .unwrap_or_default();
    let mut config: Map<String, Value> = if snapshot.is_empty() {
        let seed = bot_seed(&state, &pos).await?;
        match seed {
            Some((bot_cfg, split)) => seed_effective_config(Some(&bot_cfg), split),
            None => Map::new(),
        }
    } else {
        snapshot
    };
    let mut updated_fields: Vec<String> = Vec::new();
    if let Some(v) = tp {
        let old = config
            .get("take_profit_percentage")
            .cloned()
            .unwrap_or(Value::Null);
        updated_fields.push(format!(
            "take_profit_percentage: {} → {}",
            py_str(&old),
            py_repr_float(v)
        ));
        config.insert("take_profit_percentage".to_string(), json!(v));
    }
    if let Some(v) = max_so {
        let old = config
            .get("max_safety_orders")
            .cloned()
            .unwrap_or(Value::Null);
        updated_fields.push(format!("max_safety_orders: {} → {v}", py_str(&old)));
        config.insert("max_safety_orders".to_string(), json!(v));
    }
    if let Some(v) = ttp {
        let old = config
            .get("trailing_take_profit")
            .cloned()
            .unwrap_or(Value::Null);
        updated_fields.push(format!(
            "trailing_take_profit: {} → {}",
            py_str(&old),
            if v { "True" } else { "False" }
        ));
        config.insert("trailing_take_profit".to_string(), json!(v));
    }
    if let Some(v) = ttp_dev {
        let old = config
            .get("trailing_tp_deviation")
            .cloned()
            .unwrap_or(Value::Null);
        updated_fields.push(format!(
            "trailing_tp_deviation: {} → {}",
            py_str(&old),
            py_repr_float(v)
        ));
        config.insert("trailing_tp_deviation".to_string(), json!(v));
    }
    if let Some(v) = sl_en {
        let old = config
            .get("stop_loss_enabled")
            .cloned()
            .unwrap_or(Value::Null);
        updated_fields.push(format!(
            "stop_loss_enabled: {} → {}",
            py_str(&old),
            if v { "True" } else { "False" }
        ));
        config.insert("stop_loss_enabled".to_string(), json!(v));
    }
    if let Some(v) = sl_pct {
        let old = config
            .get("stop_loss_percentage")
            .cloned()
            .unwrap_or(Value::Null);
        updated_fields.push(format!(
            "stop_loss_percentage: {} → {}",
            py_str(&old),
            py_repr_float(v)
        ));
        config.insert("stop_loss_percentage".to_string(), json!(v));
    }
    let mut grace_info = Map::new();
    if let Some(n) = add_grace {
        let old_grace = config
            .get("grace_safety_orders")
            .and_then(Value::as_i64)
            .unwrap_or(0);
        let max_now = config
            .get("max_safety_orders")
            .and_then(Value::as_i64)
            .unwrap_or(5);
        match grace_ceiling(max_now, old_grace, n) {
            Ok((new_grace, ceiling)) => {
                updated_fields.push(format!("grace_safety_orders: {old_grace} → {new_grace}"));
                config.insert("grace_safety_orders".to_string(), json!(new_grace));
                grace_info.insert("grace_safety_orders".to_string(), json!(new_grace));
                grace_info.insert("safety_order_ceiling".to_string(), json!(ceiling));
            }
            Err(ceiling) => {
                return Err(ApiError::bad_request(format!(
                    "safety order ceiling {ceiling} exceeds the maximum of {EDIT_DEAL_SO_CEILING_MAX}"
                )));
            }
        }
    }
    if updated_fields.is_empty() {
        return Err(ApiError::bad_request("No settings provided to update"));
    }

    // Editing settings only previews a new cap. Applying it is a separate,
    // explicit resize-budget request, as in the Python handler.
    let mut resize_info = Map::new();
    if max_so.is_some() {
        let bot = bot_config(&state, &pos).await?;
        let first_buy = first_buy_quote(&state, &pos).await?;
        let computed = compute_resize_budget(
            Some(&Value::Object(config.clone())),
            bot.as_ref(),
            first_buy,
        )
        .map_err(|e| ApiError::internal(e.0))?;
        let old_budget = pos.max_quote_allowed.unwrap_or(0.0);
        if computed > 0.0 && (old_budget - computed).abs() >= 0.000000015 {
            resize_info.insert(
                "budget_recommendation".to_string(),
                json!({"old_budget": old_budget, "recommended_budget": computed}),
            );
        }
    }
    let updated = sqlx::query(
        "UPDATE trading.positions SET strategy_config_snapshot = $2 WHERE id = $1 AND account_id = $3",
    )
    .bind(pos.id)
    .bind(Value::Object(config.clone()))
    .bind(pos.account_id)
    .execute(&state.db)
    .await?;
    if updated.rows_affected() != 1 {
        return Err(ApiError::not_found("Position not found"));
    }

    let mut resp = Map::new();
    resp.insert(
        "message".to_string(),
        json!(format!(
            "Position {position_id} settings updated successfully"
        )),
    );
    resp.insert("updated_fields".to_string(), json!(updated_fields));
    resp.insert("new_config".to_string(), Value::Object(config));
    resp.extend(resize_info);
    resp.extend(grace_info);
    Ok(Json(Value::Object(resp)))
}

/// POST /api/positions/{position_id}/resize-budget.
async fn resize_budget(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, POSITIONS_WRITE)?;
    let mut p = Params::new(None);
    let position_id = p.path_int("position_id", &raw_id);
    p.finish()?;
    let position_id = position_id.expect("validated");
    let pos = writable_position(&state, user.user.id, position_id).await?;
    if pos.status.as_deref() != Some("open") {
        return Err(ApiError::bad_request("Position is not open"));
    }
    let bot = bot_config(&state, &pos).await?;
    let first_buy = first_buy_quote(&state, &pos).await?;
    let old_max = pos.max_quote_allowed.unwrap_or(0.0);
    let new_max = compute_resize_budget(
        pos.strategy_config_snapshot.as_ref(),
        bot.as_ref(),
        first_buy,
    )
    .map_err(|e| ApiError::internal(e.0))?;
    if new_max <= 0.0 {
        return Err(ApiError::bad_request(
            "Could not compute max deal cost — no base order size found",
        ));
    }
    let updated = sqlx::query(
        "UPDATE trading.positions SET max_quote_allowed = $2 WHERE id = $1 AND account_id = $3",
    )
    .bind(pos.id)
    .bind(new_max)
    .bind(pos.account_id)
    .execute(&state.db)
    .await?;
    if updated.rows_affected() != 1 {
        return Err(ApiError::not_found("Position not found"));
    }
    let product_id = required(pos.product_id, "product_id")?;
    let parts: Vec<&str> = product_id.split('-').collect();
    let quote_currency = if parts.len() >= 2 { parts[1] } else { "BTC" };
    Ok(Json(json!({
        "message": format!("Position {position_id} budget resized"),
        "position_id": pos.id,
        "old_max": old_max,
        "new_max": new_max,
        "quote_currency": quote_currency,
    })))
}

#[derive(sqlx::FromRow)]
struct OpenBudgetRow {
    id: i32,
    bot_id: Option<i32>,
    product_id: Option<String>,
    strategy_config_snapshot: Option<Value>,
    max_quote_allowed: Option<f64>,
}

/// POST /api/positions/resize-all-budgets.
async fn resize_all_budgets(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    require_permission(&user, POSITIONS_WRITE)?;
    let mut p = Params::new(query.as_deref());
    let account_id = p.query_opt_int("account_id");
    p.finish()?;

    let writable_ids = manager_account_ids(&state.db, user.user.id).await?;
    let pinned: Option<i32> = match account_id {
        Some(a) => {
            let aid = id_i32(a)?;
            if !writable_ids.contains(&aid) {
                return Err(ApiError::not_found("Account not found"));
            }
            Some(aid)
        }
        None => None,
    };
    let mut sql = String::from(
        "SELECT id, bot_id, product_id, strategy_config_snapshot, max_quote_allowed \
         FROM trading.positions WHERE status = 'open'",
    );
    if pinned.is_some() {
        sql.push_str(" AND account_id = $1");
    } else {
        sql.push_str(" AND account_id = ANY($1)");
    }
    let positions: Vec<OpenBudgetRow> = match pinned {
        Some(aid) => sqlx::query_as(&sql).bind(aid).fetch_all(&state.db).await?,
        None => {
            let ids = if writable_ids.is_empty() {
                vec![-1]
            } else {
                writable_ids
            };
            sqlx::query_as(&sql).bind(&ids).fetch_all(&state.db).await?
        }
    };

    let bot_ids: Vec<i32> = positions.iter().filter_map(|r| r.bot_id).collect();
    let mut bots_map: HashMap<i32, Option<Value>> = HashMap::new();
    if !bot_ids.is_empty() {
        let rows: Vec<(i32, Option<Value>)> =
            sqlx::query_as("SELECT id, strategy_config FROM trading.bots WHERE id = ANY($1)")
                .bind(&bot_ids)
                .fetch_all(&state.db)
                .await?;
        for (id, cfg) in rows {
            bots_map.insert(id, cfg);
        }
    }
    let pos_ids: Vec<i32> = positions.iter().map(|r| r.id).collect();
    let mut first_buy: HashMap<i32, f64> = HashMap::new();
    if !pos_ids.is_empty() {
        let rows: Vec<(i32, Option<f64>)> = sqlx::query_as(
            "SELECT position_id, quote_amount FROM trading.trades WHERE position_id = ANY($1) \
             AND side = 'buy' ORDER BY timestamp ASC, id ASC",
        )
        .bind(&pos_ids)
        .fetch_all(&state.db)
        .await?;
        for (pid, quote) in rows {
            if let Some(q) = quote
                && !first_buy.contains_key(&pid)
            {
                first_buy.insert(pid, q);
            }
        }
    }

    // Compute everything before writing (a compute failure 500s with nothing
    // persisted, like Python's single commit).
    let mut computed: Vec<(i32, Option<String>, f64, f64)> = Vec::new();
    for row in &positions {
        let bot_cfg = row
            .bot_id
            .and_then(|id| bots_map.get(&id))
            .and_then(|c| c.as_ref());
        let new_max = compute_resize_budget(
            row.strategy_config_snapshot.as_ref(),
            bot_cfg,
            first_buy.get(&row.id).copied(),
        )
        .map_err(|e| ApiError::internal(e.0))?;
        computed.push((
            row.id,
            row.product_id.clone(),
            row.max_quote_allowed.unwrap_or(0.0),
            new_max,
        ));
    }
    let mut results = Vec::new();
    let mut updated_count = 0;
    for (id, pair, old_max, new_max) in computed {
        if new_max > 0.0 {
            if (old_max - new_max).abs() < 0.000000015 {
                continue;
            }
            sqlx::query("UPDATE trading.positions SET max_quote_allowed = $2 WHERE id = $1")
                .bind(id)
                .bind(new_max)
                .execute(&state.db)
                .await?;
            updated_count += 1;
            results.push(json!({"id": id, "pair": pair, "old_max": old_max, "new_max": new_max}));
        } else {
            results.push(json!({"id": id, "pair": pair, "old_max": old_max,
                                "new_max": old_max,
                                "skipped": "Could not compute base order size"}));
        }
    }
    let total = positions.len();
    let message = if updated_count == 0 && results.is_empty() {
        format!("All {total} positions already have correct budgets")
    } else {
        format!("Resized {updated_count} of {total} open positions")
    };
    Ok(Json(json!({
        "message": message,
        "updated_count": updated_count,
        "total_count": total,
        "results": results,
    })))
}

/// POST /api/positions/{position_id}/add-funds (manual safety order).
async fn add_funds(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, POSITIONS_WRITE)?;
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let amount = match &obj {
        None => None,
        Some(o) => jbody::req_float(&mut errors, o, o, "btc_amount", None, None),
    };
    errors.finish()?;
    let amount = amount.expect("validated");
    let mut p = Params::new(None);
    let position_id = p.path_int("position_id", &raw_id);
    p.finish()?;
    let position_id = position_id.expect("validated");
    let pos = writable_position(&state, user.user.id, position_id).await?;
    if pos.status.as_deref() != Some("open") {
        return Err(ApiError::bad_request("Position is not open"));
    }
    let product_id = required(pos.product_id, "product_id")?;
    let quote_currency = product_id.split('-').nth(1).unwrap_or("BTC");
    let spent = required(pos.total_quote_spent, "total_quote_spent")?;
    let max_allowed = required(pos.max_quote_allowed, "max_quote_allowed")?;
    if spent + amount > max_allowed {
        return Err(ApiError::bad_request(format!(
            "Adding {amount:.8} {quote_currency} would exceed max allowed ({max_allowed:.8} {quote_currency})"
        )));
    }
    if !exchange_client_exists(&state.db, pos.account_id).await? {
        return Err(ApiError::service_unavailable(
            "Could not create exchange client for this position's account.",
        ));
    }
    // Price read and buy execution need the live exchange.
    Err(ApiError::internal("add-funds needs a live exchange client"))
}

/// PATCH /api/positions/{position_id}/notes.
async fn update_notes(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, POSITIONS_WRITE)?;
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let notes = match &obj {
        None => None,
        Some(o) => jbody::req_str(&mut errors, o, o, "notes"),
    };
    errors.finish()?;
    let notes = notes.expect("validated");
    let mut p = Params::new(None);
    let position_id = p.path_int("position_id", &raw_id);
    p.finish()?;
    let position_id = position_id.expect("validated");
    let pos = writable_position(&state, user.user.id, position_id).await?;
    sqlx::query("UPDATE trading.positions SET notes = $2 WHERE id = $1")
        .bind(pos.id)
        .bind(&notes)
        .execute(&state.db)
        .await?;
    Ok(Json(json!({
        "message": format!("Notes updated for position {position_id}"),
        "notes": notes,
    })))
}

/// Writable position for the limit-order endpoints (same manager gate as the
/// other mutating routes; read auth like Python's `get_current_user`).
async fn limit_position(
    state: &AppState,
    user_id: i32,
    position_id: i64,
) -> ApiResult<PositionRow> {
    writable_position(state, user_id, position_id).await
}

/// POST /api/positions/{position_id}/limit-close.
async fn limit_close(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, POSITIONS_WRITE)?;
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let (limit_price, time_in_force, end_time) = match &obj {
        None => (None, None, None),
        Some(o) => (
            jbody::req_float(&mut errors, o, o, "limit_price", None, None),
            jbody::default_str(&mut errors, o, "time_in_force", "gtc", None),
            parse_opt_datetime(&mut errors, o, "end_time"),
        ),
    };
    errors.finish()?;
    let (limit_price, time_in_force, end_time) = (
        limit_price.expect("validated"),
        time_in_force.expect("validated"),
        end_time.expect("validated"),
    );
    let mut p = Params::new(None);
    let position_id = p.path_int("position_id", &raw_id);
    p.finish()?;
    let position_id = position_id.expect("validated");
    let pos = limit_position(&state, user.user.id, position_id).await?;
    if pos.status.as_deref() != Some("open") {
        return Err(ApiError::bad_request("Position is not open"));
    }
    if pos.closing_via_limit.unwrap_or(false) {
        return Err(ApiError::bad_request(
            "Position already has a pending limit close order",
        ));
    }
    if !exchange_client_exists(&state.db, pos.account_id).await? {
        return Err(ApiError::service_unavailable(
            "Could not create exchange client for this position's account.",
        ));
    }
    // GTD validation and order placement need the live exchange path.
    let _ = (limit_price, time_in_force, end_time);
    Err(ApiError::internal(
        "limit-close needs a live exchange client",
    ))
}

/// Optional body datetime (`end_time`): absent-or-null is None; anything else
/// must parse like pydantic.
fn parse_opt_datetime(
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
        Some(v) => {
            errors.push(
                json!({"type": "datetime_from_date_parsing", "loc": ["body", name],
                "msg": "Input should be a valid datetime or date, input is not a valid datetime",
                "input": v}),
            );
            None
        }
    }
}

/// GET /api/positions/{position_id}/ticker.
async fn get_ticker(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(None);
    let position_id = p.path_int("position_id", &raw_id);
    p.finish()?;
    let position_id = position_id.expect("validated");
    let pos = limit_position(&state, user.user.id, position_id).await?;
    // The bot's account holds the orders (not the caller's default CEX).
    let bot_id = match pos.bot_id {
        Some(id) => id,
        None => return Err(ApiError::not_found("Bot not found for position")),
    };
    let bot_account: Option<(Option<i32>,)> =
        sqlx::query_as("SELECT account_id FROM trading.bots WHERE id = $1")
            .bind(bot_id)
            .fetch_optional(&state.db)
            .await?;
    let Some((account_id,)) = bot_account else {
        return Err(ApiError::not_found("Bot not found for position"));
    };
    if !exchange_client_exists(&state.db, account_id).await? {
        return Err(ApiError::service_unavailable(
            "Could not create exchange client",
        ));
    }
    Err(ApiError::internal("ticker needs a live exchange client"))
}

/// GET /api/positions/{position_id}/slippage-check.
async fn slippage_check(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(None);
    let position_id = p.path_int("position_id", &raw_id);
    p.finish()?;
    let position_id = position_id.expect("validated");
    let pos = limit_position(&state, user.user.id, position_id).await?;
    if pos.status.as_deref() != Some("open") {
        return Err(ApiError::bad_request("Position is not open"));
    }
    if !exchange_client_exists(&state.db, pos.account_id).await? {
        return Err(ApiError::service_unavailable(
            "Could not create exchange client for this position's account.",
        ));
    }
    Err(ApiError::internal(
        "slippage-check needs a live exchange client",
    ))
}

/// POST /api/positions/{position_id}/cancel-limit-close.
async fn cancel_limit_close(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, POSITIONS_WRITE)?;
    let mut p = Params::new(None);
    let position_id = p.path_int("position_id", &raw_id);
    p.finish()?;
    let position_id = position_id.expect("validated");
    let pos = limit_position(&state, user.user.id, position_id).await?;
    if !pos.closing_via_limit.unwrap_or(false) {
        return Err(ApiError::bad_request(
            "Position does not have a pending limit close order",
        ));
    }
    if !exchange_client_exists(&state.db, pos.account_id).await? {
        return Err(ApiError::service_unavailable(
            "Could not create exchange client for this position's account.",
        ));
    }
    Err(ApiError::internal(
        "cancel-limit-close needs a live exchange client",
    ))
}

/// POST /api/positions/{position_id}/execution-mode.
async fn set_execution_mode(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, POSITIONS_WRITE)?;
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let mode = match &obj {
        None => None,
        Some(o) => jbody::opt_str(&mut errors, o, "mode"),
    };
    errors.finish()?;
    let mode = mode.expect("validated");
    if mode
        .as_deref()
        .is_some_and(|m| m != "market" && m != "post_only_limit")
    {
        let bad = mode.expect("checked");
        return Err(ApiError::bad_request(format!(
            "Invalid mode '{bad}'. Use 'market', 'post_only_limit', or null."
        )));
    }
    let mut p = Params::new(None);
    let position_id = p.path_int("position_id", &raw_id);
    p.finish()?;
    let position_id = position_id.expect("validated");
    let pos = limit_position(&state, user.user.id, position_id).await?;

    let mut canceled = false;
    if pos.closing_via_limit.unwrap_or(false)
        && let Some(order_id) = pos.limit_close_order_id.clone().filter(|s| !s.is_empty())
    {
        // Exchange cancel is best-effort (Python swallows failures); the DB
        // reconcile below always runs.
        if exchange_client_exists(&state.db, pos.account_id).await? {
            // Live cancel would run here; the monitor reconciles regardless.
        }
        sqlx::query(
            "UPDATE trading.pending_orders SET status = 'canceled', canceled_at = $2 \
             WHERE order_id = $1 AND status IN ('pending', 'partially_filled')",
        )
        .bind(&order_id)
        .bind(utcnow())
        .execute(&state.db)
        .await?;
        sqlx::query(
            "UPDATE trading.positions SET execution_override = $2, closing_via_limit = false, \
             limit_close_order_id = NULL WHERE id = $1",
        )
        .bind(pos.id)
        .bind(mode.clone())
        .execute(&state.db)
        .await?;
        canceled = true;
    } else {
        sqlx::query("UPDATE trading.positions SET execution_override = $2 WHERE id = $1")
            .bind(pos.id)
            .bind(mode.clone())
            .execute(&state.db)
            .await?;
    }
    Ok(Json(json!({
        "position_id": pos.id,
        "execution_override": mode,
        "canceled_resting_order": canceled,
    })))
}

/// POST /api/positions/{position_id}/update-limit-close.
async fn update_limit_close(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, POSITIONS_WRITE)?;
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let (new_price, _tif, _end) = match &obj {
        None => (None, None, None),
        Some(o) => (
            jbody::req_float(&mut errors, o, o, "new_limit_price", None, None),
            jbody::opt_str(&mut errors, o, "time_in_force"),
            parse_opt_datetime(&mut errors, o, "end_time"),
        ),
    };
    errors.finish()?;
    let (new_price, _tif, _end) = (
        new_price.expect("validated"),
        _tif.expect("validated"),
        _end.expect("validated"),
    );
    let mut p = Params::new(None);
    let position_id = p.path_int("position_id", &raw_id);
    p.finish()?;
    let position_id = position_id.expect("validated");
    let pos = limit_position(&state, user.user.id, position_id).await?;
    if !pos.closing_via_limit.unwrap_or(false) {
        return Err(ApiError::bad_request(
            "Position does not have a pending limit close order",
        ));
    }
    let order_id = pos.limit_close_order_id.clone().unwrap_or_default();
    let pending: Option<(i32,)> =
        sqlx::query_as("SELECT id FROM trading.pending_orders WHERE order_id = $1")
            .bind(&order_id)
            .fetch_optional(&state.db)
            .await?;
    if pending.is_none() {
        return Err(ApiError::not_found("Pending order not found"));
    }
    if !exchange_client_exists(&state.db, pos.account_id).await? {
        return Err(ApiError::service_unavailable(
            "Could not create exchange client for this position's account.",
        ));
    }
    let _ = new_price;
    Err(ApiError::internal(
        "update-limit-close needs a live exchange client",
    ))
}

// ---------------------------------------------------------------------------
// Panic sell (account-wide emergency liquidation).
// ---------------------------------------------------------------------------

fn panic_tasks() -> &'static Mutex<HashMap<String, Value>> {
    static TASKS: OnceLock<Mutex<HashMap<String, Value>>> = OnceLock::new();
    TASKS.get_or_init(|| Mutex::new(HashMap::new()))
}

fn panic_init(task_id: &str, user_id: i32) {
    let mut tasks = panic_tasks().lock().expect("task store");
    tasks.insert(
        task_id.to_string(),
        json!({
            "task_id": task_id,
            "user_id": user_id,
            "status": "running",
            "phase": "starting",
            "message": "Initializing...",
            "bots_stopped": 0,
            "positions_total": 0,
            "positions_current": 0,
            "positions_acted": 0,
            "positions_failed": 0,
            "portfolio_rebalancer_stopped": false,
            "bot_rebalancer_groups_stopped": 0,
            "auto_buy_stopped": false,
            "min_balances_zeroed": false,
            "conversion_task_id": Value::Null,
            "conversion_status_url": Value::Null,
            "errors": [],
            "progress_pct": 0,
            "started_at": isoformat(&utcnow()),
            "completed_at": Value::Null,
        }),
    );
}

fn panic_update(task_id: &str, patch: Map<String, Value>) {
    let mut tasks = panic_tasks().lock().expect("task store");
    let Some(Value::Object(map)) = tasks.get_mut(task_id) else {
        return;
    };
    for (k, v) in patch {
        map.insert(k, v);
    }
    let total = map
        .get("positions_total")
        .and_then(Value::as_i64)
        .unwrap_or(0);
    let current = map
        .get("positions_current")
        .and_then(Value::as_i64)
        .unwrap_or(0);
    if total > 0 {
        map.insert("progress_pct".to_string(), json!(current * 100 / total));
    }
    if map
        .get("status")
        .and_then(Value::as_str)
        .is_some_and(|s| s == "completed" || s == "failed")
    {
        map.insert("completed_at".to_string(), json!(isoformat(&utcnow())));
    }
}

fn panic_patch(pairs: &[(&str, Value)]) -> Map<String, Value> {
    let mut map = Map::new();
    for (k, v) in pairs {
        map.insert((*k).to_string(), v.clone());
    }
    map
}

/// POST /api/positions/panic-sell-send-mfa.
async fn panic_sell_send_mfa(
    State(state): State<AppState>,
    user: CurrentUser,
) -> ApiResult<Json<Value>> {
    type MfaUser = (
        Option<bool>,
        Option<String>,
        Option<bool>,
        Option<String>,
        Option<String>,
    );
    let row: Option<MfaUser> = sqlx::query_as(
        "SELECT mfa_enabled, totp_secret, mfa_email_enabled, email, display_name \
             FROM auth.users WHERE id = $1",
    )
    .bind(user.user.id)
    .fetch_optional(&state.db)
    .await?;
    let (mfa_enabled, totp_secret, mfa_email_enabled, email, display_name) = match row {
        Some(r) => r,
        None => return Ok(Json(json!({"method": "none"}))),
    };
    if mfa_enabled.unwrap_or(false) && totp_secret.as_deref().is_some_and(|s| !s.is_empty()) {
        return Ok(Json(json!({"method": "totp"})));
    }
    if mfa_email_enabled.unwrap_or(false) {
        sqlx::query(
            "UPDATE auth.email_verification_tokens SET used_at = $2 WHERE user_id = $1 \
             AND token_type = 'action_mfa' AND used_at IS NULL",
        )
        .bind(user.user.id)
        .bind(utcnow())
        .execute(&state.db)
        .await?;
        // 6-digit code; randomness is untestable here (no seed email-MFA user).
        let nanos = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.subsec_nanos())
            .unwrap_or(0);
        let code = format!("{:06}", nanos % 1_000_000);
        let token = uuid::Uuid::new_v4().simple().to_string();
        let expires = utcnow() + chrono::Duration::minutes(10);
        sqlx::query(
            "INSERT INTO auth.email_verification_tokens \
             (user_id, token, verification_code, token_type, expires_at) \
             VALUES ($1, $2, $3, 'action_mfa', $4)",
        )
        .bind(user.user.id)
        .bind(&token)
        .bind(&code)
        .bind(expires)
        .execute(&state.db)
        .await?;
        // Email send is best-effort in Python (failures only logged).
        let email = email.unwrap_or_default();
        let masked = match email.find('@') {
            Some(at) if at > 2 => format!("{}***{}", &email[..2], &email[at..]),
            _ => email,
        };
        let _ = (token, code, display_name);
        return Ok(Json(json!({"method": "email", "masked_email": masked})));
    }
    Ok(Json(json!({"method": "none"})))
}

/// `verify_mfa` for panic-sell: no-op without MFA; email-code path is pure DB.
async fn verify_panic_mfa(
    state: &AppState,
    user_id: i32,
    mfa_code: Option<String>,
) -> ApiResult<()> {
    let row: Option<(Option<bool>, Option<String>, Option<bool>)> = sqlx::query_as(
        "SELECT mfa_enabled, totp_secret, mfa_email_enabled FROM auth.users WHERE id = $1",
    )
    .bind(user_id)
    .fetch_optional(&state.db)
    .await?;
    let Some((mfa_enabled, totp_secret, mfa_email_enabled)) = row else {
        return Ok(());
    };
    if mfa_enabled.unwrap_or(false) && totp_secret.as_deref().is_some_and(|s| !s.is_empty()) {
        match mfa_code {
            None => return Err(ApiError::forbidden("MFA code required")),
            // TOTP verification needs the shared secret + clock; unreachable
            // from this port (no seed TOTP user).
            Some(_) => return Err(ApiError::internal("TOTP verification needs the app server")),
        }
    }
    if mfa_email_enabled.unwrap_or(false) {
        let Some(code) = mfa_code else {
            return Err(ApiError::forbidden("MFA code required"));
        };
        let hit: Option<(i32,)> = sqlx::query_as(
            "SELECT id FROM auth.email_verification_tokens WHERE user_id = $1 \
             AND token_type = 'action_mfa' AND verification_code = $2 AND used_at IS NULL \
             AND expires_at > $3",
        )
        .bind(user_id)
        .bind(&code)
        .bind(utcnow())
        .fetch_optional(&state.db)
        .await?;
        match hit {
            None => return Err(ApiError::forbidden("Invalid or expired MFA code")),
            Some((id,)) => {
                sqlx::query("UPDATE auth.email_verification_tokens SET used_at = $2 WHERE id = $1")
                    .bind(id)
                    .bind(utcnow())
                    .execute(&state.db)
                    .await?;
            }
        }
    }
    Ok(())
}

fn literal_error(name: &str, input: &Value, expected: &str) -> Value {
    json!({"type": "literal_error", "loc": ["body", name],
           "msg": format!("Input should be {expected}"), "input": input,
           "ctx": {"expected": expected}})
}

/// POST /api/positions/panic-sell (task runs synchronously, like Python's
/// BackgroundTasks inside the parity ASGI cycle).
async fn panic_sell(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, POSITIONS_WRITE)?;
    require_permission(&user, "bots:write")?;
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    type Stops = (Option<bool>, Option<bool>, Option<bool>, Option<bool>);
    type PanicBody = (
        Option<i64>,
        Option<String>,
        Option<Option<String>>,
        Stops,
        Option<bool>,
        Option<Option<String>>,
        Option<bool>,
    );
    let (account_id, action, target, stops, zero_min, mfa_code, confirm): PanicBody = match &obj {
        None => (None, None, None, (None, None, None, None), None, None, None),
        Some(o) => {
            let account_id = jbody::req_int(&mut errors, o, o, "account_id", None, None);
            let action = jbody::req_str(&mut errors, o, o, "action");
            let target = jbody::opt_str(&mut errors, o, "target_currency");
            let stops = (
                jbody::opt_bool_default(&mut errors, o, "stop_bots", true),
                jbody::opt_bool_default(&mut errors, o, "stop_portfolio_rebalancer", true),
                jbody::opt_bool_default(&mut errors, o, "stop_bot_rebalancer", true),
                jbody::opt_bool_default(&mut errors, o, "stop_auto_buy", true),
            );
            let zero_min = jbody::opt_bool_default(&mut errors, o, "zero_min_balances", true);
            let mfa_code = jbody::opt_str(&mut errors, o, "mfa_code");
            let confirm = jbody::opt_bool_default(&mut errors, o, "confirm", false);
            (
                account_id, action, target, stops, zero_min, mfa_code, confirm,
            )
        }
    };
    // Literal validation joins the 422 collection (pydantic validates the
    // whole body before the handler runs).
    let action = match action {
        Some(a) if a == "cancel" || a == "sell" => Some(a),
        _ => {
            if let Some(o) = obj.as_ref()
                && action.is_some()
            {
                errors.push(literal_error(
                    "action",
                    o.get("action").unwrap_or(&Value::Null),
                    "'cancel' or 'sell'",
                ));
            }
            None
        }
    };
    let target = match target {
        // Absent or explicit null clears to None (no body means errors exist).
        None => None,
        Some(None) => Some(None),
        Some(Some(c)) if c == "USD" || c == "USDC" || c == "USDT" || c == "BTC" || c == "ETH" => {
            Some(Some(c))
        }
        Some(Some(_)) => {
            errors.push(literal_error(
                "target_currency",
                obj.as_ref()
                    .expect("checked")
                    .get("target_currency")
                    .unwrap_or(&Value::Null),
                "'USD', 'USDC', 'USDT', 'BTC' or 'ETH'",
            ));
            None
        }
    };
    errors.finish()?;
    let (
        account_id,
        action,
        target,
        stop_bots,
        stop_pr,
        stop_br,
        stop_ab,
        zero_min,
        mfa_code,
        confirm,
    ) = (
        account_id.expect("validated"),
        action.expect("validated"),
        target.expect("validated"),
        stops.0.expect("validated"),
        stops.1.expect("validated"),
        stops.2.expect("validated"),
        stops.3.expect("validated"),
        zero_min.expect("validated"),
        mfa_code.expect("validated"),
        confirm.expect("validated"),
    );
    if !confirm {
        return Err(ApiError::bad_request("confirm must be true"));
    }
    verify_panic_mfa(&state, user.user.id, mfa_code).await?;

    let account_id = id_i32(account_id)?;
    let writable = manager_account_ids(&state.db, user.user.id).await?;
    if !writable.contains(&account_id) {
        return Err(ApiError::forbidden("Not authorized for this account"));
    }

    let task_id = uuid::Uuid::new_v4().to_string();
    panic_init(&task_id, user.user.id);
    run_panic_sell(
        &state,
        PanicOpts {
            task_id: &task_id,
            account_id,
            action: &action,
            target_currency: target.as_deref(),
            stop_bots,
            stop_pr,
            stop_br,
            stop_ab,
            zero_min,
        },
    )
    .await;
    Ok(Json(json!({
        "task_id": task_id,
        "message": "Panic sell initiated",
        "status_url": format!("/api/positions/panic-sell-status/{task_id}"),
    })))
}

#[derive(sqlx::FromRow)]
struct PanicBotRow {
    id: i32,
    last_started_at: Option<NaiveDateTime>,
    total_running_seconds: Option<f64>,
}

#[derive(sqlx::FromRow)]
struct PanicAccountRow {
    rebalance_enabled: Option<bool>,
    auto_buy_enabled: Option<bool>,
    auto_buy_usd_enabled: Option<bool>,
    auto_buy_usdc_enabled: Option<bool>,
    auto_buy_usdt_enabled: Option<bool>,
    min_balance_usd: Option<f64>,
    min_balance_btc: Option<f64>,
    min_balance_eth: Option<f64>,
    min_balance_usdc: Option<f64>,
    min_balance_usdt: Option<f64>,
}

struct PanicOpts<'a> {
    task_id: &'a str,
    account_id: i32,
    action: &'a str,
    target_currency: Option<&'a str>,
    stop_bots: bool,
    stop_pr: bool,
    stop_br: bool,
    stop_ab: bool,
    zero_min: bool,
}

async fn run_panic_sell(state: &AppState, opts: PanicOpts<'_>) {
    let task_id = opts.task_id;
    let account_id = opts.account_id;
    let action = opts.action;
    let target_currency = opts.target_currency;
    let stop_bots = opts.stop_bots;
    let stop_pr = opts.stop_pr;
    let stop_br = opts.stop_br;
    let stop_ab = opts.stop_ab;
    let zero_min = opts.zero_min;
    let mut errors: Vec<String> = Vec::new();

    let mut bots_stopped = 0;
    if stop_bots {
        panic_update(
            task_id,
            panic_patch(&[
                ("phase", json!("stopping_bots")),
                ("message", json!("Stopping all active bots...")),
            ]),
        );
        let bots: Vec<PanicBotRow> = sqlx::query_as(
            "SELECT id, last_started_at, total_running_seconds FROM trading.bots \
             WHERE account_id = $1 AND is_active IS TRUE",
        )
        .bind(account_id)
        .fetch_all(&state.db)
        .await
        .unwrap_or_default();
        let now = utcnow();
        for bot in &bots {
            let total = bot.total_running_seconds.unwrap_or(0.0)
                + bot
                    .last_started_at
                    .map(|started| (now - started).num_milliseconds() as f64 / 1000.0)
                    .unwrap_or(0.0);
            if sqlx::query(
                "UPDATE trading.bots SET is_active = false, last_started_at = NULL, \
                 updated_at = $2, total_running_seconds = $3 WHERE id = $1",
            )
            .bind(bot.id)
            .bind(now)
            .bind(total)
            .execute(&state.db)
            .await
            .is_err()
            {
                errors.push(format!("Failed to stop bot {}", bot.id));
            } else {
                bots_stopped += 1;
            }
        }
        // cancel_pending_for_bots: no exchange client offline means skip.
        panic_update(
            task_id,
            panic_patch(&[("bots_stopped", json!(bots_stopped))]),
        );
    }

    panic_update(
        task_id,
        panic_patch(&[
            ("phase", json!("stopping_rebalancers")),
            ("message", json!("Disabling rebalancers and auto-buy...")),
        ]),
    );
    let mut pr_stopped = false;
    let mut br_stopped = 0;
    let mut ab_stopped = false;
    let mut min_zeroed = false;
    if stop_pr || stop_ab || zero_min {
        let account: Option<PanicAccountRow> = sqlx::query_as(
            "SELECT rebalance_enabled, auto_buy_enabled, auto_buy_usd_enabled, \
                 auto_buy_usdc_enabled, auto_buy_usdt_enabled, min_balance_usd, min_balance_btc, \
                 min_balance_eth, min_balance_usdc, min_balance_usdt \
                 FROM trading.accounts WHERE id = $1",
        )
        .bind(account_id)
        .fetch_optional(&state.db)
        .await
        .unwrap_or(None);
        if let Some(acc) = account {
            let rebalance = if stop_pr && acc.rebalance_enabled.unwrap_or(false) {
                pr_stopped = true;
                false
            } else {
                acc.rebalance_enabled.unwrap_or(false)
            };
            if stop_ab {
                ab_stopped = true;
            }
            if zero_min {
                min_zeroed = true;
            }
            let auto = !stop_ab;
            let zero = !zero_min;
            if sqlx::query(
                "UPDATE trading.accounts SET rebalance_enabled = $2, auto_buy_enabled = $3, \
                 auto_buy_usd_enabled = $4, auto_buy_usdc_enabled = $5, \
                 auto_buy_usdt_enabled = $6, min_balance_usd = $7, min_balance_btc = $8, \
                 min_balance_eth = $9, min_balance_usdc = $10, min_balance_usdt = $11 \
                 WHERE id = $1",
            )
            .bind(account_id)
            .bind(rebalance)
            .bind(if auto {
                acc.auto_buy_enabled.unwrap_or(false)
            } else {
                false
            })
            .bind(if auto {
                acc.auto_buy_usd_enabled.unwrap_or(false)
            } else {
                false
            })
            .bind(if auto {
                acc.auto_buy_usdc_enabled.unwrap_or(false)
            } else {
                false
            })
            .bind(if auto {
                acc.auto_buy_usdt_enabled.unwrap_or(false)
            } else {
                false
            })
            .bind(if zero {
                acc.min_balance_usd.unwrap_or(0.0)
            } else {
                0.0
            })
            .bind(if zero {
                acc.min_balance_btc.unwrap_or(0.0)
            } else {
                0.0
            })
            .bind(if zero {
                acc.min_balance_eth.unwrap_or(0.0)
            } else {
                0.0
            })
            .bind(if zero {
                acc.min_balance_usdc.unwrap_or(0.0)
            } else {
                0.0
            })
            .bind(if zero {
                acc.min_balance_usdt.unwrap_or(0.0)
            } else {
                0.0
            })
            .execute(&state.db)
            .await
            .is_err()
            {
                errors.push("Failed to update account settings: database error".to_string());
            }
            // In-memory gate clears are process-local no-ops here.
        }
    }
    if stop_br {
        let groups: Vec<(i32,)> = sqlx::query_as(
            "SELECT id FROM trading.bot_rebalancer_groups WHERE account_id = $1 AND enabled IS TRUE",
        )
        .bind(account_id)
        .fetch_all(&state.db)
        .await
        .unwrap_or_default();
        for (gid,) in &groups {
            if sqlx::query("UPDATE trading.bot_rebalancer_groups SET enabled = false WHERE id = $1")
                .bind(gid)
                .execute(&state.db)
                .await
                .is_ok()
            {
                br_stopped += 1;
            } else {
                errors.push(format!("Failed to stop bot rebalancer group {gid}"));
            }
        }
    }
    panic_update(
        task_id,
        panic_patch(&[
            ("portfolio_rebalancer_stopped", json!(pr_stopped)),
            ("bot_rebalancer_groups_stopped", json!(br_stopped)),
            ("auto_buy_stopped", json!(ab_stopped)),
            ("min_balances_zeroed", json!(min_zeroed)),
        ]),
    );

    panic_update(
        task_id,
        panic_patch(&[
            ("phase", json!("closing_positions")),
            ("message", json!("Loading open positions...")),
        ]),
    );
    let positions: Vec<(i32,)> = sqlx::query_as(
        "SELECT id FROM trading.positions WHERE account_id = $1 AND status = 'open'",
    )
    .bind(account_id)
    .fetch_all(&state.db)
    .await
    .unwrap_or_default();
    let total = positions.len() as i64;
    panic_update(
        task_id,
        panic_patch(&[
            ("positions_total", json!(total)),
            ("message", json!(format!("Closing {total} positions..."))),
        ]),
    );
    if action == "cancel" {
        // No exchange client offline: skip the resting-order cancel, mark all.
        let now = utcnow();
        let mut acted = 0;
        let mut failed = 0;
        for (idx, (pid,)) in positions.iter().enumerate() {
            if sqlx::query(
                "UPDATE trading.positions SET status = 'cancelled', closed_at = $2 WHERE id = $1",
            )
            .bind(pid)
            .bind(now)
            .execute(&state.db)
            .await
            .is_ok()
            {
                acted += 1;
            } else {
                failed += 1;
                errors.push(format!("Cancel #{pid}: database error"));
            }
            panic_update(
                task_id,
                panic_patch(&[
                    ("positions_current", json!((idx + 1) as i64)),
                    ("positions_acted", json!(acted)),
                    ("positions_failed", json!(failed)),
                    (
                        "message",
                        json!(format!("Cancelling {}/{}...", idx + 1, total)),
                    ),
                ]),
            );
        }
        let verb = "cancelled";
        panic_update(
            task_id,
            panic_patch(&[
                ("status", json!("completed")),
                ("phase", json!("completed")),
                (
                    "message",
                    json!(format!(
                        "Complete: {bots_stopped} bots stopped, {acted} positions {verb}"
                    )),
                ),
                ("errors", json!(errors)),
                ("positions_current", json!(total)),
            ]),
        );
    } else if action == "sell" {
        // Offline there is never a client; without one Python marks the task
        // failed here and aborts (conversion never triggers).
        if !exchange_client_exists(&state.db, Some(account_id))
            .await
            .unwrap_or(false)
        {
            panic_update(
                task_id,
                panic_patch(&[
                    ("status", json!("failed")),
                    ("message", json!("No exchange client for account")),
                ]),
            );
            return;
        }
        panic_update(
            task_id,
            panic_patch(&[
                ("status", json!("failed")),
                ("message", json!("Live market sells need the app server")),
            ]),
        );
        let _ = target_currency;
    }
}

/// GET /api/positions/panic-sell-status/{task_id}.
async fn get_panic_sell_status(
    State(_state): State<AppState>,
    user: CurrentUser,
    Path(task_id): Path<String>,
) -> ApiResult<Json<Value>> {
    let tasks = panic_tasks().lock().expect("task store");
    let Some(progress) = tasks.get(&task_id) else {
        return Err(ApiError::not_found("Task not found"));
    };
    if progress
        .get("user_id")
        .and_then(Value::as_i64)
        .is_some_and(|uid| uid != 0 && uid != i64::from(user.user.id))
    {
        return Err(ApiError::forbidden("Not authorized for this task"));
    }
    Ok(Json(progress.clone()))
}

#[cfg(test)]
mod page_summary_tests {
    use super::*;

    #[test]
    fn page_summary_body_keeps_python_panel_order() {
        let body = page_summary_body(json!({"a": 1}), json!({"b": 2}), json!({"c": 3}));
        let keys: Vec<&str> = body
            .as_object()
            .expect("object")
            .keys()
            .map(String::as_str)
            .collect();
        assert_eq!(keys, ["completed_stats", "realized_pnl", "balances"]);
        assert_eq!(body["balances"]["c"], 3);
    }

    #[test]
    fn page_summary_cache_round_trips_per_user_and_account() {
        // The process-wide cache honours the parity switch; skip when set.
        if std::env::var(portfolio_cache::CACHE_OFF_ENV).is_ok_and(|v| !v.is_empty() && v != "0") {
            return;
        }
        let cache = portfolio_cache::global();
        let key = portfolio_cache::positions_summary_key(910, 7);
        cache.set_body(
            &key,
            json!({"x": 1}),
            portfolio_cache::POSITIONS_SUMMARY_TTL,
        );
        assert_eq!(cache.get_body(&key), Some(json!({"x": 1})));
        // Same account under another user, and another account of the same
        // user, never see the entry.
        assert!(
            cache
                .get_body(&portfolio_cache::positions_summary_key(911, 7))
                .is_none()
        );
        assert!(
            cache
                .get_body(&portfolio_cache::positions_summary_key(910, 8))
                .is_none()
        );
    }
}

#[cfg(test)]
mod exit_progress_tests {
    use super::*;

    fn dt(s: &str) -> NaiveDateTime {
        NaiveDateTime::parse_from_str(s, "%Y-%m-%d %H:%M:%S").unwrap()
    }

    fn trade(ts: &str, side: &str, quote: f64, base: f64, tt: &str) -> ExitProgressTrade {
        (
            Some(dt(ts)),
            Some(side.to_string()),
            Some(quote),
            Some(base),
            Some(tt.to_string()),
        )
    }

    #[test]
    fn progress_sums_chunks_since_last_buy() {
        // Mirrors seeded position 108: one buy, two partial sells after it.
        let trades = vec![
            trade("2026-09-04 10:00:00", "buy", 60.0, 2.0, "initial"),
            trade("2026-09-04 12:00:00", "sell", 16.5, 0.5, "partial_sell"),
            trade("2026-09-04 13:00:00", "sell", 17.0, 0.5, "partial_sell"),
        ];
        let got = progress_from_trades(&trades, 2.0).unwrap().unwrap();
        assert_eq!(got["sold_base"], json!(1.0));
        assert_eq!(got["chunks"], json!(2));
        assert_eq!(got["avg_price"], json!(33.5));
        assert_eq!(got["remaining_base"], json!(2.0));
        assert_eq!(got["started_at"], json!("2026-09-04T12:00:00"));
        assert_eq!(got["last_chunk_at"], json!("2026-09-04T13:00:00"));
        assert_eq!(got["is_dust_remainder"], json!(false));
    }

    #[test]
    fn progress_ignores_sells_before_last_buy() {
        let trades = vec![
            trade("2026-09-04 09:00:00", "sell", 10.0, 1.0, "partial_sell"),
            trade("2026-09-04 10:00:00", "buy", 60.0, 2.0, "initial"),
            trade("2026-09-04 12:00:00", "sell", 16.5, 0.5, "partial_sell"),
        ];
        let got = progress_from_trades(&trades, 2.0).unwrap().unwrap();
        assert_eq!(got["chunks"], json!(1));
        assert_eq!(got["sold_base"], json!(0.5));
    }

    #[test]
    fn progress_none_without_chunks() {
        let trades = vec![trade("2026-09-04 10:00:00", "buy", 60.0, 2.0, "initial")];
        assert!(progress_from_trades(&trades, 2.0).unwrap().is_none());
        assert!(progress_from_trades(&[], 0.0).unwrap().is_none());
    }

    #[test]
    fn ladder_renders_latest_generation_sorted() {
        let t0 = dt("2026-09-01 12:00:00");
        let t1 = dt("2026-09-02 12:00:00");
        // DESC input order (rows[0] is the latest generation).
        let rows = vec![
            // latest generation, unsorted input
            (
                36.0,
                Some(1.0),
                Some(0.0),
                Some("pending".to_string()),
                t1,
                3,
            ),
            (
                35.0,
                Some(1.0),
                Some(0.0),
                Some("pending".to_string()),
                t1,
                2,
            ),
            // older generation: ignored even though partially filled
            (
                30.0,
                Some(1.0),
                Some(0.5),
                Some("placed".to_string()),
                t0,
                1,
            ),
        ];
        let steps = render_ladder_steps(&rows);
        assert_eq!(steps.len(), 2);
        assert_eq!(steps[0]["price"], json!(35.0));
        assert_eq!(steps[1]["price"], json!(36.0));
        assert_eq!(steps[0]["status"], json!("placed"));
        // No created_at: LadderStep has no such field (pydantic drops it).
        assert!(steps[0].get("created_at").is_none());
    }

    #[test]
    fn ladder_hides_abandoned_generation() {
        let t0 = dt("2026-09-01 12:00:00");
        let rows = vec![
            (
                27.0,
                Some(1.0),
                Some(0.0),
                Some("cancelled".to_string()),
                t0,
                1,
            ),
            (
                28.0,
                Some(1.0),
                Some(0.0),
                Some("expired".to_string()),
                t0,
                2,
            ),
        ];
        assert!(render_ladder_steps(&rows).is_empty());
        // A partial fill rescues the generation from the hide rule.
        let rows = vec![
            (
                27.0,
                Some(1.0),
                Some(0.5),
                Some("cancelled".to_string()),
                t0,
                1,
            ),
            (
                28.0,
                Some(1.0),
                Some(0.0),
                Some("cancelled".to_string()),
                t0,
                2,
            ),
        ];
        assert_eq!(render_ladder_steps(&rows).len(), 2);
    }
}

#[cfg(test)]
mod edit_deal_grace_tests {
    use super::*;

    fn obj(v: Value) -> Map<String, Value> {
        v.as_object().cloned().expect("object")
    }

    #[test]
    fn seed_without_bot_is_empty() {
        assert!(seed_effective_config(None, false).is_empty());
    }

    #[test]
    fn seed_split_budget_divides_percentage_keys_like_the_engine() {
        let bot = obj(json!({
            "base_order_percentage": 10.0, "safety_order_percentage": 6.0,
            "max_concurrent_deals": 2, "max_safety_orders": 4, "take_profit_percentage": 2.0,
        }));
        let seeded = seed_effective_config(Some(&bot), true);
        assert_eq!(seeded["base_order_percentage"], json!(5.0));
        assert_eq!(seeded["safety_order_percentage"], json!(3.0));
        assert_eq!(seeded["max_safety_orders"], json!(4));
        assert_eq!(seeded["take_profit_percentage"], json!(2.0));
        assert!(!seeded.contains_key("user_id"));
    }

    #[test]
    fn seed_without_split_keeps_raw_values() {
        let bot = obj(json!({"base_order_percentage": 10.0, "max_concurrent_deals": 2}));
        assert_eq!(
            seed_effective_config(Some(&bot), false)["base_order_percentage"],
            json!(10.0)
        );
    }

    #[test]
    fn seed_auto_calculated_sizes_are_not_divided() {
        let bot = obj(json!({
            "base_order_percentage": 10.0, "max_concurrent_deals": 2,
            "auto_calculate_order_sizes": true,
        }));
        assert_eq!(
            seed_effective_config(Some(&bot), true)["base_order_percentage"],
            json!(10.0)
        );
    }

    #[test]
    fn grace_ceiling_adds_and_reports_the_ceiling() {
        assert_eq!(grace_ceiling(4, 1, 2), Ok((3, 7)));
    }

    #[test]
    fn grace_ceiling_at_the_preview_max_is_allowed() {
        assert_eq!(grace_ceiling(4, 95, 1), Ok((96, 100)));
    }

    #[test]
    fn grace_ceiling_one_over_the_preview_max_is_rejected() {
        assert!(grace_ceiling(4, 96, 1).is_err());
    }
}
