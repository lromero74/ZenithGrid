//! Port of app/routers/blacklist_router.py except POST /ai-review: global
//! categorization CRUD, per-user overrides, category settings, AI provider
//! settings, and the single-symbol check. POST /ai-review is NOT ported
//! (it calls external AI providers over the network).

use std::collections::HashMap;

use axum::body::Bytes;
use axum::extract::{Path, RawQuery, State};
use axum::http::StatusCode;
use axum::response::{IntoResponse, Response};
use axum::routing::{get, post, put};
use axum::{Json, Router};
use chrono::{DateTime, NaiveDateTime, Utc};
use serde_json::{Map, Value, json};

use crate::AppState;
use crate::auth::{CurrentUser, Superuser, require_permission};
use crate::blacklist as blist;
use crate::error::{ApiError, ApiResult};
use crate::jbody::{self, Errors};
use crate::params::form_urlencoded_pairs;
use crate::pytime::isoformat;

pub const BLACKLIST_WRITE: &str = "blacklist:write";
pub const PREFERENCES_WRITE: &str = "preferences:write";
const ALLOWED_CATEGORIES_KEY: &str = "allowed_coin_categories";
const AI_REVIEW_PROVIDER_KEY: &str = "ai_review_provider";
const LAST_COMPLETED_KEY: &str = "coin_review_last_completed_at";
const LAST_PROVIDER_KEY: &str = "coin_review_last_provider";
const DEFAULT_ALLOWED: [&str; 1] = ["APPROVED"];
const VALID_AI_PROVIDERS: [&str; 5] = ["claude", "openai", "gemini", "grok", "muse"];
const DEFAULT_AI_PROVIDER: &str = "claude";

pub fn router() -> Router<AppState> {
    Router::new()
        .route(
            "/api/blacklist/",
            get(list_blacklisted_coins).post(add_to_blacklist),
        )
        .route("/api/blacklist/single", post(add_single_to_blacklist))
        .route(
            "/api/blacklist/categories",
            get(get_category_settings).put(update_category_settings),
        )
        .route("/api/blacklist/check/{symbol}", get(check_if_blacklisted))
        .route("/api/blacklist/collapse-risk", get(get_collapse_risk))
        .route("/api/blacklist/overrides/", get(list_user_overrides))
        .route(
            "/api/blacklist/overrides/{symbol}",
            put(set_user_override).delete(remove_user_override),
        )
        .route(
            "/api/blacklist/ai-provider",
            get(get_ai_provider_setting).put(update_ai_provider_setting),
        )
        .route(
            "/api/blacklist/{symbol}",
            put(update_blacklist_reason).delete(remove_from_blacklist),
        )
}

#[derive(sqlx::FromRow)]
struct GlobalRow {
    id: i32,
    symbol: Option<String>,
    reason: Option<String>,
    created_at: Option<NaiveDateTime>,
}

/// One row of the combined global+override list query.
#[derive(sqlx::FromRow)]
struct OwnedRow {
    id: i32,
    user_id: Option<i32>,
    symbol: Option<String>,
    reason: Option<String>,
    created_at: Option<NaiveDateTime>,
}

fn entry_response(
    id: i32,
    symbol: &str,
    reason: &Option<String>,
    created_at: &Option<NaiveDateTime>,
) -> Value {
    json!({
        "id": id,
        "symbol": symbol,
        "reason": reason,
        "created_at": created_at.as_ref().map(isoformat).unwrap_or_default(),
        "is_global": true,
        "user_override_category": null,
    })
}

/// Python `reason.split("] ", 1)[1] if reason and "] " in reason else reason`.
fn display_reason(reason: &Option<String>) -> Value {
    match reason {
        None => Value::Null,
        Some(r) => match r.split_once("] ") {
            Some((_, rest)) => Value::String(rest.to_string()),
            None => Value::String(r.clone()),
        },
    }
}

fn valid_categories_repr() -> String {
    jbody::py_str_list_repr(&blist::VALID_CATEGORIES)
}

// ---------------------------------------------------------------------------
// AI provider settings for coin review
// ---------------------------------------------------------------------------

/// Providers with API keys configured, in settings_service order.
fn configured_providers(state: &AppState) -> Vec<String> {
    let s = &state.settings;
    [
        ("claude", s.anthropic_api_key.as_str()),
        ("openai", s.openai_api_key.as_str()),
        ("gemini", s.gemini_api_key.as_str()),
        ("grok", s.grok_api_key.as_str()),
        ("muse", s.muse_api_key.as_str()),
    ]
    .into_iter()
    .filter(|(_, key)| !key.is_empty())
    .map(|(name, _)| name.to_string())
    .collect()
}

async fn stored_setting(state: &AppState, key: &str) -> ApiResult<Option<String>> {
    let row: Option<(Option<String>,)> =
        sqlx::query_as("SELECT value FROM system.settings WHERE key = $1")
            .bind(key)
            .fetch_optional(&state.db)
            .await?;
    Ok(row.and_then(|(v,)| v))
}

/// GET /api/blacklist/ai-provider (get_ai_provider_setting).
async fn get_ai_provider_setting(
    State(state): State<AppState>,
    _user: CurrentUser,
) -> ApiResult<Json<Value>> {
    let configured = configured_providers(&state);
    let stored = stored_setting(&state, AI_REVIEW_PROVIDER_KEY).await?;
    let mut provider = match stored {
        Some(v) if VALID_AI_PROVIDERS.contains(&v.to_lowercase().as_str()) => v.to_lowercase(),
        _ => DEFAULT_AI_PROVIDER.to_string(),
    };
    if !configured.contains(&provider) && !configured.is_empty() {
        provider = configured[0].clone();
    }
    Ok(Json(json!({
        "provider": provider,
        "available_providers": configured,
        "last_run_at": stored_setting(&state, LAST_COMPLETED_KEY).await?,
        "last_run_provider": stored_setting(&state, LAST_PROVIDER_KEY).await?,
    })))
}

/// PUT /api/blacklist/ai-provider (update_ai_provider_setting, superuser only).
async fn update_ai_provider_setting(
    State(state): State<AppState>,
    _admin: Superuser,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let provider = match &obj {
        None => None,
        Some(o) => jbody::req_str(&mut errors, o, &o.clone(), "provider"),
    };
    errors.finish()?;
    let provider = provider.expect("validated").to_lowercase();

    let configured = configured_providers(&state);
    if !configured.contains(&provider) {
        return Err(ApiError::bad_request(format!(
            "Provider '{provider}' is not configured. Available: {}",
            jbody::py_str_list_repr(&configured),
        )));
    }
    let now = crate::pytime::utcnow();
    let existing: Option<(i32,)> = sqlx::query_as("SELECT id FROM system.settings WHERE key = $1")
        .bind(AI_REVIEW_PROVIDER_KEY)
        .fetch_optional(&state.db)
        .await?;
    if existing.is_some() {
        sqlx::query(
            "UPDATE system.settings SET value = $1, value_type = 'string', updated_at = $2 WHERE key = $3",
        )
        .bind(&provider)
        .bind(now)
        .bind(AI_REVIEW_PROVIDER_KEY)
        .execute(&state.db)
        .await?;
    } else {
        sqlx::query(
            "INSERT INTO system.settings (key, value, value_type, description, updated_at) \
             VALUES ($1, $2, 'string', 'AI provider for coin review (claude, openai, gemini, grok, muse)', $3)",
        )
        .bind(AI_REVIEW_PROVIDER_KEY)
        .bind(&provider)
        .bind(now)
        .execute(&state.db)
        .await?;
    }
    Ok(Json(json!({
        "provider": provider,
        "available_providers": configured,
        "last_run_at": stored_setting(&state, LAST_COMPLETED_KEY).await?,
        "last_run_provider": stored_setting(&state, LAST_PROVIDER_KEY).await?,
    })))
}

// ---------------------------------------------------------------------------
// Category settings
// ---------------------------------------------------------------------------

/// GET /api/blacklist/categories (get_category_settings).
async fn get_category_settings(
    State(state): State<AppState>,
    _user: CurrentUser,
) -> ApiResult<Json<Value>> {
    let row: Option<(Option<String>,)> =
        sqlx::query_as("SELECT value FROM system.settings WHERE key = $1")
            .bind(ALLOWED_CATEGORIES_KEY)
            .fetch_optional(&state.db)
            .await?;
    // Python: json.loads(value) or default on missing/empty/unparsable.
    let allowed: Vec<String> = match row {
        Some((Some(v),)) if !v.is_empty() => serde_json::from_str::<Vec<String>>(&v)
            .unwrap_or_else(|_| DEFAULT_ALLOWED.iter().map(ToString::to_string).collect()),
        _ => DEFAULT_ALLOWED.iter().map(ToString::to_string).collect(),
    };
    Ok(Json(json!({
        "allowed_categories": allowed,
        "all_categories": blist::VALID_CATEGORIES,
    })))
}

/// PUT /api/blacklist/categories (update_category_settings, superuser only).
async fn update_category_settings(
    State(state): State<AppState>,
    _admin: Superuser,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let allowed_in: Option<Vec<String>> = match &obj {
        None => None,
        Some(o) => match o.get("allowed_categories") {
            None => {
                errors.push(
                    json!({"type": "missing", "loc": ["body", "allowed_categories"],
                    "msg": "Field required", "input": o}),
                );
                None
            }
            Some(Value::Array(items)) => {
                let mut out = Vec::with_capacity(items.len());
                let mut ok = true;
                for (i, item) in items.iter().enumerate() {
                    match item {
                        Value::String(s) => out.push(s.clone()),
                        _ => {
                            errors.push(json!({"type": "string_type",
                                "loc": ["body", "allowed_categories", i],
                                "msg": "Input should be a valid string", "input": item}));
                            ok = false;
                        }
                    }
                }
                ok.then_some(out)
            }
            Some(v) => {
                errors.push(
                    json!({"type": "list_type", "loc": ["body", "allowed_categories"],
                    "msg": "Input should be a valid list", "input": v}),
                );
                None
            }
        },
    };
    errors.finish()?;
    let allowed_in = allowed_in.expect("validated");

    let invalid: Vec<&String> = allowed_in
        .iter()
        .filter(|c| !blist::VALID_CATEGORIES.contains(&c.to_uppercase().as_str()))
        .collect();
    if !invalid.is_empty() {
        return Err(ApiError::bad_request(format!(
            "Invalid categories: {}. Valid: {}",
            jbody::py_str_list_repr(&invalid),
            valid_categories_repr(),
        )));
    }
    let allowed: Vec<String> = allowed_in.iter().map(|c| c.to_uppercase()).collect();
    // Python json.dumps default separators: '["A", "B"]'.
    let stored = format!(
        "[{}]",
        allowed
            .iter()
            .map(|s| format!("{s:?}"))
            .collect::<Vec<_>>()
            .join(", ")
    );
    // The Settings model stamps updated_at client-side (default + onupdate).
    let now = crate::pytime::utcnow();
    let existing: Option<(i32,)> = sqlx::query_as("SELECT id FROM system.settings WHERE key = $1")
        .bind(ALLOWED_CATEGORIES_KEY)
        .fetch_optional(&state.db)
        .await?;
    if existing.is_some() {
        sqlx::query(
            "UPDATE system.settings SET value = $1, value_type = 'json', updated_at = $2 WHERE key = $3",
        )
        .bind(&stored)
        .bind(now)
        .bind(ALLOWED_CATEGORIES_KEY)
        .execute(&state.db)
        .await?;
    } else {
        sqlx::query(
            "INSERT INTO system.settings (key, value, value_type, description, updated_at) \
             VALUES ($1, $2, 'json', 'Categories of coins allowed to open new positions', $3)",
        )
        .bind(ALLOWED_CATEGORIES_KEY)
        .bind(&stored)
        .bind(now)
        .execute(&state.db)
        .await?;
    }
    Ok(Json(json!({
        "allowed_categories": allowed,
        "all_categories": blist::VALID_CATEGORIES,
    })))
}

// ---------------------------------------------------------------------------
// Per-user overrides
// ---------------------------------------------------------------------------

#[derive(sqlx::FromRow)]
struct OverrideRow {
    symbol: Option<String>,
    reason: Option<String>,
}

/// GET /api/blacklist/overrides/ (list_user_overrides).
async fn list_user_overrides(
    State(state): State<AppState>,
    user: CurrentUser,
) -> ApiResult<Json<Value>> {
    let rows: Vec<OverrideRow> = sqlx::query_as(
        "SELECT symbol, reason FROM trading.blacklisted_coins \
         WHERE user_id = $1 ORDER BY symbol",
    )
    .bind(user.user.id)
    .fetch_all(&state.db)
    .await?;
    Ok(Json(Value::Array(
        rows.into_iter()
            .map(|o| {
                json!({
                    "symbol": o.symbol,
                    "category": blist::category_from_reason(o.reason.as_deref()),
                    "reason": display_reason(&o.reason),
                })
            })
            .collect(),
    )))
}

/// PUT /api/blacklist/overrides/{symbol} (set_user_override).
async fn set_user_override(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(symbol): Path<String>,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, PREFERENCES_WRITE)?;
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let (category, reason) = match &obj {
        None => (None, None),
        Some(o) => {
            let whole = o.clone();
            (
                jbody::req_str(&mut errors, o, &whole, "category"),
                jbody::opt_str(&mut errors, o, "reason"),
            )
        }
    };
    errors.finish()?;
    let (category, reason) = (category.expect("validated"), reason.expect("validated"));

    let normalized = symbol.to_uppercase().trim().to_string();
    if normalized.is_empty() {
        return Err(ApiError::bad_request("Symbol cannot be empty"));
    }
    let category = category.to_uppercase();
    if !blist::VALID_CATEGORIES.contains(&category.as_str()) {
        return Err(ApiError::bad_request(format!(
            "Invalid category: {category}. Valid: {}",
            valid_categories_repr(),
        )));
    }
    let reason_text = reason.unwrap_or_else(|| "User override".to_string());
    let full_reason = format!("[{category}] {reason_text}");

    let existing: Option<(i32,)> = sqlx::query_as(
        "SELECT id FROM trading.blacklisted_coins WHERE symbol = $1 AND user_id = $2",
    )
    .bind(&normalized)
    .bind(user.user.id)
    .fetch_optional(&state.db)
    .await?;
    if let Some((id,)) = existing {
        sqlx::query("UPDATE trading.blacklisted_coins SET reason = $1 WHERE id = $2")
            .bind(&full_reason)
            .bind(id)
            .execute(&state.db)
            .await?;
    } else {
        sqlx::query(
            "INSERT INTO trading.blacklisted_coins (symbol, reason, user_id) VALUES ($1, $2, $3)",
        )
        .bind(&normalized)
        .bind(&full_reason)
        .bind(user.user.id)
        .execute(&state.db)
        .await?;
    }
    Ok(Json(json!({
        "symbol": normalized,
        "category": category,
        "reason": reason_text,
    })))
}

/// DELETE /api/blacklist/overrides/{symbol} (remove_user_override).
async fn remove_user_override(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(symbol): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, PREFERENCES_WRITE)?;
    let normalized = symbol.to_uppercase().trim().to_string();
    let existing: Option<(i32,)> = sqlx::query_as(
        "SELECT id FROM trading.blacklisted_coins WHERE symbol = $1 AND user_id = $2",
    )
    .bind(&normalized)
    .bind(user.user.id)
    .fetch_optional(&state.db)
    .await?;
    match existing {
        None => Err(ApiError::not_found(format!(
            "No override found for {normalized}"
        ))),
        Some((id,)) => {
            sqlx::query("DELETE FROM trading.blacklisted_coins WHERE id = $1")
                .bind(id)
                .execute(&state.db)
                .await?;
            Ok(Json(json!({
                "message": format!("Override removed for {normalized}, reverted to global category")
            })))
        }
    }
}

// ---------------------------------------------------------------------------
// Global categorization CRUD
// ---------------------------------------------------------------------------

/// GET /api/blacklist/ (list_blacklisted_coins). `account_id` shows a shared
/// account owner's overrides; non-members get 404 (not 403) either way.
async fn list_blacklisted_coins(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut errors = Errors::default();
    let mut map = HashMap::new();
    if let Some(q) = query.as_deref() {
        for (k, v) in form_urlencoded_pairs(q) {
            map.insert(k, v);
        }
    }
    let account_id = jbody::query_int_param(&map, &mut errors, "account_id");
    errors.finish()?;
    let account_id = account_id.map(|n| i32::try_from(n).unwrap_or(i32::MAX));

    let mut override_user_id = user.user.id;
    if let Some(aid) = account_id {
        let owner: Option<(i32,)> =
            sqlx::query_as("SELECT user_id FROM trading.accounts WHERE id = $1")
                .bind(aid)
                .fetch_optional(&state.db)
                .await?;
        match owner {
            None => return Err(ApiError::not_found("Account not found")),
            Some((owner_id,)) if owner_id == user.user.id => {}
            Some((owner_id,)) => {
                let member: Option<(i32,)> = sqlx::query_as(
                    "SELECT 1 FROM auth.account_memberships WHERE account_id = $1 AND user_id = $2 \
                     AND (expires_at IS NULL OR expires_at > (now() AT TIME ZONE 'utc'))",
                )
                .bind(aid)
                .bind(user.user.id)
                .fetch_optional(&state.db)
                .await?;
                if member.is_none() {
                    return Err(ApiError::not_found("Account not found"));
                }
                override_user_id = owner_id;
            }
        }
    }

    // Global entries plus the target user's overrides in one ordered query;
    // only the global rows are returned, with the override attached.
    let owned: Vec<OwnedRow> = sqlx::query_as(
        "SELECT id, user_id, symbol, reason, created_at FROM trading.blacklisted_coins \
             WHERE user_id IS NULL OR user_id = $1 ORDER BY symbol",
    )
    .bind(override_user_id)
    .fetch_all(&state.db)
    .await?;
    let mut overrides: HashMap<String, String> = HashMap::new();
    let mut globals = Vec::new();
    for row in &owned {
        if row.user_id.is_some() {
            if let Some(s) = &row.symbol {
                overrides.insert(
                    s.clone(),
                    blist::category_from_reason(row.reason.as_deref()).to_string(),
                );
            }
        } else {
            globals.push((
                row.id,
                row.symbol.clone().unwrap_or_default(),
                row.reason.clone(),
                row.created_at,
            ));
        }
    }
    Ok(Json(Value::Array(
        globals
            .into_iter()
            .map(|(id, symbol, reason, created_at)| {
                let mut v = entry_response(id, &symbol, &reason, &created_at);
                if let Some(cat) = overrides.get(&symbol) {
                    v["user_override_category"] = Value::String(cat.clone());
                }
                v
            })
            .collect(),
    )))
}

/// POST /api/blacklist/ (add_to_blacklist, blacklist:write) -> 201.
/// Already-categorized and blank symbols are skipped; an empty result is 201 [].
async fn add_to_blacklist(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Response> {
    require_permission(&user, BLACKLIST_WRITE)?;
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let (symbols, reason) = match &obj {
        None => (None, None),
        Some(o) => {
            let whole = o.clone();
            (
                jbody::req_list_of_str(&mut errors, o, &whole, "symbols"),
                jbody::opt_str(&mut errors, o, "reason"),
            )
        }
    };
    errors.finish()?;
    let (symbols, reason) = (symbols.expect("validated"), reason.expect("validated"));
    let reason: Option<String> = reason;

    let mut added = Vec::new();
    for symbol in &symbols {
        let normalized = symbol.to_uppercase().trim().to_string();
        if normalized.is_empty() {
            continue;
        }
        let existing: Option<(i32,)> = sqlx::query_as(
            "SELECT id FROM trading.blacklisted_coins WHERE symbol = $1 AND user_id IS NULL",
        )
        .bind(&normalized)
        .fetch_optional(&state.db)
        .await?;
        if existing.is_some() {
            continue;
        }
        let row: (i32, Option<NaiveDateTime>) = sqlx::query_as(
            "INSERT INTO trading.blacklisted_coins (symbol, reason, user_id) \
             VALUES ($1, $2, NULL) RETURNING id, created_at",
        )
        .bind(&normalized)
        .bind(reason.as_deref())
        .fetch_one(&state.db)
        .await?;
        added.push(entry_response(row.0, &normalized, &reason, &row.1));
    }
    // One commit like Python's single commit after the loop (each statement in
    // sqlx is implicitly committed here; the observable behavior matches).
    Ok((StatusCode::CREATED, Json(Value::Array(added))).into_response())
}

/// POST /api/blacklist/single (add_single_to_blacklist) -> 201.
async fn add_single_to_blacklist(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Response> {
    require_permission(&user, BLACKLIST_WRITE)?;
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let (symbol, reason) = match &obj {
        None => (None, None),
        Some(o) => {
            let whole = o.clone();
            (
                jbody::req_str(&mut errors, o, &whole, "symbol"),
                jbody::opt_str(&mut errors, o, "reason"),
            )
        }
    };
    errors.finish()?;
    let (symbol, reason) = (symbol.expect("validated"), reason.expect("validated"));

    let normalized = symbol.to_uppercase().trim().to_string();
    if normalized.is_empty() {
        return Err(ApiError::bad_request("Symbol cannot be empty"));
    }
    let existing: Option<(i32,)> = sqlx::query_as(
        "SELECT id FROM trading.blacklisted_coins WHERE symbol = $1 AND user_id IS NULL",
    )
    .bind(&normalized)
    .fetch_optional(&state.db)
    .await?;
    if existing.is_some() {
        return Err(ApiError {
            status: StatusCode::CONFLICT,
            detail: Value::String(format!("{normalized} is already categorized")),
            bearer_challenge: false,
            retry_after: None,
        });
    }
    let row: GlobalRow = sqlx::query_as(
        "INSERT INTO trading.blacklisted_coins (symbol, reason, user_id) \
         VALUES ($1, $2, NULL) RETURNING id, symbol, reason, created_at",
    )
    .bind(&normalized)
    .bind(reason.as_deref())
    .fetch_one(&state.db)
    .await?;
    Ok((
        StatusCode::CREATED,
        Json(entry_response(
            row.id,
            &row.symbol.unwrap_or(normalized),
            &row.reason,
            &row.created_at,
        )),
    )
        .into_response())
}

async fn global_entry(state: &AppState, symbol: &str) -> ApiResult<GlobalRow> {
    let normalized = symbol.to_uppercase().trim().to_string();
    let row: Option<GlobalRow> = sqlx::query_as(
        "SELECT id, symbol, reason, created_at FROM trading.blacklisted_coins \
         WHERE symbol = $1 AND user_id IS NULL",
    )
    .bind(&normalized)
    .fetch_optional(&state.db)
    .await?;
    row.ok_or_else(|| ApiError::not_found(format!("{normalized} is not categorized")))
}

/// DELETE /api/blacklist/{symbol} (remove_from_blacklist).
async fn remove_from_blacklist(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(symbol): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, BLACKLIST_WRITE)?;
    let entry = global_entry(&state, &symbol).await?;
    let normalized = symbol.to_uppercase().trim().to_string();
    sqlx::query("DELETE FROM trading.blacklisted_coins WHERE id = $1")
        .bind(entry.id)
        .execute(&state.db)
        .await?;
    Ok(Json(
        json!({"message": format!("{normalized} removed from categorization")}),
    ))
}

/// PUT /api/blacklist/{symbol} (update_blacklist_reason).
async fn update_blacklist_reason(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(symbol): Path<String>,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, BLACKLIST_WRITE)?;
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let reason: Option<Option<String>> = match &obj {
        None => None,
        Some(o) => jbody::opt_str(&mut errors, o, "reason"),
    };
    errors.finish()?;
    let reason = reason.expect("validated");

    let entry = global_entry(&state, &symbol).await?;
    // Free-text edits keep the row's existing category prefix (the weekly
    // review and delist classifier key off it).
    let new_reason: Option<String> = match reason {
        Some(r)
            if !r.is_empty()
                && !blist::VALID_CATEGORIES
                    .iter()
                    .any(|c| r.starts_with(&format!("[{c}]"))) =>
        {
            let existing_cat = blist::category_from_reason(entry.reason.as_deref());
            Some(format!("[{existing_cat}] {r}").trim().to_string())
        }
        other => other,
    };
    let row: GlobalRow = sqlx::query_as(
        "UPDATE trading.blacklisted_coins SET reason = $1 WHERE id = $2 \
         RETURNING id, symbol, reason, created_at",
    )
    .bind(new_reason.as_deref())
    .bind(entry.id)
    .fetch_one(&state.db)
    .await?;
    let normalized = symbol.to_uppercase().trim().to_string();
    Ok(Json(entry_response(
        row.id,
        &row.symbol.unwrap_or(normalized),
        &row.reason,
        &row.created_at,
    )))
}

/// GET /api/blacklist/check/{symbol} (check_if_blacklisted): the global
/// categorization resolved for the coinbase exchange view.
async fn check_if_blacklisted(
    State(state): State<AppState>,
    _user: CurrentUser,
    Path(symbol): Path<String>,
) -> ApiResult<Json<Value>> {
    let normalized = symbol.to_uppercase().trim().to_string();
    let rows: Vec<blist::BlacklistRow> = sqlx::query_as(
        "SELECT id, user_id, symbol, reason, exchange FROM trading.blacklisted_coins \
         WHERE symbol = $1 AND user_id IS NULL",
    )
    .bind(&normalized)
    .fetch_all(&state.db)
    .await?;
    let resolved = blist::resolve(&rows, "coinbase");
    match resolved.get(normalized.as_str()) {
        None => Ok(Json(json!({
            "symbol": normalized,
            "is_categorized": false,
            "category": null,
            "reason": null,
        }))),
        Some(entry) => Ok(Json(json!({
            "symbol": normalized,
            "is_categorized": true,
            "category": blist::category_from_reason(entry.reason.as_deref()),
            "reason": entry.reason,
        }))),
    }
}

// ---------------------------------------------------------------------------
// Collapse risk (GET /api/blacklist/collapse-risk)
// ---------------------------------------------------------------------------
// Port of `get_collapse_risk` + `collapse_store.get_collapse_risks`: daily
// per-coin collapse scores persisted as one JSON row in system.settings
// (`coin_collapse_risk`), served fail-open (missing/malformed/stale payload
// yields empty coins). Two deliberate deltas from Python, both documented:
// - No in-process 60 s payload cache: every request reads the row fresh.
//   (Like the seasonality port skipping `api_cache`, this is fresher, never
//   staler — and keeps parity deterministic. The classifier writes daily.)
// - Symbol case mapping uses Unicode uppercase like Python `str.upper()`;
//   coin symbols are ASCII in practice.

const COLLAPSE_RISK_KEY: &str = "coin_collapse_risk";
const COLLAPSE_STALE_SECONDS: i64 = 48 * 60 * 60;
const COLLAPSE_BLOCK_SCORE: i64 = 5;

/// Python `int(v)`: truncates floats, parses digit strings, counts bools;
/// anything else is missing (the caller skips the entry).
fn py_int_value(v: &Value) -> Option<i64> {
    match v {
        Value::Number(n) => n.as_i64().or_else(|| n.as_f64().map(|f| f.trunc() as i64)),
        Value::Bool(b) => Some(i64::from(*b)),
        Value::String(s) => s.parse::<i64>().ok(),
        _ => None,
    }
}

/// Python `list(v.get(name, []))`: a list is kept as-is, a string becomes its
/// chars, a missing key is `[]`; any other present type raises, so the caller
/// skips the entry.
fn py_str_list(v: Option<&Value>) -> Option<Vec<String>> {
    match v {
        None => Some(Vec::new()),
        Some(Value::Array(items)) => items
            .iter()
            .map(|item| item.as_str().map(str::to_string))
            .collect::<Option<Vec<String>>>(),
        Some(Value::String(s)) => Some(s.chars().map(|c| c.to_string()).collect()),
        Some(_) => None,
    }
}

/// `datetime.fromisoformat` for payload timestamps: RFC3339 with offset,
/// else naive interpreted as UTC; unparseable is missing (caller fails open).
fn parse_computed_at(raw: &str) -> Option<DateTime<Utc>> {
    if let Ok(dt) = DateTime::parse_from_rfc3339(raw) {
        return Some(dt.with_timezone(&Utc));
    }
    let no_z = raw.strip_suffix(['Z', 'z']).unwrap_or(raw);
    if let Ok(dt) = DateTime::parse_from_rfc3339(no_z) {
        return Some(dt.with_timezone(&Utc));
    }
    NaiveDateTime::parse_from_str(no_z, "%Y-%m-%dT%H:%M:%S%.f")
        .or_else(|_| NaiveDateTime::parse_from_str(no_z, "%Y-%m-%d %H:%M:%S%.f"))
        .or_else(|_| NaiveDateTime::parse_from_str(no_z, "%Y-%m-%dT%H:%M:%S"))
        .or_else(|_| NaiveDateTime::parse_from_str(no_z, "%Y-%m-%d %H:%M:%S"))
        .ok()
        .map(|naive| naive.and_utc())
}

/// Pure port of `get_collapse_risks` + response building: parsed settings
/// payload (or `None` when the row is missing/empty/malformed) at `now`.
fn collapse_response(payload: Option<&Value>, now: DateTime<Utc>) -> Value {
    let mut coins = Map::new();
    if let Some(data) = payload {
        let computed_at = data
            .get("computed_at")
            .and_then(Value::as_str)
            .and_then(parse_computed_at);
        let fresh =
            computed_at.is_some_and(|at| (now - at).num_seconds() <= COLLAPSE_STALE_SECONDS);
        if fresh && let Some(entries) = data.get("coins").and_then(Value::as_object) {
            for (sym, v) in entries {
                let score = v.get("score").and_then(py_int_value);
                let signals = py_str_list(v.get("signals"));
                let reasons = py_str_list(v.get("reasons"));
                if let (Some(score), Some(signals), Some(reasons)) = (score, signals, reasons) {
                    coins.insert(
                        sym.to_uppercase(),
                        json!({
                            "score": score,
                            "signals": signals,
                            "reasons": reasons,
                            "blocking": score >= COLLAPSE_BLOCK_SCORE,
                        }),
                    );
                }
            }
        }
    }
    json!({"block_score": COLLAPSE_BLOCK_SCORE, "coins": coins})
}

/// GET /api/blacklist/collapse-risk (get_collapse_risk): daily per-coin
/// collapse-risk scores, empty when the payload is missing/malformed/stale.
async fn get_collapse_risk(
    State(state): State<AppState>,
    _user: CurrentUser,
) -> ApiResult<Json<Value>> {
    let raw = stored_setting(&state, COLLAPSE_RISK_KEY).await?;
    let payload: Option<Value> = raw
        .filter(|s| !s.is_empty())
        .and_then(|s| serde_json::from_str(&s).ok());
    Ok(Json(collapse_response(payload.as_ref(), Utc::now())))
}

#[cfg(test)]
mod collapse_risk_tests {
    use super::*;
    use chrono::TimeZone;

    fn utc(y: i32, m: u32, d: u32, h: u32) -> DateTime<Utc> {
        Utc.with_ymd_and_hms(y, m, d, h, 0, 0).unwrap()
    }

    fn payload(computed_at: &str, coins: Value) -> Value {
        json!({"computed_at": computed_at, "coins": coins})
    }

    #[test]
    fn missing_or_empty_payload_yields_empty_coins() {
        let now = utc(2026, 11, 29, 12);
        for payload in [None, Some(json!(null)), Some(json!({})), Some(json!("x"))] {
            let body = collapse_response(payload.as_ref(), now);
            assert_eq!(body, json!({"block_score": 5, "coins": {}}));
        }
    }

    #[test]
    fn stale_payload_yields_empty_coins() {
        // 49 h old exceeds the 48 h staleness window; exactly 48 h is fresh.
        let now = utc(2026, 11, 29, 12);
        let coins = json!({"BTC": {"score": 9, "signals": ["s"], "reasons": ["r"]}});
        let stale = collapse_response(
            Some(&payload("2026-11-27T11:00:00+00:00", coins.clone())),
            now,
        );
        assert_eq!(stale["coins"], json!({}));
        let fresh = collapse_response(Some(&payload("2026-11-27T12:00:00+00:00", coins)), now);
        assert_eq!(fresh["coins"]["BTC"]["score"], 9);
    }

    #[test]
    fn entries_uppercase_blocking_and_skip_malformed() {
        let now = utc(2026, 11, 29, 12);
        let coins = json!({
            "btc": {"score": 7, "signals": ["s1"], "reasons": ["r1"]},
            "eth": {"score": 2, "signals": [], "reasons": []},
            "bad": {"score": "high", "signals": [], "reasons": []},
            "bad2": {"signals": [], "reasons": []},
        });
        let body = collapse_response(Some(&payload("2026-11-29T00:00:00+00:00", coins)), now);
        assert_eq!(
            body["coins"],
            json!({
                "BTC": {"score": 7, "signals": ["s1"], "reasons": ["r1"], "blocking": true},
                "ETH": {"score": 2, "signals": [], "reasons": [], "blocking": false},
            })
        );
        assert_eq!(body["block_score"], 5);
    }

    #[test]
    fn python_int_and_list_edge_semantics() {
        assert_eq!(py_int_value(&json!(5.9)), Some(5));
        assert_eq!(py_int_value(&json!("5")), Some(5));
        assert_eq!(py_int_value(&json!(true)), Some(1));
        assert_eq!(py_int_value(&json!("high")), None);
        assert_eq!(
            py_str_list(Some(&json!("ab"))),
            Some(vec!["a".to_string(), "b".to_string()])
        );
        assert_eq!(py_str_list(None), Some(Vec::new()));
        assert_eq!(py_str_list(Some(&json!(42))), None);
    }
}
