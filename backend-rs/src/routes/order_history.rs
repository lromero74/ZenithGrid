//! Port of app/routers/order_history.py — GET /api/order-history/,
//! /failed, /failed/paginated and /stats.

use axum::extract::{RawQuery, State};
use axum::routing::get;
use axum::{Json, Router};
use chrono::NaiveDateTime;
use serde_json::{Value, json};

use crate::AppState;
use crate::access::accessible_account_ids;
use crate::auth::CurrentUser;
use crate::error::ApiResult;
use crate::params::Params;
use crate::pytime::isoformat;

pub fn router() -> Router<AppState> {
    Router::new()
        .route("/api/order-history/", get(get_order_history))
        .route("/api/order-history/failed", get(get_failed_orders))
        .route(
            "/api/order-history/failed/paginated",
            get(get_failed_orders_paginated),
        )
        .route("/api/order-history/stats", get(get_order_stats))
}

#[derive(sqlx::FromRow)]
struct OrderHistoryRow {
    id: i32,
    timestamp: NaiveDateTime,
    // Inner join guarantees non-null; a NULL would decode-error to a 500,
    // matching Python's response-model validation failure.
    bot_id: i32,
    bot_name: String,
    account_id: Option<i32>,
    position_id: Option<i32>,
    product_id: String,
    side: String,
    order_type: String,
    trade_type: String,
    quote_amount: f64,
    base_amount: Option<f64>,
    price: Option<f64>,
    status: String,
    order_id: Option<String>,
    error_message: Option<String>,
}

fn row_json(r: &OrderHistoryRow) -> Value {
    json!({
        "id": r.id,
        "timestamp": isoformat(&r.timestamp),
        "bot_id": r.bot_id,
        "bot_name": r.bot_name,
        "account_id": r.account_id,
        "position_id": r.position_id,
        "product_id": r.product_id,
        "side": r.side,
        "order_type": r.order_type,
        "trade_type": r.trade_type,
        "quote_amount": r.quote_amount,
        "base_amount": r.base_amount,
        "price": r.price,
        "status": r.status,
        "order_id": r.order_id,
        "error_message": r.error_message,
    })
}

const SELECT: &str = "SELECT oh.id, oh.timestamp, oh.bot_id, b.name AS bot_name, b.account_id, \
     oh.position_id, oh.product_id, oh.side, oh.order_type, oh.trade_type, oh.quote_amount, \
     oh.base_amount, oh.price, oh.status, oh.order_id, oh.error_message";

/// Scope plus the optional bot/account/status filters shared by the list,
/// failed and paginated routes. Python applies the filters with `is not
/// None`, so an empty status string is a real filter (matches nothing).
struct HistoryFilter<'a> {
    user_id: i32,
    acc_ids: &'a [i32],
    bot_id: Option<i64>,
    account_id: Option<i64>,
    status: Option<&'a str>,
}

impl HistoryFilter<'_> {
    /// `SELECT ...` or `SELECT count(*) ...` plus the shared WHERE clause.
    /// Placeholders stay in bind order ($3 bot, $4 account, $5 status).
    fn base_sql(&self, select: &str) -> String {
        let mut sql = format!(
            "{select} FROM trading.order_history oh JOIN trading.bots b ON oh.bot_id = b.id \
             WHERE (b.user_id = $1 OR b.account_id = ANY($2))"
        );
        let mut n = 3;
        if self.bot_id.is_some() {
            sql += &format!(" AND oh.bot_id = ${n}");
            n += 1;
        }
        if self.account_id.is_some() {
            sql += &format!(" AND b.account_id = ${n}");
            n += 1;
        }
        if self.status.is_some() {
            sql += &format!(" AND oh.status = ${n}");
        }
        sql
    }
}

/// Shared list query.
async fn fetch_history(
    state: &AppState,
    filter: &HistoryFilter<'_>,
    limit: i64,
    offset: i64,
) -> ApiResult<Vec<Value>> {
    let mut sql = filter.base_sql(SELECT);
    sql += &format!(" ORDER BY oh.timestamp DESC LIMIT {limit} OFFSET {offset}");
    let mut q = sqlx::query_as::<_, OrderHistoryRow>(&sql)
        .bind(filter.user_id)
        .bind(filter.acc_ids);
    if let Some(b) = filter.bot_id {
        q = q.bind(b);
    }
    if let Some(a) = filter.account_id {
        q = q.bind(a);
    }
    if let Some(s) = filter.status {
        q = q.bind(s);
    }
    Ok(q.fetch_all(&state.db).await?.iter().map(row_json).collect())
}

/// Shared count query with the same scope and filters as [`fetch_history`].
async fn count_history(state: &AppState, filter: &HistoryFilter<'_>) -> ApiResult<i64> {
    let sql = filter.base_sql("SELECT count(*)");
    let mut q = sqlx::query_scalar::<_, i64>(&sql)
        .bind(filter.user_id)
        .bind(filter.acc_ids);
    if let Some(b) = filter.bot_id {
        q = q.bind(b);
    }
    if let Some(a) = filter.account_id {
        q = q.bind(a);
    }
    if let Some(s) = filter.status {
        q = q.bind(s);
    }
    Ok(q.fetch_one(&state.db).await?)
}

/// GET /api/order-history/
async fn get_order_history(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let bot_id = p.query_opt_int("bot_id");
    let account_id = p.query_opt_int("account_id");
    let status = p.query_opt_str("status");
    let limit = p.query_int("limit", 100, Some(1), Some(1000));
    let offset = p.query_int("offset", 0, Some(0), None);
    p.finish()?;

    let acc_ids = accessible_account_ids(&state.db, user.user.id).await?;
    let filter = HistoryFilter {
        user_id: user.user.id,
        acc_ids: &acc_ids,
        bot_id,
        account_id,
        status: status.as_deref(),
    };
    let items = fetch_history(&state, &filter, limit, offset).await?;
    Ok(Json(Value::Array(items)))
}

/// GET /api/order-history/failed — the list route with status forced.
async fn get_failed_orders(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let bot_id = p.query_opt_int("bot_id");
    let account_id = p.query_opt_int("account_id");
    let limit = p.query_int("limit", 50, Some(1), Some(500));
    p.finish()?;

    let acc_ids = accessible_account_ids(&state.db, user.user.id).await?;
    let filter = HistoryFilter {
        user_id: user.user.id,
        acc_ids: &acc_ids,
        bot_id,
        account_id,
        status: Some("failed"),
    };
    let items = fetch_history(&state, &filter, limit, 0).await?;
    Ok(Json(Value::Array(items)))
}

/// GET /api/order-history/failed/paginated
async fn get_failed_orders_paginated(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let bot_id = p.query_opt_int("bot_id");
    let account_id = p.query_opt_int("account_id");
    let page = p.query_int("page", 1, Some(1), None);
    let page_size = p.query_int("page_size", 25, Some(1), Some(100));
    p.finish()?;

    let acc_ids = accessible_account_ids(&state.db, user.user.id).await?;
    let filter = HistoryFilter {
        user_id: user.user.id,
        acc_ids: &acc_ids,
        bot_id,
        account_id,
        status: Some("failed"),
    };
    let total = count_history(&state, &filter).await?;
    let offset = (page - 1) * page_size;
    // Python: `(total + page_size - 1) // page_size if total > 0 else 1`.
    let total_pages = if total > 0 {
        (total + page_size - 1) / page_size
    } else {
        1
    };
    let items = fetch_history(&state, &filter, page_size, offset).await?;
    Ok(Json(json!({
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
    })))
}

/// GET /api/order-history/stats
async fn get_order_stats(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let bot_id = p.query_opt_int("bot_id");
    let account_id = p.query_opt_int("account_id");
    p.finish()?;

    let acc_ids = accessible_account_ids(&state.db, user.user.id).await?;
    let mut sql = String::from(
        "SELECT count(*), count(*) FILTER (WHERE oh.status = 'success'), \
         count(*) FILTER (WHERE oh.status = 'failed'), \
         count(*) FILTER (WHERE oh.status = 'canceled') \
         FROM trading.order_history oh JOIN trading.bots b ON oh.bot_id = b.id \
         WHERE (b.user_id = $1 OR b.account_id = ANY($2))",
    );
    let mut n = 3;
    if bot_id.is_some() {
        sql += &format!(" AND oh.bot_id = ${n}");
        n += 1;
    }
    if account_id.is_some() {
        sql += &format!(" AND b.account_id = ${n}");
    }
    let mut q = sqlx::query_as::<_, (i64, i64, i64, i64)>(&sql)
        .bind(user.user.id)
        .bind(&acc_ids);
    if let Some(b) = bot_id {
        q = q.bind(b);
    }
    if let Some(a) = account_id {
        q = q.bind(a);
    }
    let (total, successful, failed, canceled) = q.fetch_one(&state.db).await?;
    // Python returns literal int 0 (not 0.0) when there are no orders.
    let (success_rate, failure_rate) = if total > 0 {
        (
            json!(successful as f64 / total as f64 * 100.0),
            json!(failed as f64 / total as f64 * 100.0),
        )
    } else {
        (json!(0), json!(0))
    };
    Ok(Json(json!({
        "total_orders": total,
        "successful_orders": successful,
        "failed_orders": failed,
        "canceled_orders": canceled,
        "success_rate": success_rate,
        "failure_rate": failure_rate,
    })))
}
