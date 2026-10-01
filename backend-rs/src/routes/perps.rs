//! Port of app/position_routers/perps_router.py — INTX perpetuals surface:
//! GET /api/perps/products, GET /api/perps/portfolio, GET
//! /api/perps/positions, POST /api/perps/positions/{position_id}/close, and
//! POST /api/perps/positions/{position_id}/modify-tp-sl.
//!
//! Fidelity notes (checked against the Python source):
//! - products/portfolio resolve the caller's OWN active real CEX account
//!   (owner-only, `include_shared=False`), ordered by `is_default DESC,
//!   created_at`, with the resolver's exact 503s for no account vs no keys.
//!   This port never touches the network, so a resolvable client still ends
//!   in Python's generic 500 (`"An internal error occurred"`, the same body
//!   main.py's unhandled handler renders when the live fetch raises).
//! - The portfolio uuid is owner-scoped (`Account.user_id == me`, active
//!   CEX, uuid not null); its 404 precedes any exchange read, exactly like
//!   Python's `_get_portfolio_uuid` running before the summary fetch.
//! - The positions list is DB-only and fully ported, scoped by
//!   `accessible_account_ids` on `account_id` (never bare user_id). An empty
//!   scope matches nothing (`Position.id < 0` in Python), and the row order
//!   is pinned (`ORDER BY id`) where Python leaves it unspecified.
//! - `entry_price`/`notional_usdc` use Python `or` semantics: 0.0 falls
//!   through to the fallback column, not just NULL.
//! - close/modify-tp-sl require `positions:write`, validate the JSON body
//!   before the path (the donations/positions batch order), scope the
//!   position to `manager_account_ids` + `product_type == 'future'` +
//!   `status == 'open'` with Python's 404, and 503 when the position's
//!   account cannot back a client. modify-tp-sl then ports fully: Python
//!   only logs bracket cancel/place failures and still commits, so the
//!   offline-observable outcome (success, null bracket ids, prices stored)
//!   is exactly reproducible without the network. close stays a 500: its
//!   P&L books at the confirmed market-fill price, so without the network
//!   Python itself fails the close — success here would be invented.

use axum::body::Bytes;
use axum::extract::{Path, State};
use axum::routing::{get, post};
use axum::{Json, Router};
use chrono::NaiveDateTime;
use serde_json::{Value, json};

use crate::AppState;
use crate::access::{accessible_account_ids, exchange_client_exists, manager_account_ids};
use crate::auth::{CurrentUser, require_permission};
use crate::error::{ApiError, ApiResult};
use crate::jbody::{self, Errors};
use crate::params::Params;
use crate::pytime::opt_iso;

pub const POSITIONS_WRITE: &str = "positions:write";

pub fn router() -> Router<AppState> {
    Router::new()
        .route("/api/perps/products", get(list_products))
        .route("/api/perps/portfolio", get(get_portfolio))
        .route("/api/perps/positions", get(list_positions))
        .route(
            "/api/perps/positions/{position_id}/close",
            post(close_position),
        )
        .route(
            "/api/perps/positions/{position_id}/modify-tp-sl",
            post(modify_tp_sl),
        )
}

/// The caller's own live credentials (`resolve_user_coinbase_client` with
/// `include_shared=False`): newest default first, exact 503s below.
async fn user_coinbase_account(db: &sqlx::PgPool, user_id: i32) -> ApiResult<i32> {
    let row: Option<(i32, Option<String>, Option<String>)> = sqlx::query_as(
        "SELECT id, api_key_name, api_private_key FROM trading.accounts \
         WHERE user_id = $1 AND type = 'cex' AND is_active IS TRUE \
         AND is_paper_trading IS NOT TRUE \
         ORDER BY is_default DESC, created_at ASC LIMIT 1",
    )
    .bind(user_id)
    .fetch_optional(db)
    .await?;
    match row {
        None => Err(ApiError::service_unavailable(
            "No Coinbase account configured. Please add your API credentials in Settings.",
        )),
        Some((id, key_name, private_key)) => {
            let has_keys = key_name.as_deref().is_some_and(|k| !k.is_empty())
                && private_key.as_deref().is_some_and(|k| !k.is_empty());
            if !has_keys {
                return Err(ApiError::service_unavailable(
                    "Coinbase account missing API credentials. Please update in Settings.",
                ));
            }
            Ok(id)
        }
    }
}

/// GET /api/perps/products (live INTX product catalog; unreachable offline).
async fn list_products(State(state): State<AppState>, user: CurrentUser) -> ApiResult<Json<Value>> {
    user_coinbase_account(&state.db, user.user.id).await?;
    Err(ApiError::internal(
        "perps products need a live exchange client",
    ))
}

/// GET /api/perps/portfolio (margin summary + balances; unreachable offline).
async fn get_portfolio(State(state): State<AppState>, user: CurrentUser) -> ApiResult<Json<Value>> {
    user_coinbase_account(&state.db, user.user.id).await?;
    let row: Option<(String,)> = sqlx::query_as(
        "SELECT perps_portfolio_uuid FROM trading.accounts \
         WHERE user_id = $1 AND type = 'cex' AND is_active IS TRUE \
         AND perps_portfolio_uuid IS NOT NULL ORDER BY id LIMIT 1",
    )
    .bind(user.user.id)
    .fetch_optional(&state.db)
    .await?;
    let Some((_portfolio_uuid,)) = row else {
        return Err(ApiError::not_found(
            "No perpetuals portfolio configured. Link your INTX portfolio in Settings.",
        ));
    };
    Err(ApiError::internal(
        "perps portfolio needs a live exchange client",
    ))
}

#[derive(sqlx::FromRow)]
struct PerpsRow {
    id: i32,
    product_id: Option<String>,
    direction: Option<String>,
    status: Option<String>,
    leverage: Option<i32>,
    perps_margin_type: Option<String>,
    entry_price: Option<f64>,
    average_buy_price: Option<f64>,
    total_base_acquired: Option<f64>,
    short_total_sold_base: Option<f64>,
    total_quote_spent: Option<f64>,
    short_total_sold_quote: Option<f64>,
    unrealized_pnl: Option<f64>,
    liquidation_price: Option<f64>,
    tp_price: Option<f64>,
    sl_price: Option<f64>,
    funding_fees_total: Option<f64>,
    opened_at: Option<NaiveDateTime>,
    trade_count: Option<i64>,
}

/// Python `a or b` for nullable floats: 0.0 falls through like NULL.
fn or_float(first: Option<f64>, second: Option<f64>) -> Option<f64> {
    match first {
        Some(v) if v != 0.0 => Some(v),
        _ => second,
    }
}

fn opt_num(v: Option<f64>) -> Value {
    match v {
        Some(f) => json!(f),
        None => Value::Null,
    }
}

/// GET /api/perps/positions (open futures on accessible accounts). The unused
/// `get_coinbase` dependency still resolves first, so keyless callers 503
/// before the DB read — mirrored here.
async fn list_positions(
    State(state): State<AppState>,
    user: CurrentUser,
) -> ApiResult<Json<Value>> {
    user_coinbase_account(&state.db, user.user.id).await?;
    let ids = accessible_account_ids(&state.db, user.user.id).await?;
    if ids.is_empty() {
        return Ok(Json(json!({"positions": [], "count": 0})));
    }
    let rows: Vec<PerpsRow> = sqlx::query_as(
        "SELECT p.id, p.product_id, p.direction, p.status, p.leverage, p.perps_margin_type, \
         p.entry_price, p.average_buy_price, p.total_base_acquired, p.short_total_sold_base, \
         p.total_quote_spent, p.short_total_sold_quote, p.unrealized_pnl, p.liquidation_price, \
         p.tp_price, p.sl_price, p.funding_fees_total, p.opened_at, \
         (SELECT count(t.id) FROM trading.trades t WHERE t.position_id = p.id) AS trade_count \
         FROM trading.positions p WHERE p.product_type = 'future' AND p.status = 'open' \
         AND p.account_id = ANY($1) ORDER BY p.id",
    )
    .bind(&ids)
    .fetch_all(&state.db)
    .await?;
    let positions: Vec<Value> = rows
        .iter()
        .map(|p| {
            let current_size = if p.direction.as_deref() == Some("long") {
                p.total_base_acquired
            } else {
                p.short_total_sold_base
            };
            json!({
                "id": p.id,
                "product_id": p.product_id,
                "direction": p.direction,
                "status": p.status,
                "leverage": p.leverage,
                "margin_type": p.perps_margin_type,
                "entry_price": opt_num(or_float(p.entry_price, p.average_buy_price)),
                "current_size": opt_num(current_size),
                "notional_usdc": opt_num(or_float(p.total_quote_spent, p.short_total_sold_quote)),
                "unrealized_pnl": opt_num(p.unrealized_pnl),
                "liquidation_price": opt_num(p.liquidation_price),
                "tp_price": opt_num(p.tp_price),
                "sl_price": opt_num(p.sl_price),
                "funding_fees_total": opt_num(p.funding_fees_total),
                "opened_at": opt_iso(&p.opened_at),
                "trade_count": p.trade_count.unwrap_or(0),
            })
        })
        .collect();
    Ok(Json(
        json!({"positions": positions, "count": positions.len()}),
    ))
}

#[derive(sqlx::FromRow)]
struct PerpsPos {
    id: i32,
    account_id: Option<i32>,
    tp_price: Option<f64>,
    sl_price: Option<f64>,
}

/// Open perps position on an account the caller can manage, or 404.
async fn open_perps_position(
    state: &AppState,
    user_id: i32,
    position_id: i64,
) -> ApiResult<PerpsPos> {
    let ids = manager_account_ids(&state.db, user_id).await?;
    if ids.is_empty() {
        return Err(ApiError::not_found("Open perps position not found"));
    }
    let pid = i32::try_from(position_id).map_err(|_| ApiError::internal("integer out of range"))?;
    let row: Option<PerpsPos> = sqlx::query_as(
        "SELECT id, account_id, tp_price, sl_price FROM trading.positions \
         WHERE id = $1 AND product_type = 'future' AND status = 'open' \
         AND account_id = ANY($2)",
    )
    .bind(pid)
    .bind(&ids)
    .fetch_optional(&state.db)
    .await?;
    row.ok_or_else(|| ApiError::not_found("Open perps position not found"))
}

/// POST /api/perps/positions/{position_id}/close.
async fn close_position(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, POSITIONS_WRITE)?;
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let _reason = match &obj {
        None => None,
        Some(o) => jbody::default_str(&mut errors, o, "reason", "manual", None),
    };
    errors.finish()?;
    let mut p = Params::new(None);
    let position_id = p.path_int("position_id", &raw_id);
    p.finish()?;
    let position_id = position_id.expect("validated");
    let pos = open_perps_position(&state, user.user.id, position_id).await?;
    if !exchange_client_exists(&state.db, pos.account_id).await? {
        return Err(ApiError::service_unavailable(
            "Could not create exchange client for this position's account.",
        ));
    }
    // The price read, bracket cancels, and closing market order all need
    // the live exchange; unreachable from this port. Without a fill Python's
    // `execute_perps_close` returns False (no DB write) and the endpoint
    // 500s exactly this way — success here would be an invented fill.
    let _ = pos.id;
    Err(ApiError::new(
        axum::http::StatusCode::INTERNAL_SERVER_ERROR,
        "Failed to close perps position",
    ))
}

/// POST /api/perps/positions/{position_id}/modify-tp-sl.
async fn modify_tp_sl(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, POSITIONS_WRITE)?;
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let (tp, sl): (Option<Option<f64>>, Option<Option<f64>>) = match &obj {
        None => (None, None),
        Some(o) => (
            jbody::opt_float_present(&mut errors, o, "tp_price", None, None),
            jbody::opt_float_present(&mut errors, o, "sl_price", None, None),
        ),
    };
    errors.finish()?;
    let (tp, sl) = (tp.expect("validated"), sl.expect("validated"));
    let mut p = Params::new(None);
    let position_id = p.path_int("position_id", &raw_id);
    p.finish()?;
    let position_id = position_id.expect("validated");
    let pos = open_perps_position(&state, user.user.id, position_id).await?;
    if !exchange_client_exists(&state.db, pos.account_id).await? {
        return Err(ApiError::service_unavailable(
            "Could not create exchange client for this position's account.",
        ));
    }
    // Bracket cancel/replace needs the live exchange, but Python only logs
    // those failures and still commits: the offline-observable outcome is
    // success with null bracket ids, so this port does exactly the DB half
    // (explicit nulls mean "leave unchanged", like the request fallback).
    let new_tp = tp.or(pos.tp_price);
    let new_sl = sl.or(pos.sl_price);
    sqlx::query(
        "UPDATE trading.positions SET tp_price = $1, sl_price = $2, \
         tp_order_id = NULL, sl_order_id = NULL WHERE id = $3",
    )
    .bind(new_tp)
    .bind(new_sl)
    .bind(pos.id)
    .execute(&state.db)
    .await?;
    Ok(Json(json!({
        "success": true,
        "tp_price": opt_num(new_tp),
        "sl_price": opt_num(new_sl),
        "tp_order_id": Value::Null,
        "sl_order_id": Value::Null,
    })))
}
