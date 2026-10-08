//! Port of app/routers/sources_router.py (subscription read/write routes)
//! plus the DB-backed `GET /api/market-data` from app/routers/system_router.py.
//!
//! Mirroring notes (checked against the Python sources):
//! - Every route here requires auth (`get_current_user`); none needs a live
//!   exchange client or Redis, so all seven are portable. The network-bound
//!   siblings (`POST /api/sources/add`, `/check-robots`, every
//!   `/api/ticker|prices|/candles|/products|/coins|/orderbook|/market/*`
//!   route, `/api/coin-icons/*`, `/api/market-stream/*`,
//!   `/api/product-precision/*`) stay python-side — see PYTHON_ONLY.
//! - Listings run the same SQL as Python (`is_enabled IS TRUE`, optional
//!   `type` filter only when non-empty, `ORDER BY type, name`); a missing
//!   subscription row means `is_subscribed: true`, exactly like Python.
//! - `PUT settings` distinguishes absent (no change) from explicit null
//!   (reset) via key presence, mirroring `model_fields_set`.
//! - Subscription upserts follow Python's select-then-insert/update so id
//!   sequences advance identically; `DELETE` orphans cascade through the
//!   same FK Python relies on. Bots are never started.

use axum::body::Bytes;
use axum::extract::{Path, RawQuery, State};
use axum::http::StatusCode;
use axum::routing::{delete, get, post, put};
use axum::{Json, Router};
use chrono::NaiveDateTime;
use serde_json::{Map, Value, json};

use crate::AppState;
use crate::auth::{CurrentUser, require_permission};

pub const PREFERENCES_WRITE: &str = "preferences:write";
use crate::error::{ApiError, ApiResult};
use crate::jbody::{self, Errors};
use crate::params::Params;
use crate::pytime::{isoformat, utcnow};

pub const MAX_CUSTOM_SOURCES_PER_USER: i64 = 10;

pub fn router() -> Router<AppState> {
    Router::new()
        .route("/api/sources/", get(list_sources))
        .route("/api/sources/subscribed", get(list_subscribed_sources))
        .route(
            "/api/sources/{source_id}/subscribe",
            post(subscribe_to_source),
        )
        .route(
            "/api/sources/{source_id}/unsubscribe",
            post(unsubscribe_from_source),
        )
        .route(
            "/api/sources/{source_id}/settings",
            put(update_source_settings),
        )
        .route("/api/sources/{source_id}", delete(delete_custom_source))
        .route("/api/market-data", get(get_market_data))
}

/// Path errors collected up front (accounts.rs convention).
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

/// Narrow a validated path id to int32 (out-of-range 500s like asyncpg).
fn id32(n: i64) -> ApiResult<i32> {
    i32::try_from(n).map_err(ApiError::internal)
}

#[derive(sqlx::FromRow)]
struct SourceRow {
    id: i32,
    source_key: String,
    name: String,
    source_type: String,
    url: String,
    website: Option<String>,
    description: Option<String>,
    channel_id: Option<String>,
    is_system: Option<bool>,
    is_enabled: Option<bool>,
    category: Option<String>,
}

#[derive(sqlx::FromRow)]
struct SubRow {
    source_id: i32,
    is_subscribed: Option<bool>,
    user_category: Option<String>,
    retention_days: Option<i32>,
}

const SOURCE_COLUMNS: &str = "id, source_key, name, type AS source_type, url, website, \
    description, channel_id, is_system, is_enabled, category";

/// `is_system`/`is_enabled` are nullable in the schema but required bools in
/// the response model; a NULL fails response validation (500) on both sides.
fn req_bool(v: Option<bool>) -> ApiResult<bool> {
    v.ok_or_else(|| ApiError::internal("null boolean in content_sources"))
}

async fn fetch_sources(
    db: &sqlx::PgPool,
    source_type: Option<String>,
) -> ApiResult<Vec<SourceRow>> {
    let rows: Vec<SourceRow> = if let Some(t) = source_type
        && !t.is_empty()
    {
        sqlx::query_as(&format!(
            "SELECT {SOURCE_COLUMNS} FROM content.content_sources \
             WHERE is_enabled IS TRUE AND type = $1 ORDER BY type, name"
        ))
        .bind(t)
        .fetch_all(db)
        .await?
    } else {
        sqlx::query_as(&format!(
            "SELECT {SOURCE_COLUMNS} FROM content.content_sources \
             WHERE is_enabled IS TRUE ORDER BY type, name"
        ))
        .fetch_all(db)
        .await?
    };
    Ok(rows)
}

async fn fetch_subs(db: &sqlx::PgPool, user_id: i32) -> ApiResult<Vec<SubRow>> {
    Ok(sqlx::query_as(
        "SELECT source_id, is_subscribed, user_category, retention_days \
         FROM content.user_source_subscriptions WHERE user_id = $1",
    )
    .bind(user_id)
    .fetch_all(db)
    .await?)
}

/// `count_user_custom_sources`: subscribed non-system rows for this user.
async fn custom_count(db: &sqlx::PgPool, user_id: i32) -> ApiResult<i64> {
    let (n,): (i64,) = sqlx::query_as(
        "SELECT count(sub.id) FROM content.user_source_subscriptions sub \
         JOIN content.content_sources s ON s.id = sub.source_id \
         WHERE sub.user_id = $1 AND sub.is_subscribed IS TRUE AND s.is_system IS FALSE",
    )
    .bind(user_id)
    .fetch_one(db)
    .await?;
    Ok(n)
}

fn source_item(s: &SourceRow, sub: Option<&SubRow>, default_subscribed: bool) -> ApiResult<Value> {
    let is_subscribed = match sub {
        None => default_subscribed,
        Some(r) => r.is_subscribed.unwrap_or(default_subscribed),
    };
    Ok(json!({
        "id": s.id,
        "source_key": s.source_key,
        "name": s.name,
        "type": s.source_type,
        "url": s.url,
        "website": s.website,
        "description": s.description,
        "channel_id": s.channel_id,
        "is_system": req_bool(s.is_system)?,
        "is_enabled": req_bool(s.is_enabled)?,
        "is_subscribed": is_subscribed,
        "category": s.category.clone().unwrap_or_else(|| "CryptoCurrency".to_string()),
        "user_category": sub.and_then(|r| r.user_category.clone()),
        "retention_days": sub.and_then(|r| r.retention_days),
    }))
}

fn opt_json(v: &Option<String>) -> Value {
    v.clone().map(Value::String).unwrap_or(Value::Null)
}

/// GET /api/sources/ — all enabled sources with this user's status.
async fn list_sources(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let source_type = p.query_opt_str("type");
    take_param_errors_to_result(p)?;
    let sources = fetch_sources(&state.db, source_type).await?;
    let subs = fetch_subs(&state.db, user.user.id).await?;
    let by_id: std::collections::HashMap<i32, &SubRow> =
        subs.iter().map(|r| (r.source_id, r)).collect();
    let mut items = Vec::with_capacity(sources.len());
    for s in &sources {
        items.push(source_item(s, by_id.get(&s.id).copied(), true)?);
    }
    Ok(Json(json!({
        "sources": items,
        "total": items.len(),
        "custom_source_count": custom_count(&state.db, user.user.id).await?,
        "max_custom_sources": MAX_CUSTOM_SOURCES_PER_USER,
    })))
}

fn take_param_errors_to_result(p: Params) -> ApiResult<()> {
    let items = take_param_errors(p);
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

/// GET /api/sources/subscribed — enabled sources not explicitly unsubscribed.
async fn list_subscribed_sources(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let source_type = p.query_opt_str("type");
    take_param_errors_to_result(p)?;
    let sources = fetch_sources(&state.db, source_type).await?;
    let subs = fetch_subs(&state.db, user.user.id).await?;
    let by_id: std::collections::HashMap<i32, &SubRow> =
        subs.iter().map(|r| (r.source_id, r)).collect();
    let mut items = Vec::new();
    for s in &sources {
        if let Some(r) = by_id.get(&s.id)
            && r.is_subscribed == Some(false)
        {
            continue;
        }
        items.push(source_item(s, by_id.get(&s.id).copied(), true)?);
    }
    Ok(Json(json!({
        "sources": items,
        "total": items.len(),
        "custom_source_count": custom_count(&state.db, user.user.id).await?,
        "max_custom_sources": MAX_CUSTOM_SOURCES_PER_USER,
    })))
}

async fn lookup_source(db: &sqlx::PgPool, source_id: i32) -> ApiResult<(i32, String)> {
    let row: Option<(i32, String)> =
        sqlx::query_as("SELECT id, name FROM content.content_sources WHERE id = $1")
            .bind(source_id)
            .fetch_optional(db)
            .await?;
    row.ok_or_else(|| ApiError::not_found("Source not found"))
}

/// `set_user_subscription` insert/update half: returns after writing.
async fn set_subscription(
    db: &sqlx::PgPool,
    user_id: i32,
    source_id: i32,
    subscribed: bool,
) -> ApiResult<()> {
    let existing: Option<(i32,)> = sqlx::query_as(
        "SELECT id FROM content.user_source_subscriptions WHERE user_id = $1 AND source_id = $2",
    )
    .bind(user_id)
    .bind(source_id)
    .fetch_optional(db)
    .await?;
    if existing.is_some() {
        sqlx::query(
            "UPDATE content.user_source_subscriptions SET is_subscribed = $1 \
             WHERE user_id = $2 AND source_id = $3",
        )
        .bind(subscribed)
        .bind(user_id)
        .bind(source_id)
        .execute(db)
        .await?;
    } else {
        sqlx::query(
            "INSERT INTO content.user_source_subscriptions (user_id, source_id, is_subscribed) \
             VALUES ($1, $2, $3)",
        )
        .bind(user_id)
        .bind(source_id)
        .bind(subscribed)
        .execute(db)
        .await?;
    }
    Ok(())
}

/// POST /api/sources/{source_id}/subscribe.
async fn subscribe_to_source(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, PREFERENCES_WRITE)?;
    let mut p = Params::new(None);
    let id = p.path_int("source_id", &raw_id);
    take_param_errors_to_result(p)?;
    let source_id = id32(id.expect("validated"))?;
    let (_, name) = lookup_source(&state.db, source_id).await?;
    set_subscription(&state.db, user.user.id, source_id, true).await?;
    Ok(Json(json!({
        "source_id": source_id,
        "is_subscribed": true,
        "message": format!("Subscribed to {name}"),
    })))
}

/// POST /api/sources/{source_id}/unsubscribe.
async fn unsubscribe_from_source(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, PREFERENCES_WRITE)?;
    let mut p = Params::new(None);
    let id = p.path_int("source_id", &raw_id);
    take_param_errors_to_result(p)?;
    let source_id = id32(id.expect("validated"))?;
    let (_, name) = lookup_source(&state.db, source_id).await?;
    set_subscription(&state.db, user.user.id, source_id, false).await?;
    Ok(Json(json!({
        "source_id": source_id,
        "is_subscribed": false,
        "message": format!("Unsubscribed from {name}"),
    })))
}

/// Nullable string field where key presence means "set" (null resets),
/// mirroring `model_fields_set`.
fn nullable_str(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    name: &str,
) -> Option<Option<String>> {
    match obj.get(name) {
        Some(Value::Null) => Some(None),
        Some(Value::String(s)) => Some(Some(s.clone())),
        Some(v) => {
            errors.push(json!({
                "type": "string_type", "loc": ["body", name],
                "msg": "Input should be a valid string", "input": v,
            }));
            None
        }
        None => None,
    }
}

/// PUT /api/sources/{source_id}/settings — per-user category/retention.
async fn update_source_settings(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, PREFERENCES_WRITE)?;
    let mut p = Params::new(None);
    let id = p.path_int("source_id", &raw_id);
    let path_items = take_param_errors(p);
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    // Outer None = field absent (untouched); Some(..) = present.
    // nullable_str / opt_int_present yield None both for explicit null
    // (reset) and for invalid input (error already pushed; finish_merged
    // below returns before the value is touched).
    let (want_category, want_retention) = match &obj {
        None => (None, None),
        Some(o) => {
            let cat = if o.contains_key("user_category") {
                Some(nullable_str(&mut errors, o, "user_category"))
            } else {
                None
            };
            let ret = if o.contains_key("retention_days") {
                Some(jbody::opt_int_present(
                    &mut errors,
                    o,
                    "retention_days",
                    Some(1),
                    Some(90),
                ))
            } else {
                None
            };
            (cat, ret)
        }
    };
    finish_merged(path_items, errors)?;
    let source_id = id32(id.expect("validated"))?;
    let (_, name) = lookup_source(&state.db, source_id).await?;
    let sub: Option<(i32,)> = sqlx::query_as(
        "SELECT id FROM content.user_source_subscriptions WHERE user_id = $1 AND source_id = $2",
    )
    .bind(user.user.id)
    .bind(source_id)
    .fetch_optional(&state.db)
    .await?;
    if sub.is_none() {
        sqlx::query(
            "INSERT INTO content.user_source_subscriptions (user_id, source_id, is_subscribed) \
             VALUES ($1, $2, true)",
        )
        .bind(user.user.id)
        .bind(source_id)
        .execute(&state.db)
        .await?;
    }
    // want_category: None = absent; Some(None) = invalid or explicit null.
    // Validation already failed above for invalid, so unwrap safely.
    if let Some(cat) = want_category {
        let v = cat.expect("validated");
        sqlx::query(
            "UPDATE content.user_source_subscriptions SET user_category = $1 \
             WHERE user_id = $2 AND source_id = $3",
        )
        .bind(v.clone())
        .bind(user.user.id)
        .bind(source_id)
        .execute(&state.db)
        .await?;
    }
    if let Some(ret) = want_retention {
        let v = ret.expect("validated");
        sqlx::query(
            "UPDATE content.user_source_subscriptions SET retention_days = $1 \
             WHERE user_id = $2 AND source_id = $3",
        )
        .bind(v)
        .bind(user.user.id)
        .bind(source_id)
        .execute(&state.db)
        .await?;
    }
    let row: Option<(Option<String>, Option<i32>)> = sqlx::query_as(
        "SELECT user_category, retention_days FROM content.user_source_subscriptions \
         WHERE user_id = $1 AND source_id = $2",
    )
    .bind(user.user.id)
    .bind(source_id)
    .fetch_optional(&state.db)
    .await?;
    let (user_category, retention_days) = row.expect("row just ensured");
    Ok(Json(json!({
        "source_id": source_id,
        "user_category": opt_json(&user_category),
        "retention_days": retention_days,
        "message": format!("Updated settings for {name}"),
    })))
}

/// DELETE /api/sources/{source_id} — unsubscribe; delete when orphaned.
async fn delete_custom_source(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, PREFERENCES_WRITE)?;
    let mut p = Params::new(None);
    let id = p.path_int("source_id", &raw_id);
    take_param_errors_to_result(p)?;
    let source_id = id32(id.expect("validated"))?;
    let row: Option<(i32, String, Option<bool>)> =
        sqlx::query_as("SELECT id, name, is_system FROM content.content_sources WHERE id = $1")
            .bind(source_id)
            .fetch_optional(&state.db)
            .await?;
    let Some((_, name, is_system)) = row else {
        return Err(ApiError::not_found("Source not found"));
    };
    if is_system.unwrap_or(false) {
        return Err(ApiError::bad_request(
            "Cannot delete system sources. Use unsubscribe instead.",
        ));
    }
    let sub: Option<(i32,)> = sqlx::query_as(
        "SELECT id FROM content.user_source_subscriptions WHERE user_id = $1 AND source_id = $2",
    )
    .bind(user.user.id)
    .bind(source_id)
    .fetch_optional(&state.db)
    .await?;
    if sub.is_some() {
        sqlx::query(
            "UPDATE content.user_source_subscriptions SET is_subscribed = false \
             WHERE user_id = $1 AND source_id = $2",
        )
        .bind(user.user.id)
        .bind(source_id)
        .execute(&state.db)
        .await?;
    }
    let (remaining,): (i64,) = sqlx::query_as(
        "SELECT count(*) FROM content.user_source_subscriptions \
         WHERE source_id = $1 AND is_subscribed IS TRUE",
    )
    .bind(source_id)
    .fetch_one(&state.db)
    .await?;
    let message = if remaining == 0 {
        sqlx::query("DELETE FROM content.content_sources WHERE id = $1")
            .bind(source_id)
            .execute(&state.db)
            .await?;
        format!("Deleted source and content: {name}")
    } else {
        format!("Unsubscribed from {name} (other users still subscribed)")
    };
    Ok(Json(json!({ "message": message })))
}

#[derive(sqlx::FromRow)]
struct MarketRow {
    id: i32,
    timestamp: Option<NaiveDateTime>,
    price: Option<f64>,
    macd_value: Option<f64>,
    macd_signal: Option<f64>,
    macd_histogram: Option<f64>,
}

/// GET /api/market-data — indicator rows for charting (global, ordered).
async fn get_market_data(
    State(state): State<AppState>,
    _user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let hours = p.query_int("hours", 24, None, None);
    take_param_errors_to_result(p)?;
    let start = utcnow() - chrono::Duration::hours(hours);
    let rows: Vec<MarketRow> = sqlx::query_as(
        "SELECT id, timestamp, price, macd_value, macd_signal, macd_histogram \
         FROM system.market_data WHERE timestamp >= $1 ORDER BY timestamp",
    )
    .bind(start)
    .fetch_all(&state.db)
    .await?;
    let mut items = Vec::with_capacity(rows.len());
    for r in &rows {
        let (Some(ts), Some(price)) = (r.timestamp, r.price) else {
            return Err(ApiError::internal("null timestamp/price in market_data"));
        };
        items.push(json!({
            "id": r.id,
            "timestamp": isoformat(&ts),
            "price": price,
            "macd_value": r.macd_value,
            "macd_signal": r.macd_signal,
            "macd_histogram": r.macd_histogram,
        }));
    }
    Ok(Json(Value::Array(items)))
}
