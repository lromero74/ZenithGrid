//! Port of the offline routes in app/routers/settings_router.py:
//! `GET /api/settings/{key}` and `PUT /api/settings/{key}`.
//!
//! Deliberately NOT ported (need a live signed exchange client — named, not
//! dropped): `POST /api/settings` (takes `Depends(get_coinbase)` and 503s
//! without a keyed account) and `POST /api/test-connection` (places live
//! balance calls through a temporary client).
//!
//! `GET /api/settings` also stays python-side (ledger PYTHON_ONLY): it reads
//! the in-process settings object that `POST /api/settings` mutates.

use axum::extract::{Path, RawQuery, State};
use axum::routing::get;
use axum::{Json, Router};
use chrono::NaiveDateTime;
use serde_json::{Value, json};

use crate::AppState;
use crate::auth::{CurrentUser, Superuser, require_permission};
use crate::error::{ApiError, ApiResult};
use crate::params::Params;
use crate::pytime::{isoformat, opt_iso, utcnow};

pub const SETTINGS_READ: &str = "settings:read";

pub fn router() -> Router<AppState> {
    Router::new().route(
        "/api/settings/{key}",
        get(get_setting_by_key).put(update_setting_by_key),
    )
}

// NOTE: GET /api/settings stays python-side (ledger PYTHON_ONLY). It reads
// the in-process settings object that POST /api/settings mutates, so a Rust
// copy would serve stale values after every update until restart.

#[derive(sqlx::FromRow)]
struct SettingRow {
    key: Option<String>,
    value: Option<String>,
    value_type: Option<String>,
    description: Option<String>,
    updated_at: Option<NaiveDateTime>,
}

/// GET /api/settings/{key} -> get_setting_by_key.
async fn get_setting_by_key(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(key): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, SETTINGS_READ)?;
    let row: Option<SettingRow> = sqlx::query_as(
        "SELECT key, value, value_type, description, updated_at \
         FROM system.settings WHERE key = $1",
    )
    .bind(&key)
    .fetch_optional(&state.db)
    .await?;
    let Some(row) = row else {
        return Err(ApiError::not_found(format!("Setting '{key}' not found")));
    };
    Ok(Json(json!({
        "key": row.key,
        "value": row.value,
        "value_type": row.value_type,
        "description": row.description,
        "updated_at": opt_iso(&row.updated_at),
    })))
}

/// PUT /api/settings/{key} -> update_setting_by_key (`value` is a required
/// query parameter; superuser only).
async fn update_setting_by_key(
    State(state): State<AppState>,
    _admin: Superuser,
    Path(key): Path<String>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let value = p.query_req_str("value", 0, usize::MAX);
    p.finish()?;
    let value = value.expect("validated");
    let row: Option<SettingRow> = sqlx::query_as(
        "SELECT key, value, value_type, description, updated_at \
         FROM system.settings WHERE key = $1",
    )
    .bind(&key)
    .fetch_optional(&state.db)
    .await?;
    if row.is_none() {
        return Err(ApiError::not_found(format!("Setting '{key}' not found")));
    }
    let now = utcnow();
    sqlx::query("UPDATE system.settings SET value = $1, updated_at = $2 WHERE key = $3")
        .bind(&value)
        .bind(now)
        .bind(&key)
        .execute(&state.db)
        .await?;
    Ok(Json(json!({
        "message": format!("Setting '{key}' updated successfully"),
        "key": key,
        "value": value,
        "updated_at": isoformat(&now),
    })))
}
