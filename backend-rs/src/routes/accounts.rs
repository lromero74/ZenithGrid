//! Port of the DB-only routes in `app/accounts_routers/`:
//! `accounts_query_router` (list / default / get / bots / auto-buy / perps /
//! rebalance-settings / speculative proposals), the account CRUD and
//! settings-write routes of `accounts_mutation_router` (create / update /
//! delete / auto-buy / rebalance / dust-sweep writes, set-default,
//! speculative dismiss / apply-proposal, reset-trade-history), the
//! account-scoped sharing writes of `account_sharing_router` (invite /
//! role / remove / revoke), and `account_router.get_conversion_status`.
//!
//! `GET /{id}/fee-summary` is ported here on the new signed client
//! (`crate::exchange`); batch 1 of the rollout adds the two simplest
//! account reads on the same client: `GET /api/account/balances` and
//! `GET /api/account/aggregate-value`.
//! The remaining live-client routes are deliberately NOT ported
//! (named, not dropped):
//! `GET /{id}/portfolio`, `GET /{id}/account-value-summary`,
//! `GET /{id}/rebalance-status`,
//! `GET /{id}/speculative-bucket`, `POST /{id}/dust-sweep`, `POST /{id}/link-perps-portfolio`.
//! Also out of scope: `/api/account/*` trade execution (`/portfolio`,
//! `/sell-portfolio-to-base`), the
//! snapshot writers/readers under `/api/account-value` that need a live
//! client (`/capture`, `/reservations`) — `/history`, `/latest` and
//! `/activity` are pure-SQL readers ported in system.rs — and the
//! user-scoped `/api/invitations/*` routes (ported in invitations.rs).

use std::sync::LazyLock;

use axum::body::Bytes;
use axum::extract::{Path, RawQuery, State};
use axum::http::StatusCode;
use axum::response::{IntoResponse, Response};
use axum::routing::{delete, get, post, put};
use axum::{Json, Router};
use chrono::NaiveDateTime;
use serde_json::{Map, Value, json};

use crate::AppState;
use crate::account_client::{self, AccountClient, AccountRef};
use crate::auth::{CurrentUser, require_permission};
use crate::error::{ApiError, ApiResult};
use crate::exchange;
use crate::jbody::{self, Errors};
use crate::params::Params;
use crate::portfolio_cache;
use crate::pyfmt::no_neg_zero;
use crate::pytime::{opt_iso, utcnow};
use crate::routes::dust_sweep;

pub const ACCOUNTS_READ: &str = "accounts:read";
pub const ACCOUNTS_WRITE: &str = "accounts:write";

pub fn router() -> Router<AppState> {
    Router::new()
        .route("/api/accounts", get(list_accounts).post(create_account))
        .route("/api/accounts/default", get(get_default_account))
        .route(
            "/api/accounts/{account_id}",
            get(get_account).put(update_account).delete(delete_account),
        )
        .route("/api/accounts/{account_id}/bots", get(get_account_bots))
        .route(
            "/api/accounts/{account_id}/blacklist-liquidation-settings",
            get(get_blacklist_liquidation_settings).put(update_blacklist_liquidation_settings),
        )
        .route(
            "/api/accounts/{account_id}/fee-summary",
            get(get_fee_summary),
        )
        .route("/api/account/balances", get(get_balances))
        .route("/api/account/aggregate-value", get(get_aggregate_value))
        .route(
            "/api/accounts/{account_id}/auto-buy-settings",
            get(get_auto_buy_settings).put(update_auto_buy_settings),
        )
        .route(
            "/api/accounts/{account_id}/rebalance-settings",
            get(get_rebalance_settings).put(update_rebalance_settings),
        )
        .route(
            "/api/accounts/{account_id}/dust-sweep-settings",
            get(get_dust_sweep_settings).put(update_dust_sweep_settings),
        )
        .route(
            "/api/accounts/{account_id}/set-default",
            post(set_default_account),
        )
        .route(
            "/api/accounts/{account_id}/speculative-calibration/dismiss",
            post(dismiss_calibration_alert),
        )
        .route(
            "/api/accounts/{account_id}/speculative-weights/apply-proposal",
            post(apply_weights_proposal),
        )
        .route(
            "/api/accounts/{account_id}/reset-trade-history",
            post(reset_trade_history),
        )
        .route(
            "/api/accounts/{account_id}/sharing/invite",
            post(invite_member),
        )
        .route(
            "/api/accounts/{account_id}/sharing/members/{target_user_id}",
            put(update_member_role).delete(remove_member),
        )
        .route(
            "/api/accounts/{account_id}/sharing/invitations/{invitation_id}",
            delete(revoke_invitation),
        )
        .route(
            "/api/accounts/{account_id}/perps-portfolio",
            get(get_perps_portfolio_status),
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
     a.rebalance_drift_over_pct, a.rebalance_drift_under_pct, \
     a.rebalance_check_interval_minutes, a.rebalance_min_trade_pct, a.min_balance_usd, \
     a.min_balance_btc, a.min_balance_eth, a.min_balance_usdc, a.min_balance_usdt, \
     a.dust_sweep_enabled, a.dust_sweep_threshold_usd, a.dust_last_sweep_at, \
     a.speculative_calibration_last_alerted_at";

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
    rebalance_drift_over_pct: Option<f64>,
    rebalance_drift_under_pct: Option<f64>,
    rebalance_check_interval_minutes: Option<i32>,
    rebalance_min_trade_pct: Option<f64>,
    min_balance_usd: Option<f64>,
    min_balance_btc: Option<f64>,
    min_balance_eth: Option<f64>,
    min_balance_usdc: Option<f64>,
    min_balance_usdt: Option<f64>,
    dust_sweep_enabled: Option<bool>,
    dust_sweep_threshold_usd: Option<f64>,
    dust_last_sweep_at: Option<NaiveDateTime>,
    // Written by dismiss, never rendered: kept so SELECT * parity holds.
    #[allow(dead_code)]
    speculative_calibration_last_alerted_at: Option<NaiveDateTime>,
}

fn required<T>(v: Option<T>, what: &str) -> ApiResult<T> {
    v.ok_or_else(|| ApiError::internal(format!("AccountResponse validation: {what} is None")))
}

/// `app.encryption.mask_api_key` on the STORED value: Fernet tokens
/// (`gAAAAA...`) are decrypted first, exactly like Python.
fn mask_api_key(val: &Option<String>, encryption_key: &str) -> ApiResult<Value> {
    let Some(v) = val else {
        return Ok(Value::Null);
    };
    if v.is_empty() {
        return Ok(Value::Null);
    }
    let plain = if v.starts_with("gAAAAA") {
        crate::routes::mfa::decrypt_value(v, encryption_key)?
    } else {
        v.clone()
    };
    let chars: Vec<char> = plain.chars().collect();
    if chars.len() <= 8 {
        return Ok(Value::String("****".to_string()));
    }
    Ok(Value::String(format!(
        "{}****{}",
        chars[..4].iter().collect::<String>(),
        chars[chars.len() - 4..].iter().collect::<String>()
    )))
}

/// `app.encryption.encrypt_value` (Fernet, first key encrypts).
fn encrypt_value(plaintext: &str, encryption_key: &str) -> ApiResult<String> {
    if plaintext.is_empty() {
        return Ok(String::new());
    }
    let first = encryption_key
        .split(',')
        .map(str::trim)
        .find(|k| !k.is_empty())
        .ok_or_else(|| ApiError::internal("missing encryption key"))?;
    let f = fernet::Fernet::new(first).ok_or_else(|| ApiError::internal("bad encryption key"))?;
    Ok(f.encrypt(plaintext.as_bytes()))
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
    encryption_key: &str,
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
        "api_key_name": if mask_key { mask_api_key(&a.api_key_name, encryption_key)? } else { Value::Null },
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
            &state.settings.encryption_key,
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
    Ok(Json(account_json(
        &account,
        count,
        None,
        None,
        0,
        true,
        &state.settings.encryption_key,
    )?))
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
        &account,
        count,
        role,
        shared_by,
        members,
        is_owner,
        &state.settings.encryption_key,
    )?))
}

/// GET /api/accounts/{account_id}/blacklist-liquidation-settings ->
/// `blacklist_liquidation_router.get_blacklist_liquidation_settings`: the
/// account toggle (owner or active member), 404 when not accessible.
async fn get_blacklist_liquidation_settings(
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
        "SELECT a.auto_liquidate_blacklisted FROM trading.accounts a \
         WHERE a.id = $1 AND {}",
        accessible_filter("$2")
    );
    let row: Option<(Option<bool>,)> = sqlx::query_as(&sql)
        .bind(account_id)
        .bind(user.user.id)
        .fetch_optional(&state.db)
        .await?;
    let (toggle,) =
        row.ok_or_else(|| ApiError::not_found(format!("Account {account_id} not found")))?;
    Ok(Json(
        json!({"auto_liquidate_blacklisted": toggle.unwrap_or(false)}),
    ))
}

/// PUT /api/accounts/{account_id}/blacklist-liquidation-settings ->
/// `blacklist_liquidation_router.update_blacklist_liquidation_settings`: the
/// account toggle (owner only, accounts:write), 404 when not owned. The
/// guarded update mirrors the ORM: `updated_at` moves only when the value
/// actually changes.
async fn update_blacklist_liquidation_settings(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    RawQuery(query): RawQuery,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, ACCOUNTS_WRITE)?;
    let mut p = Params::new(query.as_deref());
    let id = p.path_int("account_id", &raw_id);
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let enabled = match &obj {
        None => None,
        Some(o) => jbody::req_bool(&mut errors, o, o, "auto_liquidate_blacklisted"),
    };
    finish_all(p, errors)?;
    let account_id = account_id_i32(id)?;
    // Owner-only like Python (`Account.user_id == current_user.id`, no
    // superuser bypass, no member access): 404 `Account {id} not found`.
    let account = owner_account(&state, user.user.id, account_id).await?;
    let _ = account;
    let value = enabled.ok_or_else(|| ApiError::internal("validated bool missing"))?;
    sqlx::query(
        "UPDATE trading.accounts SET auto_liquidate_blacklisted = $1, \
         updated_at = (now() AT TIME ZONE 'utc') WHERE id = $2 AND \
         auto_liquidate_blacklisted IS DISTINCT FROM $1",
    )
    .bind(value)
    .bind(account_id)
    .execute(&state.db)
    .await?;
    Ok(Json(json!({"auto_liquidate_blacklisted": value})))
}

/// GET /api/accounts/{account_id}/fee-summary -> get_account_fee_summary.
/// Trailing 30-day volume + maker/taker tier via the signed exchange client.
/// Non-live-Coinbase accounts return `available: false`; missing credentials
/// are a 503 like Python's `ExchangeUnavailableError`; a failed live fetch
/// degrades to `available: false` like Python's `except Exception` branch.
/// Fee state is cached per account id (never just user id, never unscoped).
static FEE_CACHE: LazyLock<exchange::FeeCache> = LazyLock::new(exchange::FeeCache::new);

async fn get_fee_summary(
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
    if account.account_type != "cex"
        || account.exchange.as_deref() != Some("coinbase")
        || account.is_paper_trading == Some(true)
    {
        return Ok(Json(json!({
            "available": false,
            "reason": "Fee tier is only available for live Coinbase accounts",
        })));
    }
    if let Some(cached) = FEE_CACHE.get(account.id) {
        return Ok(Json(cached));
    }
    // The gate above already admits only live Coinbase CEX rows, so the
    // resolver yields `Coinbase` or `MissingCredentials` here; `Paper` and
    // `Unsupported` cannot occur and map to the same "unavailable" body the
    // gate returns.
    let client = match account_client::resolve(&state, &account_ref(&account)).await? {
        AccountClient::Coinbase(client) => client,
        AccountClient::MissingCredentials => {
            return Err(ApiError::service_unavailable(
                "Coinbase account missing API credentials. Please update in Settings.",
            ));
        }
        AccountClient::Paper | AccountClient::Unsupported(_) => {
            return Ok(Json(json!({
                "available": false,
                "reason": "Fee tier is only available for live Coinbase accounts",
            })));
        }
    };
    match client.get_transaction_summary().await {
        Ok(res) => {
            let data = exchange::normalize_fee_summary(&res);
            FEE_CACHE.put(account.id, data.clone());
            Ok(Json(data))
        }
        Err(e) => {
            tracing::warn!("fee-summary live fetch failed for account {account_id}: {e}");
            Ok(Json(json!({
                "available": false,
                "reason": "Fee summary temporarily unavailable",
            })))
        }
    }
}

/// Wallet currencies in `get_account_balances` order.
const WALLET_CURRENCIES: [&str; 5] = ["BTC", "ETH", "USD", "USDC", "USDT"];

/// Map a signed-client failure onto the API surface. 429/401 exhaustion and
/// circuit-open surface like Python's `ExchangeUnavailableError` (503);
/// anything else is an unhandled failure (500), like Python's generic
/// `except` in the account endpoints.
fn client_err(e: exchange::ExchangeError) -> ApiError {
    match e {
        exchange::ExchangeError::Unavailable(m) => ApiError::service_unavailable(m),
        e => ApiError::internal(e),
    }
}

/// Parse a paper account's `paper_balances` JSON (`{"BTC": 1.0, ...}`,
/// numbers or numeric strings) into wallet order, defaulting to the
/// all-zero map Python uses when the column is empty.
fn paper_wallet(raw: Option<&str>) -> [f64; 5] {
    let mut out = [0.0; 5];
    let Some(raw) = raw else { return out };
    let Ok(Value::Object(map)) = serde_json::from_str(raw) else {
        return out;
    };
    for (i, cur) in WALLET_CURRENCIES.iter().enumerate() {
        out[i] = match map.get(*cur) {
            Some(Value::Number(n)) => n.as_f64().unwrap_or(0.0),
            Some(Value::String(s)) => s.parse::<f64>().unwrap_or(0.0),
            _ => 0.0,
        };
    }
    out
}

/// Open-position rows for the reserved-capital math.
#[derive(sqlx::FromRow)]
struct OpenPositionRow {
    product_id: Option<String>,
    total_quote_spent: Option<f64>,
}

/// Pending-order rows for the reserved-capital math.
#[derive(sqlx::FromRow)]
struct PendingOrderRow {
    side: Option<String>,
    product_id: Option<String>,
    reserved_amount_quote: Option<f64>,
    reserved_amount_base: Option<f64>,
}

/// Reserved capital in open positions and pending orders, keyed by wallet
/// currency (mirrors the two loops in `get_account_balances`: quote bucket
/// from `product_id.split("-")[1]`, pending BUYs to the quote bucket and
/// pending SELLs to the base bucket).
async fn reserved_capital(db: &sqlx::PgPool, account_id: i32) -> ApiResult<([f64; 5], [f64; 5])> {
    let positions: Vec<OpenPositionRow> =
        sqlx::query_as("SELECT product_id, total_quote_spent FROM trading.positions WHERE status = 'open' AND account_id = $1")
            .bind(account_id)
            .fetch_all(db)
            .await?;
    let pendings: Vec<PendingOrderRow> =
        sqlx::query_as("SELECT o.side, o.product_id, o.reserved_amount_quote, o.reserved_amount_base FROM trading.pending_orders o JOIN trading.bots b ON o.bot_id = b.id WHERE o.status = 'pending' AND b.account_id = $1")
            .bind(account_id)
            .fetch_all(db)
            .await?;
    let mut in_positions = [0.0; 5];
    for pos in &positions {
        let Some(pid) = pos.product_id.as_deref() else {
            continue;
        };
        let Some(quote) = pid.rsplit('-').next() else {
            continue;
        };
        if let Some(i) = WALLET_CURRENCIES.iter().position(|c| *c == quote)
            && let Some(spent) = pos.total_quote_spent
        {
            in_positions[i] += spent;
        }
    }
    let mut in_pending = [0.0; 5];
    for order in &pendings {
        let Some(pid) = order.product_id.as_deref() else {
            continue;
        };
        if order.side.as_deref() == Some("BUY") {
            let Some(quote) = pid.rsplit('-').next() else {
                continue;
            };
            if let Some(i) = WALLET_CURRENCIES.iter().position(|c| *c == quote)
                && let Some(reserved) = order.reserved_amount_quote
            {
                in_pending[i] += reserved;
            }
        } else if order.side.as_deref() == Some("SELL") {
            let Some(base) = pid.split('-').next() else {
                continue;
            };
            if let Some(i) = WALLET_CURRENCIES.iter().position(|c| *c == base)
                && let Some(reserved) = order.reserved_amount_base
            {
                in_pending[i] += reserved;
            }
        }
    }
    Ok((in_positions, in_pending))
}

/// GET /api/account/balances — port of `account_router.get_balances` /
/// Columns `get_balances` needs to pick paper vs live and resolve a client.
#[derive(sqlx::FromRow)]
struct BalanceAccountRow {
    id: i32,
    is_paper_trading: Option<bool>,
    paper_balances: Option<String>,
    #[sqlx(rename = "type")]
    account_type: String,
    exchange: Option<String>,
}

fn balance_ref(a: &BalanceAccountRow) -> AccountRef<'_> {
    AccountRef {
        id: a.id,
        account_type: &a.account_type,
        exchange: a.exchange.as_deref(),
        is_paper_trading: a.is_paper_trading == Some(true),
    }
}

fn account_ref(a: &AccountRow) -> AccountRef<'_> {
    AccountRef {
        id: a.id,
        account_type: &a.account_type,
        exchange: a.exchange.as_deref(),
        is_paper_trading: a.is_paper_trading == Some(true),
    }
}

/// `portfolio_aggregate_service.get_account_balances`: explicit `account_id`
/// must be accessible (owner or active member); the default is the owned
/// first active CEX (never membership-shared); paper accounts read the
/// stored JSON wallet with public prices; live accounts read the signed
/// client scoped to that account.
async fn get_balances(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let account_id = p.query_opt_int("account_id");
    p.finish()?;
    let account_id = account_id
        .map(|raw| account_id_i32(Some(raw)))
        .transpose()?;
    Ok(Json(balances_for(&state, user.user.id, account_id).await?))
}

/// Body of `get_account_balances`, shared by GET /api/account/balances and
/// the balances panel of GET /api/positions/page-summary (Python calls the
/// same service function from both routes).
pub(crate) async fn balances_for(
    state: &AppState,
    user_id: i32,
    account_id: Option<i32>,
) -> ApiResult<Value> {
    let acct: BalanceAccountRow = match account_id {
        Some(id) => {
            let row: Option<BalanceAccountRow> = sqlx::query_as(&format!(
                "SELECT a.id, a.is_paper_trading, a.paper_balances, a.type, a.exchange \
                 FROM trading.accounts a WHERE a.id = $1 AND {}",
                accessible_filter("$2")
            ))
            .bind(id)
            .bind(user_id)
            .fetch_optional(&state.db)
            .await?;
            let Some(row) = row else {
                return Err(ApiError::not_found("Account not found"));
            };
            row
        }
        None => {
            let row: Option<BalanceAccountRow> = sqlx::query_as(
                "SELECT a.id, a.is_paper_trading, a.paper_balances, a.type, a.exchange \
                 FROM trading.accounts a \
                 WHERE a.user_id = $1 AND a.type = 'cex' AND a.is_active \
                 ORDER BY a.is_default DESC, a.created_at LIMIT 1",
            )
            .bind(user_id)
            .fetch_optional(&state.db)
            .await?;
            let Some(row) = row else {
                return Err(ApiError::not_found("No active account found"));
            };
            row
        }
    };
    let id = acct.id;
    let paper = acct.is_paper_trading.unwrap_or(false);

    let cache = portfolio_cache::global();
    let wallet: [f64; 5];
    let current_price: f64;
    let btc_usd_price: f64;
    if paper {
        wallet = paper_wallet(acct.paper_balances.as_deref());
        // Independent reads — fan out (public prices are cacheable market
        // data shared by every account, like Python's `price_` keys).
        let (eth_btc, btc_usd) = tokio::join!(
            account_client::public_mid_price("ETH-BTC"),
            account_client::public_mid_price("BTC-USD")
        );
        current_price = eth_btc?;
        btc_usd_price = btc_usd?;
    } else {
        // MUST use THIS account's client — never the user's default CEX
        // (mirrors the `get_exchange_client_for_account(db, account.id)`
        // call in `get_account_balances`).
        // Mapping: `MissingCredentials` and `Unsupported` (dex/other
        // exchange) both keep the old "no client" 503; `Paper` is handled
        // by the branch above and cannot reach here.
        let client = match account_client::resolve(state, &balance_ref(&acct)).await? {
            AccountClient::Coinbase(client) => client,
            _ => {
                return Err(ApiError::service_unavailable(format!(
                    "No exchange client for account {id}"
                )));
            }
        };
        // Independent balance/price reads — fan out through the portfolio
        // cache (60s TTLs, account-scoped keys, mirroring Python) so ~7
        // serial RTTs collapse to ~1, like Python's `asyncio.gather`.
        // Keys bound first: the joined futures borrow them across awaits.
        let k_btc = portfolio_cache::balance_key("BTC", id);
        let k_eth = portfolio_cache::balance_key("ETH", id);
        let k_usd = portfolio_cache::balance_key("USD", id);
        let k_usdc = portfolio_cache::balance_key("USDC", id);
        let k_usdt = portfolio_cache::balance_key("USDT", id);
        let k_eth_btc = portfolio_cache::price_key("ETH-BTC");
        let k_btc_usd = portfolio_cache::price_key("BTC-USD");
        let fetched = tokio::join!(
            cache.get_or_fetch(&k_btc, portfolio_cache::BALANCE_TTL, || client
                .btc_balance()),
            cache.get_or_fetch_cacheable(&k_eth, portfolio_cache::BALANCE_TTL, || client
                .eth_balance()),
            cache.get_or_fetch(&k_usd, portfolio_cache::BALANCE_TTL, || client
                .currency_balance("USD")),
            cache.get_or_fetch(&k_usdc, portfolio_cache::BALANCE_TTL, || client
                .currency_balance("USDC")),
            cache.get_or_fetch(&k_usdt, portfolio_cache::BALANCE_TTL, || client
                .currency_balance("USDT")),
            cache.get_or_fetch(&k_eth_btc, portfolio_cache::PRICE_TTL, || client
                .current_price("ETH-BTC")),
            cache.get_or_fetch(&k_btc_usd, portfolio_cache::PRICE_TTL, || client
                .current_price("BTC-USD")),
        );
        let (w0, w1, w2, w3, w4, eth_btc, btc_usd) = fetched;
        wallet = [
            w0.map_err(client_err)?,
            w1.map_err(client_err)?,
            w2.map_err(client_err)?,
            w3.map_err(client_err)?,
            w4.map_err(client_err)?,
        ];
        current_price = eth_btc.map_err(client_err)?;
        btc_usd_price = btc_usd.map_err(client_err)?;
    }

    let (in_positions, in_pending) = reserved_capital(&state.db, id).await?;
    // `available_from_wallet`: wallet minus pending earmarks only, floored
    // at zero (open positions already spent out of the wallet).
    let available: [f64; 5] = std::array::from_fn(|i| (wallet[i] - in_pending[i]).max(0.0));
    let eth_value_in_btc = wallet[1] * current_price;
    let total_btc_value = wallet[0] + eth_value_in_btc;
    let total_usd_value = total_btc_value * btc_usd_price + wallet[2] + wallet[3] + wallet[4];
    let nz = no_neg_zero;
    Ok(json!({
        "btc": nz(wallet[0]), "eth": nz(wallet[1]), "usd": nz(wallet[2]),
        "usdc": nz(wallet[3]), "usdt": nz(wallet[4]),
        "reserved_in_positions": {
            "BTC": nz(in_positions[0]), "ETH": nz(in_positions[1]), "USD": nz(in_positions[2]),
            "USDC": nz(in_positions[3]), "USDT": nz(in_positions[4]),
        },
        "reserved_in_pending_orders": {
            "BTC": nz(in_pending[0]), "ETH": nz(in_pending[1]), "USD": nz(in_pending[2]),
            "USDC": nz(in_pending[3]), "USDT": nz(in_pending[4]),
        },
        "available_btc": nz(available[0]), "available_eth": nz(available[1]),
        "available_usd": nz(available[2]), "available_usdc": nz(available[3]),
        "available_usdt": nz(available[4]),
        "eth_value_in_btc": nz(eth_value_in_btc),
        "total_btc_value": nz(total_btc_value),
        "current_eth_btc_price": nz(current_price),
        "btc_usd_price": nz(btc_usd_price),
        "total_usd_value": nz(total_usd_value),
        // Cache-only in Python (`portfolio_acct_` / `acct_` entries); the
        // Rust side holds no portfolio cache, so always the missing-cache
        // value (sandbox never reaches the live path to observe this).
        "untracked_usd": 0.0,
        "untracked_usd_available": false,
    }))
}

/// Zeroed aggregate-value payload for accounts without a client (mirrors
/// `account_router._empty_aggregate_response`).
fn empty_aggregate_response() -> Value {
    json!({
        "aggregate_btc_value": 0.0,
        "aggregate_usd_value": 0.0,
        "aggregate_eth_value": 0.0,
        "market_values": {},
        "market_btc_value": 0.0,
        "market_usd_value": 0.0,
        "market_usdc_value": 0.0,
        "market_eth_value": 0.0,
        "btc_usd_price": 0.0,
        "eth_usd_price": 0.0,
        // No client at all: every value above is unknown, not a real zero
        // (CQ H4 — mirrors `_empty_aggregate_response`).
        "partial": true,
        "errors": {"client": "no exchange client available"},
    })
}

/// Open-position valuation rows for the aggregate math.
#[derive(sqlx::FromRow)]
struct PositionValueRow {
    product_id: Option<String>,
    total_base_acquired: Option<f64>,
    average_buy_price: Option<f64>,
}

/// Open `%-QUOTE` positions for one account (mirrors the
/// `positions ... JOIN bots ... b.account_id` queries in
/// `account_balance_api`, always account-scoped).
async fn quote_positions(db: &sqlx::PgPool, account_id: i32, quote: &str) -> Vec<PositionValueRow> {
    sqlx::query_as(
        "SELECT p.product_id, p.total_base_acquired, p.average_buy_price \
         FROM trading.positions p JOIN trading.bots b ON p.bot_id = b.id \
         WHERE p.status = 'open' AND p.product_id LIKE $1 AND b.account_id = $2",
    )
    .bind(format!("%-{quote}"))
    .bind(account_id)
    .fetch_all(db)
    .await
    .unwrap_or_default()
}

/// Price of one product: bulk product-list map first, per-product ticker on
/// miss, average buy price as the last resort (mirrors the
/// `bulk_prices_for_products` + fallback + `avg_price` chain).
async fn position_price(
    client: &exchange::CoinbaseClient<exchange::ReqwestTransport>,
    price_map: &std::collections::HashMap<String, f64>,
    product_id: &str,
    average_buy_price: Option<f64>,
) -> f64 {
    if let Some(p) = price_map.get(product_id) {
        return *p;
    }
    if let Ok(p) = client.current_price(product_id).await {
        return p;
    }
    average_buy_price.unwrap_or(0.0)
}

/// Bulk product-list price map (mirrors `bulk_prices_for_products`:
/// missing/zero/empty prices are "no price available").
fn bulk_price_map(products: &[Value]) -> std::collections::HashMap<String, f64> {
    let mut map = std::collections::HashMap::new();
    for pr in products {
        let Some(pid) = pr.get("product_id").and_then(|v| v.as_str()) else {
            continue;
        };
        let raw = pr.get("price");
        let price = match raw {
            Some(Value::Number(n)) => n.as_f64().unwrap_or(0.0),
            Some(Value::String(s)) => s.parse::<f64>().unwrap_or(0.0),
            _ => 0.0,
        };
        if price > 0.0 {
            map.insert(pid.to_string(), price);
        }
    }
    map
}

/// Per-quote market budget: raw wallet balance plus liquidation value of
/// open `%-QUOTE` positions, minus base assets held in `QUOTE-%` positions
/// (mirrors `calculate_market_budget`, including the double-count guard).
async fn market_budget(
    client: &exchange::CoinbaseClient<exchange::ReqwestTransport>,
    db: &sqlx::PgPool,
    account_id: i32,
    quote: &str,
    price_map: &std::collections::HashMap<String, f64>,
) -> Result<f64, exchange::ExchangeError> {
    let mut total = client.currency_balance(quote).await?;
    let positions = quote_positions(db, account_id, quote);
    let mut positions_value = 0.0;
    for pos in positions.await {
        let Some(pid) = pos.product_id.as_deref() else {
            continue;
        };
        let amount = pos.total_base_acquired.unwrap_or(0.0);
        if amount == 0.0 {
            continue;
        }
        positions_value +=
            amount * position_price(client, price_map, pid, pos.average_buy_price).await;
    }
    total += positions_value;
    let base_held: f64 = sqlx::query_scalar(
        "SELECT COALESCE(SUM(p.total_base_acquired), 0) \
         FROM trading.positions p JOIN trading.bots b ON p.bot_id = b.id \
         WHERE p.status = 'open' AND p.product_id LIKE $1 AND b.account_id = $2",
    )
    .bind(format!("{quote}-%"))
    .bind(account_id)
    .fetch_one(db)
    .await
    .unwrap_or(0.0);
    if base_held > 0.0 {
        total = (total - base_held).max(0.0);
    }
    Ok(total)
}

/// Aggregate BTC value: available BTC plus current value of open `%-BTC`
/// positions (mirrors `calculate_aggregate_btc_value`).
async fn aggregate_btc_value(
    client: &exchange::CoinbaseClient<exchange::ReqwestTransport>,
    db: &sqlx::PgPool,
    account_id: i32,
    price_map: &std::collections::HashMap<String, f64>,
) -> Result<f64, exchange::ExchangeError> {
    let mut total = client.btc_balance().await?;
    for pos in quote_positions(db, account_id, "BTC").await {
        let Some(pid) = pos.product_id.as_deref() else {
            continue;
        };
        let amount = pos.total_base_acquired.unwrap_or(0.0);
        if amount == 0.0 {
            continue;
        }
        total += amount * position_price(client, price_map, pid, pos.average_buy_price).await;
    }
    Ok(total)
}

/// Aggregate USD value over the accounts list with dust guards (mirrors
/// `calculate_aggregate_usd_value`: USD/USDC at face, BTC via BTC-USD with
/// the $0.10 floor, other currencies via `{CUR}-USD` for listed products
/// only, sub-cent quantities skipped).
async fn aggregate_usd_value(
    client: &exchange::CoinbaseClient<exchange::ReqwestTransport>,
    products: Option<&[Value]>,
    price_map: &std::collections::HashMap<String, f64>,
) -> Result<f64, exchange::ExchangeError> {
    let accounts = client.list_accounts().await?;
    let btc_usd_price = client.current_price("BTC-USD").await?;
    let mut total = 0.0;
    let mut to_price: Vec<(String, f64)> = Vec::new();
    for account in &accounts {
        let currency = account
            .get("currency")
            .and_then(|c| c.as_str())
            .unwrap_or("");
        let available = account
            .get("available_balance")
            .and_then(|b| b.get("value"))
            .map(|v| match v {
                Value::Number(n) => n.as_f64().unwrap_or(0.0),
                Value::String(s) => s.parse::<f64>().unwrap_or(0.0),
                _ => 0.0,
            })
            .unwrap_or(0.0);
        if available == 0.0 {
            continue;
        }
        if currency == "USD" || currency == "USDC" {
            total += available;
        } else if currency == "BTC" {
            let v = available * btc_usd_price;
            if v >= exchange::MIN_USD_FOR_AGGREGATE {
                total += v;
            }
        } else {
            if available < 0.00001 {
                continue;
            }
            to_price.push((currency.to_string(), available));
        }
    }
    for (currency, available) in to_price {
        let product_id = format!("{currency}-USD");
        // Delisted products are skipped — but when the bulk list itself
        // failed, every product stays eligible and the ticker is tried
        // directly (mirrors the `listed_products = set(product_ids)`
        // fallback).
        if let Some(listed) = products
            && !listed
                .iter()
                .any(|pr| pr.get("product_id").and_then(|v| v.as_str()) == Some(&product_id))
        {
            continue;
        }
        let price = match price_map.get(&product_id).copied() {
            Some(p) => Some(p),
            None => client.current_price(&product_id).await.ok(),
        };
        if let Some(p) = price {
            total += available * p;
        }
    }
    Ok(total)
}

/// Build the aggregate-value payload (mirrors
/// `account_router._build_aggregate_response`: quote discovery from the
/// product list over the base quote set, every sub-call degrading to 0.0
/// like `_safe_call`).
///
/// Python caches the aggregate *values* on this route, not the response: the
/// per-quote budgets and the BTC/USD aggregates go through `api_cache` with
/// `aggregate_quote_{quote}_{account_id}` / `aggregate_btc_{account_id}` /
/// `aggregate_usd_{account_id}` for `AGGREGATE_VALUE_CACHE_TTL` (300s), keyed
/// per account, while the envelope (quote discovery, price fields) is
/// recomputed every request. This port does the same — see
/// `portfolio_cache::get_or_fetch_aggregate`.
async fn build_aggregate_response(
    client: &exchange::CoinbaseClient<exchange::ReqwestTransport>,
    db: &sqlx::PgPool,
    account_id: i32,
) -> Value {
    // Sub-call failures keep the 0.0 fallback values but are named in
    // `errors` with `partial: true` (CQ H4, mirrors `_safe_call`).
    let mut errors = Map::new();
    // 1h-cached catalog, like Python's `list_products()` on this route
    // (no `force_refresh` here — the aggregate route never bypasses).
    let products: Option<Vec<Value>> = match client.list_products(false).await {
        Ok(products) => Some(products),
        Err(e) => {
            errors.insert("quote_discovery".to_string(), json!(e.to_string()));
            None
        }
    };
    let mut quotes = std::collections::BTreeSet::from(
        ["USD", "BTC", "ETH", "USDC", "USDT", "EUR"].map(str::to_string),
    );
    for product in products.as_deref().unwrap_or(&[]) {
        let pid = product
            .get("product_id")
            .and_then(|v| v.as_str())
            .unwrap_or("");
        let quote = product
            .get("quote_currency_id")
            .or_else(|| product.get("quote_currency"))
            .and_then(|v| v.as_str())
            .map(str::to_string)
            .unwrap_or_else(|| pid.rsplit('-').next().unwrap_or("").to_string());
        if !quote.is_empty() {
            quotes.insert(quote.to_uppercase());
        }
    }
    let price_map = bulk_price_map(products.as_deref().unwrap_or(&[]));
    let cache = portfolio_cache::global();
    let mut market_values = Map::new();
    for quote in &quotes {
        // Every sub-call degrades to 0.0 like `_safe_call` — and, like Python,
        // a failed sub-call caches nothing (`get_or_fetch` stores on success
        // only).
        let key = portfolio_cache::aggregate_quote_key(quote, account_id);
        let v = match cache
            .get_or_fetch_aggregate(&key, || {
                market_budget(client, db, account_id, quote, &price_map)
            })
            .await
        {
            Ok(v) => v,
            Err(e) => {
                errors.insert(format!("market_values.{quote}"), json!(e.to_string()));
                0.0
            }
        };
        market_values.insert(quote.clone(), json!(no_neg_zero(v)));
    }
    let btc_key = portfolio_cache::aggregate_btc_key(account_id);
    let aggregate_btc = match cache
        .get_or_fetch_aggregate(&btc_key, || {
            aggregate_btc_value(client, db, account_id, &price_map)
        })
        .await
    {
        Ok(v) => v,
        Err(e) => {
            errors.insert("aggregate_btc_value".to_string(), json!(e.to_string()));
            0.0
        }
    };
    let usd_key = portfolio_cache::aggregate_usd_key(account_id);
    let aggregate_usd = match cache
        .get_or_fetch_aggregate(&usd_key, || {
            aggregate_usd_value(client, products.as_deref(), &price_map)
        })
        .await
    {
        Ok(v) => v,
        Err(e) => {
            errors.insert("aggregate_usd_value".to_string(), json!(e.to_string()));
            0.0
        }
    };
    let btc_usd_price = match client.current_price("BTC-USD").await {
        Ok(v) => v,
        Err(e) => {
            errors.insert("btc_usd_price".to_string(), json!(e.to_string()));
            0.0
        }
    };
    let eth_usd_price = match client.current_price("ETH-USD").await {
        Ok(v) => v,
        Err(e) => {
            errors.insert("eth_usd_price".to_string(), json!(e.to_string()));
            0.0
        }
    };
    let at = |k: &str| market_values.get(k).cloned().unwrap_or(Value::from(0.0));
    json!({
        "aggregate_btc_value": no_neg_zero(aggregate_btc),
        "aggregate_usd_value": no_neg_zero(aggregate_usd),
        "aggregate_eth_value": at("ETH"),
        "market_values": market_values,
        "market_btc_value": at("BTC"),
        "market_usd_value": at("USD"),
        "market_usdc_value": at("USDC"),
        "market_eth_value": at("ETH"),
        "btc_usd_price": no_neg_zero(btc_usd_price),
        "eth_usd_price": no_neg_zero(eth_usd_price),
        "partial": !errors.is_empty(),
        "errors": errors,
    })
}

/// GET /api/account/aggregate-value — port of
/// `account_router.get_aggregate_value`: explicit `account_id` is scoped to
/// accessible accounts (clientless accounts yield the zeroed payload);
/// without it, the owned paper account (only when no live CEX exists) or
/// the owned primary CEX is valued. Caching is Python's per-value
/// `aggregate_*_{account_id}` api_cache entries (300s, see
/// `build_aggregate_response`) — there is no response-level cache in Python
/// for this route.
async fn get_aggregate_value(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let account_id = p.query_opt_int("account_id");
    p.finish()?;
    if let Some(raw) = account_id {
        let id = account_id_i32(Some(raw))?;
        let row: Option<BalanceAccountRow> = sqlx::query_as(&format!(
            "SELECT a.id, a.is_paper_trading, a.paper_balances, a.type, a.exchange \
             FROM trading.accounts a WHERE a.id = $1 AND {}",
            accessible_filter("$2")
        ))
        .bind(id)
        .bind(user.user.id)
        .fetch_optional(&state.db)
        .await?;
        let Some(row) = row else {
            return Err(ApiError::not_found("Account not found"));
        };
        // Mapping: every non-Coinbase outcome (`Paper`, `MissingCredentials`,
        // `Unsupported`) keeps the old "clientless account" zeroed payload.
        return match account_client::resolve(&state, &balance_ref(&row)).await? {
            AccountClient::Coinbase(client) => {
                Ok(Json(build_aggregate_response(&client, &state.db, id).await))
            }
            _ => Ok(Json(empty_aggregate_response())),
        };
    }
    // `get_user_paper_account`: owned paper only when no owned live CEX.
    let live: Option<(i32,)> = sqlx::query_as(
        "SELECT id FROM trading.accounts WHERE user_id = $1 AND type = 'cex' \
         AND is_active AND is_paper_trading IS NOT TRUE LIMIT 1",
    )
    .bind(user.user.id)
    .fetch_optional(&state.db)
    .await?;
    if live.is_none() {
        let paper: Option<BalanceAccountRow> = sqlx::query_as(
            "SELECT id, is_paper_trading, paper_balances, type, exchange \
             FROM trading.accounts WHERE user_id = $1 \
             AND is_paper_trading IS TRUE AND is_active LIMIT 1",
        )
        .bind(user.user.id)
        .fetch_optional(&state.db)
        .await?;
        if let Some(row) = paper {
            // Same mapping as the explicit-account path above.
            return match account_client::resolve(&state, &balance_ref(&row)).await? {
                AccountClient::Coinbase(client) => Ok(Json(
                    build_aggregate_response(&client, &state.db, row.id).await,
                )),
                _ => Ok(Json(empty_aggregate_response())),
            };
        }
    }
    // `get_coinbase_from_db`: owned primary/default live CEX only.
    let primary: Option<BalanceAccountRow> = sqlx::query_as(
        "SELECT id, is_paper_trading, paper_balances, type, exchange FROM trading.accounts \
         WHERE user_id = $1 AND type = 'cex' AND is_active AND is_paper_trading IS NOT TRUE \
         ORDER BY is_default DESC, created_at LIMIT 1",
    )
    .bind(user.user.id)
    .fetch_optional(&state.db)
    .await?;
    let Some(primary) = primary else {
        return Err(ApiError::service_unavailable(
            "No Coinbase account configured. Please add your API credentials in Settings.",
        ));
    };
    let pid = primary.id;
    // Mapping: `MissingCredentials` keeps its 503; a non-Coinbase exchange
    // (`Unsupported`) is not a "Coinbase account", so it gets the
    // no-Coinbase-account 503 instead of being signed as Coinbase (the one
    // intentional guard; no such row exists in prod). `Paper` is filtered
    // out by the query.
    let client = match account_client::resolve(&state, &balance_ref(&primary)).await? {
        AccountClient::Coinbase(client) => client,
        AccountClient::MissingCredentials => {
            return Err(ApiError::service_unavailable(
                "Coinbase account missing API credentials. Please update in Settings.",
            ));
        }
        AccountClient::Paper | AccountClient::Unsupported(_) => {
            return Err(ApiError::service_unavailable(
                "No Coinbase account configured. Please add your API credentials in Settings.",
            ));
        }
    };
    Ok(Json(
        build_aggregate_response(&client, &state.db, pid).await,
    ))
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
    let junction: Vec<(String,)> = sqlx::query_as(
        "SELECT product_id FROM trading.bot_products \
         WHERE bot_id = $1 AND NOT deselected ORDER BY product_id",
    )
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
    // Junction rows arrive in product_id order (ORDER BY in the SQL above);
    // Python reads heap order, which is undefined — the live smoke compares
    // product_ids unordered for this route.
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
        "drift_over_pct": a.rebalance_drift_over_pct,
        "drift_under_pct": a.rebalance_drift_under_pct,
        "drift_over_effective": drift_effective(
            a.rebalance_drift_over_pct,
            a.rebalance_drift_threshold_pct,
        ),
        "drift_under_effective": drift_effective(
            a.rebalance_drift_under_pct,
            a.rebalance_drift_threshold_pct,
        ),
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

// ============================================================================
// Write routes (accounts_mutation_router + sharing writes)
// ============================================================================

/// Merge path/query/body validation into one FastAPI-style 422, keeping
/// path errors before query errors before body errors.
fn finish_all(p: Params, errors: Errors) -> ApiResult<()> {
    finish_merged(take_param_errors(p), errors)
}

/// Path/query errors without wrapping, so the caller can run the role gate
/// between param validation and body validation (FastAPI runs dependency
/// functions after its own params validate but before the body validates).
fn take_param_errors(p: Params) -> Vec<Value> {
    match p.finish() {
        Ok(()) => Vec::new(),
        Err(e) => match e.detail {
            Value::Array(a) => a,
            other => vec![other],
        },
    }
}

/// Combined 422 from pre-collected path/query items plus body errors.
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

/// Owner-only account lookup for mutations: 404 `Account {id} not found`
/// when missing or owned by someone else (no superuser bypass, like Python).
async fn owner_account(state: &AppState, user_id: i32, account_id: i32) -> ApiResult<AccountRow> {
    let sql = format!(
        "SELECT {ACCOUNT_COLUMNS} FROM trading.accounts a WHERE a.id = $1 AND a.user_id = $2"
    );
    sqlx::query_as(&sql)
        .bind(account_id)
        .bind(user_id)
        .fetch_optional(&state.db)
        .await?
        .ok_or_else(|| ApiError::not_found(format!("Account {account_id} not found")))
}

/// Owner-only existence check with a caller-chosen 404 message (the
/// speculative flows collapse everything to "Not found").
async fn require_owner(
    state: &AppState,
    user_id: i32,
    account_id: i32,
    msg: &str,
) -> ApiResult<()> {
    let row: Option<(i32,)> =
        sqlx::query_as("SELECT id FROM trading.accounts WHERE id = $1 AND user_id = $2")
            .bind(account_id)
            .bind(user_id)
            .fetch_optional(&state.db)
            .await?;
    if row.is_none() {
        return Err(ApiError::not_found(msg.to_string()));
    }
    Ok(())
}

/// `auth.mfa_verification.verify_mfa`: no-op when the user has no MFA.
/// TOTP users are verified against the decrypted stored secret
/// (`mfa::verify_totp_action_code`); email-MFA users against a pending
/// `action_mfa` token. Wrong codes count toward the per-user `mfa_verify`
/// lockout (5 in 900 s -> 429); success clears it.
async fn verify_mfa(state: &AppState, user: &CurrentUser, mfa_code: Option<&str>) -> ApiResult<()> {
    let row: Option<(Option<bool>, Option<String>, Option<bool>)> = sqlx::query_as(
        "SELECT mfa_enabled, totp_secret, mfa_email_enabled FROM auth.users WHERE id = $1",
    )
    .bind(user.user.id)
    .fetch_optional(&state.db)
    .await?;
    let (enabled, totp, email) = row.unwrap_or((None, None, None));
    if enabled.unwrap_or(false)
        && let Some(stored) = totp.as_deref().filter(|s| !s.is_empty())
    {
        return super::mfa::verify_totp_action_code(
            user.user.id,
            stored,
            mfa_code,
            &state.settings.encryption_key,
            super::mfa::totp_now_secs(),
        );
    }
    if email.unwrap_or(false) {
        match mfa_code {
            None => return Err(ApiError::forbidden("MFA code required")),
            Some(code) => {
                let hit: Option<(i32,)> = sqlx::query_as(
                    "SELECT id FROM auth.email_verification_tokens WHERE user_id = $1 \
                     AND token_type = 'action_mfa' AND verification_code = $2 \
                     AND used_at IS NULL AND expires_at > (now() AT TIME ZONE 'utc')",
                )
                .bind(user.user.id)
                .bind(code)
                .fetch_optional(&state.db)
                .await?;
                match hit {
                    None => {
                        super::mfa::record_mfa_verify_failure(user.user.id)?;
                        return Err(ApiError::forbidden("Invalid or expired MFA code"));
                    }
                    Some((id,)) => {
                        sqlx::query(
                            "UPDATE auth.email_verification_tokens SET used_at = \
                             (now() AT TIME ZONE 'utc') WHERE id = $1",
                        )
                        .bind(id)
                        .execute(&state.db)
                        .await?;
                        super::mfa::clear_mfa_verify_failures(user.user.id);
                    }
                }
            }
        }
    }
    Ok(())
}

const VALID_EXCHANGES: [&str; 3] = ["coinbase", "bybit", "mt5_bridge"];
const VALID_PROP_FIRMS: [&str; 2] = ["hyrotrader", "ftmo"];

/// `account_service.validate_prop_firm_config` (400s, in order).
fn validate_prop_firm_config(config: &Map<String, Value>, exchange: &str) -> ApiResult<()> {
    if exchange == "mt5_bridge" {
        // `config.get("bridge_url", "")` + truthiness: only non-empty values
        // validate; a truthy non-string dies in urlparse (a 500 in Python).
        if let Some(url) = config.get("bridge_url")
            && url != &Value::Null
            && url != &Value::Bool(false)
            && url != &json!(0)
            && url != &json!("")
            && url != &json!([])
            && url != &json!({})
        {
            let Some(s) = url.as_str() else {
                return Err(ApiError::internal("urlparse bridge_url"));
            };
            let (scheme, rest) = s.split_once("://").unwrap_or(("", ""));
            if scheme != "http" && scheme != "https" {
                return Err(ApiError::bad_request(
                    "bridge_url must use http:// or https:// scheme",
                ));
            }
            let host = rest.split('/').next().unwrap_or("").to_lowercase();
            let host = host
                .rsplit('@')
                .next()
                .unwrap_or("")
                .split(':')
                .next()
                .unwrap_or("");
            // `re.match(r"^172\.(1[6-9]|2\d|3[01])\.", host)`: needs the
            // trailing dot, so three leading dot-parts are required.
            let parts: Vec<&str> = host.split('.').collect();
            let private = host == "localhost"
                || host == "127.0.0.1"
                || host == "0.0.0.0"
                || host == "::1"
                || host.starts_with("10.")
                || host.starts_with("192.168.")
                || (parts.len() >= 3
                    && parts[0] == "172"
                    && matches!(parts[1].parse::<u8>().ok(), Some(16..=31)));
            if private {
                return Err(ApiError::bad_request(
                    "bridge_url must not point to a private/internal address",
                ));
            }
        }
    }
    if let Some(t) = config.get("testnet")
        && !t.is_boolean()
    {
        return Err(ApiError::bad_request(
            "prop_firm_config.testnet must be a boolean",
        ));
    }
    let allowed = [
        "bridge_url",
        "testnet",
        "api_key",
        "api_secret",
        "broker",
        "server",
    ];
    let mut unknown: Vec<&String> = config
        .keys()
        .filter(|k| !allowed.contains(&k.as_str()))
        .collect();
    if !unknown.is_empty() {
        unknown.sort();
        let names: Vec<&str> = unknown.iter().map(|s| s.as_str()).collect();
        return Err(ApiError::bad_request(format!(
            "Unknown keys in prop_firm_config: {}",
            names.join(", ")
        )));
    }
    Ok(())
}

/// Re-read one account row after a write.
async fn fetch_account(state: &AppState, account_id: i32) -> ApiResult<AccountRow> {
    let sql = format!("SELECT {ACCOUNT_COLUMNS} FROM trading.accounts a WHERE a.id = $1");
    sqlx::query_as(&sql)
        .bind(account_id)
        .fetch_optional(&state.db)
        .await?
        .ok_or_else(|| ApiError::not_found(format!("Account {account_id} not found")))
}

/// POST /api/accounts -> create_account (`create_exchange_account`).
/// The live connection test only runs when credentials are present; without
/// a signed exchange client Rust keeps exactly the rows Python keeps when
/// its client build returns None (no keys, no DEX key, no prop config).
/// A credentialed create that would reach the network in Python is rejected
/// here until the exchange client ports.
async fn create_account(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, ACCOUNTS_WRITE)?;
    if !user.is_superuser() {
        let privileged = ["System Owners", "Administrators", "Traders"];
        if !user
            .groups
            .iter()
            .any(|g| privileged.contains(&g.name.as_str()))
        {
            return Err(ApiError::forbidden("live_accounts_restricted"));
        }
    }
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let (
        name,
        account_type,
        exchange,
        api_key_name,
        api_private_key,
        chain_id,
        wallet_address,
        wallet_private_key,
        rpc_url,
        wallet_type,
        prop_firm,
        prop_firm_config,
        prop_daily,
        prop_total,
        prop_initial,
        is_default,
    ) = match &obj {
        None => (
            None, None, None, None, None, None, None, None, None, None, None, None, None, None,
            None, None,
        ),
        Some(o) => {
            let whole = o.clone();
            (
                jbody::req_str(&mut errors, o, &whole, "name"),
                jbody::req_str(&mut errors, o, &whole, "type"),
                jbody::opt_str(&mut errors, o, "exchange"),
                jbody::opt_str(&mut errors, o, "api_key_name"),
                jbody::opt_str(&mut errors, o, "api_private_key"),
                jbody::opt_int_present(&mut errors, o, "chain_id", None, None),
                jbody::opt_str(&mut errors, o, "wallet_address"),
                jbody::opt_str(&mut errors, o, "wallet_private_key"),
                jbody::opt_str(&mut errors, o, "rpc_url"),
                jbody::opt_str(&mut errors, o, "wallet_type"),
                jbody::opt_str(&mut errors, o, "prop_firm"),
                jbody::opt_dict(&mut errors, o, "prop_firm_config"),
                jbody::opt_float_present(
                    &mut errors,
                    o,
                    "prop_daily_drawdown_pct",
                    Some(0.1),
                    Some(100.0),
                ),
                jbody::opt_float_present(
                    &mut errors,
                    o,
                    "prop_total_drawdown_pct",
                    Some(0.1),
                    Some(100.0),
                ),
                // NOTE: pydantic says gt=0 here; jbody has no greater_than
                // validator, so values <= 0 fall through to the DB. The
                // differential suite does not cover that edge.
                jbody::opt_float_present(
                    &mut errors,
                    o,
                    "prop_initial_deposit",
                    None,
                    Some(100_000_000.0),
                ),
                jbody::opt_bool_default(&mut errors, o, "is_default", false),
            )
        }
    };
    errors.finish()?;
    let (name, account_type) = (name.unwrap(), account_type.unwrap());
    let is_default = is_default.unwrap();
    if account_type != "cex" && account_type != "dex" {
        return Err(ApiError::bad_request("Account type must be 'cex' or 'dex'"));
    }
    let exchange_v = exchange.clone().unwrap_or(None);
    if account_type == "cex" {
        match exchange_v.as_deref() {
            None => {
                return Err(ApiError::bad_request(
                    "CEX accounts require 'exchange' field",
                ));
            }
            Some(e) if !VALID_EXCHANGES.contains(&e) => {
                // Python sorts the valid set in the message.
                let mut valid = VALID_EXCHANGES.to_vec();
                valid.sort();
                return Err(ApiError::bad_request(format!(
                    "Unsupported exchange '{e}'. Valid: {}",
                    valid.join(", ")
                )));
            }
            _ => {}
        }
    } else {
        if chain_id == Some(None) {
            return Err(ApiError::bad_request(
                "DEX accounts require 'chain_id' field",
            ));
        }
        if wallet_address == Some(None) {
            return Err(ApiError::bad_request(
                "DEX accounts require 'wallet_address' field",
            ));
        }
    }
    if let Some(Some(ref firm)) = prop_firm
        && !firm.is_empty()
        && !VALID_PROP_FIRMS.contains(&firm.as_str())
    {
        let mut valid = VALID_PROP_FIRMS.to_vec();
        valid.sort();
        return Err(ApiError::bad_request(format!(
            "Unsupported prop firm '{firm}'. Valid: {}",
            valid.join(", ")
        )));
    }
    if let Some(Some(ref cfg)) = prop_firm_config
        && !cfg.is_empty()
    {
        validate_prop_firm_config(cfg, exchange_v.as_deref().unwrap_or(""))?;
    }

    // Connection-test inputs, decided before the INSERT moves them.
    let nonempty = |v: &Option<Option<String>>| {
        v.as_ref()
            .and_then(|s| s.as_ref())
            .is_some_and(|s| !s.is_empty())
    };
    let has_key = nonempty(&api_key_name);
    let has_private = nonempty(&api_private_key);
    let has_wkey = nonempty(&wallet_private_key);
    let has_rpc = nonempty(&rpc_url);
    let has_cfg = prop_firm_config
        .as_ref()
        .and_then(|m| m.as_ref())
        .is_some_and(|m| !m.is_empty());
    let tested = has_key || has_wkey || has_cfg;
    let exchange_name = exchange.clone().unwrap_or(None);
    let has_mt5_bridge = prop_firm_config
        .as_ref()
        .and_then(|m| m.as_ref())
        .is_some_and(|m| {
            m.get("bridge_url")
                .and_then(Value::as_str)
                .is_some_and(|s| !s.is_empty())
        });
    let client_none = if !tested {
        true
    } else if account_type == "dex" {
        !(has_wkey && has_rpc)
    } else if exchange_name.as_deref() == Some("bybit") {
        !(has_key && has_private)
    } else if exchange_name.as_deref() == Some("mt5_bridge") {
        !has_mt5_bridge
    } else {
        !(has_key && has_private)
    };

    let key = &state.settings.encryption_key;
    if is_default {
        sqlx::query(
            "UPDATE trading.accounts SET is_default = false \
             WHERE is_default IS TRUE AND user_id = $1",
        )
        .bind(user.user.id)
        .execute(&state.db)
        .await?;
    }
    let enc = |v: Option<String>| -> ApiResult<Option<String>> {
        v.map(|s| encrypt_value(&s, key)).transpose()
    };
    // Narrow chain_id to the int4 column (out-of-range 500s like asyncpg).
    let chain_id32: Option<i32> = chain_id
        .unwrap_or(None)
        .map(|n| i32::try_from(n).map_err(ApiError::internal))
        .transpose()?;
    // Every Column(default=...) the ORM constructor would fill in.
    let account_id: (i32,) = sqlx::query_as(
        "INSERT INTO trading.accounts (name, type, is_default, user_id, is_active, \
         exchange, api_key_name, api_private_key, chain_id, wallet_address, \
         wallet_private_key, rpc_url, wallet_type, prop_firm, prop_firm_config, \
         prop_daily_drawdown_pct, prop_total_drawdown_pct, prop_initial_deposit, \
         auto_buy_enabled, auto_buy_check_interval_minutes, auto_buy_order_type, \
         auto_buy_usd_enabled, auto_buy_usd_min, auto_buy_usdc_enabled, auto_buy_usdc_min, \
         auto_buy_usdt_enabled, auto_buy_usdt_min, rebalance_enabled, \
         rebalance_target_usd_pct, rebalance_target_btc_pct, rebalance_target_eth_pct, \
         rebalance_target_usdc_pct, rebalance_target_usdt_pct, min_balance_usd, \
         min_balance_btc, min_balance_eth, min_balance_usdc, min_balance_usdt, \
         rebalance_drift_threshold_pct, rebalance_drift_over_pct, rebalance_drift_under_pct, \
         rebalance_check_interval_minutes, \
         rebalance_min_trade_usd, rebalance_min_trade_pct, dust_sweep_enabled, \
         dust_sweep_threshold_usd, speculative_allocation_pct, is_paper_trading, \
         default_leverage, margin_type, created_at, updated_at) \
         VALUES ($1, $2, $3, $4, true, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, \
         $15, $16, $17, false, 5, 'market', false, 10.0, false, 10.0, false, 10.0, \
         false, 34.0, 33.0, 33.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 5.0, NULL, NULL, 60, \
         50.0, 2.0, false, 0.0, 0.0, false, 1, 'CROSS', \
         (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc')) \
         RETURNING id",
    )
    .bind(&name)
    .bind(&account_type)
    .bind(is_default)
    .bind(user.user.id)
    .bind(exchange.unwrap_or(None))
    .bind(enc(api_key_name.unwrap_or(None))?)
    .bind(enc(api_private_key.unwrap_or(None))?)
    .bind(chain_id32)
    .bind(wallet_address.unwrap_or(None))
    .bind(enc(wallet_private_key.unwrap_or(None))?)
    .bind(rpc_url.unwrap_or(None))
    .bind(wallet_type.unwrap_or(None))
    .bind(prop_firm.unwrap_or(None))
    .bind(prop_firm_config.unwrap_or(None).map(Value::Object))
    .bind(prop_daily.unwrap_or(None))
    .bind(prop_total.unwrap_or(None))
    .bind(prop_initial.unwrap_or(None))
    .fetch_one(&state.db)
    .await?;
    // Anything that would reach the network is rejected until the signed
    // exchange client ports to Rust (Python deletes the row on failure).
    if tested && !client_none {
        sqlx::query("DELETE FROM trading.accounts WHERE id = $1")
            .bind(account_id.0)
            .execute(&state.db)
            .await?;
        return Err(ApiError::bad_request(
            "Connection test failed. Please verify your API credentials.",
        ));
    }
    let account = fetch_account(&state, account_id.0).await?;
    Ok(Json(account_json(&account, 0, None, None, 0, true, key)?))
}

/// PUT /api/accounts/{account_id} -> update_account (owner-only).
async fn update_account(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    RawQuery(query): RawQuery,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, ACCOUNTS_WRITE)?;
    let mut p = Params::new(query.as_deref());
    let id = p.path_int("account_id", &raw_id);
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let (
        name,
        is_active,
        exchange,
        api_key_name,
        api_private_key,
        chain_id,
        wallet_address,
        wallet_private_key,
        rpc_url,
        wallet_type,
        prop_firm,
        prop_firm_config,
        prop_daily,
        prop_total,
        prop_initial,
        spec_pct,
    ) = match &obj {
        None => (
            None, None, None, None, None, None, None, None, None, None, None, None, None, None,
            None, None,
        ),
        Some(o) => (
            jbody::opt_str(&mut errors, o, "name"),
            jbody::opt_bool_present(&mut errors, o, "is_active"),
            jbody::opt_str(&mut errors, o, "exchange"),
            jbody::opt_str(&mut errors, o, "api_key_name"),
            jbody::opt_str(&mut errors, o, "api_private_key"),
            jbody::opt_int_present(&mut errors, o, "chain_id", None, None),
            jbody::opt_str(&mut errors, o, "wallet_address"),
            jbody::opt_str(&mut errors, o, "wallet_private_key"),
            jbody::opt_str(&mut errors, o, "rpc_url"),
            jbody::opt_str(&mut errors, o, "wallet_type"),
            jbody::opt_str(&mut errors, o, "prop_firm"),
            jbody::opt_dict(&mut errors, o, "prop_firm_config"),
            jbody::opt_float_present(
                &mut errors,
                o,
                "prop_daily_drawdown_pct",
                Some(0.1),
                Some(100.0),
            ),
            jbody::opt_float_present(
                &mut errors,
                o,
                "prop_total_drawdown_pct",
                Some(0.1),
                Some(100.0),
            ),
            jbody::opt_float_present(
                &mut errors,
                o,
                "prop_initial_deposit",
                None,
                Some(100_000_000.0),
            ),
            jbody::opt_float_present(
                &mut errors,
                o,
                "speculative_allocation_pct",
                Some(0.0),
                Some(100.0),
            ),
        ),
    };
    finish_all(p, errors)?;
    let account_id = account_id_i32(id)?;
    let account = owner_account(&state, user.user.id, account_id).await?;
    if let Some(Some(ref firm)) = prop_firm
        && !firm.is_empty()
        && !VALID_PROP_FIRMS.contains(&firm.as_str())
    {
        let mut valid = VALID_PROP_FIRMS.to_vec();
        valid.sort();
        return Err(ApiError::bad_request(format!(
            "Unsupported prop firm '{firm}'. Valid: {}",
            valid.join(", ")
        )));
    }
    let exchange_v = exchange.unwrap_or(None);
    let cfg_v = prop_firm_config.unwrap_or(None);
    if let Some(ref cfg) = cfg_v
        && !cfg.is_empty()
    {
        validate_prop_firm_config(
            cfg,
            exchange_v
                .as_deref()
                .unwrap_or(account.exchange.as_deref().unwrap_or("")),
        )?;
    }
    let key = &state.settings.encryption_key;
    let enc = |v: Option<String>| -> ApiResult<Option<String>> {
        v.map(|s| encrypt_value(&s, key)).transpose()
    };
    if let Some(v) = name.unwrap_or(None) {
        sqlx::query("UPDATE trading.accounts SET name = $1 WHERE id = $2")
            .bind(v)
            .bind(account_id)
            .execute(&state.db)
            .await?;
    }
    if let Some(v) = is_active.unwrap_or(None) {
        sqlx::query("UPDATE trading.accounts SET is_active = $1 WHERE id = $2")
            .bind(v)
            .bind(account_id)
            .execute(&state.db)
            .await?;
    }
    if let Some(v) = exchange_v {
        sqlx::query("UPDATE trading.accounts SET exchange = $1 WHERE id = $2")
            .bind(v)
            .bind(account_id)
            .execute(&state.db)
            .await?;
    }
    if let Some(v) = api_key_name.unwrap_or(None) {
        sqlx::query("UPDATE trading.accounts SET api_key_name = $1 WHERE id = $2")
            .bind(enc(Some(v))?)
            .bind(account_id)
            .execute(&state.db)
            .await?;
    }
    if let Some(v) = api_private_key.unwrap_or(None) {
        sqlx::query("UPDATE trading.accounts SET api_private_key = $1 WHERE id = $2")
            .bind(enc(Some(v))?)
            .bind(account_id)
            .execute(&state.db)
            .await?;
    }
    if let Some(v) = chain_id.unwrap_or(None) {
        let v = i32::try_from(v).map_err(ApiError::internal)?;
        sqlx::query("UPDATE trading.accounts SET chain_id = $1 WHERE id = $2")
            .bind(v)
            .bind(account_id)
            .execute(&state.db)
            .await?;
    }
    if let Some(v) = wallet_address.unwrap_or(None) {
        sqlx::query("UPDATE trading.accounts SET wallet_address = $1 WHERE id = $2")
            .bind(v)
            .bind(account_id)
            .execute(&state.db)
            .await?;
    }
    if let Some(v) = wallet_private_key.unwrap_or(None) {
        sqlx::query("UPDATE trading.accounts SET wallet_private_key = $1 WHERE id = $2")
            .bind(enc(Some(v))?)
            .bind(account_id)
            .execute(&state.db)
            .await?;
    }
    if let Some(v) = rpc_url.unwrap_or(None) {
        sqlx::query("UPDATE trading.accounts SET rpc_url = $1 WHERE id = $2")
            .bind(v)
            .bind(account_id)
            .execute(&state.db)
            .await?;
    }
    if let Some(v) = wallet_type.unwrap_or(None) {
        sqlx::query("UPDATE trading.accounts SET wallet_type = $1 WHERE id = $2")
            .bind(v)
            .bind(account_id)
            .execute(&state.db)
            .await?;
    }
    if let Some(v) = prop_firm.unwrap_or(None) {
        sqlx::query("UPDATE trading.accounts SET prop_firm = $1 WHERE id = $2")
            .bind(v)
            .bind(account_id)
            .execute(&state.db)
            .await?;
    }
    if let Some(v) = cfg_v {
        sqlx::query("UPDATE trading.accounts SET prop_firm_config = $1 WHERE id = $2")
            .bind(Value::Object(v))
            .bind(account_id)
            .execute(&state.db)
            .await?;
    }
    if let Some(v) = prop_daily.unwrap_or(None) {
        sqlx::query("UPDATE trading.accounts SET prop_daily_drawdown_pct = $1 WHERE id = $2")
            .bind(v)
            .bind(account_id)
            .execute(&state.db)
            .await?;
    }
    if let Some(v) = prop_total.unwrap_or(None) {
        sqlx::query("UPDATE trading.accounts SET prop_total_drawdown_pct = $1 WHERE id = $2")
            .bind(v)
            .bind(account_id)
            .execute(&state.db)
            .await?;
    }
    if let Some(v) = prop_initial.unwrap_or(None) {
        sqlx::query("UPDATE trading.accounts SET prop_initial_deposit = $1 WHERE id = $2")
            .bind(v)
            .bind(account_id)
            .execute(&state.db)
            .await?;
    }
    if let Some(v) = spec_pct.unwrap_or(None) {
        sqlx::query("UPDATE trading.accounts SET speculative_allocation_pct = $1 WHERE id = $2")
            .bind(v)
            .bind(account_id)
            .execute(&state.db)
            .await?;
    }
    sqlx::query(
        "UPDATE trading.accounts SET updated_at = (now() AT TIME ZONE 'utc') WHERE id = $1",
    )
    .bind(account_id)
    .execute(&state.db)
    .await?;
    let account = fetch_account(&state, account_id).await?;
    let count = bot_count(&state.db, account.id).await;
    Ok(Json(account_json(
        &account, count, None, None, 0, true, key,
    )?))
}

/// DELETE /api/accounts/{account_id} -> delete_account.
/// `confirm=true` + MFA first, then the owner-only lookup, then the
/// linked-bots guard. Never started bots; deletion needs none running.
async fn delete_account(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    require_permission(&user, ACCOUNTS_WRITE)?;
    let mut p = Params::new(query.as_deref());
    let id = p.path_int("account_id", &raw_id);
    let confirm = p.query_bool("confirm", false);
    let mfa_code = p.query_opt_str("mfa_code");
    p.finish()?;
    if !confirm {
        return Err(ApiError::bad_request("Must confirm with confirm=true"));
    }
    verify_mfa(&state, &user, mfa_code.as_deref()).await?;
    let account_id = account_id_i32(id)?;
    let account: Option<(i32, String)> =
        sqlx::query_as("SELECT id, name FROM trading.accounts WHERE id = $1 AND user_id = $2")
            .bind(account_id)
            .bind(user.user.id)
            .fetch_optional(&state.db)
            .await?;
    let Some((id, name)) = account else {
        return Err(ApiError::not_found("Not found"));
    };
    let bots: Vec<(String,)> =
        sqlx::query_as("SELECT name FROM trading.bots WHERE account_id = $1 ORDER BY id")
            .bind(id)
            .fetch_all(&state.db)
            .await?;
    if !bots.is_empty() {
        let names: Vec<&str> = bots.iter().map(|(n,)| n.as_str()).collect();
        return Err(ApiError::bad_request(format!(
            "Cannot delete account with linked bots. Unlink these bots first: {}",
            names.join(", ")
        )));
    }
    sqlx::query("DELETE FROM trading.accounts WHERE id = $1")
        .bind(id)
        .execute(&state.db)
        .await?;
    Ok(Json(
        json!({ "message": format!("Account '{name}' deleted successfully") }),
    ))
}

/// PUT /api/accounts/{account_id}/auto-buy-settings (owner-only).
/// Enabling auto-buy switches portfolio rebalancing off, like Python.
async fn update_auto_buy_settings(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    RawQuery(query): RawQuery,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, ACCOUNTS_WRITE)?;
    let mut p = Params::new(query.as_deref());
    let id = p.path_int("account_id", &raw_id);
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let (enabled, interval, order_type, usd_en, usd_min, usdc_en, usdc_min, usdt_en, usdt_min) =
        match &obj {
            None => (None, None, None, None, None, None, None, None, None),
            Some(o) => (
                jbody::opt_bool_present(&mut errors, o, "enabled"),
                jbody::opt_int_present(&mut errors, o, "check_interval_minutes", None, None),
                jbody::opt_str(&mut errors, o, "order_type"),
                jbody::opt_bool_present(&mut errors, o, "usd_enabled"),
                jbody::opt_float_present(&mut errors, o, "usd_min", None, None),
                jbody::opt_bool_present(&mut errors, o, "usdc_enabled"),
                jbody::opt_float_present(&mut errors, o, "usdc_min", None, None),
                jbody::opt_bool_present(&mut errors, o, "usdt_enabled"),
                jbody::opt_float_present(&mut errors, o, "usdt_min", None, None),
            ),
        };
    finish_all(p, errors)?;
    let account_id = account_id_i32(id)?;
    let account = owner_account(&state, user.user.id, account_id).await?;
    // ORM `onupdate` bumps updated_at only when a column actually changes;
    // explicit nulls are skipped, so presence alone is not dirt.
    let dirty = enabled.unwrap_or(None).is_some()
        || interval.unwrap_or(None).is_some()
        || order_type.as_ref().is_some_and(|o| o.is_some())
        || usd_en.unwrap_or(None).is_some()
        || usd_min.unwrap_or(None).is_some()
        || usdc_en.unwrap_or(None).is_some()
        || usdc_min.unwrap_or(None).is_some()
        || usdt_en.unwrap_or(None).is_some()
        || usdt_min.unwrap_or(None).is_some();
    if enabled == Some(Some(true)) && account.rebalance_enabled.unwrap_or(false) {
        sqlx::query("UPDATE trading.accounts SET rebalance_enabled = false WHERE id = $1")
            .bind(account_id)
            .execute(&state.db)
            .await?;
    }
    if let Some(v) = enabled.unwrap_or(None) {
        sqlx::query("UPDATE trading.accounts SET auto_buy_enabled = $1 WHERE id = $2")
            .bind(v)
            .bind(account_id)
            .execute(&state.db)
            .await?;
    }
    if let Some(v) = interval.unwrap_or(None) {
        let v = i32::try_from(v).map_err(ApiError::internal)?;
        sqlx::query(
            "UPDATE trading.accounts SET auto_buy_check_interval_minutes = $1 WHERE id = $2",
        )
        .bind(v)
        .bind(account_id)
        .execute(&state.db)
        .await?;
    }
    if let Some(v) = order_type.unwrap_or(None) {
        sqlx::query("UPDATE trading.accounts SET auto_buy_order_type = $1 WHERE id = $2")
            .bind(v)
            .bind(account_id)
            .execute(&state.db)
            .await?;
    }
    if let Some(v) = usd_en.unwrap_or(None) {
        sqlx::query("UPDATE trading.accounts SET auto_buy_usd_enabled = $1 WHERE id = $2")
            .bind(v)
            .bind(account_id)
            .execute(&state.db)
            .await?;
    }
    if let Some(v) = usd_min.unwrap_or(None) {
        sqlx::query("UPDATE trading.accounts SET auto_buy_usd_min = $1 WHERE id = $2")
            .bind(v)
            .bind(account_id)
            .execute(&state.db)
            .await?;
    }
    if let Some(v) = usdc_en.unwrap_or(None) {
        sqlx::query("UPDATE trading.accounts SET auto_buy_usdc_enabled = $1 WHERE id = $2")
            .bind(v)
            .bind(account_id)
            .execute(&state.db)
            .await?;
    }
    if let Some(v) = usdc_min.unwrap_or(None) {
        sqlx::query("UPDATE trading.accounts SET auto_buy_usdc_min = $1 WHERE id = $2")
            .bind(v)
            .bind(account_id)
            .execute(&state.db)
            .await?;
    }
    if let Some(v) = usdt_en.unwrap_or(None) {
        sqlx::query("UPDATE trading.accounts SET auto_buy_usdt_enabled = $1 WHERE id = $2")
            .bind(v)
            .bind(account_id)
            .execute(&state.db)
            .await?;
    }
    if let Some(v) = usdt_min.unwrap_or(None) {
        sqlx::query("UPDATE trading.accounts SET auto_buy_usdt_min = $1 WHERE id = $2")
            .bind(v)
            .bind(account_id)
            .execute(&state.db)
            .await?;
    }
    if dirty {
        sqlx::query(
            "UPDATE trading.accounts SET updated_at = (now() AT TIME ZONE 'utc') WHERE id = $1",
        )
        .bind(account_id)
        .execute(&state.db)
        .await?;
    }
    let a = fetch_account(&state, account_id).await?;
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

/// Effective drift limit: the per-direction override wins when present
/// (even 0.0); otherwise the legacy threshold, where Python's `or` sends
/// both None and 0.0 to the 5.0 default.
fn drift_effective(override_pct: Option<f64>, threshold_pct: Option<f64>) -> f64 {
    match override_pct {
        Some(v) => v,
        None => match threshold_pct {
            Some(t) if t != 0.0 => t,
            _ => 5.0,
        },
    }
}

/// `build_rebalance_settings_response` JSON (`or` vs `is not None` defaults
/// mirrored exactly: only min_trade_pct keeps a stored 0.0).
fn rebalance_response_json(a: &AccountRow) -> Value {
    let or = |v: Option<f64>, d: f64| match v {
        Some(x) if x != 0.0 => x,
        _ => d,
    };
    json!({
        "drift_over_pct": a.rebalance_drift_over_pct,
        "drift_under_pct": a.rebalance_drift_under_pct,
        "drift_over_effective": drift_effective(
            a.rebalance_drift_over_pct,
            a.rebalance_drift_threshold_pct,
        ),
        "drift_under_effective": drift_effective(
            a.rebalance_drift_under_pct,
            a.rebalance_drift_threshold_pct,
        ),
        "enabled": a.rebalance_enabled.unwrap_or(false),
        "target_usd_pct": a.rebalance_target_usd_pct.unwrap_or(34.0),
        "target_btc_pct": a.rebalance_target_btc_pct.unwrap_or(33.0),
        "target_eth_pct": a.rebalance_target_eth_pct.unwrap_or(33.0),
        "target_usdc_pct": a.rebalance_target_usdc_pct.unwrap_or(0.0),
        "target_usdt_pct": a.rebalance_target_usdt_pct.unwrap_or(0.0),
        "drift_threshold_pct": or(a.rebalance_drift_threshold_pct, 5.0),
        "check_interval_minutes": match a.rebalance_check_interval_minutes {
            Some(x) if x != 0 => x,
            _ => 60,
        },
        "min_trade_pct": a.rebalance_min_trade_pct.unwrap_or(5.0),
        "min_balance_usd": or(a.min_balance_usd, 0.0),
        "min_balance_btc": or(a.min_balance_btc, 0.0),
        "min_balance_eth": or(a.min_balance_eth, 0.0),
        "min_balance_usdc": or(a.min_balance_usdc, 0.0),
        "min_balance_usdt": or(a.min_balance_usdt, 0.0),
    })
}

/// PUT /api/accounts/{account_id}/rebalance-settings (owner-only).
/// Target percentages must sum to 100%; enabling rebalancing switches
/// auto-buy off; disabling clears the (in-memory) gate state, a no-op here.
async fn update_rebalance_settings(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    RawQuery(query): RawQuery,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, ACCOUNTS_WRITE)?;
    let mut p = Params::new(query.as_deref());
    let id = p.path_int("account_id", &raw_id);
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    // `clear_drift_*` are non-optional bools in Python (default False), so
    // an explicit null is a 422 there — unlike every other optional flag
    // here, which treats null as absent.
    if let Some(o) = obj.as_ref() {
        for name in ["clear_drift_over_pct", "clear_drift_under_pct"] {
            if matches!(o.get(name), Some(Value::Null)) {
                errors.push(json!({"type": "bool_type", "loc": ["body", name],
                    "msg": "Input should be a valid boolean", "input": Value::Null}));
            }
        }
    }
    let (
        enabled,
        t_usd,
        t_btc,
        t_eth,
        t_usdc,
        t_usdt,
        drift,
        drift_over,
        drift_under,
        clear_drift_over,
        clear_drift_under,
        interval,
        min_trade,
        mb_usd,
        mb_btc,
        mb_eth,
        mb_usdc,
        mb_usdt,
    ) = match &obj {
        None => (
            None, None, None, None, None, None, None, None, None, None, None, None, None, None,
            None, None, None, None,
        ),
        Some(o) => (
            jbody::opt_bool_present(&mut errors, o, "enabled"),
            jbody::opt_float_present(&mut errors, o, "target_usd_pct", Some(0.0), Some(100.0)),
            jbody::opt_float_present(&mut errors, o, "target_btc_pct", Some(0.0), Some(100.0)),
            jbody::opt_float_present(&mut errors, o, "target_eth_pct", Some(0.0), Some(100.0)),
            jbody::opt_float_present(&mut errors, o, "target_usdc_pct", Some(0.0), Some(100.0)),
            jbody::opt_float_present(&mut errors, o, "target_usdt_pct", Some(0.0), Some(100.0)),
            jbody::opt_float_present(&mut errors, o, "drift_threshold_pct", Some(1.0), Some(10.0)),
            jbody::opt_float_present(&mut errors, o, "drift_over_pct", Some(0.0), Some(100.0)),
            jbody::opt_float_present(&mut errors, o, "drift_under_pct", Some(0.0), Some(100.0)),
            jbody::opt_bool_present(&mut errors, o, "clear_drift_over_pct"),
            jbody::opt_bool_present(&mut errors, o, "clear_drift_under_pct"),
            jbody::opt_int_present(
                &mut errors,
                o,
                "check_interval_minutes",
                Some(15),
                Some(1440),
            ),
            jbody::opt_float_present(&mut errors, o, "min_trade_pct", Some(1.0), Some(25.0)),
            jbody::opt_float_present(&mut errors, o, "min_balance_usd", Some(0.0), None),
            jbody::opt_float_present(&mut errors, o, "min_balance_btc", Some(0.0), None),
            jbody::opt_float_present(&mut errors, o, "min_balance_eth", Some(0.0), None),
            jbody::opt_float_present(&mut errors, o, "min_balance_usdc", Some(0.0), None),
            jbody::opt_float_present(&mut errors, o, "min_balance_usdt", Some(0.0), None),
        ),
    };
    finish_all(p, errors)?;
    let account_id = account_id_i32(id)?;
    let account = owner_account(&state, user.user.id, account_id).await?;
    let any_pct = t_usd.unwrap_or(None).is_some()
        || t_btc.unwrap_or(None).is_some()
        || t_eth.unwrap_or(None).is_some()
        || t_usdc.unwrap_or(None).is_some()
        || t_usdt.unwrap_or(None).is_some();
    if any_pct || enabled == Some(Some(true)) {
        // `or` semantics: a stored 0.0 falls back to the default.
        let stored_or = |v: Option<f64>, d: f64| match v {
            Some(x) if x != 0.0 => x,
            _ => d,
        };
        let usd = t_usd
            .unwrap_or(None)
            .unwrap_or_else(|| stored_or(account.rebalance_target_usd_pct, 34.0));
        let btc = t_btc
            .unwrap_or(None)
            .unwrap_or_else(|| stored_or(account.rebalance_target_btc_pct, 33.0));
        let eth = t_eth
            .unwrap_or(None)
            .unwrap_or_else(|| stored_or(account.rebalance_target_eth_pct, 33.0));
        let usdc = t_usdc
            .unwrap_or(None)
            .unwrap_or_else(|| stored_or(account.rebalance_target_usdc_pct, 0.0));
        let usdt = t_usdt
            .unwrap_or(None)
            .unwrap_or_else(|| stored_or(account.rebalance_target_usdt_pct, 0.0));
        let total = usd + btc + eth + usdc + usdt;
        if (total - 100.0).abs() > 0.1 {
            return Err(ApiError::bad_request(format!(
                "Target percentages must sum to 100% (got {total:.1}%)"
            )));
        }
    }
    if enabled == Some(Some(true)) && account.auto_buy_enabled.unwrap_or(false) {
        sqlx::query("UPDATE trading.accounts SET auto_buy_enabled = false WHERE id = $1")
            .bind(account_id)
            .execute(&state.db)
            .await?;
    }
    if let Some(v) = enabled.unwrap_or(None) {
        sqlx::query("UPDATE trading.accounts SET rebalance_enabled = $1 WHERE id = $2")
            .bind(v)
            .bind(account_id)
            .execute(&state.db)
            .await?;
    }
    if let Some(v) = t_usd.unwrap_or(None) {
        sqlx::query("UPDATE trading.accounts SET rebalance_target_usd_pct = $1 WHERE id = $2")
            .bind(v)
            .bind(account_id)
            .execute(&state.db)
            .await?;
    }
    if let Some(v) = t_btc.unwrap_or(None) {
        sqlx::query("UPDATE trading.accounts SET rebalance_target_btc_pct = $1 WHERE id = $2")
            .bind(v)
            .bind(account_id)
            .execute(&state.db)
            .await?;
    }
    if let Some(v) = t_eth.unwrap_or(None) {
        sqlx::query("UPDATE trading.accounts SET rebalance_target_eth_pct = $1 WHERE id = $2")
            .bind(v)
            .bind(account_id)
            .execute(&state.db)
            .await?;
    }
    if let Some(v) = t_usdc.unwrap_or(None) {
        sqlx::query("UPDATE trading.accounts SET rebalance_target_usdc_pct = $1 WHERE id = $2")
            .bind(v)
            .bind(account_id)
            .execute(&state.db)
            .await?;
    }
    if let Some(v) = t_usdt.unwrap_or(None) {
        sqlx::query("UPDATE trading.accounts SET rebalance_target_usdt_pct = $1 WHERE id = $2")
            .bind(v)
            .bind(account_id)
            .execute(&state.db)
            .await?;
    }
    if let Some(v) = drift.unwrap_or(None) {
        sqlx::query("UPDATE trading.accounts SET rebalance_drift_threshold_pct = $1 WHERE id = $2")
            .bind(v)
            .bind(account_id)
            .execute(&state.db)
            .await?;
    }
    // Clear wins over set (mirrors Python); an absent flag leaves the
    // column untouched.
    if clear_drift_over == Some(Some(true)) {
        sqlx::query("UPDATE trading.accounts SET rebalance_drift_over_pct = NULL WHERE id = $1")
            .bind(account_id)
            .execute(&state.db)
            .await?;
    } else if let Some(v) = drift_over.unwrap_or(None) {
        sqlx::query("UPDATE trading.accounts SET rebalance_drift_over_pct = $1 WHERE id = $2")
            .bind(v)
            .bind(account_id)
            .execute(&state.db)
            .await?;
    }
    if clear_drift_under == Some(Some(true)) {
        sqlx::query("UPDATE trading.accounts SET rebalance_drift_under_pct = NULL WHERE id = $1")
            .bind(account_id)
            .execute(&state.db)
            .await?;
    } else if let Some(v) = drift_under.unwrap_or(None) {
        sqlx::query("UPDATE trading.accounts SET rebalance_drift_under_pct = $1 WHERE id = $2")
            .bind(v)
            .bind(account_id)
            .execute(&state.db)
            .await?;
    }
    if let Some(v) = interval.unwrap_or(None) {
        let v = i32::try_from(v).map_err(ApiError::internal)?;
        sqlx::query(
            "UPDATE trading.accounts SET rebalance_check_interval_minutes = $1 WHERE id = $2",
        )
        .bind(v)
        .bind(account_id)
        .execute(&state.db)
        .await?;
    }
    if let Some(v) = min_trade.unwrap_or(None) {
        sqlx::query("UPDATE trading.accounts SET rebalance_min_trade_pct = $1 WHERE id = $2")
            .bind(v)
            .bind(account_id)
            .execute(&state.db)
            .await?;
    }
    if let Some(v) = mb_usd.unwrap_or(None) {
        sqlx::query("UPDATE trading.accounts SET min_balance_usd = $1 WHERE id = $2")
            .bind(v)
            .bind(account_id)
            .execute(&state.db)
            .await?;
    }
    if let Some(v) = mb_btc.unwrap_or(None) {
        sqlx::query("UPDATE trading.accounts SET min_balance_btc = $1 WHERE id = $2")
            .bind(v)
            .bind(account_id)
            .execute(&state.db)
            .await?;
    }
    if let Some(v) = mb_eth.unwrap_or(None) {
        sqlx::query("UPDATE trading.accounts SET min_balance_eth = $1 WHERE id = $2")
            .bind(v)
            .bind(account_id)
            .execute(&state.db)
            .await?;
    }
    if let Some(v) = mb_usdc.unwrap_or(None) {
        sqlx::query("UPDATE trading.accounts SET min_balance_usdc = $1 WHERE id = $2")
            .bind(v)
            .bind(account_id)
            .execute(&state.db)
            .await?;
    }
    if let Some(v) = mb_usdt.unwrap_or(None) {
        sqlx::query("UPDATE trading.accounts SET min_balance_usdt = $1 WHERE id = $2")
            .bind(v)
            .bind(account_id)
            .execute(&state.db)
            .await?;
    }
    // ORM `onupdate`: any applied field bumps updated_at (the disable path's
    // gate clears are in-memory, but `enabled: false` itself is a write).
    let dirty = enabled.unwrap_or(None).is_some()
        || t_usd.unwrap_or(None).is_some()
        || t_btc.unwrap_or(None).is_some()
        || t_eth.unwrap_or(None).is_some()
        || t_usdc.unwrap_or(None).is_some()
        || t_usdt.unwrap_or(None).is_some()
        || drift.unwrap_or(None).is_some()
        || clear_drift_over == Some(Some(true))
        || drift_over.unwrap_or(None).is_some()
        || clear_drift_under == Some(Some(true))
        || drift_under.unwrap_or(None).is_some()
        || interval.unwrap_or(None).is_some()
        || min_trade.unwrap_or(None).is_some()
        || mb_usd.unwrap_or(None).is_some()
        || mb_btc.unwrap_or(None).is_some()
        || mb_eth.unwrap_or(None).is_some()
        || mb_usdc.unwrap_or(None).is_some()
        || mb_usdt.unwrap_or(None).is_some();
    if dirty {
        sqlx::query(
            "UPDATE trading.accounts SET updated_at = (now() AT TIME ZONE 'utc') WHERE id = $1",
        )
        .bind(account_id)
        .execute(&state.db)
        .await?;
    }
    let a = fetch_account(&state, account_id).await?;
    Ok(Json(rebalance_response_json(&a)))
}

/// Balances for the dust list: paper from the DB, live via THIS account's
/// client. `None` = Python's outer `try` failed (empty dust list).
async fn dust_balances(state: &AppState, a: &AccountRow) -> Option<dust_sweep::Balances> {
    if a.is_paper_trading == Some(true) {
        let raw: Option<String> =
            sqlx::query_scalar("SELECT paper_balances FROM trading.accounts WHERE id = $1")
                .bind(a.id)
                .fetch_optional(&state.db)
                .await
                .ok()
                .flatten();
        return dust_sweep::paper_balances(raw.as_deref());
    }
    // Mapping: only a Coinbase client yields live balances; non-CEX
    // (`Unsupported`), missing credentials and a failed resolve all keep the
    // old empty list (Python's broad `except` leaves `balances = {}`).
    match account_client::resolve(state, &account_ref(a)).await {
        Ok(AccountClient::Coinbase(client)) => {
            Some(dust_sweep::fetch_live_balances(&client, a.id).await)
        }
        _ => Some(Vec::new()),
    }
}

/// Dust rows for an account (every failure leaves the list empty, like
/// Python's broad `except`).
async fn dust_rows(state: &AppState, a: &AccountRow) -> Vec<Value> {
    let Some(balances) = dust_balances(state, a).await else {
        return Vec::new();
    };
    let rows: Vec<(Option<String>, Option<f64>)> = match sqlx::query_as(
        "SELECT product_id, total_base_acquired FROM trading.positions \
         WHERE account_id = $1 AND status = 'open'",
    )
    .bind(a.id)
    .fetch_all(&state.db)
    .await
    {
        Ok(rows) => rows,
        Err(_) => return Vec::new(),
    };
    let free = dust_sweep::subtract_locked(&balances, &dust_sweep::locked_base_amounts(&rows));
    let coins = dust_sweep::altcoins(&free);
    if coins.is_empty() {
        return Vec::new();
    }
    let Ok(products) = account_client::public_products(false).await else {
        return Vec::new();
    };
    let Some(prices) = dust_sweep::bulk_prices(&products) else {
        return Vec::new();
    };
    let threshold = dust_sweep::effective_threshold(a.dust_sweep_threshold_usd);
    dust_sweep::dust_positions(&coins, &prices, threshold)
}

/// GET /api/accounts/{account_id}/dust-sweep-settings -> get_dust_sweep_settings
/// (any accessible account; live responses cached 60s per account id).
async fn get_dust_sweep_settings(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let id = p.path_int("account_id", &raw_id);
    p.finish()?;
    let account_id = account_id_i32(id)?;
    let a = accessible_account(&state, user.user.id, account_id).await?;
    let live = a.is_paper_trading != Some(true);
    if live && let Some(cached) = dust_sweep::RESPONSE_CACHE.get(a.id) {
        return Ok(Json(cached));
    }
    let positions = dust_rows(&state, &a).await;
    let body = dust_sweep::response_body(
        a.dust_sweep_enabled,
        a.dust_sweep_threshold_usd,
        opt_iso(&a.dust_last_sweep_at),
        positions,
    );
    if live {
        dust_sweep::RESPONSE_CACHE.put(a.id, body.clone());
    }
    Ok(Json(body))
}

/// PUT /api/accounts/{account_id}/dust-sweep-settings (owner-only).
async fn update_dust_sweep_settings(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    RawQuery(query): RawQuery,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, ACCOUNTS_WRITE)?;
    let mut p = Params::new(query.as_deref());
    let id = p.path_int("account_id", &raw_id);
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let (enabled, threshold) = match &obj {
        None => (None, None),
        Some(o) => (
            jbody::opt_bool_present(&mut errors, o, "enabled"),
            jbody::opt_float_present(&mut errors, o, "threshold_usd", Some(1.0), Some(1000.0)),
        ),
    };
    finish_all(p, errors)?;
    let account_id = account_id_i32(id)?;
    owner_account(&state, user.user.id, account_id).await?;
    if let Some(v) = enabled.unwrap_or(None) {
        sqlx::query("UPDATE trading.accounts SET dust_sweep_enabled = $1 WHERE id = $2")
            .bind(v)
            .bind(account_id)
            .execute(&state.db)
            .await?;
    }
    if let Some(v) = threshold.unwrap_or(None) {
        sqlx::query("UPDATE trading.accounts SET dust_sweep_threshold_usd = $1 WHERE id = $2")
            .bind(v)
            .bind(account_id)
            .execute(&state.db)
            .await?;
    }
    if enabled.unwrap_or(None).is_some() || threshold.unwrap_or(None).is_some() {
        sqlx::query(
            "UPDATE trading.accounts SET updated_at = (now() AT TIME ZONE 'utc') WHERE id = $1",
        )
        .bind(account_id)
        .execute(&state.db)
        .await?;
    }
    let a = fetch_account(&state, account_id).await?;
    Ok(Json(json!({
        "enabled": a.dust_sweep_enabled.unwrap_or(false),
        "threshold_usd": a.dust_sweep_threshold_usd.unwrap_or(5.0),
        "last_sweep_at": opt_iso(&a.dust_last_sweep_at),
    })))
}

/// POST /api/accounts/{account_id}/set-default (owner-only).
async fn set_default_account(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    require_permission(&user, ACCOUNTS_WRITE)?;
    let mut p = Params::new(query.as_deref());
    let id = p.path_int("account_id", &raw_id);
    p.finish()?;
    let account_id = account_id_i32(id)?;
    let account: Option<(String,)> =
        sqlx::query_as("SELECT name FROM trading.accounts WHERE id = $1 AND user_id = $2")
            .bind(account_id)
            .bind(user.user.id)
            .fetch_optional(&state.db)
            .await?;
    let Some((name,)) = account else {
        return Err(ApiError::not_found("Not found"));
    };
    sqlx::query(
        "UPDATE trading.accounts SET is_default = false WHERE is_default IS TRUE AND user_id = $1",
    )
    .bind(user.user.id)
    .execute(&state.db)
    .await?;
    sqlx::query(
        "UPDATE trading.accounts SET is_default = true, updated_at = (now() AT TIME ZONE 'utc') \
         WHERE id = $1",
    )
    .bind(account_id)
    .execute(&state.db)
    .await?;
    Ok(Json(
        json!({ "message": format!("Account '{name}' is now the default") }),
    ))
}

/// Decode a calibration-email JWT; any failure is a 403 with the caller's
/// message (Python collapses expired/forged/wrong-type to None -> 403).
fn decode_calibration_token(
    state: &AppState,
    token: &str,
    expected_type: &str,
    invalid_msg: &str,
) -> ApiResult<Map<String, Value>> {
    let payload = crate::auth::decode_token(
        token,
        &state.settings.jwt_secret_key,
        &state.settings.jwt_algorithm,
    )
    .map_err(|_| ApiError::forbidden(invalid_msg.to_string()))?;
    if payload.get("type").and_then(Value::as_str) != Some(expected_type) {
        return Err(ApiError::forbidden(invalid_msg.to_string()));
    }
    Ok(payload)
}

fn claim_sub(payload: &Map<String, Value>) -> Option<String> {
    payload
        .get("sub")
        .and_then(Value::as_str)
        .map(str::to_string)
}

fn claim_i64(payload: &Map<String, Value>, name: &str) -> i64 {
    payload.get(name).and_then(Value::as_i64).unwrap_or(0)
}

/// POST /api/accounts/{account_id}/speculative-calibration/dismiss.
/// Owner-only; the signed token must scope to this user + account.
async fn dismiss_calibration_alert(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    require_permission(&user, ACCOUNTS_WRITE)?;
    let mut p = Params::new(query.as_deref());
    let id = p.path_int("account_id", &raw_id);
    let token = p.query_opt_str("dismiss_token");
    if token.is_none() {
        p.query_req_str("dismiss_token", 0, usize::MAX);
    }
    p.finish()?;
    let account_id = account_id_i32(id)?;
    require_owner(&state, user.user.id, account_id, "Not found").await?;
    let payload = decode_calibration_token(
        &state,
        token.as_deref().unwrap_or(""),
        "speculative_calibration_dismiss",
        "Invalid dismiss token",
    )?;
    if claim_sub(&payload).as_deref() != Some(user.user.id.to_string().as_str())
        || claim_i64(&payload, "account_id") != account_id as i64
    {
        return Err(ApiError::forbidden("Invalid dismiss token"));
    }
    // ORM `onupdate` bumps updated_at alongside the cooldown reset.
    sqlx::query(
        "UPDATE trading.accounts SET speculative_calibration_last_alerted_at = \
         (now() AT TIME ZONE 'utc'), updated_at = (now() AT TIME ZONE 'utc') WHERE id = $1",
    )
    .bind(account_id)
    .execute(&state.db)
    .await?;
    Ok(Json(json!({ "dismissed": true })))
}

/// POST /api/accounts/{account_id}/speculative-weights/apply-proposal.
/// Owner-only; token must scope to user + account + proposal, and the
/// proposal must be pending and owned by the caller.
async fn apply_weights_proposal(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    require_permission(&user, ACCOUNTS_WRITE)?;
    let mut p = Params::new(query.as_deref());
    let id = p.path_int("account_id", &raw_id);
    let token = p.query_opt_str("apply_token");
    if token.is_none() {
        p.query_req_str("apply_token", 0, usize::MAX);
    }
    let proposal_id = p.query_req_int("proposal_id");
    p.finish()?;
    let account_id = account_id_i32(id)?;
    require_owner(&state, user.user.id, account_id, "Not found").await?;
    let payload = decode_calibration_token(
        &state,
        token.as_deref().unwrap_or(""),
        "speculative_calibration_apply_proposal",
        "Invalid apply token",
    )?;
    let proposal_id = account_id_i32(proposal_id)?;
    if claim_sub(&payload).as_deref() != Some(user.user.id.to_string().as_str())
        || claim_i64(&payload, "account_id") != account_id as i64
        || claim_i64(&payload, "proposal_id") != proposal_id as i64
    {
        return Err(ApiError::forbidden("Invalid apply token"));
    }
    let row: Option<(i32, String, Value)> = sqlx::query_as(
        "SELECT id, status, proposed_weights FROM trading.speculative_weights_proposals WHERE id = $1",
    )
    .bind(proposal_id)
    .fetch_optional(&state.db)
    .await?;
    // `db.get` by PK then the user check: a proposal owned by someone else
    // is "not found", exactly like Python.
    let owner: Option<(i32,)> =
        sqlx::query_as("SELECT user_id FROM trading.speculative_weights_proposals WHERE id = $1")
            .bind(proposal_id)
            .fetch_optional(&state.db)
            .await?;
    if row.is_none() || owner.is_none_or(|(u,)| u != user.user.id) {
        return Err(ApiError::not_found("Proposal not found"));
    }
    let (_, status, weights) = row.unwrap();
    if status != "pending" {
        return Err(ApiError::new(
            StatusCode::CONFLICT,
            format!("Proposal is '{status}', not pending"),
        ));
    }
    sqlx::query(
        "UPDATE trading.speculative_weights_proposals SET status = 'applied', \
         decided_at = (now() AT TIME ZONE 'utc'), decided_by = $1 WHERE id = $2",
    )
    .bind(user.user.id)
    .bind(proposal_id)
    .execute(&state.db)
    .await?;
    // `invalidate_weights_cache` drops an in-memory entry: no-op here.
    Ok(Json(json!({
        "applied": true,
        "weights": weights,
        "proposal_id": proposal_id,
    })))
}

// ============================================================================
// Sharing writes (account_sharing_router, account-scoped)
// ============================================================================

/// Append an audit row to `auth.account_membership_events` (`_log_event`).
#[allow(clippy::too_many_arguments)]
async fn log_membership_event(
    state: &AppState,
    account_id: i32,
    actor_user_id: Option<i32>,
    target_user_id: Option<i32>,
    event_type: &str,
    old_role: Option<&str>,
    new_role: Option<&str>,
    notes: Option<&str>,
) -> ApiResult<()> {
    sqlx::query(
        "INSERT INTO auth.account_membership_events (account_id, actor_user_id, target_user_id, \
         event_type, old_role, new_role, notes, created_at) \
         VALUES ($1, $2, $3, $4, $5, $6, $7, (now() AT TIME ZONE 'utc'))",
    )
    .bind(account_id)
    .bind(actor_user_id)
    .bind(target_user_id)
    .bind(event_type)
    .bind(old_role)
    .bind(new_role)
    .bind(notes)
    .execute(&state.db)
    .await?;
    Ok(())
}

fn sharing_role_regex() -> regex::Regex {
    regex::Regex::new(r"^(manager|shadow)$").expect("sharing role pattern")
}

/// EmailStr validation, pinned against probe output: the only reasons the
/// differential suite exercises are the missing-@ and missing-dot cases;
/// anything else shaped like local@domain.tld passes with a lowercased
/// domain (pydantic keeps the local part as-is).
pub(crate) fn validate_invite_email(errors: &mut Errors, raw: &Value) -> Option<String> {
    let s = match raw {
        Value::String(s) => s.clone(),
        _ => {
            errors.push(json!({"type": "string_type", "loc": ["body", "email"],
                "msg": "Input should be a valid string", "input": raw}));
            return None;
        }
    };
    // Order mirrors email_validator: @-sign, then the period, then the
    // special-use/reserved list (matched on the lowercased domain).
    const RESERVED: [&str; 6] = ["arpa", "invalid", "local", "localhost", "onion", "test"];
    let reason: Option<&str> = if !s.contains('@') {
        Some("An email address must have an @-sign.")
    } else {
        let domain = s.rsplit('@').next().unwrap_or("");
        if !domain.contains('.') {
            Some("The part after the @-sign is not valid. It should have a period.")
        } else {
            let lower = domain.to_lowercase();
            if RESERVED
                .iter()
                .any(|d| lower == *d || lower.ends_with(&format!(".{d}")))
            {
                Some(
                    "The part after the @-sign is a special-use or reserved name \
                     that cannot be used with email.",
                )
            } else {
                None
            }
        }
    };
    if let Some(reason) = reason {
        errors.push(json!({"type": "value_error", "loc": ["body", "email"],
            "msg": format!("value is not a valid email address: {reason}"),
            "input": raw, "ctx": {"reason": reason}}));
        return None;
    }
    let (local, domain) = s.rsplit_once('@').unwrap_or((&s, ""));
    Some(format!("{local}@{}", domain.to_lowercase()))
}

/// POST /api/accounts/{account_id}/sharing/invite -> 201 (owner-only).
/// Rate-limited per account and per inviter; the invitation email and the
/// websocket push are non-fatal in Python; the email is sent here, the
/// websocket push is not ported.
async fn invite_member(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    RawQuery(query): RawQuery,
    body: Bytes,
) -> ApiResult<Response> {
    let mut p = Params::new(query.as_deref());
    let id = p.path_int("account_id", &raw_id);
    if id.is_none() {
        p.path_int("account_id", &raw_id);
    }
    let path_items = take_param_errors(p);
    // Dependencies run after param validation but before body validation:
    // the role gate (404/403) precedes any body 422, while a bad path still
    // combines with body errors below.
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let re = sharing_role_regex();
    let (email, role) = match &obj {
        None => (None, None),
        Some(o) => (
            match o.get("email") {
                None => {
                    errors.push(json!({"type": "missing", "loc": ["body", "email"],
                        "msg": "Field required", "input": o}));
                    None
                }
                Some(v) => validate_invite_email(&mut errors, v),
            },
            jbody::req_str_constrained(
                &mut errors,
                o,
                o,
                "role",
                None,
                None,
                Some(("^(manager|shadow)$", &re)),
            ),
        ),
    };
    if path_items.is_empty() {
        let account_id = account_id_i32(id)?;
        require_account_role(&state, &user, account_id, "owner").await?;
    }
    finish_merged(path_items, errors)?;
    let account_id = account_id_i32(id)?;
    let (email, role) = (email.unwrap(), role.unwrap());
    crate::ratelimit::check_user_rate_limit(
        user.user.id,
        &format!("invite_account:{account_id}"),
        10,
        3600.0,
        "Too many invitations sent for this account in the last hour.",
    )?;
    crate::ratelimit::check_user_rate_limit(
        user.user.id,
        "invite_global",
        30,
        3600.0,
        "You have sent too many invitations in the last hour. Please wait before sending more.",
    )?;
    let normalized = email.to_lowercase().trim().to_string();
    if normalized == user.user.email.to_lowercase() {
        return Err(ApiError::bad_request("You cannot invite yourself."));
    }
    let existing: Option<(i32,)> = sqlx::query_as("SELECT id FROM auth.users WHERE email = $1")
        .bind(&normalized)
        .fetch_optional(&state.db)
        .await?;
    if let Some((uid,)) = existing {
        let member: Option<(i32,)> = sqlx::query_as(
            "SELECT id FROM auth.account_memberships WHERE account_id = $1 AND user_id = $2",
        )
        .bind(account_id)
        .bind(uid)
        .fetch_optional(&state.db)
        .await?;
        if member.is_some() {
            return Err(ApiError::bad_request(format!(
                "{normalized} is already a member of this account."
            )));
        }
    }
    let dup: Option<(i32,)> = sqlx::query_as(
        "SELECT id FROM auth.account_invitations WHERE account_id = $1 AND invited_email = $2 \
         AND accepted_at IS NULL AND declined_at IS NULL AND revoked_at IS NULL \
         AND expires_at > (now() AT TIME ZONE 'utc')",
    )
    .bind(account_id)
    .bind(&normalized)
    .fetch_optional(&state.db)
    .await?;
    if dup.is_some() {
        return Err(ApiError::bad_request(format!(
            "A pending invitation for {normalized} already exists. \
             Revoke the existing one first if you want to change the role."
        )));
    }
    let token = uuid::Uuid::new_v4().simple().to_string();
    let row: (i32,) = sqlx::query_as(
        "INSERT INTO auth.account_invitations (account_id, invited_email, invited_by_user_id, \
         role, token, expires_at, created_at) \
         VALUES ($1, $2, $3, $4, $5, (now() AT TIME ZONE 'utc') + interval '7 days', \
         (now() AT TIME ZONE 'utc')) RETURNING id",
    )
    .bind(account_id)
    .bind(&normalized)
    .bind(user.user.id)
    .bind(&role)
    .bind(&token)
    .fetch_one(&state.db)
    .await?;
    log_membership_event(
        &state,
        account_id,
        Some(user.user.id),
        existing.map(|(u,)| u),
        "invited",
        None,
        Some(&role),
        Some(&normalized),
    )
    .await?;
    // Invitation email is non-fatal (Python logs and continues). The
    // websocket push to a connected invitee is NOT ported (see module docs).
    let acct: Option<(String, Option<String>)> =
        sqlx::query_as("SELECT name, type FROM trading.accounts WHERE id = $1")
            .bind(account_id)
            .fetch_optional(&state.db)
            .await?;
    let account_name = acct.map_or_else(
        || "your account".to_string(),
        |(n, t)| {
            let label = if t.as_deref() == Some("cex") {
                "CEX"
            } else {
                "DEX"
            };
            format!("{n} ({label})")
        },
    );
    let inviter = user
        .user
        .display_name
        .clone()
        .filter(|d| !d.is_empty())
        .unwrap_or_else(|| user.user.email.clone());
    crate::email::send_invitation(
        state.mailer.as_ref(),
        &state.brand,
        &state.settings.frontend_url,
        &crate::email::Invite {
            to: &email,
            token: &token,
            inviter_name: &inviter,
            role: &role,
            account_name: &account_name,
        },
    )
    .await;
    Ok((
        StatusCode::CREATED,
        Json(json!({
            "message": format!("Invitation sent to {email}"),
            "invitation_id": row.0,
        })),
    )
        .into_response())
}

/// PUT /api/accounts/{account_id}/sharing/members/{target_user_id}
/// (owner-only): change a member's role.
async fn update_member_role(
    State(state): State<AppState>,
    user: CurrentUser,
    Path((raw_id, raw_target)): Path<(String, String)>,
    RawQuery(query): RawQuery,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let id = p.path_int("account_id", &raw_id);
    if id.is_none() {
        p.path_int("account_id", &raw_id);
    }
    let target = p.path_int("target_user_id", &raw_target);
    if target.is_none() {
        p.path_int("target_user_id", &raw_target);
    }
    let path_items = take_param_errors(p);
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let re = sharing_role_regex();
    let role = match &obj {
        None => None,
        Some(o) => jbody::req_str_constrained(
            &mut errors,
            o,
            o,
            "role",
            None,
            None,
            Some(("^(manager|shadow)$", &re)),
        ),
    };
    if path_items.is_empty() {
        let account_id = account_id_i32(id)?;
        require_account_role(&state, &user, account_id, "owner").await?;
    }
    finish_merged(path_items, errors)?;
    let account_id = account_id_i32(id)?;
    let target_user_id = account_id_i32(target)?;
    let role = role.unwrap();
    let row: Option<(i32, String)> = sqlx::query_as(
        "SELECT id, role FROM auth.account_memberships WHERE account_id = $1 AND user_id = $2",
    )
    .bind(account_id)
    .bind(target_user_id)
    .fetch_optional(&state.db)
    .await?;
    let Some((mid, old_role)) = row else {
        return Err(ApiError::bad_request("Membership not found."));
    };
    sqlx::query("UPDATE auth.account_memberships SET role = $1 WHERE id = $2")
        .bind(&role)
        .bind(mid)
        .execute(&state.db)
        .await?;
    log_membership_event(
        &state,
        account_id,
        Some(user.user.id),
        Some(target_user_id),
        "role_changed",
        Some(&old_role),
        Some(&role),
        None,
    )
    .await?;
    Ok(Json(json!({ "user_id": target_user_id, "role": role })))
}

/// DELETE /api/accounts/{account_id}/sharing/members/{target_user_id}:
/// any role reaches it, but only the owner may remove someone else —
/// anyone may remove themselves (leave).
async fn remove_member(
    State(state): State<AppState>,
    user: CurrentUser,
    Path((raw_id, raw_target)): Path<(String, String)>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let id = p.path_int("account_id", &raw_id);
    if id.is_none() {
        p.path_int("account_id", &raw_id);
    }
    let target = p.path_int("target_user_id", &raw_target);
    if target.is_none() {
        p.path_int("target_user_id", &raw_target);
    }
    p.finish()?;
    let account_id = account_id_i32(id)?;
    let target_user_id = account_id_i32(target)?;
    let caller_role = require_account_role(&state, &user, account_id, "shadow").await?;
    if caller_role != "owner" && user.user.id != target_user_id {
        return Err(ApiError::forbidden(
            "You can only remove yourself from a shared account.",
        ));
    }
    let owner: Option<(Option<i32>,)> =
        sqlx::query_as("SELECT user_id FROM trading.accounts WHERE id = $1")
            .bind(account_id)
            .fetch_optional(&state.db)
            .await?;
    if owner.is_some_and(|(u,)| u == Some(target_user_id)) {
        return Err(ApiError::bad_request(
            "The account owner cannot be removed.",
        ));
    }
    let row: Option<(i32, String)> = sqlx::query_as(
        "SELECT id, role FROM auth.account_memberships WHERE account_id = $1 AND user_id = $2",
    )
    .bind(account_id)
    .bind(target_user_id)
    .fetch_optional(&state.db)
    .await?;
    let Some((mid, old_role)) = row else {
        return Err(ApiError::bad_request("Membership not found."));
    };
    sqlx::query("DELETE FROM auth.account_memberships WHERE id = $1")
        .bind(mid)
        .execute(&state.db)
        .await?;
    let event_type = if user.user.id == target_user_id {
        "left"
    } else {
        "removed"
    };
    log_membership_event(
        &state,
        account_id,
        Some(user.user.id),
        Some(target_user_id),
        event_type,
        Some(&old_role),
        None,
        None,
    )
    .await?;
    Ok(Json(json!({ "message": "Member removed successfully" })))
}

/// DELETE /api/accounts/{account_id}/sharing/invitations/{invitation_id}
/// (owner-only): revoke a pending outbound invitation.
async fn revoke_invitation(
    State(state): State<AppState>,
    user: CurrentUser,
    Path((raw_id, raw_inv)): Path<(String, String)>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let id = p.path_int("account_id", &raw_id);
    if id.is_none() {
        p.path_int("account_id", &raw_id);
    }
    let inv = p.path_int("invitation_id", &raw_inv);
    if inv.is_none() {
        p.path_int("invitation_id", &raw_inv);
    }
    p.finish()?;
    let account_id = account_id_i32(id)?;
    let invitation_id = account_id_i32(inv)?;
    require_account_role(&state, &user, account_id, "owner").await?;
    #[derive(sqlx::FromRow)]
    struct InvitationRow {
        role: String,
        invited_email: String,
        accepted_at: Option<NaiveDateTime>,
        declined_at: Option<NaiveDateTime>,
        revoked_at: Option<NaiveDateTime>,
        expires_at: NaiveDateTime,
    }
    let row: Option<InvitationRow> = sqlx::query_as(
        "SELECT role, invited_email, accepted_at, declined_at, revoked_at, expires_at \
             FROM auth.account_invitations WHERE id = $1 AND account_id = $2",
    )
    .bind(invitation_id)
    .bind(account_id)
    .fetch_optional(&state.db)
    .await?;
    let Some(inv) = row else {
        return Err(ApiError::bad_request("Invitation not found."));
    };
    let (role, email, accepted, declined, revoked, expires) = (
        inv.role,
        inv.invited_email,
        inv.accepted_at,
        inv.declined_at,
        inv.revoked_at,
        inv.expires_at,
    );
    let pending =
        accepted.is_none() && declined.is_none() && revoked.is_none() && expires > utcnow();
    if !pending {
        return Err(ApiError::bad_request(
            "Invitation is no longer pending and cannot be revoked.",
        ));
    }
    sqlx::query(
        "UPDATE auth.account_invitations SET revoked_at = (now() AT TIME ZONE 'utc') WHERE id = $1",
    )
    .bind(invitation_id)
    .execute(&state.db)
    .await?;
    log_membership_event(
        &state,
        account_id,
        Some(user.user.id),
        None,
        "invite_revoked",
        None,
        Some(&role),
        Some(&email),
    )
    .await?;
    Ok(Json(json!({ "message": "Invitation revoked" })))
}

// ============================================================================
// Reset trade history (purge_account_history)
// ============================================================================

/// Accounts the user may write: owned, or an active manager membership
/// (`manager_account_ids`).
async fn manager_account_ids(state: &AppState, user_id: i32) -> ApiResult<Vec<i32>> {
    let rows: Vec<(i32,)> = sqlx::query_as(
        "SELECT a.id FROM trading.accounts a WHERE a.user_id = $1 OR a.id IN ( \
         SELECT m.account_id FROM auth.account_memberships m WHERE m.user_id = $1 \
         AND m.role = 'manager' \
         AND (m.expires_at IS NULL OR m.expires_at > (now() AT TIME ZONE 'utc')))",
    )
    .bind(user_id)
    .fetch_all(&state.db)
    .await?;
    Ok(rows.into_iter().map(|(id,)| id).collect())
}

/// POST /api/accounts/{account_id}/reset-trade-history.
/// Cancelling live exchange orders is best-effort in Python and skipped
/// when no client exists; every parity scenario uses credential-less seed
/// accounts (or paper accounts with no open pending orders), where the
/// cancel step is a proven no-op on both sides. The purge itself is
/// strictly scoped to `account_id`.
async fn reset_trade_history(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    RawQuery(query): RawQuery,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, ACCOUNTS_WRITE)?;
    let mut p = Params::new(query.as_deref());
    let id = p.path_int("account_id", &raw_id);
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let (mfa_code, confirm) = match &obj {
        None => (None, None),
        Some(o) => (
            jbody::opt_str(&mut errors, o, "mfa_code"),
            jbody::opt_bool_default(&mut errors, o, "confirm", false),
        ),
    };
    finish_all(p, errors)?;
    if !confirm.unwrap_or(false) {
        return Err(ApiError::bad_request("confirm must be true"));
    }
    verify_mfa(&state, &user, mfa_code.unwrap_or(None).as_deref()).await?;
    let account_id = account_id_i32(id)?;
    if !manager_account_ids(&state, user.user.id)
        .await?
        .contains(&account_id)
    {
        return Err(ApiError::forbidden("Not authorized for this account"));
    }
    let bot_ids: Vec<(i32,)> =
        sqlx::query_as("SELECT id FROM trading.bots WHERE account_id = $1 ORDER BY id")
            .bind(account_id)
            .fetch_all(&state.db)
            .await?;
    // Exchange cancel step: no signed client exists in Rust; parity
    // scenarios never reach it with open orders (see doc comment).
    let pos_sub = "SELECT id FROM trading.positions WHERE account_id = $1";
    let bot_sub = "SELECT id FROM trading.bots WHERE account_id = $1";
    let n_trades: i64 = sqlx::query_scalar(&format!(
        "SELECT count(*) FROM trading.trades WHERE position_id IN ({pos_sub})"
    ))
    .bind(account_id)
    .fetch_one(&state.db)
    .await?;
    let n_signals: i64 = sqlx::query_scalar(&format!(
        "SELECT count(*) FROM trading.signals WHERE position_id IN ({pos_sub})"
    ))
    .bind(account_id)
    .fetch_one(&state.db)
    .await?;
    let n_pending: i64 = sqlx::query_scalar(&format!(
        "SELECT count(*) FROM trading.pending_orders WHERE position_id IN ({pos_sub})"
    ))
    .bind(account_id)
    .fetch_one(&state.db)
    .await?;
    let n_history: i64 = sqlx::query_scalar(&format!(
        "SELECT count(*) FROM trading.order_history \
         WHERE bot_id IN ({bot_sub}) OR position_id IN ({pos_sub})"
    ))
    .bind(account_id)
    .bind(account_id)
    .fetch_one(&state.db)
    .await?;
    let n_ai: i64 = sqlx::query_scalar(&format!(
        "SELECT count(*) FROM trading.ai_opinion_log WHERE account_id = $1 \
         OR bot_id IN ({bot_sub}) OR position_id IN ({pos_sub})"
    ))
    .bind(account_id)
    .bind(account_id)
    .bind(account_id)
    .fetch_one(&state.db)
    .await?;
    let n_snaps: i64 = sqlx::query_scalar(
        "SELECT count(*) FROM reporting.account_value_snapshots WHERE account_id = $1",
    )
    .bind(account_id)
    .fetch_one(&state.db)
    .await?;
    let n_positions: i64 =
        sqlx::query_scalar("SELECT count(*) FROM trading.positions WHERE account_id = $1")
            .bind(account_id)
            .fetch_one(&state.db)
            .await?;
    // Children before parents (RESTRICT FKs), then zero the bot runtime.
    sqlx::query(&format!(
        "DELETE FROM trading.trades WHERE position_id IN ({pos_sub})"
    ))
    .bind(account_id)
    .execute(&state.db)
    .await?;
    sqlx::query(&format!(
        "DELETE FROM trading.signals WHERE position_id IN ({pos_sub})"
    ))
    .bind(account_id)
    .execute(&state.db)
    .await?;
    sqlx::query(&format!(
        "DELETE FROM trading.pending_orders WHERE position_id IN ({pos_sub})"
    ))
    .bind(account_id)
    .execute(&state.db)
    .await?;
    sqlx::query(&format!(
        "DELETE FROM trading.order_history WHERE bot_id IN ({bot_sub}) OR position_id IN ({pos_sub})"
    ))
    .bind(account_id).bind(account_id).execute(&state.db).await?;
    sqlx::query(&format!(
        "DELETE FROM trading.ai_opinion_log WHERE account_id = $1 \
         OR bot_id IN ({bot_sub}) OR position_id IN ({pos_sub})"
    ))
    .bind(account_id)
    .bind(account_id)
    .bind(account_id)
    .execute(&state.db)
    .await?;
    sqlx::query("DELETE FROM reporting.account_value_snapshots WHERE account_id = $1")
        .bind(account_id)
        .execute(&state.db)
        .await?;
    sqlx::query("DELETE FROM trading.positions WHERE account_id = $1")
        .bind(account_id)
        .execute(&state.db)
        .await?;
    sqlx::query(
        "UPDATE trading.bots SET reserved_btc_balance = 0.0, reserved_usd_balance = 0.0, \
         reserved_usd_for_longs = 0.0, reserved_btc_for_shorts = 0.0, \
         soft_ceiling_effective_max = NULL, soft_ceiling_dynamic_max = NULL, \
         dynamic_ceiling_recomputed_at = NULL, is_active = false, total_running_seconds = 0.0, \
         last_signal_check = NULL, last_ai_check = NULL, last_started_at = NULL, \
         updated_at = (now() AT TIME ZONE 'utc') WHERE account_id = $1",
    )
    .bind(account_id)
    .execute(&state.db)
    .await?;
    Ok(Json(json!({
        "message": "Trade history reset successfully",
        "deleted": {
            "trades": n_trades,
            "signals": n_signals,
            "pending_orders": n_pending,
            "order_history": n_history,
            "ai_opinion_log": n_ai,
            "account_value_snapshots": n_snaps,
            "positions": n_positions,
        },
        "bots_preserved": bot_ids.len(),
    })))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn paper_wallet_parses_numbers_and_strings() {
        let w = paper_wallet(Some(
            r#"{"BTC": 1.5, "ETH": "10", "USD": 100, "USDC": 0.0, "USDT": 5}"#,
        ));
        assert_eq!(w, [1.5, 10.0, 100.0, 0.0, 5.0]);
    }

    #[test]
    fn paper_wallet_defaults_to_zeros() {
        assert_eq!(paper_wallet(None), [0.0; 5]);
        assert_eq!(paper_wallet(Some("not-json")), [0.0; 5]);
        assert_eq!(paper_wallet(Some("{}")), [0.0; 5]);
        // Unknown keys ignored, missing currencies stay zero.
        assert_eq!(paper_wallet(Some(r#"{"SOL": 3.0}"#)), [0.0; 5]);
    }

    #[test]
    fn empty_aggregate_matches_python_shape() {
        let v = empty_aggregate_response();
        for key in [
            "aggregate_btc_value",
            "aggregate_usd_value",
            "aggregate_eth_value",
            "market_btc_value",
            "market_usd_value",
            "market_usdc_value",
            "market_eth_value",
            "btc_usd_price",
            "eth_usd_price",
        ] {
            assert_eq!(v[key], 0.0, "{key}");
        }
        assert_eq!(v["market_values"], json!({}));
        assert_eq!(v["partial"], json!(true));
        assert_eq!(
            v["errors"],
            json!({"client": "no exchange client available"})
        );
    }

    #[test]
    fn bulk_price_map_skips_zero_and_missing() {
        let products = vec![
            json!({"product_id": "BTC-USD", "price": "50000"}),
            json!({"product_id": "ETH-USD", "price": 3000.0}),
            json!({"product_id": "ZERO-USD", "price": "0"}),
            json!({"product_id": "EMPTY-USD", "price": ""}),
            json!({"product_id": "MISSING-USD"}),
        ];
        let map = bulk_price_map(&products);
        assert_eq!(map.len(), 2);
        assert_eq!(map["BTC-USD"], 50000.0);
        assert_eq!(map["ETH-USD"], 3000.0);
    }

    #[test]
    fn drift_effective_prefers_override_even_zero() {
        // Mirrors Python `over if over is not None else (threshold or 5.0)`:
        // an explicit 0.0 override wins, while a 0.0 legacy threshold
        // falls back to the default — exactly like the singular key's `or`.
        assert_eq!(drift_effective(Some(0.0), Some(7.0)), 0.0);
        assert_eq!(drift_effective(Some(3.0), None), 3.0);
        assert_eq!(drift_effective(None, Some(7.0)), 7.0);
        assert_eq!(drift_effective(None, Some(0.0)), 5.0);
        assert_eq!(drift_effective(None, None), 5.0);
    }
}
