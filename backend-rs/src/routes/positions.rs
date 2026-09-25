//! Port of app/position_routers/ (position_query_router.get_positions ...).

use std::collections::{HashMap, HashSet};

use axum::extract::{RawQuery, State};
use axum::http::{HeaderMap, HeaderValue, header};
use axum::response::{IntoResponse, Response};
use axum::routing::get;
use axum::{Json, Router};
use chrono::NaiveDateTime;
use serde_json::{Value, json};

use crate::AppState;
use crate::access::wealth_account_ids;
use crate::auth::CurrentUser;
use crate::blacklist::{BlacklistRow, category_from_reason, normalize_exchange, resolve};
use crate::engine::sizing::compute_resize_budget;
use crate::error::{ApiError, ApiResult};
use crate::params::Params;
use crate::pyfmt::{py_round, py_title};
use crate::pytime::opt_iso;

pub fn router() -> Router<AppState> {
    Router::new().route("/api/positions/", get(get_positions))
}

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
    strategy_config_snapshot: Option<Value>,
    initial_quote_balance: Option<f64>,
    max_quote_allowed: Option<f64>,
    total_quote_spent: Option<f64>,
    total_base_acquired: Option<f64>,
    average_buy_price: Option<f64>,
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
           p.status, p.opened_at, p.closed_at, p.strategy_config_snapshot, p.initial_quote_balance, \
           p.max_quote_allowed, p.total_quote_spent, p.total_base_acquired, p.average_buy_price, \
           p.sell_price, p.total_quote_received, p.profit_quote, p.profit_percentage, p.entry_fees_quote, \
           p.exit_fees_quote, p.btc_usd_price_at_open, p.btc_usd_price_at_close, p.profit_usd, \
           p.last_error_message, p.last_error_timestamp, p.notes, p.exit_reason, p.exit_source, \
           p.exit_trigger_reason, p.exit_process_role, p.exit_hostname, p.exit_order_id, \
           p.closing_via_limit, p.limit_close_order_id, p.execution_override, \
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

    let open_list = status.as_deref() == Some("open");
    let mut out = Vec::with_capacity(positions.len());
    for pos in positions {
        let product_id = required(pos.product_id, "product_id")?;
        let mut snapshot = pos.strategy_config_snapshot;
        let computed_max_budget = if pos.status.as_deref() == Some("open") {
            let bot_config = pos
                .bot_id
                .and_then(|id| bot_configs.get(&id))
                .and_then(|c| c.as_ref());
            let computed =
                compute_resize_budget(snapshot.as_ref(), bot_config, pos.first_buy_quote_amount)
                    .map_err(|e| ApiError::internal(e.0))?;
            (computed > 0.0).then_some(computed)
        } else {
            None
        };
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
