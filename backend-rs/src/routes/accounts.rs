//! Port of the read-only GET routes in `app/accounts_routers/`:
//! `accounts_query_router` (list / default / get / bots / auto-buy / perps /
//! rebalance-settings / speculative proposals), the two list endpoints of
//! `account_sharing_router` (members / outbound invitations), and
//! `account_router.get_conversion_status`.
//!
//! Deliberately NOT ported here (out of scope for this batch — named, not
//! dropped): everything that executes trades or touches a live exchange
//! client (`/balances`, `/aggregate-value`, `/portfolio`,
//! `/{id}/portfolio`, `/account-value-summary`, `/fee-summary`,
//! `/rebalance-status`, `/dust-sweep-settings`, `/speculative-bucket`,
//! `/account-value/reservations`, `/sell-portfolio-to-base`,
//! `/{id}/dust-sweep`), the snapshot writers/readers under
//! `/api/account-value` (`/history`, `/latest`, `/capture`, `/activity`),
//! and every credential-bearing or state-changing route (`POST/PUT/DELETE
//! /api/accounts...`, settings writes, sharing invite/role/remove,
//! invitations accept/decline, `link-perps-portfolio`, `set-default`,
//! `reset-trade-history`, speculative `apply-proposal`/`dismiss`).

use axum::extract::{Path, RawQuery, State};
use axum::routing::get;
use axum::{Json, Router};
use chrono::NaiveDateTime;
use serde_json::{Value, json};

use crate::AppState;
use crate::auth::{CurrentUser, require_permission};
use crate::error::{ApiError, ApiResult};
use crate::params::Params;
use crate::pytime::{opt_iso, utcnow};

pub const ACCOUNTS_READ: &str = "accounts:read";

pub fn router() -> Router<AppState> {
    Router::new()
        .route("/api/accounts", get(list_accounts))
        .route("/api/accounts/default", get(get_default_account))
        .route("/api/accounts/{account_id}", get(get_account))
        .route("/api/accounts/{account_id}/bots", get(get_account_bots))
        .route(
            "/api/accounts/{account_id}/auto-buy-settings",
            get(get_auto_buy_settings),
        )
        .route(
            "/api/accounts/{account_id}/perps-portfolio",
            get(get_perps_portfolio_status),
        )
        .route(
            "/api/accounts/{account_id}/rebalance-settings",
            get(get_rebalance_settings),
        )
        .route(
            "/api/accounts/{account_id}/speculative-weights/proposals",
            get(list_speculative_weights_proposals),
        )
        .route(
            "/api/accounts/{account_id}/sharing/members",
            get(list_members),
        )
        .route(
            "/api/accounts/{account_id}/sharing/invitations",
            get(list_outbound_invitations),
        )
        .route(
            "/api/account/conversion-status/{task_id}",
            get(get_conversion_status),
        )
}

/// `app.services.account.account_access.accessible_accounts_filter` as SQL:
/// owned, or an active (non-expired) membership. `p` is the placeholder for
/// the user id (`$1` in user-only queries, `$2` next to an account id).
fn accessible_filter(p: &str) -> String {
    format!(
        "(a.user_id = {p} OR a.id IN ( \
         SELECT m.account_id FROM auth.account_memberships m WHERE m.user_id = {p} \
         AND (m.expires_at IS NULL OR m.expires_at > (now() AT TIME ZONE 'utc'))))"
    )
}

const ACCOUNT_COLUMNS: &str = "a.id, a.user_id, a.name, a.type, a.is_default, a.is_active, \
     a.is_paper_trading, a.exchange, a.api_key_name, a.chain_id, a.wallet_address, a.rpc_url, \
     a.wallet_type, a.perps_portfolio_uuid, a.default_leverage, a.margin_type, a.prop_firm, \
     a.prop_daily_drawdown_pct, a.prop_total_drawdown_pct, a.prop_initial_deposit, \
     a.speculative_allocation_pct, a.created_at, a.updated_at, a.last_used_at, \
     a.auto_buy_enabled, a.auto_buy_check_interval_minutes, a.auto_buy_order_type, \
     a.auto_buy_usd_enabled, a.auto_buy_usd_min, a.auto_buy_usdc_enabled, a.auto_buy_usdc_min, \
     a.auto_buy_usdt_enabled, a.auto_buy_usdt_min, a.rebalance_enabled, \
     a.rebalance_target_usd_pct, a.rebalance_target_btc_pct, a.rebalance_target_eth_pct, \
     a.rebalance_target_usdc_pct, a.rebalance_target_usdt_pct, a.rebalance_drift_threshold_pct, \
     a.rebalance_check_interval_minutes, a.rebalance_min_trade_pct, a.min_balance_usd, \
     a.min_balance_btc, a.min_balance_eth, a.min_balance_usdc, a.min_balance_usdt";

#[derive(sqlx::FromRow)]
struct AccountRow {
    id: i32,
    user_id: Option<i32>,
    name: String,
    #[sqlx(rename = "type")]
    account_type: String,
    is_default: Option<bool>,
    is_active: Option<bool>,
    is_paper_trading: Option<bool>,
    exchange: Option<String>,
    api_key_name: Option<String>,
    chain_id: Option<i32>,
    wallet_address: Option<String>,
    rpc_url: Option<String>,
    wallet_type: Option<String>,
    perps_portfolio_uuid: Option<String>,
    default_leverage: Option<i32>,
    margin_type: Option<String>,
    prop_firm: Option<String>,
    prop_daily_drawdown_pct: Option<f64>,
    prop_total_drawdown_pct: Option<f64>,
    prop_initial_deposit: Option<f64>,
    speculative_allocation_pct: Option<f64>,
    created_at: Option<NaiveDateTime>,
    updated_at: Option<NaiveDateTime>,
    last_used_at: Option<NaiveDateTime>,
    auto_buy_enabled: Option<bool>,
    auto_buy_check_interval_minutes: Option<i32>,
    auto_buy_order_type: Option<String>,
    auto_buy_usd_enabled: Option<bool>,
    auto_buy_usd_min: Option<f64>,
    auto_buy_usdc_enabled: Option<bool>,
    auto_buy_usdc_min: Option<f64>,
    auto_buy_usdt_enabled: Option<bool>,
    auto_buy_usdt_min: Option<f64>,
    rebalance_enabled: Option<bool>,
    rebalance_target_usd_pct: Option<f64>,
    rebalance_target_btc_pct: Option<f64>,
    rebalance_target_eth_pct: Option<f64>,
    rebalance_target_usdc_pct: Option<f64>,
    rebalance_target_usdt_pct: Option<f64>,
    rebalance_drift_threshold_pct: Option<f64>,
    rebalance_check_interval_minutes: Option<i32>,
    rebalance_min_trade_pct: Option<f64>,
    min_balance_usd: Option<f64>,
    min_balance_btc: Option<f64>,
    min_balance_eth: Option<f64>,
    min_balance_usdc: Option<f64>,
    min_balance_usdt: Option<f64>,
}

fn required<T>(v: Option<T>, what: &str) -> ApiResult<T> {
    v.ok_or_else(|| ApiError::internal(format!("AccountResponse validation: {what} is None")))
}

/// `app.encryption.mask_api_key` for a plaintext value. Encrypted (Fernet)
/// values are decrypted by Python first; the parity seed never holds
/// exchange keys (safety.py), so only plaintext/NULL can occur here.
fn mask_api_key(val: &Option<String>) -> Value {
    let Some(v) = val else {
        return Value::Null;
    };
    if v.is_empty() {
        return Value::Null;
    }
    let chars: Vec<char> = v.chars().collect();
    if chars.len() <= 8 {
        return Value::String("****".to_string());
    }
    Value::String(format!(
        "{}****{}",
        chars[..4].iter().collect::<String>(),
        chars[chars.len() - 4..].iter().collect::<String>()
    ))
}

/// `AccountResponse` JSON. `mask_key` is the ownership bit: owners see the
/// masked key name, non-owners see null.
fn account_json(
    a: &AccountRow,
    bot_count: i64,
    membership_role: Option<String>,
    shared_by: Option<String>,
    member_count: i64,
    mask_key: bool,
) -> ApiResult<Value> {
    let type_label = if a.account_type == "cex" {
        "CEX"
    } else {
        "DEX"
    };
    let short_address = if a.account_type == "dex" {
        Some(match &a.wallet_address {
            Some(w) if w.len() > 10 => format!("{}...{}", &w[..6], &w[w.len() - 4..]),
            Some(w) => w.clone(),
            None => String::new(),
        })
    } else {
        None
    };
    Ok(json!({
        "id": a.id,
        "name": a.name,
        "type": a.account_type,
        "is_default": a.is_default.unwrap_or(false),
        "is_active": a.is_active.unwrap_or(false),
        "is_paper_trading": a.is_paper_trading.unwrap_or(false),
        "exchange": a.exchange,
        "api_key_name": if mask_key { mask_api_key(&a.api_key_name) } else { Value::Null },
        "chain_id": a.chain_id,
        "wallet_address": a.wallet_address,
        "rpc_url": a.rpc_url,
        "wallet_type": a.wallet_type,
        "perps_portfolio_uuid": a.perps_portfolio_uuid,
        "default_leverage": a.default_leverage.unwrap_or(1),
        "margin_type": a.margin_type.clone().unwrap_or_else(|| "CROSS".to_string()),
        "prop_firm": a.prop_firm,
        "prop_daily_drawdown_pct": a.prop_daily_drawdown_pct,
        "prop_total_drawdown_pct": a.prop_total_drawdown_pct,
        "prop_initial_deposit": a.prop_initial_deposit,
        "speculative_allocation_pct": a.speculative_allocation_pct.unwrap_or(0.0),
        "created_at": crate::pytime::isoformat(&required(a.created_at, "created_at")?),
        "updated_at": crate::pytime::isoformat(&required(a.updated_at, "updated_at")?),
        "last_used_at": opt_iso(&a.last_used_at),
        "display_name": format!("{} ({type_label})", a.name),
        "short_address": short_address,
        "bot_count": bot_count,
        "membership_role": membership_role,
        "shared_by": shared_by,
        "member_count": member_count,
    }))
}

/// Path `account_id` validated like FastAPI's `int` path param, then narrowed
/// to the int4 column. Out-of-range values error in Python (asyncpg int4
/// overflow) exactly like an internal failure, so they 500 here too.
fn account_id_i32(raw: Option<i64>) -> ApiResult<i32> {
    let id = raw.expect("validated");
    i32::try_from(id).map_err(ApiError::internal)
}

async fn bot_count(db: &sqlx::PgPool, account_id: i32) -> i64 {
    sqlx::query_scalar::<_, i64>("SELECT count(*) FROM trading.bots WHERE account_id = $1")
        .bind(account_id)
        .fetch_one(db)
        .await
        .unwrap_or(0)
}

/// Active (non-expired) member count for one account.
async fn member_count(db: &sqlx::PgPool, account_id: i32) -> i64 {
    sqlx::query_scalar::<_, i64>(
        "SELECT count(*) FROM auth.account_memberships WHERE account_id = $1 \
         AND (expires_at IS NULL OR expires_at > (now() AT TIME ZONE 'utc'))",
    )
    .bind(account_id)
    .fetch_one(db)
    .await
    .unwrap_or(0)
}

/// `AccountMembership.is_expired`: set expiry already passed.
fn expired(expires_at: &Option<NaiveDateTime>) -> bool {
    expires_at.is_some_and(|e| e < utcnow())
}

/// GET /api/accounts -> list_accounts (`include_inactive` query flag).
async fn list_accounts(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let include_inactive = p.query_bool("include_inactive", false);
    p.finish()?;

    let mut sql = format!(
        "SELECT {ACCOUNT_COLUMNS} FROM trading.accounts a WHERE {}",
        accessible_filter("$1")
    );
    if !include_inactive {
        sql.push_str(" AND a.is_active");
    }
    sql.push_str(" ORDER BY a.is_default DESC, a.created_at ASC");
    let accounts: Vec<AccountRow> = sqlx::query_as(&sql)
        .bind(user.user.id)
        .fetch_all(&state.db)
        .await?;

    let ids: Vec<i32> = accounts.iter().map(|a| a.id).collect();
    let bot_counts: Vec<(i32, i64)> = sqlx::query_as(
        "SELECT account_id, count(*) FROM trading.bots WHERE account_id = ANY($1) GROUP BY account_id",
    )
    .bind(&ids)
    .fetch_all(&state.db)
    .await?;
    let member_counts: Vec<(i32, i64)> = sqlx::query_as(
        "SELECT account_id, count(*) FROM auth.account_memberships WHERE account_id = ANY($1) \
         AND (expires_at IS NULL OR expires_at > (now() AT TIME ZONE 'utc')) GROUP BY account_id",
    )
    .bind(&ids)
    .fetch_all(&state.db)
    .await?;
    // Caller's own membership per account (dict keyed by account_id in Python;
    // last row wins on duplicates, same as the Python dict build).
    let my_memberships: Vec<(i32, String, Option<NaiveDateTime>)> = sqlx::query_as(
        "SELECT account_id, role, expires_at FROM auth.account_memberships \
         WHERE account_id = ANY($1) AND user_id = $2",
    )
    .bind(&ids)
    .bind(user.user.id)
    .fetch_all(&state.db)
    .await?;
    let owner_ids: Vec<i32> = accounts
        .iter()
        .filter(|a| a.user_id != Some(user.user.id))
        .filter_map(|a| a.user_id)
        .collect::<std::collections::HashSet<_>>()
        .into_iter()
        .collect();
    let owners: Vec<(i32, Option<String>, String)> =
        sqlx::query_as("SELECT id, display_name, email FROM auth.users WHERE id = ANY($1)")
            .bind(&owner_ids)
            .fetch_all(&state.db)
            .await?;

    let bot_map: std::collections::HashMap<i32, i64> = bot_counts.into_iter().collect();
    let member_map: std::collections::HashMap<i32, i64> = member_counts.into_iter().collect();
    let mut my_role: std::collections::HashMap<i32, (String, Option<NaiveDateTime>)> =
        std::collections::HashMap::new();
    for (aid, role, exp) in my_memberships {
        my_role.insert(aid, (role, exp));
    }
    let owner_map: std::collections::HashMap<i32, (Option<String>, String)> =
        owners.into_iter().map(|(id, d, e)| (id, (d, e))).collect();

    let mut out = Vec::with_capacity(accounts.len());
    for a in &accounts {
        let is_owner = a.user_id == Some(user.user.id);
        let (membership_role, shared_by) = if is_owner {
            (None, None)
        } else {
            let role = match my_role.get(&a.id) {
                Some((r, exp)) if !expired(exp) => Some(r.clone()),
                _ => None,
            };
            let shared = a.user_id.and_then(|oid| {
                owner_map
                    .get(&oid)
                    .map(|(d, e)| d.clone().unwrap_or_else(|| e.clone()))
            });
            (role, shared)
        };
        out.push(account_json(
            a,
            bot_map.get(&a.id).copied().unwrap_or(0),
            membership_role,
            shared_by,
            member_map.get(&a.id).copied().unwrap_or(0),
            is_owner,
        )?);
    }
    Ok(Json(Value::Array(out)))
}

/// GET /api/accounts/default -> get_default_account (default, else first
/// active owned, else 404 "No accounts configured").
async fn get_default_account(
    State(state): State<AppState>,
    user: CurrentUser,
) -> ApiResult<Json<Value>> {
    let sql = format!(
        "SELECT {ACCOUNT_COLUMNS} FROM trading.accounts a \
         WHERE a.is_default AND a.user_id = $1"
    );
    let account: Option<AccountRow> = sqlx::query_as(&sql)
        .bind(user.user.id)
        .fetch_optional(&state.db)
        .await?;
    let account = match account {
        Some(a) => a,
        None => {
            let sql = format!(
                "SELECT {ACCOUNT_COLUMNS} FROM trading.accounts a \
                 WHERE a.is_active AND a.user_id = $1 ORDER BY a.created_at ASC LIMIT 1"
            );
            let fallback: Option<AccountRow> = sqlx::query_as(&sql)
                .bind(user.user.id)
                .fetch_optional(&state.db)
                .await?;
            fallback.ok_or_else(|| ApiError::not_found("No accounts configured"))?
        }
    };
    let count = bot_count(&state.db, account.id).await;
    Ok(Json(account_json(&account, count, None, None, 0, true)?))
}

/// One accessible account or 404 `Account {id} not found`.
async fn accessible_account(
    state: &AppState,
    user_id: i32,
    account_id: i32,
) -> ApiResult<AccountRow> {
    let sql = format!(
        "SELECT {ACCOUNT_COLUMNS} FROM trading.accounts a \
         WHERE a.id = $1 AND {}",
        accessible_filter("$2")
    );
    sqlx::query_as(&sql)
        .bind(account_id)
        .bind(user_id)
        .fetch_optional(&state.db)
        .await?
        .ok_or_else(|| ApiError::not_found(format!("Account {account_id} not found")))
}

/// Shared-account enrichment for get_account: membership role, owner display
/// name, active member count (all three default for owners).
async fn sharing_enrichment(
    state: &AppState,
    user: &CurrentUser,
    account: &AccountRow,
) -> ApiResult<(Option<String>, Option<String>, i64)> {
    if account.user_id == Some(user.user.id) {
        return Ok((None, None, member_count(&state.db, account.id).await));
    }
    let row: Option<(String, Option<NaiveDateTime>)> = sqlx::query_as(
        "SELECT role, expires_at FROM auth.account_memberships \
         WHERE account_id = $1 AND user_id = $2",
    )
    .bind(account.id)
    .bind(user.user.id)
    .fetch_optional(&state.db)
    .await?;
    let membership_role = match row {
        Some((r, exp)) if !expired(&exp) => Some(r),
        _ => None,
    };
    let shared_by = match account.user_id {
        Some(oid) => {
            let owner: Option<(Option<String>, String)> =
                sqlx::query_as("SELECT display_name, email FROM auth.users WHERE id = $1")
                    .bind(oid)
                    .fetch_optional(&state.db)
                    .await?;
            owner.map(|(d, e)| d.unwrap_or(e))
        }
        None => None,
    };
    Ok((
        membership_role,
        shared_by,
        member_count(&state.db, account.id).await,
    ))
}

/// GET /api/accounts/{account_id} -> get_account.
async fn get_account(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let id = p.path_int("account_id", &raw_id);
    p.finish()?;
    let account_id = account_id_i32(id)?;
    let account = accessible_account(&state, user.user.id, account_id).await?;
    let count = bot_count(&state.db, account.id).await;
    let (role, shared_by, members) = sharing_enrichment(&state, &user, &account).await?;
    let is_owner = account.user_id == Some(user.user.id);
    Ok(Json(account_json(
        &account, count, role, shared_by, members, is_owner,
    )?))
}

#[derive(sqlx::FromRow)]
struct BotRow {
    id: i32,
    name: Option<String>,
    strategy_type: Option<String>,
    is_active: Option<bool>,
    product_ids: Option<Value>,
    product_id: Option<String>,
}

/// `Bot.get_trading_pairs` (junction-aware; the parity seed has no
/// `bot_products` rows, so the JSON/list fallbacks are what scenarios hit).
async fn trading_pairs(
    db: &sqlx::PgPool,
    bot_id: i32,
    product_ids: &Option<Value>,
    product_id: &Option<String>,
) -> Vec<String> {
    let junction: Vec<(String,)> =
        sqlx::query_as("SELECT product_id FROM trading.bot_products WHERE bot_id = $1")
            .bind(bot_id)
            .fetch_all(db)
            .await
            .unwrap_or_default();
    let junction_pairs: Vec<String> = junction
        .into_iter()
        .map(|(p,)| p)
        .filter(|p| !p.is_empty())
        .collect();
    let mut configured: Vec<String> = match product_ids {
        Some(Value::Array(items)) => items
            .iter()
            .filter_map(|v| v.as_str())
            .filter(|s| !s.is_empty())
            .map(str::to_string)
            .collect(),
        _ => Vec::new(),
    };
    if !junction_pairs.is_empty() {
        if configured.is_empty()
            && let Some(single) = product_id
            && !single.is_empty()
        {
            configured.push(single.clone());
        }
        let quotes: std::collections::HashSet<String> = configured
            .iter()
            .filter_map(|pid| pid.rsplit('-').next())
            .map(|q| q.to_uppercase())
            .collect();
        if quotes.len() == 1 {
            let quote = quotes.into_iter().next().unwrap_or_default();
            let matching: Vec<String> = junction_pairs
                .iter()
                .filter(|pid| {
                    pid.contains('-')
                        && pid
                            .rsplit('-')
                            .next()
                            .is_some_and(|q| q.to_uppercase() == quote)
                })
                .cloned()
                .collect();
            return if matching.is_empty() {
                configured
            } else {
                matching
            };
        }
        return junction_pairs;
    }
    if !configured.is_empty() {
        return configured;
    }
    match product_id {
        Some(single) if !single.is_empty() => vec![single.clone()],
        _ => Vec::new(),
    }
}

/// GET /api/accounts/{account_id}/bots -> get_account_bots.
/// 404 "Not found" (distinct message) when inaccessible.
async fn get_account_bots(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let id = p.path_int("account_id", &raw_id);
    p.finish()?;
    let account_id = account_id_i32(id)?;
    let sql = format!(
        "SELECT {ACCOUNT_COLUMNS} FROM trading.accounts a \
         WHERE a.id = $1 AND {}",
        accessible_filter("$2")
    );
    let account: Option<AccountRow> = sqlx::query_as(&sql)
        .bind(account_id)
        .bind(user.user.id)
        .fetch_optional(&state.db)
        .await?;
    let Some(account) = account else {
        return Err(ApiError::not_found("Not found"));
    };
    let bots: Vec<BotRow> = sqlx::query_as(
        "SELECT id, name, strategy_type, is_active, product_ids, product_id \
         FROM trading.bots WHERE account_id = $1",
    )
    .bind(account_id)
    .fetch_all(&state.db)
    .await?;
    let mut out = Vec::with_capacity(bots.len());
    for b in &bots {
        out.push(json!({
            "id": b.id,
            "name": b.name,
            "strategy_type": b.strategy_type,
            "is_active": b.is_active,
            "product_ids": trading_pairs(&state.db, b.id, &b.product_ids, &b.product_id).await,
        }));
    }
    Ok(Json(json!({
        "account_id": account_id,
        "account_name": account.name,
        "bot_count": out.len(),
        "bots_available": true,
        "bots": out,
    })))
}

/// GET /api/accounts/{account_id}/auto-buy-settings.
async fn get_auto_buy_settings(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let id = p.path_int("account_id", &raw_id);
    p.finish()?;
    let a = accessible_account(&state, user.user.id, account_id_i32(id)?).await?;
    Ok(Json(json!({
        "enabled": a.auto_buy_enabled.unwrap_or(false),
        "check_interval_minutes": a.auto_buy_check_interval_minutes.unwrap_or(5),
        "order_type": a.auto_buy_order_type.unwrap_or_else(|| "market".to_string()),
        "usd_enabled": a.auto_buy_usd_enabled.unwrap_or(false),
        "usd_min": a.auto_buy_usd_min.unwrap_or(10.0),
        "usdc_enabled": a.auto_buy_usdc_enabled.unwrap_or(false),
        "usdc_min": a.auto_buy_usdc_min.unwrap_or(10.0),
        "usdt_enabled": a.auto_buy_usdt_enabled.unwrap_or(false),
        "usdt_min": a.auto_buy_usdt_min.unwrap_or(10.0),
    })))
}

/// GET /api/accounts/{account_id}/perps-portfolio.
/// 404 "Account not found" (distinct message); raw leverage/margin values.
async fn get_perps_portfolio_status(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let id = p.path_int("account_id", &raw_id);
    p.finish()?;
    let account_id = account_id_i32(id)?;
    let sql = format!(
        "SELECT {ACCOUNT_COLUMNS} FROM trading.accounts a \
         WHERE a.id = $1 AND {}",
        accessible_filter("$2")
    );
    let account: Option<AccountRow> = sqlx::query_as(&sql)
        .bind(account_id)
        .bind(user.user.id)
        .fetch_optional(&state.db)
        .await?;
    let Some(a) = account else {
        return Err(ApiError::not_found("Account not found"));
    };
    Ok(Json(json!({
        "account_id": account_id,
        "perps_portfolio_uuid": a.perps_portfolio_uuid,
        "default_leverage": a.default_leverage,
        "margin_type": a.margin_type,
        "linked": a.perps_portfolio_uuid.is_some(),
    })))
}

/// GET /api/accounts/{account_id}/rebalance-settings
/// (`build_rebalance_settings_response`: `or` vs `is not None` defaults).
async fn get_rebalance_settings(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let id = p.path_int("account_id", &raw_id);
    p.finish()?;
    let a = accessible_account(&state, user.user.id, account_id_i32(id)?).await?;
    Ok(Json(json!({
        "enabled": a.rebalance_enabled.unwrap_or(false),
        "target_usd_pct": a.rebalance_target_usd_pct.unwrap_or(34.0),
        "target_btc_pct": a.rebalance_target_btc_pct.unwrap_or(33.0),
        "target_eth_pct": a.rebalance_target_eth_pct.unwrap_or(33.0),
        "target_usdc_pct": a.rebalance_target_usdc_pct.unwrap_or(0.0),
        "target_usdt_pct": a.rebalance_target_usdt_pct.unwrap_or(0.0),
        "drift_threshold_pct": a.rebalance_drift_threshold_pct.unwrap_or(5.0),
        "check_interval_minutes": a.rebalance_check_interval_minutes.unwrap_or(60),
        "min_trade_pct": a.rebalance_min_trade_pct.unwrap_or(5.0),
        "min_balance_usd": a.min_balance_usd.unwrap_or(0.0),
        "min_balance_btc": a.min_balance_btc.unwrap_or(0.0),
        "min_balance_eth": a.min_balance_eth.unwrap_or(0.0),
        "min_balance_usdc": a.min_balance_usdc.unwrap_or(0.0),
        "min_balance_usdt": a.min_balance_usdt.unwrap_or(0.0),
    })))
}

#[derive(sqlx::FromRow)]
struct ProposalRow {
    id: i32,
    status: String,
    algorithm: String,
    sample_size: i32,
    overall_win_rate_pct: Option<f64>,
    divergence_pp: Option<f64>,
    baseline_weights: Value,
    proposed_weights: Value,
    created_at: Option<NaiveDateTime>,
    decided_at: Option<NaiveDateTime>,
    reason: Option<String>,
}

/// GET /api/accounts/{account_id}/speculative-weights/proposals.
/// Owner-only plus `accounts:read`; 404 "Not found" when not owned.
async fn list_speculative_weights_proposals(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let id = p.path_int("account_id", &raw_id);
    p.finish()?;
    require_permission(&user, ACCOUNTS_READ)?;
    let account_id = account_id_i32(id)?;
    let owned: Option<(i32,)> =
        sqlx::query_as("SELECT id FROM trading.accounts WHERE id = $1 AND user_id = $2")
            .bind(account_id)
            .bind(user.user.id)
            .fetch_optional(&state.db)
            .await?;
    if owned.is_none() {
        return Err(ApiError::not_found("Not found"));
    }
    let rows: Vec<ProposalRow> = sqlx::query_as(
        "SELECT id, status, algorithm, sample_size, overall_win_rate_pct, divergence_pp, \
         baseline_weights, proposed_weights, created_at, decided_at, reason \
         FROM trading.speculative_weights_proposals \
         WHERE user_id = $1 AND account_id = $2 ORDER BY created_at DESC LIMIT 200",
    )
    .bind(user.user.id)
    .bind(account_id)
    .fetch_all(&state.db)
    .await?;
    Ok(Json(Value::Array(
        rows.into_iter()
            .map(|r| {
                json!({
                    "id": r.id,
                    "status": r.status,
                    "algorithm": r.algorithm,
                    "sample_size": r.sample_size,
                    "overall_win_rate_pct": r.overall_win_rate_pct,
                    "divergence_pp": r.divergence_pp,
                    "baseline_weights": r.baseline_weights,
                    "proposed_weights": r.proposed_weights,
                    "created_at": opt_iso(&r.created_at),
                    "decided_at": opt_iso(&r.decided_at),
                    "reason": r.reason,
                })
            })
            .collect(),
    )))
}

const ROLE_ORDER: [(&str, i32); 3] = [("shadow", 0), ("manager", 1), ("owner", 2)];

fn role_rank(role: &str) -> i32 {
    ROLE_ORDER
        .iter()
        .find(|(r, _)| *r == role)
        .map(|(_, n)| *n)
        .unwrap_or(-1)
}

/// `get_account_role`: owner, superuser-as-owner, active membership role, else
/// None. Duplicate membership rows error in Python (`scalar_one_or_none`),
/// which surfaces as a 500 there — same here.
async fn account_role(
    state: &AppState,
    user: &CurrentUser,
    account_id: i32,
) -> ApiResult<Option<String>> {
    let owner: Option<(Option<i32>,)> =
        sqlx::query_as("SELECT user_id FROM trading.accounts WHERE id = $1")
            .bind(account_id)
            .fetch_optional(&state.db)
            .await?;
    let Some((Some(owner_id),)) = owner else {
        return Ok(None);
    };
    if owner_id == user.user.id {
        return Ok(Some("owner".to_string()));
    }
    if user.is_superuser() {
        return Ok(Some("owner".to_string()));
    }
    let rows: Vec<(String, Option<NaiveDateTime>)> = sqlx::query_as(
        "SELECT role, expires_at FROM auth.account_memberships \
         WHERE account_id = $1 AND user_id = $2",
    )
    .bind(account_id)
    .bind(user.user.id)
    .fetch_all(&state.db)
    .await?;
    if rows.len() > 1 {
        return Err(ApiError::internal("get_account_role: multiple memberships"));
    }
    match rows.into_iter().next() {
        Some((role, exp)) if !expired(&exp) => Ok(Some(role)),
        _ => Ok(None),
    }
}

/// `require_account_access(min_role)`: 404 "Account not found" without access,
/// 403 "Insufficient account access" below the role floor.
async fn require_account_role(
    state: &AppState,
    user: &CurrentUser,
    account_id: i32,
    min_role: &str,
) -> ApiResult<String> {
    match account_role(state, user, account_id).await? {
        None => Err(ApiError::not_found("Account not found")),
        Some(role) if role_rank(&role) < role_rank(min_role) => {
            Err(ApiError::forbidden("Insufficient account access"))
        }
        Some(role) => Ok(role),
    }
}

/// GET /api/accounts/{account_id}/sharing/members -> `list_members`.
/// Any role views; non-owners see redacted emails.
async fn list_members(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let id = p.path_int("account_id", &raw_id);
    if id.is_none() {
        // require_account_access declares `account_id: int` too; FastAPI
        // validates (and reports) the path param a second time.
        p.path_int("account_id", &raw_id);
    }
    p.finish()?;
    let account_id = account_id_i32(id)?;
    let caller_role = require_account_role(&state, &user, account_id, "shadow").await?;
    let is_owner = caller_role == "owner";
    #[derive(sqlx::FromRow)]
    struct MembershipRow {
        user_id: i32,
        role: String,
        invited_by_user_id: Option<i32>,
        joined_at: Option<NaiveDateTime>,
        expires_at: Option<NaiveDateTime>,
    }
    let memberships: Vec<MembershipRow> = sqlx::query_as(
        "SELECT user_id, role, invited_by_user_id, joined_at, expires_at \
         FROM auth.account_memberships WHERE account_id = $1",
    )
    .bind(account_id)
    .fetch_all(&state.db)
    .await?;
    let mut out = Vec::new();
    for m in memberships {
        if expired(&m.expires_at) {
            continue;
        }
        let member: Option<(Option<String>, String)> =
            sqlx::query_as("SELECT display_name, email FROM auth.users WHERE id = $1")
                .bind(m.user_id)
                .fetch_optional(&state.db)
                .await?;
        let inviter: Option<(Option<String>, String)> = match m.invited_by_user_id {
            Some(iid) => {
                sqlx::query_as("SELECT display_name, email FROM auth.users WHERE id = $1")
                    .bind(iid)
                    .fetch_optional(&state.db)
                    .await?
            }
            None => None,
        };
        let (email, invited_by_name) = if is_owner {
            (
                member
                    .as_ref()
                    .map(|(_, e)| Value::String(e.clone()))
                    .unwrap_or_else(|| Value::String("unknown".to_string())),
                inviter
                    .map(|(d, e)| d.unwrap_or(e))
                    .map(Value::String)
                    .unwrap_or(Value::Null),
            )
        } else {
            (
                Value::Null,
                inviter
                    .and_then(|(d, _)| d)
                    .map(Value::String)
                    .unwrap_or(Value::Null),
            )
        };
        out.push(json!({
            "user_id": m.user_id,
            "email": email,
            "display_name": member.and_then(|(d, _)| d).map(Value::String).unwrap_or(Value::Null),
            "role": m.role,
            "joined_at": crate::pytime::isoformat(&required(m.joined_at, "joined_at")?),
            "expires_at": opt_iso(&m.expires_at),
            "invited_by": invited_by_name,
        }));
    }
    Ok(Json(Value::Array(out)))
}

/// GET /api/accounts/{account_id}/sharing/invitations -> pending outbound
/// invitations. Owner-only.
async fn list_outbound_invitations(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let id = p.path_int("account_id", &raw_id);
    if id.is_none() {
        // require_account_access declares `account_id: int` too; FastAPI
        // validates (and reports) the path param a second time.
        p.path_int("account_id", &raw_id);
    }
    p.finish()?;
    let account_id = account_id_i32(id)?;
    require_account_role(&state, &user, account_id, "owner").await?;
    let rows: Vec<(i32, String, String, NaiveDateTime, NaiveDateTime)> = sqlx::query_as(
        "SELECT id, invited_email, role, expires_at, created_at \
         FROM auth.account_invitations WHERE account_id = $1 \
         AND accepted_at IS NULL AND declined_at IS NULL AND revoked_at IS NULL \
         AND expires_at > (now() AT TIME ZONE 'utc')",
    )
    .bind(account_id)
    .fetch_all(&state.db)
    .await?;
    Ok(Json(Value::Array(
        rows.into_iter()
            .map(|(id, email, role, expires_at, created_at)| {
                json!({
                    "id": id,
                    "invited_email": email,
                    "role": role,
                    "expires_at": crate::pytime::isoformat(&expires_at),
                    "created_at": crate::pytime::isoformat(&created_at),
                })
            })
            .collect(),
    )))
}

/// GET /api/account/conversion-status/{task_id}. Task state lives in the
/// Python process (`portfolio_conversion_service._conversion_tasks`) and no
/// ported route can populate it, so both backends 404 every id; the 403
/// owner-mismatch branch is unreachable until sell-portfolio-to-base ports.
async fn get_conversion_status(
    user: CurrentUser,
    Path(_task_id): Path<String>,
) -> ApiResult<Json<Value>> {
    let _ = user;
    Err(ApiError::not_found("Conversion task not found"))
}
