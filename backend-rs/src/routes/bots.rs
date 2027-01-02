//! Port of app/bot_routers/ (bot CRUD, control, logs, stats, validation, rebalancer).
//!
//! Differential-parity notes (see parity/test_bots_detail.py):
//! - Bots are created stopped and start/stop only flip flags; the monitor loop
//!   that would trade on them does not run in this port.
//! - This port has no exchange client, so every exchange-backed value degrades
//!   exactly like Python with no usable client: the list returns the
//!   counts-only shape without one (paper accounts construct offline, so the
//!   full path runs there with DB-priced budgets), stats use the budget
//!   fallback, sell-all and the bidirectional reservation path report "No
//!   exchange client", and validate-config / get-worst-case-minimum report
//!   "No active exchange or paper trading account" (or the offline paper
//!   degraded result). Position prices are never fetched live; the spent
//!   fallback matches Python whenever its price lookups fail.
//! - `rebalancer_gated` / `rebalancer_bot_overweight` are in-memory monitor
//!   state in Python; this port always reports false.
//! - Strategy constructor defaults, declared parameter bounds, and risk-preset
//!   defaults are probed from the Python registry and bundled in
//!   bot_strategy_data.json so stored configs match Python key-for-key.
//!   The backend remains authoritative for live financial math.

use std::collections::{BTreeSet, HashMap, HashSet};

use axum::body::Bytes;
use axum::extract::{Path, RawQuery, State};
use axum::response::{IntoResponse, Response};
use axum::routing::{get, post};
use axum::{Json, Router};
use base64::Engine as _;
use chrono::NaiveDateTime;
use rust_decimal::Decimal;
use serde_json::{Map, Value, json};

use crate::AppState;
use crate::access::{accessible_account_ids, exchange_client_exists, manager_account_ids};
use crate::auth::{CurrentUser, require_permission};
use crate::bot_telemetry;
use crate::error::{ApiError, ApiResult};
use crate::jbody::{self, Errors};
use crate::params::Params;
use crate::pyfmt::{no_neg_zero, py_repr_float, py_repr_num, py_str, py_truthy};
use crate::pytime::{isoformat, opt_iso, utcnow};
use crate::soft_block;

mod link_metadata;
mod link_to_account;
mod sync_preview;
mod sync_to_linked;
mod unlink;

use link_metadata::{add_bot_link_metadata, load_bot_links};

pub const BOTS_WRITE: &str = "bots:write";
pub const BOTS_DELETE: &str = "bots:delete";

const VALID_CATEGORIES: [&str; 6] = [
    "APPROVED",
    "BORDERLINE",
    "QUESTIONABLE",
    "MEME",
    "BLACKLISTED",
    "DELIST_RISK",
];
const ADAPTIVE_INTENSITIES: [&str; 3] = ["light", "medium", "heavy"];

/// Strategy ids in app/strategies (StrategyRegistry._strategies).
const KNOWN_STRATEGIES: [&str; 8] = [
    "ai_team",
    "dsl_trading",
    "grid_trading",
    "indicator_based",
    "market_making",
    "spatial_arbitrage",
    "statistical_arbitrage",
    "triangular_arbitrage",
];

pub fn router() -> Router<AppState> {
    Router::new()
        .route("/api/bots/", get(list_bots).post(create_bot))
        .route(
            "/api/bots/get-worst-case-minimum",
            post(get_worst_case_minimum),
        )
        .route(
            "/api/bots/rebalancer",
            get(get_rebalancer_state).put(save_rebalancer),
        )
        .route("/api/bots/rebalancer/ledger", get(get_deal_exchange_ledger))
        .route("/api/bots/validate-config", post(validate_bot_config))
        .route(
            "/api/bots/{bot_id}",
            get(get_bot).put(update_bot).delete(delete_bot),
        )
        .route(
            "/api/bots/{bot_id}/cancel-all-positions",
            post(cancel_all_positions),
        )
        .route("/api/bots/{bot_id}/clone", post(clone_bot))
        .route(
            "/api/bots/{bot_id}/copy-to-account",
            post(copy_bot_to_account),
        )
        .route(
            "/api/bots/{bot_id}/decision-logs",
            get(get_unified_decision_logs),
        )
        .route("/api/bots/{bot_id}/force-run", post(force_run_bot))
        .route("/api/bots/{bot_id}/indicator-logs", get(get_indicator_logs))
        .route(
            "/api/bots/{bot_id}/indicator-logs/scan-telemetry",
            get(get_indicator_scan_telemetry),
        )
        .route(
            "/api/bots/{bot_id}/indicator-logs/summary",
            get(get_indicator_logs_summary),
        )
        .route(
            "/api/bots/{bot_id}/link-to-account",
            post(link_to_account::link_bot_to_account),
        )
        .route(
            "/api/bots/{bot_id}/logs",
            get(ai_bot_logs).post(create_ai_bot_log),
        )
        .route(
            "/api/bots/{bot_id}/scanner-logs",
            get(get_scanner_logs)
                .post(create_scanner_log)
                .delete(clear_scanner_logs),
        )
        .route(
            "/api/bots/{bot_id}/sell-all-positions",
            post(sell_all_positions),
        )
        .route("/api/bots/{bot_id}/start", post(start_bot))
        .route("/api/bots/{bot_id}/stats", get(get_bot_stats))
        .route(
            "/api/bots/{bot_id}/sync-preview",
            get(sync_preview::bot_sync_preview),
        )
        .route("/api/bots/{bot_id}/stop", post(stop_bot))
        .route(
            "/api/bots/{bot_id}/sync-to-linked",
            post(sync_to_linked::sync_bot_to_linked),
        )
        .route("/api/bots/{bot_id}/unlink", post(unlink::unlink_bot))
        .route(
            "/api/bots/{bot_id}/webhook-token",
            post(regenerate_webhook_token).delete(revoke_webhook_token),
        )
}

/// Probed Python registry data (constructor defaults, declared parameter
/// bounds, risk presets); see bot_strategy_data.json.
static STRATEGY_DATA: std::sync::LazyLock<Map<String, Value>> = std::sync::LazyLock::new(|| {
    match serde_json::from_str(include_str!("bot_strategy_data.json")) {
        Ok(Value::Object(m)) => m,
        _ => panic!("bundled bot strategy data corrupt"),
    }
});

fn strategy_defaults(strategy_type: &str) -> Option<Map<String, Value>> {
    STRATEGY_DATA
        .get("defaults")?
        .get(strategy_type)
        .and_then(|v| v.as_object().cloned())
}

fn strategy_parameters(strategy_type: &str) -> Option<Vec<Value>> {
    STRATEGY_DATA
        .get("parameters")?
        .get(strategy_type)?
        .as_array()
        .cloned()
}

fn risk_preset(name: &str) -> Option<Map<String, Value>> {
    STRATEGY_DATA
        .get("presets")?
        .get(name)
        .and_then(|v| v.as_object().cloned())
}

/// `secrets.token_urlsafe(32)`: 32 random bytes, urlsafe-base64, no padding.
fn new_webhook_token() -> String {
    let mut bytes = [0u8; 32];
    rand::fill(&mut bytes);
    base64::prelude::BASE64_URL_SAFE_NO_PAD.encode(bytes)
}

#[derive(sqlx::FromRow)]
struct AiBotLogRow {
    id: i32,
    bot_id: Option<i32>,
    timestamp: Option<NaiveDateTime>,
    thinking: Option<String>,
    decision: Option<String>,
    confidence: Option<f64>,
    current_price: Option<f64>,
    position_status: Option<String>,
    product_id: Option<String>,
    context: Option<Value>,
}

#[derive(sqlx::FromRow, Clone)]
struct BotRow {
    id: i32,
    user_id: Option<i32>,
    name: Option<String>,
    description: Option<String>,
    account_id: Option<i32>,
    exchange_type: Option<String>,
    market_type: Option<String>,
    strategy_type: Option<String>,
    strategy_config: Option<Value>,
    product_id: Option<String>,
    product_ids: Option<Value>,
    split_budget_across_pairs: Option<bool>,
    is_active: Option<bool>,
    check_interval_seconds: Option<i32>,
    reserved_btc_balance: Option<f64>,
    reserved_usd_balance: Option<f64>,
    budget_percentage: Option<f64>,
    created_at: Option<NaiveDateTime>,
    updated_at: Option<NaiveDateTime>,
    last_signal_check: Option<NaiveDateTime>,
    bot_rebalancer_enabled: Option<bool>,
    bot_rebalancer_target_pct: Option<f64>,
    reserved_usd_for_longs: Option<f64>,
    reserved_btc_for_shorts: Option<f64>,
    soft_ceiling_effective_max: Option<i32>,
    soft_ceiling_dynamic_max: Option<i32>,
    webhook_token: Option<String>,
    total_running_seconds: Option<f64>,
    last_started_at: Option<NaiveDateTime>,
    link_group_id: Option<String>,
}

const BOT_COLUMNS: &str = "id, user_id, name, description, account_id, exchange_type, \
     market_type, strategy_type, strategy_config, product_id, product_ids, \
     split_budget_across_pairs, is_active, check_interval_seconds, reserved_btc_balance, \
     reserved_usd_balance, budget_percentage, created_at, updated_at, last_signal_check, \
     bot_rebalancer_enabled, bot_rebalancer_target_pct, reserved_usd_for_longs, \
     reserved_btc_for_shorts, soft_ceiling_effective_max, soft_ceiling_dynamic_max, webhook_token, \
     total_running_seconds, last_started_at, link_group_id";

/// Integer ids bind to int4 columns: out-of-range values make asyncpg raise,
/// surfacing as Python's unhandled 500 — mirror that instead of 404.
fn id_i32(raw: i64) -> ApiResult<i32> {
    i32::try_from(raw).map_err(|_| ApiError::internal("integer out of range"))
}

/// Bot readable by the user: owns it, or can access its account.
async fn readable_bot_exists(state: &AppState, user_id: i32, bot_id: i64) -> ApiResult<bool> {
    let bot_id = id_i32(bot_id)?;
    let accounts = accessible_account_ids(&state.db, user_id).await?;
    let row: Option<(i32,)> = sqlx::query_as(
        "SELECT id FROM trading.bots WHERE id = $1 AND (user_id = $2 OR account_id = ANY($3))",
    )
    .bind(bot_id)
    .bind(user_id)
    .bind(&accounts)
    .fetch_optional(&state.db)
    .await?;
    Ok(row.is_some())
}

/// Full bot row when readable (`user owns OR account accessible`), else None
/// (callers map to 404, matching the Python `or_` filter).
async fn readable_bot(state: &AppState, user_id: i32, bot_id: i64) -> ApiResult<Option<BotRow>> {
    let bot_id = id_i32(bot_id)?;
    let accounts = accessible_account_ids(&state.db, user_id).await?;
    let row: Option<BotRow> = sqlx::query_as(&format!(
        "SELECT {BOT_COLUMNS} FROM trading.bots \
         WHERE id = $1 AND (user_id = $2 OR account_id = ANY($3))"
    ))
    .bind(bot_id)
    .bind(user_id)
    .bind(&accounts)
    .fetch_optional(&state.db)
    .await?;
    Ok(row)
}

/// Full bot row when writable (owner or manager of its account), else None.
/// Mirrors `bot_write_filter`.
async fn writable_bot(state: &AppState, user_id: i32, bot_id: i64) -> ApiResult<Option<BotRow>> {
    let bot_id = id_i32(bot_id)?;
    let accounts = manager_account_ids(&state.db, user_id).await?;
    let row: Option<BotRow> = sqlx::query_as(&format!(
        "SELECT {BOT_COLUMNS} FROM trading.bots \
         WHERE id = $1 AND (user_id = $2 OR account_id = ANY($3))"
    ))
    .bind(bot_id)
    .bind(user_id)
    .bind(&accounts)
    .fetch_optional(&state.db)
    .await?;
    Ok(row)
}

/// Junction-table pairs for a bot (may be empty).
async fn bot_junction_pairs(state: &AppState, bot_id: i32) -> ApiResult<Vec<String>> {
    let rows: Vec<(String,)> = sqlx::query_as(
        "SELECT product_id FROM trading.bot_products \
         WHERE bot_id = $1 AND NOT deselected ORDER BY product_id",
    )
    .bind(bot_id)
    .fetch_all(&state.db)
    .await?;
    Ok(rows
        .into_iter()
        .map(|(p,)| p)
        .filter(|p| !p.is_empty())
        .collect())
}

fn str_list(value: &Option<Value>) -> Vec<String> {
    match value {
        Some(Value::Array(items)) => items
            .iter()
            .filter_map(|v| v.as_str())
            .filter(|s| !s.is_empty())
            .map(str::to_string)
            .collect(),
        _ => Vec::new(),
    }
}

fn quote_of(pair: &str) -> Option<String> {
    pair.split('-').nth(1).map(|q| q.to_uppercase())
}

/// Quote via rsplit (used by `get_trading_pairs` junction matching).
fn rquote_of(pair: &str) -> Option<String> {
    pair.rsplit('-')
        .next()
        .map(|q| q.to_uppercase())
        .filter(|q| !q.is_empty())
}

/// `Bot.get_trading_pairs` (junction-aware; never invents a default).
fn trading_pairs(junction: &[String], row: &BotRow) -> Vec<String> {
    if !junction.is_empty() {
        // Junction rows arrive in product_id order (ORDER BY in the SQL);
        // Python reads heap order, which is undefined — the live smoke
        // compares product_ids unordered for this route.
        let mut configured = str_list(&row.product_ids);
        if configured.is_empty()
            && let Some(pid) = row.product_id.as_deref()
            && !pid.is_empty()
        {
            configured.push(pid.to_string());
        }
        let quotes: std::collections::HashSet<String> =
            configured.iter().filter_map(|p| rquote_of(p)).collect();
        if quotes.len() == 1 {
            let want = quotes.into_iter().next().expect("one quote");
            let matching: Vec<String> = junction
                .iter()
                .filter(|p| p.contains('-') && rquote_of(p).as_deref() == Some(&want))
                .cloned()
                .collect();
            if !matching.is_empty() {
                return matching;
            }
            return configured;
        }
        return junction.to_vec();
    }
    let configured = str_list(&row.product_ids);
    if !configured.is_empty() {
        return configured;
    }
    match row.product_id.as_deref().filter(|s| !s.is_empty()) {
        Some(pid) => vec![pid.to_string()],
        None => Vec::new(),
    }
}

/// `Bot.get_quote_currency` from already-resolved pairs.
fn quote_currency(pairs: &[String]) -> String {
    for pair in pairs {
        if pair.contains('-') {
            return pair.split('-').nth(1).unwrap_or("").to_uppercase();
        }
    }
    "BTC".to_string()
}

/// Serialize a bot the way `BotResponse` does. Any NULL in a non-nullable
/// column fails Python's `model_validate`, surfacing as the unhandled 500 —
/// mirror that instead of inventing defaults.
/// Enriched stats for `bot_response`: `None` renders the bare schema defaults
/// (detail, counts-only list, create/clone/copy — exactly like Python, which
/// only enriches the full client-backed list path).
#[allow(clippy::too_many_arguments)]
fn bot_response(
    row: &BotRow,
    junction: &[String],
    open_count: i64,
    total_count: i64,
    closed_count: i64,
    closed_today_count: i64,
    reveal_secret: bool,
    enrich: Option<(&StatsBlock, &BudgetOut)>,
) -> ApiResult<Value> {
    let (
        Some(name),
        Some(strategy_type),
        Some(Value::Object(strategy_config)),
        Some(market_type),
        Some(split),
        Some(reserved_btc),
        Some(reserved_usd),
        Some(budget_pct),
        Some(is_active),
        Some(created_at),
        Some(updated_at),
        Some(reb_enabled),
        Some(reb_target),
    ) = (
        row.name.clone(),
        row.strategy_type.clone(),
        row.strategy_config.clone(),
        row.market_type.clone(),
        row.split_budget_across_pairs,
        row.reserved_btc_balance,
        row.reserved_usd_balance,
        row.budget_percentage,
        row.is_active,
        row.created_at,
        row.updated_at,
        row.bot_rebalancer_enabled,
        row.bot_rebalancer_target_pct,
    )
    else {
        return Err(ApiError::internal("bot row failed BotResponse validation"));
    };
    let pairs = trading_pairs(junction, row);
    let quote = quote_currency(&pairs);
    let configured = row.webhook_token.is_some();
    Ok(json!({
        "id": row.id,
        "name": name,
        "description": row.description,
        "strategy_type": strategy_type,
        "strategy_config": strategy_config,
        "market_type": market_type,
        "product_id": row.product_id,
        "product_ids": row.product_ids.clone().unwrap_or(Value::Null),
        "split_budget_across_pairs": split,
        "reserved_btc_balance": reserved_btc,
        "reserved_usd_balance": reserved_usd,
        "budget_percentage": budget_pct,
        "is_active": is_active,
        "created_at": isoformat(&created_at),
        "updated_at": isoformat(&updated_at),
        "last_signal_check": opt_iso(&row.last_signal_check),
        "open_positions_count": open_count,
        "total_positions_count": total_count,
        "closed_positions_count": closed_count,
        "closed_today_count": closed_today_count,
        "trades_per_day": enrich.map_or(0.0, |(s, _)| s.trades_per_day),
        "total_pnl_usd": enrich.map_or(0.0, |(s, _)| s.total_pnl_usd),
        "total_pnl_btc": enrich.map_or(0.0, |(s, _)| s.total_pnl_btc),
        "total_pnl_percentage": enrich.map_or(0.0, |(s, _)| s.total_pnl_percentage),
        "avg_daily_pnl_usd": enrich.map_or(0.0, |(s, _)| s.avg_daily_pnl_usd),
        "avg_daily_pnl_btc": enrich.map_or(0.0, |(s, _)| s.avg_daily_pnl_btc),
        "insufficient_funds": enrich.is_some_and(|(_, b)| b.insufficient),
        "budget_utilization_percentage": enrich.map_or(0.0, |(_, b)| b.utilization),
        "budget_data_available": enrich.is_none_or(|(_, b)| b.available),
        "win_rate": enrich.map_or(0.0, |(s, _)| s.win_rate),
        "avg_daily_pnl_usd_active": enrich.map_or(0.0, |(s, _)| s.avg_daily_pnl_usd_active),
        "avg_daily_pnl_btc_active": enrich.map_or(0.0, |(s, _)| s.avg_daily_pnl_btc_active),
        "aggregate_running_days": enrich.map_or(0.0, |(s, _)| s.aggregate_running_days),
        "calendar_days": enrich.map_or(0.0, |(s, _)| s.calendar_days),
        "quote_currency": quote,
        "account_id": row.account_id,
        "exchange_type": row.exchange_type,
        "rebalancer_gated": false,
        "bot_rebalancer_enabled": reb_enabled,
        "bot_rebalancer_target_pct": reb_target,
        "rebalancer_bot_overweight": false,
        "soft_ceiling_effective_max": row.soft_ceiling_effective_max,
        "deal_exchange_net_slots": null,
        "effective_max_deals": null,
        "soft_ceiling_dynamic_max": row.soft_ceiling_dynamic_max,
        "webhook_token": if reveal_secret { row.webhook_token.clone().map(Value::String).unwrap_or(Value::Null) } else { Value::Null },
        "webhook_configured": configured,
        "check_interval_seconds": row.check_interval_seconds,
        "link_group_id": row.link_group_id,
        "linked_account_ids": [],
        "in_sync": null,
    }))
}

/// One full stats position row (`calculate_bot_pnl` / budget inputs).
#[derive(sqlx::FromRow)]
struct FullPosition {
    bot_id: Option<i32>,
    status: Option<String>,
    profit_usd: Option<f64>,
    profit_quote: Option<f64>,
    product_id: Option<String>,
    exit_reason: Option<String>,
    total_quote_spent: Option<f64>,
    closed_at: Option<NaiveDateTime>,
    btc_usd_price_at_close: Option<f64>,
    btc_usd_price_at_open: Option<f64>,
    total_base_acquired: Option<f64>,
}

const FULL_POSITION_COLUMNS: &str = "bot_id, status, profit_usd, profit_quote, product_id, \
     exit_reason, total_quote_spent, closed_at, btc_usd_price_at_close, btc_usd_price_at_open, \
     total_base_acquired";

/// `FALLBACK_BTC_USD_PRICE` (app.constants): BTC/USD used when a position
/// recorded no stored price.
const FALLBACK_BTC_USD_PRICE: f64 = 100_000.0;

/// Naive-datetime difference in seconds (Python `timedelta.total_seconds`).
fn secs_between(a: NaiveDateTime, b: NaiveDateTime) -> f64 {
    (a - b).num_microseconds().unwrap_or(0) as f64 / 1_000_000.0
}

/// Enriched stats block shared by the list/detail `BotResponse`
/// (`calculate_bot_pnl` + the `closed_today` count the list computes next to
/// it). Every float is neg-zero-normalized like Python's `sum()`-from-`0`.
struct StatsBlock {
    trades_per_day: f64,
    total_pnl_usd: f64,
    total_pnl_btc: f64,
    total_pnl_percentage: f64,
    avg_daily_pnl_usd: f64,
    avg_daily_pnl_btc: f64,
    avg_daily_pnl_usd_active: f64,
    avg_daily_pnl_btc_active: f64,
    win_rate: f64,
    aggregate_running_days: f64,
    calendar_days: f64,
    closed_today_count: i64,
}

/// `calculate_bot_pnl` (bot_stats_service.py), verbatim. `created_at` is
/// `None` only for rows `BotResponse` already rejects; Python raises its
/// unhandled 500 there too, so this errors the same way.
fn bot_stats_from_parts(
    bot: &BotRow,
    created_at: Option<NaiveDateTime>,
    positions: &[FullPosition],
    now: NaiveDateTime,
    timeframe: Option<&str>,
) -> ApiResult<StatsBlock> {
    let created_at =
        created_at.ok_or_else(|| ApiError::internal("bot row failed BotStats validation"))?;
    let timeframe_days: Option<i64> = match timeframe {
        Some("7d") => Some(7),
        Some("14d") => Some(14),
        Some("30d") => Some(30),
        Some("3m") => Some(90),
        Some("6m") => Some(180),
        Some("1y") => Some(365),
        _ => None,
    };
    let cutoff = timeframe_days.map(|d| now - chrono::Duration::days(d));
    let is_btc_pair = |pid: &Option<String>| pid.as_deref().is_some_and(|p| p.contains("-BTC"));
    // `resolve_btc_usd_price`: close, then open, then the fixed fallback.
    let resolve_btc = |pos: &FullPosition| {
        [pos.btc_usd_price_at_close, pos.btc_usd_price_at_open]
            .into_iter()
            .flatten()
            .find(|p| *p > 0.0)
            .unwrap_or(FALLBACK_BTC_USD_PRICE)
    };
    let closed: Vec<&FullPosition> = positions
        .iter()
        .filter(|p| p.status.as_deref() == Some("closed"))
        .collect();
    let mut total_pnl_usd = 0.0f64;
    let mut total_pnl_btc = 0.0f64;
    let mut recent_usd = 0.0f64;
    let mut recent_btc = 0.0f64;
    let mut winning = 0i64;
    let mut deployed = 0.0f64;
    for pos in &closed {
        let profit_usd = pos.profit_usd.unwrap_or(0.0);
        let btc_pair = is_btc_pair(&pos.product_id);
        let profit_btc = if btc_pair {
            pos.profit_quote.unwrap_or(0.0)
        } else {
            let px = resolve_btc(pos);
            if px > 0.0 { profit_usd / px } else { 0.0 }
        };
        total_pnl_usd += profit_usd;
        total_pnl_btc += profit_btc;
        let is_recent = match (cutoff, pos.closed_at) {
            (None, _) => true,
            (Some(cut), Some(at)) => at >= cut,
            (Some(_), None) => false,
        };
        if is_recent {
            recent_usd += profit_usd;
            recent_btc += profit_btc;
        }
        if pos.exit_reason.as_deref() != Some("manual") && pos.profit_usd.is_some_and(|p| p > 0.0) {
            winning += 1;
        }
        let spent = pos.total_quote_spent.unwrap_or(0.0);
        deployed += if btc_pair {
            spent * resolve_btc(pos)
        } else {
            spent
        };
    }
    // `max(1, ...)` keeps the int: recent/days below is a float either way.
    let days_recent = match timeframe_days {
        None => 1.0f64.max(secs_between(now, created_at) / 86400.0),
        Some(d) => d as f64,
    };
    let days_active = secs_between(now, created_at) / 86400.0;
    let trades_per_day = if days_active > 0.0 {
        closed.len() as f64 / days_active
    } else {
        0.0
    };
    let driven = closed
        .iter()
        .filter(|p| p.exit_reason.as_deref() != Some("manual"))
        .count();
    let win_rate = if driven == 0 {
        0.0
    } else {
        winning as f64 / driven as f64 * 100.0
    };
    let pnl_pct = if deployed > 0.0 {
        total_pnl_usd / deployed * 100.0
    } else {
        0.0
    };
    // Stored seconds plus the current session, when active.
    let mut running_secs = bot.total_running_seconds.unwrap_or(0.0);
    if bot.is_active.unwrap_or(false)
        && let Some(started) = bot.last_started_at
    {
        running_secs += secs_between(now, started);
    }
    let running_days = running_secs / 86400.0;
    let (avg_active_usd, avg_active_btc) = if running_days >= 0.01 {
        (recent_usd / running_days, recent_btc / running_days)
    } else {
        (recent_usd / days_recent, recent_btc / days_recent)
    };
    let today_start = now.date().and_hms_opt(0, 0, 0).expect("midnight exists");
    let closed_today = closed
        .iter()
        .filter(|p| p.closed_at.is_some_and(|c| c >= today_start))
        .count() as i64;
    Ok(StatsBlock {
        trades_per_day: no_neg_zero(trades_per_day),
        total_pnl_usd: no_neg_zero(total_pnl_usd),
        total_pnl_btc: no_neg_zero(total_pnl_btc),
        total_pnl_percentage: no_neg_zero(pnl_pct),
        avg_daily_pnl_usd: no_neg_zero(recent_usd / days_recent),
        avg_daily_pnl_btc: no_neg_zero(recent_btc / days_recent),
        avg_daily_pnl_usd_active: no_neg_zero(avg_active_usd),
        avg_daily_pnl_btc_active: no_neg_zero(avg_active_btc),
        win_rate: no_neg_zero(win_rate),
        aggregate_running_days: no_neg_zero(running_days),
        calendar_days: no_neg_zero(days_active),
        closed_today_count: closed_today,
    })
}

/// `calculate_budget_utilization` result.
struct BudgetOut {
    utilization: f64,
    insufficient: bool,
    available: bool,
}

fn budget_unavailable() -> BudgetOut {
    BudgetOut {
        utilization: 0.0,
        insufficient: false,
        available: false,
    }
}

/// `calculate_budget_utilization` (bot_stats_service.py), verbatim.
/// `prices` is the fetched price map (empty offline); `aggregate` is the
/// account's market budget for the bot's quote (`None` = unavailable, like
/// Python's early return). A truthy non-numeric `max_concurrent_deals`
/// raises `TypeError` in Python (caught into unavailable); a present but
/// non-object `strategy_config` raises `AttributeError` outside the guarded
/// block (the endpoint 500s) — mirrored here.
fn calculate_budget_utilization(
    bot: &BotRow,
    quote: &str,
    open_positions: &[&FullPosition],
    prices: &HashMap<String, f64>,
    aggregate: Option<f64>,
) -> ApiResult<BudgetOut> {
    let raw_deals = bot
        .strategy_config
        .as_ref()
        .map(|c| {
            c.as_object()
                .ok_or_else(|| ApiError::internal("bot row failed BotBudget validation"))
        })
        .transpose()?
        .and_then(|m| {
            ["max_concurrent_deals", "max_concurrent_positions"]
                .into_iter()
                .filter_map(|k| m.get(k))
                .find(|v| py_truthy(v))
        });
    // Raw-value semantics: only numbers/bools survive the comparisons below.
    let max_deals = match raw_deals {
        None => 1.0f64,
        Some(Value::Bool(b)) => f64::from(*b as u8),
        Some(Value::Number(n)) => n.as_f64().unwrap_or(f64::MAX),
        Some(_) => return Ok(budget_unavailable()),
    };
    let aggregate = match aggregate {
        Some(a) => a,
        None => return Ok(budget_unavailable()),
    };
    // `Bot.get_reserved_balance`: percentage slice, else the legacy balance
    // for the bot's quote. `None` on either path raises in Python.
    let reserved = match bot.budget_percentage {
        None => return Ok(budget_unavailable()),
        Some(pct) => {
            if pct > 0.0 {
                aggregate * (pct / 100.0)
            } else if quote == "USD" {
                bot.reserved_usd_balance
                    .ok_or_else(|| ApiError::internal("bot row failed BotBudget validation"))?
            } else {
                bot.reserved_btc_balance
                    .ok_or_else(|| ApiError::internal("bot row failed BotBudget validation"))?
            }
        }
    };
    let mut in_positions = 0.0f64;
    for pos in open_positions {
        // `prices.get(None)` misses exactly like Python, falling to spent.
        let pid = pos.product_id.as_deref().unwrap_or("");
        match prices.get(pid) {
            Some(px) => match pos.total_base_acquired {
                Some(base) => in_positions += base * px,
                None => return Ok(budget_unavailable()),
            },
            None => match pos.total_quote_spent {
                Some(spent) => in_positions += spent,
                None => return Ok(budget_unavailable()),
            },
        }
    }
    let utilization = if reserved > 0.0 {
        in_positions / reserved * 100.0
    } else {
        0.0
    };
    let insufficient = if (open_positions.len() as f64) < max_deals {
        (reserved - in_positions) < reserved / max_deals.max(1.0)
    } else {
        false
    };
    Ok(BudgetOut {
        utilization: no_neg_zero(utilization),
        insufficient,
        available: true,
    })
}

/// `validate_quote_currency`: one shared quote or a 400 listing the mix.
fn validate_quote_currency(pairs: &[String]) -> ApiResult<Option<String>> {
    if pairs.is_empty() {
        return Ok(None);
    }
    let mut quotes: Vec<String> = pairs.iter().filter_map(|p| quote_of(p)).collect();
    quotes.sort();
    quotes.dedup();
    if quotes.len() > 1 {
        return Err(ApiError::bad_request(format!(
            "All trading pairs must use the same quote currency. Found: {}. \
             Please use only BTC-based pairs OR only USD-based pairs, not a mix.",
            quotes.join(", ")
        )));
    }
    Ok(quotes.into_iter().next())
}

/// Merge risk-preset defaults under user values (`ai_risk_preset` only fills
/// missing keys; unknown presets are ignored like Python).
fn apply_risk_preset(config: Map<String, Value>) -> Map<String, Value> {
    let preset_name = config
        .get("ai_risk_preset")
        .and_then(|v| v.as_str())
        .unwrap_or("");
    if preset_name.is_empty() {
        return config;
    }
    match risk_preset(preset_name) {
        Some(defaults) => {
            let mut merged = defaults;
            for (k, v) in config {
                merged.insert(k, v);
            }
            merged
        }
        None => config,
    }
}

/// `StrategyRegistry.get_strategy` side effect: constructor defaults fill
/// missing keys (shallow `setdefault`), caller keys win.
fn with_strategy_defaults(strategy_type: &str, config: Map<String, Value>) -> Map<String, Value> {
    match strategy_defaults(strategy_type) {
        Some(defaults) => {
            let mut merged = defaults;
            for (k, v) in config {
                merged.insert(k, v);
            }
            merged
        }
        None => config,
    }
}

fn as_f64(v: &Value) -> Option<f64> {
    match v {
        Value::Number(n) => n.as_f64(),
        Value::Bool(b) => Some(f64::from(*b as u8)),
        _ => None,
    }
}

/// Mirror of `StrategyRegistry.get_strategy` outcomes for bot create/update:
/// unknown ids are rejected by the caller; among known strategies only the
/// grid constructor raises `ValueError` for JSON-typed configs. A `ValueError`
/// becomes 400 "Invalid strategy configuration"; any other failure is a 500
/// like Python's unhandled handler.
fn strategy_construct_valid(strategy_type: &str, config: &Map<String, Value>) -> ApiResult<()> {
    if strategy_type != "grid_trading" || config.is_empty() {
        return Ok(());
    }
    let fail_400 = || ApiError::bad_request("Invalid strategy configuration");
    let range_manual = match config.get("range_mode") {
        None => true,
        Some(Value::String(s)) => s == "manual",
        Some(_) => false,
    };
    if range_manual {
        let upper = config.get("upper_limit");
        let lower = config.get("lower_limit");
        match (upper, lower) {
            (Some(u), Some(l)) if !u.is_null() && !l.is_null() => {
                match (u, l) {
                    (Value::Number(_), Value::Number(_)) => {
                        let (fu, fl) =
                            (as_f64(u).unwrap_or(f64::NAN), as_f64(l).unwrap_or(f64::NAN));
                        if fu <= fl {
                            return Err(fail_400());
                        }
                    }
                    (Value::String(a), Value::String(b)) => {
                        if a <= b {
                            return Err(fail_400());
                        }
                    }
                    // Python compares same-type values and raises TypeError
                    // (500) on mixed/other types.
                    _ => return Err(ApiError::internal("non-comparable grid range")),
                }
            }
            _ => return Err(fail_400()),
        }
    }
    let num_levels = match config.get("num_grid_levels") {
        None => 20.0,
        Some(v) => match as_f64(v) {
            Some(f) => f,
            // Python: None and non-numeric comparisons raise TypeError (500).
            None => return Err(ApiError::internal("non-numeric grid levels")),
        },
    };
    if num_levels < 5.0 {
        return Err(fail_400());
    }
    let investment = match config.get("total_investment_quote") {
        None => 0.0,
        Some(v) => match as_f64(v) {
            Some(f) => f,
            None => return Err(ApiError::internal("non-numeric grid investment")),
        },
    };
    if investment <= 0.0 {
        return Err(fail_400());
    }
    Ok(())
}

fn check_strategy(strategy_type: &str, config: &Map<String, Value>) -> ApiResult<()> {
    if !KNOWN_STRATEGIES.contains(&strategy_type) {
        return Err(ApiError::bad_request(format!(
            "Unknown strategy: {strategy_type}"
        )));
    }
    strategy_construct_valid(strategy_type, config)
}

/// `validate_strategy_config_bounds`: declared-parameter range/type checks
/// plus the short/bidirectional take-profit and dynamic-allocation guards.
fn validate_config_bounds(strategy_type: &str, config: &Map<String, Value>) -> ApiResult<()> {
    if config.is_empty() {
        return Ok(());
    }
    if let Some(sv) = config.get("streaming_enabled")
        && !sv.is_boolean()
    {
        return Err(ApiError::bad_request(
            "streaming_enabled: expected a boolean",
        ));
    }
    // Unknown strategies are reported by the caller; the bounds check skips
    // them entirely (including the short/dynamic guards below).
    let params = match strategy_parameters(strategy_type) {
        Some(p) => p,
        None => return Ok(()),
    };
    {
        let mut problems: Vec<String> = Vec::new();
        for param in params {
            let name = param.get("name").and_then(Value::as_str).unwrap_or("");
            let value = match config.get(name) {
                None | Some(Value::Null) => continue,
                Some(v) => v,
            };
            let label = param
                .get("display_name")
                .and_then(Value::as_str)
                .filter(|s| !s.is_empty())
                .unwrap_or(name);
            let ptype = param.get("type").and_then(Value::as_str).unwrap_or("");
            if ptype == "float" || ptype == "int" {
                let num = match value {
                    Value::Bool(_) => None,
                    Value::Number(n) => n.as_f64(),
                    _ => None,
                };
                let Some(f) = num else {
                    problems.push(format!("{label}: expected a number"));
                    continue;
                };
                if !f.is_finite() {
                    problems.push(format!("{label}: must be a finite number"));
                    continue;
                }
                let min = param.get("min_value").filter(|v| !v.is_null());
                if let Some(m) = min
                    && let Some(mf) = m.as_f64()
                    && f < mf
                {
                    problems.push(format!(
                        "{label}: must be ≥ {} (got {})",
                        py_repr_num(m),
                        py_repr_num(value)
                    ));
                }
                let max = param.get("max_value").filter(|v| !v.is_null());
                if let Some(m) = max
                    && let Some(mf) = m.as_f64()
                    && f > mf
                {
                    problems.push(format!(
                        "{label}: must be ≤ {} (got {})",
                        py_repr_num(m),
                        py_repr_num(value)
                    ));
                }
            } else if ptype == "string" {
                let options: Vec<String> = param
                    .get("options")
                    .and_then(|v| v.as_array())
                    .map(|a| {
                        a.iter()
                            .filter_map(|o| o.as_str().map(str::to_string))
                            .collect()
                    })
                    .unwrap_or_default();
                if !options.is_empty() {
                    let ok = value
                        .as_str()
                        .is_some_and(|s| options.iter().any(|o| o == s));
                    if !ok {
                        problems.push(format!(
                            "{label}: must be one of {}",
                            jbody::py_str_list_repr(&options)
                        ));
                    }
                }
            }
        }
        if !problems.is_empty() {
            return Err(ApiError::bad_request(format!(
                "Invalid strategy configuration: {}",
                problems.join("; ")
            )));
        }
    }
    let enable_bi = config.get("enable_bidirectional").is_some_and(py_truthy);
    let direction = config
        .get("direction")
        .filter(|v| py_truthy(v))
        .or_else(|| config.get("trade_direction").filter(|v| py_truthy(v)));
    let direction_str = match direction {
        None => String::new(),
        Some(Value::String(s)) => s.to_lowercase(),
        // Python calls `.lower()` on a truthy non-string and raises
        // AttributeError (500).
        Some(_) => return Err(ApiError::internal("non-string direction")),
    };
    let is_shortish = enable_bi || direction_str == "short" || direction_str == "sell";
    let tp_type = match config.get("take_profit_order_type") {
        None | Some(Value::Null) => String::new(),
        Some(Value::String(s)) => s.to_lowercase(),
        Some(_) => return Err(ApiError::internal("non-string take-profit type")),
    };
    if is_shortish && (tp_type == "limit" || tp_type == "post_only_limit") {
        return Err(ApiError::bad_request(
            "Short/bidirectional bots do not support limit or post-only take-profit closes yet; \
             use market take_profit_order_type or disable bidirectional/short mode.",
        ));
    }
    if config
        .get("enable_dynamic_allocation")
        .is_some_and(py_truthy)
    {
        return Err(ApiError::bad_request(
            "enable_dynamic_allocation is not implemented yet; remove it from strategy_config \
             or set it to false.",
        ));
    }
    Ok(())
}

/// Per-bot `allowed_categories` guard against typos that silently block trading.
fn check_allowed_categories(config: &Map<String, Value>) -> ApiResult<()> {
    let allowed = match config.get("allowed_categories") {
        None | Some(Value::Null) => return Ok(()),
        Some(Value::Array(items)) if items.is_empty() => return Ok(()),
        Some(v) => v,
    };
    let mut invalid: Vec<String> = Vec::new();
    match allowed {
        Value::Array(items) => {
            for item in items {
                match item.as_str() {
                    Some(s) if VALID_CATEGORIES.contains(&s.to_uppercase().as_str()) => {}
                    Some(s) => invalid.push(s.to_string()),
                    // Python calls `.upper()` on the item and raises
                    // AttributeError (500) for non-strings.
                    None => return Err(ApiError::internal("non-string category")),
                }
            }
        }
        Value::String(s) => {
            for ch in s.chars() {
                let upper = ch.to_uppercase().to_string();
                if !VALID_CATEGORIES.contains(&upper.as_str()) {
                    invalid.push(ch.to_string());
                }
            }
        }
        _ => return Err(ApiError::internal("non-list categories")),
    }
    if !invalid.is_empty() {
        return Err(ApiError::bad_request(format!(
            "Invalid allowed_categories: {}. Valid: {}",
            jbody::py_str_list_repr(&invalid),
            jbody::py_str_list_repr(&VALID_CATEGORIES)
        )));
    }
    Ok(())
}

/// Auto-correct `market_focus` for AI autonomous bots (quote-currency match).
fn auto_correct_market_focus(strategy_type: &str, config: &mut Map<String, Value>) {
    if strategy_type != "ai_autonomous" {
        return;
    }
    let quote = match config.get("quote_currency").and_then(|v| v.as_str()) {
        Some(q) if !q.is_empty() => q.to_string(),
        _ => return,
    };
    if let Some(Value::String(focus)) = config.get("market_focus")
        && focus != &quote
    {
        config.insert("quote_currency".to_string(), Value::String(quote.clone()));
        config.insert("market_focus".to_string(), Value::String(quote));
    }
}

/// Raw query pairs (last value wins), like the sibling list routes.
fn raw_query_map(raw: Option<&str>) -> HashMap<String, String> {
    let mut map = HashMap::new();
    if let Some(q) = raw {
        for (k, v) in crate::params::form_urlencoded_pairs(q) {
            map.insert(k, v);
        }
    }
    map
}

/// GET /api/bots/{bot_id}/logs (bot_ai_logs_router.get_ai_bot_logs)
async fn ai_bot_logs(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    let limit = p.query_int("limit", 50, Some(1), Some(1000));
    let offset = p.query_int("offset", 0, Some(0), None);
    let product_id = p.query_opt_str("product_id");
    let position_id = p.query_opt_int("position_id");
    let since = p.query_opt_datetime("since");
    p.finish()?;
    let bot_id = bot_id.expect("validated");

    if !readable_bot_exists(&state, user.user.id, bot_id).await? {
        return Err(ApiError::not_found("Bot not found"));
    }

    let mut sql = String::from(
        "SELECT id, bot_id, timestamp, thinking, decision, confidence, current_price, \
         position_status, product_id, context FROM system.ai_bot_logs WHERE bot_id = $1",
    );
    let mut n = 1;
    let product_id = product_id.filter(|s| !s.is_empty());
    if product_id.is_some() {
        n += 1;
        sql.push_str(&format!(" AND product_id = ${n}"));
    }
    if position_id.is_some() {
        n += 1;
        sql.push_str(&format!(" AND position_id = ${n}"));
    }
    if since.is_some() {
        n += 1;
        sql.push_str(&format!(" AND timestamp >= ${n}"));
    }
    sql.push_str(&format!(
        " ORDER BY timestamp DESC LIMIT ${} OFFSET ${}",
        n + 1,
        n + 2
    ));

    let mut q = sqlx::query_as::<_, AiBotLogRow>(&sql).bind(bot_id as i32);
    if let Some(pid) = &product_id {
        q = q.bind(pid);
    }
    if let Some(pos) = position_id {
        q = q.bind(id_i32(pos)?);
    }
    if let Some(s) = since {
        q = q.bind(s);
    }
    let rows = q.bind(limit).bind(offset).fetch_all(&state.db).await?;

    Ok(Json(Value::Array(
        rows.into_iter()
            .map(|r| {
                json!({
                    "id": r.id,
                    "bot_id": r.bot_id,
                    "timestamp": opt_iso(&r.timestamp),
                    "thinking": r.thinking,
                    "decision": r.decision,
                    "confidence": r.confidence,
                    "current_price": r.current_price,
                    "position_status": r.position_status,
                    "product_id": r.product_id,
                    "context": r.context,
                })
            })
            .collect(),
    )))
}

/// GET /api/bots/ (list_bots): counts-only shape. Python enriches the rows
/// with live PnL/budget data when an exchange client exists; with no client
/// (the parity environment) it returns bare counts, which is what this port
/// serves. Live enrichment needs the network and is out of scope here.
/// Mirror of the list endpoint's client probe: the default keyed live-CEX
/// account (`get_coinbase_from_db`: first by default, then oldest, needing
/// both key fields) or any active paper account (`_get_paper_account`,
/// whose virtual client always constructs). Only the ordering/query shape
/// is mirrored — construction itself never fails offline.
async fn list_budget_client_available(db: &sqlx::PgPool, user_id: i32) -> ApiResult<bool> {
    let mut sql = "SELECT api_key_name, api_private_key FROM trading.accounts \
         WHERE type = 'cex' AND is_active IS TRUE AND is_paper_trading IS NOT TRUE"
        .to_string();
    if user_id != 0 {
        sql.push_str(" AND user_id = $1");
    }
    sql.push_str(" ORDER BY is_default DESC, created_at LIMIT 1");
    let mut q = sqlx::query_as::<_, (Option<String>, Option<String>)>(&sql);
    if user_id != 0 {
        q = q.bind(user_id);
    }
    let keyed = q.fetch_optional(db).await?;
    if keyed
        .is_some_and(|(k, p)| k.is_some_and(|s| !s.is_empty()) && p.is_some_and(|s| !s.is_empty()))
    {
        return Ok(true);
    }
    let paper: Option<(i32,)> = sqlx::query_as(
        "SELECT id FROM trading.accounts WHERE user_id = $1 \
         AND is_active IS TRUE AND is_paper_trading IS TRUE LIMIT 1",
    )
    .bind(user_id)
    .fetch_optional(db)
    .await?;
    Ok(paper.is_some())
}

/// Default virtual balances for never-initialized paper accounts.
fn default_paper_balances() -> Map<String, Value> {
    Map::from_iter(
        [
            ("BTC", 1.0),
            ("ETH", 10.0),
            ("USD", 100_000.0),
            ("USDC", 0.0),
            ("USDT", 0.0),
        ]
        .into_iter()
        .map(|(k, v)| (k.to_string(), Value::from(v))),
    )
}

/// `PaperTradingClient.calculate_market_budget` for a paper account: virtual
/// balances plus open positions in the quote's pairs, priced at the average
/// buy price. The live-price lookups (`bulk_prices_for_products`,
/// `get_current_price`) have no Rust counterpart, so this is the exact
/// offline shape — which is also what Python computes whenever those
/// lookups fail (the parity/hermetic case). Never `None`: mirrors the
/// always-float Python return.
async fn paper_market_budget(db: &sqlx::PgPool, account_id: i32, quote: &str) -> ApiResult<f64> {
    let row: Option<(Option<String>,)> =
        sqlx::query_as("SELECT paper_balances FROM trading.accounts WHERE id = $1")
            .bind(account_id)
            .fetch_optional(db)
            .await?;
    // `if account.paper_balances:` — missing/empty falls back to the default
    // balances; anything unparseable (or not an object) raises in Python too.
    let balances: Map<String, Value> = match row.and_then(|(b,)| b) {
        None => default_paper_balances(),
        Some(raw) if raw.is_empty() => default_paper_balances(),
        Some(raw) => serde_json::from_str::<Value>(&raw)
            .ok()
            .and_then(|v| v.as_object().cloned())
            .ok_or_else(|| ApiError::internal("paper account balances are invalid"))?,
    };
    let mut total = balances
        .get(quote)
        .map(|v| {
            // `dict.get(quote, 0.0)`; bools add as 0/1, anything else
            // non-numeric raises on `+=`.
            match v {
                Value::Bool(b) => Ok(f64::from(*b as u8)),
                Value::Number(n) => n
                    .as_f64()
                    .ok_or_else(|| ApiError::internal("paper account balances are invalid")),
                _ => Err(ApiError::internal("paper account balances are invalid")),
            }
        })
        .transpose()?
        .unwrap_or(0.0);
    let rows: Vec<(Option<f64>, Option<f64>)> = sqlx::query_as(
        "SELECT total_base_acquired, average_buy_price FROM trading.positions \
         WHERE account_id = $1 AND status = 'open' AND product_id LIKE $2",
    )
    .bind(account_id)
    .bind(format!("%-{quote}"))
    .fetch_all(db)
    .await?;
    for (base, avg) in rows {
        // `if pos.total_base_acquired` / `elif pos.average_buy_price`:
        // falsy amounts/prices contribute nothing.
        if base.is_some_and(|b| b != 0.0) && avg.is_some_and(|a| a != 0.0) {
            total += base.unwrap_or(0.0) * avg.unwrap_or(0.0);
        }
    }
    Ok(total)
}

async fn list_bots(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let active_only = p.query_bool("active_only", false);
    let projection_timeframe = p.query_opt_str("projection_timeframe");
    let account_id = p.query_opt_int("account_id");
    p.finish()?;
    let mut account_id_opt: Option<i32> = None;
    if let Some(n) = account_id {
        account_id_opt = Some(id_i32(n)?);
    }
    let account_id = account_id_opt;

    let accessible = accessible_account_ids(&state.db, user.user.id).await?;
    if let Some(aid) = account_id {
        let row: Option<(i32,)> = sqlx::query_as(
            "SELECT id FROM trading.accounts WHERE id = $1 AND (user_id = $2 OR id = ANY($3))",
        )
        .bind(aid)
        .bind(user.user.id)
        .bind(&accessible)
        .fetch_optional(&state.db)
        .await?;
        if row.is_none() {
            return Err(ApiError::not_found("Not found"));
        }
    }

    let mut sql = format!(
        "SELECT {BOT_COLUMNS} FROM trading.bots \
         WHERE (user_id = $1 OR account_id = ANY($2))"
    );
    if account_id.is_some() {
        sql.push_str(" AND account_id = $3");
    }
    if active_only {
        sql.push_str(" AND is_active");
    }
    sql.push_str(" ORDER BY created_at DESC");
    let mut q = sqlx::query_as::<_, BotRow>(&sql)
        .bind(user.user.id)
        .bind(&accessible);
    if let Some(aid) = account_id {
        q = q.bind(aid);
    }
    let bots = q.fetch_all(&state.db).await?;
    let links = load_bot_links(&state.db, &bots).await?;

    let bot_account_ids: Vec<i32> = {
        let mut ids: Vec<i32> = bots.iter().filter_map(|b| b.account_id).collect();
        ids.sort();
        ids.dedup();
        ids
    };
    let bot_ids: Vec<i32> = bots.iter().map(|b| b.id).collect();
    // No exchange client (nor paper fallback) means the counts-only shape:
    // bare `BotResponse` rows with position counts, exactly like Python.
    if !list_budget_client_available(&state.db, user.user.id).await? {
        let counts: Vec<(i32, i64, i64)> = if bot_ids.is_empty() || bot_account_ids.is_empty() {
            Vec::new()
        } else {
            sqlx::query_as(
                "SELECT bot_id, COUNT(*), COUNT(CASE WHEN status = 'open' THEN 1 END) \
                 FROM trading.positions WHERE bot_id = ANY($1) AND account_id = ANY($2) \
                 GROUP BY bot_id",
            )
            .bind(&bot_ids)
            .bind(&bot_account_ids)
            .fetch_all(&state.db)
            .await?
        };
        let counts_map: HashMap<i32, (i64, i64)> = counts
            .into_iter()
            .map(|(bid, total, open)| (bid, (open, total)))
            .collect();
        let mut out = Vec::with_capacity(bots.len());
        for bot in &bots {
            let (open, total) = counts_map.get(&bot.id).copied().unwrap_or((0, 0));
            let junction = bot_junction_pairs(&state, bot.id).await?;
            let response = bot_response(bot, &junction, open, total, 0, 0, false, None)?;
            out.push(add_bot_link_metadata(response, bot, &links));
        }
        return Ok(Json(Value::Array(out)));
    }
    // Full path: per-bot PnL/days math plus per-account budget aggregates.
    // Position prices are always unfetched here (no exchange client in the
    // shadow), matching Python's empty-map fallback whenever its price
    // lookups fail.
    let all_positions: Vec<FullPosition> = if bot_ids.is_empty() || bot_account_ids.is_empty() {
        Vec::new()
    } else {
        sqlx::query_as(&format!(
            "SELECT {FULL_POSITION_COLUMNS} FROM trading.positions \
             WHERE bot_id = ANY($1) AND account_id = ANY($2) ORDER BY id",
        ))
        .bind(&bot_ids)
        .bind(&bot_account_ids)
        .fetch_all(&state.db)
        .await?
    };
    let paper_flags: Vec<(i32, Option<bool>)> = if bot_account_ids.is_empty() {
        Vec::new()
    } else {
        sqlx::query_as("SELECT id, is_paper_trading FROM trading.accounts WHERE id = ANY($1)")
            .bind(&bot_account_ids)
            .fetch_all(&state.db)
            .await?
    };
    let is_paper: HashMap<i32, bool> = paper_flags
        .into_iter()
        .map(|(id, flag)| (id, flag.unwrap_or(false)))
        .collect();
    let prices: HashMap<String, f64> = HashMap::new();
    let mut aggregates: HashMap<(i32, String), Option<f64>> = HashMap::new();
    // Partition rows by bot (each row belongs to exactly one bot).
    let mut by_bot: HashMap<i32, Vec<FullPosition>> = HashMap::new();
    for pos in all_positions {
        if let Some(bid) = pos.bot_id {
            by_bot.entry(bid).or_default().push(pos);
        }
    }
    let now = utcnow();
    let timeframe = projection_timeframe.as_deref();
    let mut out = Vec::with_capacity(bots.len());
    for bot in &bots {
        let junction = bot_junction_pairs(&state, bot.id).await?;
        let pairs = trading_pairs(&junction, bot);
        let quote = quote_currency(&pairs);
        let mine = by_bot.remove(&bot.id).unwrap_or_default();
        let open: Vec<&FullPosition> = mine
            .iter()
            .filter(|p| p.status.as_deref() == Some("open"))
            .collect();
        let closed_count = mine
            .iter()
            .filter(|p| p.status.as_deref() == Some("closed"))
            .count() as i64;
        let stats = bot_stats_from_parts(bot, bot.created_at, &mine, now, timeframe)?;
        // Per-account market budgets, cached by (account, quote) exactly like
        // `build_account_budget_aggregates` (no-bleed partition). Non-paper
        // accounts have no fetchable client here, mirroring the offline
        // client-build failure.
        let aggregate = match bot.account_id {
            None => None,
            Some(aid) => match aggregates.get(&(aid, quote.clone())) {
                Some(cached) => *cached,
                None => {
                    let value = if is_paper.get(&aid).copied().unwrap_or(false) {
                        Some(paper_market_budget(&state.db, aid, &quote).await?)
                    } else {
                        None
                    };
                    aggregates.insert((aid, quote.clone()), value);
                    value
                }
            },
        };
        let budget = calculate_budget_utilization(bot, &quote, &open, &prices, aggregate)?;
        let response = bot_response(
            bot,
            &junction,
            open.len() as i64,
            mine.len() as i64,
            closed_count,
            stats.closed_today_count,
            false,
            Some((&stats, &budget)),
        )?;
        out.push(add_bot_link_metadata(response, bot, &links));
    }
    Ok(Json(Value::Array(out)))
}

/// GET /api/bots/{bot_id} (get_bot).
async fn get_bot(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(None);
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    p.finish()?;
    let bot_id = bot_id.expect("validated");
    let bot = readable_bot(&state, user.user.id, bot_id)
        .await?
        .ok_or_else(|| ApiError::not_found("Bot not found"))?;
    let counts: (i64, i64) = sqlx::query_as(
        "SELECT COUNT(*), COUNT(CASE WHEN status = 'open' THEN 1 END) \
         FROM trading.positions WHERE bot_id = $1",
    )
    .bind(bot.id)
    .fetch_one(&state.db)
    .await?;
    let junction = bot_junction_pairs(&state, bot.id).await?;
    let response = bot_response(&bot, &junction, counts.1, counts.0, 0, 0, false, None)?;
    let links = load_bot_links(&state.db, std::slice::from_ref(&bot)).await?;
    Ok(Json(add_bot_link_metadata(response, &bot, &links)))
}

/// Shared bidirectional-budget prefix: the long/short sum guard, then the
/// exchange gate. With no client Python raises "No exchange client for
/// account" (400); live reservation math needs the network.
async fn bidirectional_gate(
    state: &AppState,
    config: &Map<String, Value>,
    account_id: Option<i32>,
) -> ApiResult<(Option<f64>, Option<f64>)> {
    let long_pct = config
        .get("long_budget_percentage")
        .and_then(as_f64)
        .unwrap_or(50.0);
    let short_pct = config
        .get("short_budget_percentage")
        .and_then(as_f64)
        .unwrap_or(50.0);
    if ((long_pct + short_pct) - 100.0).abs() > 0.01 {
        return Err(ApiError::bad_request(format!(
            "Long and short budget percentages must sum to 100% (got {}% + {}% = {}%)",
            py_repr_float(long_pct),
            py_repr_float(short_pct),
            py_repr_float(long_pct + short_pct)
        )));
    }
    if !exchange_client_exists(&state.db, account_id).await? {
        return Err(ApiError::bad_request("No exchange client for account"));
    }
    // A resolvable client would do live aggregate math here; without the
    // network this port reports the same failure Python hits offline.
    Err(ApiError::bad_request(
        "Failed to calculate aggregate values",
    ))
}

/// POST /api/bots/ (create_bot) -> 201. Created bots are stopped.
async fn create_bot(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Response> {
    require_permission(&user, BOTS_WRITE)?;
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let (
        name,
        description,
        account_id,
        market_type,
        strategy_type,
        strategy_config,
        product_id,
        product_ids,
        split,
        reserved_btc,
        reserved_usd,
        budget_pct,
        webhook_enabled,
    ) = match &obj {
        None => (
            None, None, None, None, None, None, None, None, None, None, None, None, None,
        ),
        Some(o) => {
            let whole = o.clone();
            (
                jbody::req_str(&mut errors, o, &whole, "name"),
                jbody::opt_str(&mut errors, o, "description"),
                jbody::opt_int_present(&mut errors, o, "account_id", None, None),
                jbody::default_str(&mut errors, o, "market_type", "spot", None),
                jbody::req_str(&mut errors, o, &whole, "strategy_type"),
                jbody::req_dict(&mut errors, o, &whole, "strategy_config"),
                jbody::default_str(&mut errors, o, "product_id", "ETH-BTC", None),
                jbody::opt_list_of_str(&mut errors, o, "product_ids"),
                jbody::opt_bool_default(&mut errors, o, "split_budget_across_pairs", false),
                jbody::opt_float_default(
                    &mut errors,
                    o,
                    "reserved_btc_balance",
                    0.0,
                    Some(0.0),
                    None,
                ),
                jbody::opt_float_default(
                    &mut errors,
                    o,
                    "reserved_usd_balance",
                    0.0,
                    Some(0.0),
                    None,
                ),
                jbody::opt_float_default(&mut errors, o, "budget_percentage", 0.0, Some(0.0), None),
                jbody::opt_bool_default(&mut errors, o, "webhook_enabled", false),
            )
        }
    };
    errors.finish()?;
    let (
        name,
        description,
        account_id,
        market_type,
        strategy_type,
        strategy_config,
        product_id,
        product_ids,
        split,
        reserved_btc,
        reserved_usd,
        budget_pct,
        webhook_enabled,
    ) = (
        name.expect("validated"),
        description.expect("validated"),
        account_id.expect("validated"),
        market_type.expect("validated"),
        strategy_type.expect("validated"),
        strategy_config.expect("validated"),
        product_id.expect("validated"),
        product_ids.expect("validated"),
        split.expect("validated"),
        reserved_btc.expect("validated"),
        reserved_usd.expect("validated"),
        budget_pct.expect("validated"),
        webhook_enabled.expect("validated"),
    );
    check_strategy(&strategy_type, &strategy_config)?;

    let mut config = apply_risk_preset(strategy_config);
    let account_id = match account_id {
        None => None,
        Some(n) => Some(id_i32(n)?),
    };

    if let Some(aid) = account_id {
        let row: Option<(i32,)> = sqlx::query_as(
            "SELECT a.id FROM trading.accounts a WHERE a.id = $1 AND (a.user_id = $2 OR a.id IN ( \
               SELECT m.account_id FROM auth.account_memberships m WHERE m.user_id = $2 \
               AND m.role = 'manager' AND (m.expires_at IS NULL \
                 OR m.expires_at > (now() AT TIME ZONE 'utc'))))",
        )
        .bind(aid)
        .bind(user.user.id)
        .fetch_optional(&state.db)
        .await?;
        if row.is_none() {
            return Err(ApiError::forbidden(
                "Manager access required to create bots on this account",
            ));
        }
    }

    let dup: Option<(i32,)> =
        sqlx::query_as("SELECT id FROM trading.bots WHERE name = $1 AND user_id = $2")
            .bind(&name)
            .bind(user.user.id)
            .fetch_optional(&state.db)
            .await?;
    if dup.is_some() {
        return Err(ApiError::bad_request(format!(
            "Bot with name '{name}' already exists"
        )));
    }

    let mut pair_list: Vec<String> = product_ids.unwrap_or_default();
    if pair_list.is_empty() && !product_id.is_empty() {
        pair_list.push(product_id.clone());
    }
    let quote = validate_quote_currency(&pair_list)?;
    if let Some(q) = &quote {
        config.insert("quote_currency".to_string(), Value::String(q.clone()));
    }
    let merged = with_strategy_defaults(&strategy_type, config);
    check_strategy(&strategy_type, &merged)?;
    validate_config_bounds(&strategy_type, &merged)?;
    let mut merged = merged;
    let allowed = merged.get("allowed_categories").cloned();
    if allowed.as_ref().is_some_and(py_truthy) {
        check_allowed_categories(&merged)?;
    }
    auto_correct_market_focus(&strategy_type, &mut merged);

    let enable_bi = merged.get("enable_bidirectional").is_some_and(py_truthy);
    let (reserve_usd, reserve_btc) = if enable_bi {
        bidirectional_gate(&state, &merged, account_id).await?
    } else {
        (Some(0.0), Some(0.0))
    };

    let webhook_token: Option<String> = if webhook_enabled {
        Some(new_webhook_token())
    } else {
        None
    };
    let now = utcnow();
    // ORM column defaults (`exchange_type`, `check_interval_seconds`,
    // `total_running_seconds`, `seasonality_paused`, rebalancer flags) are
    // written explicitly: raw SQL gets no Python-side defaults.
    let row: BotRow = sqlx::query_as(&format!(
        "INSERT INTO trading.bots (name, description, account_id, market_type, strategy_type, \
         strategy_config, product_id, product_ids, split_budget_across_pairs, \
         reserved_btc_balance, reserved_usd_balance, budget_percentage, is_active, user_id, \
         webhook_token, reserved_usd_for_longs, reserved_btc_for_shorts, created_at, updated_at, \
         exchange_type, check_interval_seconds, total_running_seconds, seasonality_paused, \
         bot_rebalancer_enabled, bot_rebalancer_target_pct) \
         VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, FALSE, $13, $14, $15, $16, $17, \
         $18, 'cex', 300, 0.0, FALSE, FALSE, 0.0) RETURNING {BOT_COLUMNS}"
    ))
    .bind(&name)
    .bind(description.as_deref())
    .bind(account_id)
    .bind(if market_type.is_empty() { "spot".to_string() } else { market_type })
    .bind(&strategy_type)
    .bind(Value::Object(merged.clone()))
    .bind(&product_id)
    .bind(Value::Array(
        product_ids_value(&pair_list),
    ))
    .bind(split)
    .bind(reserved_btc)
    .bind(reserved_usd)
    .bind(budget_pct)
    .bind(user.user.id)
    .bind(webhook_token.clone())
    .bind(reserve_usd)
    .bind(reserve_btc)
    .bind(now)
    .bind(now)
    .fetch_one(&state.db)
    .await?;

    let mut junction: Vec<String> = Vec::new();
    for pid in &pair_list {
        if pid.is_empty() {
            continue;
        }
        sqlx::query(
            "INSERT INTO trading.bot_products (bot_id, product_id, created_at) VALUES ($1, $2, $3)",
        )
        .bind(row.id)
        .bind(pid)
        .bind(now)
        .execute(&state.db)
        .await?;
        junction.push(pid.clone());
    }

    Ok((
        axum::http::StatusCode::CREATED,
        Json(bot_response(&row, &junction, 0, 0, 0, 0, true, None)?),
    )
        .into_response())
}

/// product_ids column value: `product_ids or []` (never null on create).
fn product_ids_value(pair_list: &[String]) -> Vec<Value> {
    pair_list.iter().cloned().map(Value::String).collect()
}

/// PUT /api/bots/{bot_id} (update_bot).
async fn update_bot(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, BOTS_WRITE)?;
    let mut errors = Errors::default();
    let mut p = Params::new(None);
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    let obj = jbody::parse_object(&body, &mut errors);
    let (
        name,
        description,
        account_id_ignored,
        market_type,
        strategy_config,
        product_id,
        product_ids,
        split,
        reserved_btc,
        reserved_usd,
        budget_pct,
        reb_enabled,
        reb_target,
    ) = match &obj {
        None => (
            None, None, None, None, None, None, None, None, None, None, None, None, None,
        ),
        Some(o) => (
            jbody::opt_str(&mut errors, o, "name"),
            jbody::opt_str(&mut errors, o, "description"),
            // Accepted (and validated) for 422 parity; updates never move a
            // bot across accounts, matching Python which ignores the field.
            jbody::opt_int_present(&mut errors, o, "account_id", None, None),
            jbody::opt_str(&mut errors, o, "market_type"),
            jbody::opt_dict(&mut errors, o, "strategy_config"),
            jbody::opt_str(&mut errors, o, "product_id"),
            jbody::opt_list_of_str(&mut errors, o, "product_ids"),
            jbody::opt_bool_present(&mut errors, o, "split_budget_across_pairs"),
            jbody::opt_float_present(&mut errors, o, "reserved_btc_balance", Some(0.0), None),
            jbody::opt_float_present(&mut errors, o, "reserved_usd_balance", Some(0.0), None),
            jbody::opt_float_present(&mut errors, o, "budget_percentage", Some(0.0), None),
            jbody::opt_bool_present(&mut errors, o, "bot_rebalancer_enabled"),
            jbody::opt_float_present(&mut errors, o, "bot_rebalancer_target_pct", Some(0.0), None),
        ),
    };
    errors.finish()?;
    p.finish()?;
    let bot_id = bot_id.expect("validated");
    let (
        name,
        description,
        _,
        market_type,
        strategy_config,
        product_id,
        product_ids,
        split,
        reserved_btc,
        reserved_usd,
        budget_pct,
        reb_enabled,
        reb_target,
    ) = (
        name.expect("validated"),
        description.expect("validated"),
        account_id_ignored.expect("validated"),
        market_type.expect("validated"),
        strategy_config.expect("validated"),
        product_id.expect("validated"),
        product_ids.expect("validated"),
        split.expect("validated"),
        reserved_btc.expect("validated"),
        reserved_usd.expect("validated"),
        budget_pct.expect("validated"),
        reb_enabled.expect("validated"),
        reb_target.expect("validated"),
    );

    let bot = writable_bot(&state, user.user.id, bot_id)
        .await?
        .ok_or_else(|| ApiError::not_found("Bot not found"))?;

    let junction = bot_junction_pairs(&state, bot.id).await?;
    let original_pairs = trading_pairs(&junction, &bot);
    let original_quote = quote_currency(&original_pairs);

    if product_id.is_some()
        && product_ids.is_none()
        && str_list(&bot.product_ids).is_empty()
        && junction.len() > 1
    {
        let new_quote = product_id
            .as_deref()
            .filter(|s| s.contains('-'))
            .map(|s| s.rsplit('-').next().unwrap_or("").to_uppercase())
            .unwrap_or_default();
        if new_quote != original_quote {
            return Err(ApiError::bad_request(
                "Quote-currency changes for a multi-pair bot require the complete product_ids list",
            ));
        }
    }

    // Mutable working copy; persisted column-by-column below.
    let mut name_v = bot.name.clone().unwrap_or_default();
    let mut description_v = bot.description.clone();
    let mut market_type_v = bot.market_type.clone();
    let mut config_v: Map<String, Value> = match bot.strategy_config.clone() {
        Some(Value::Object(m)) => m,
        _ => return Err(ApiError::internal("bot row failed BotResponse validation")),
    };
    let mut product_id_v = bot.product_id.clone();
    let mut product_ids_v = bot.product_ids.clone();
    let mut split_v = bot.split_budget_across_pairs;
    let mut reserved_btc_v = bot.reserved_btc_balance;
    let mut reserved_usd_v = bot.reserved_usd_balance;
    let mut budget_pct_v = bot.budget_percentage;
    let mut reb_enabled_v = bot.bot_rebalancer_enabled;
    let mut reb_target_v = bot.bot_rebalancer_target_pct;

    if let Some(n) = name {
        let dup: Option<(i32,)> =
            match bot.user_id {
                Some(uid) => {
                    sqlx::query_as(
                        "SELECT id FROM trading.bots WHERE name = $1 AND id != $2 AND user_id = $3",
                    )
                    .bind(&n)
                    .bind(bot.id)
                    .bind(uid)
                    .fetch_optional(&state.db)
                    .await?
                }
                None => sqlx::query_as(
                    "SELECT id FROM trading.bots WHERE name = $1 AND id != $2 AND user_id IS NULL",
                )
                .bind(&n)
                .bind(bot.id)
                .fetch_optional(&state.db)
                .await?,
            };
        if dup.is_some() {
            return Err(ApiError::bad_request(format!(
                "Bot with name '{n}' already exists"
            )));
        }
        name_v = n;
    }
    if let Some(d) = description {
        description_v = Some(d);
    }
    if let Some(m) = market_type {
        market_type_v = Some(m);
    }
    let config_changed = strategy_config.is_some();
    if let Some(cfg) = strategy_config {
        let merged = apply_risk_preset(cfg);
        let stype = bot.strategy_type.as_deref().unwrap_or("");
        let merged_full = with_strategy_defaults(stype, merged);
        // Update calls only `get_strategy`, so an unknown strategy surfaces
        // as "Invalid strategy configuration" (unlike create's definition
        // check which names the strategy).
        if !KNOWN_STRATEGIES.contains(&stype) {
            return Err(ApiError::bad_request("Invalid strategy configuration"));
        }
        strategy_construct_valid(stype, &merged_full).map_err(|e| {
            if e.status == axum::http::StatusCode::BAD_REQUEST {
                ApiError::bad_request("Invalid strategy configuration")
            } else {
                e
            }
        })?;
        validate_config_bounds(stype, &merged_full)?;
        if merged_full.get("allowed_categories").is_some_and(py_truthy) {
            check_allowed_categories(&merged_full)?;
        }
        config_v = merged_full;
    }
    if let Some(pid) = product_id.clone() {
        product_id_v = Some(pid);
    }
    let mut junction_v: Option<Vec<String>> = None;
    if let Some(pids) = product_ids {
        product_ids_v = Some(Value::Array(
            pids.iter().cloned().map(Value::String).collect(),
        ));
        junction_v = Some(pids);
    } else if product_id.is_some()
        && str_list(&bot.product_ids).is_empty()
        && junction.len() <= 1
        && let Some(pid) = product_id.clone()
    {
        junction_v = Some(vec![pid]);
    }
    if let Some(s) = split {
        split_v = Some(s);
    }
    if let Some(v) = reserved_btc {
        reserved_btc_v = Some(v);
    }
    if let Some(v) = reserved_usd {
        reserved_usd_v = Some(v);
    }
    let budget_changed = budget_pct.is_some();
    if let Some(v) = budget_pct {
        budget_pct_v = Some(v);
    }
    if let Some(v) = reb_enabled {
        reb_enabled_v = Some(v);
    }
    if let Some(v) = reb_target {
        reb_target_v = Some(v);
    }

    // Final pairs use the updated columns (junction rows for the quote check
    // come from the request, mirroring the ORM state Python validates).
    let probe = BotRow {
        product_id: product_id_v.clone(),
        product_ids: product_ids_v.clone(),
        ..bot.clone()
    };
    let probe_junction: Vec<String> = match &junction_v {
        Some(j) => j.clone(),
        None => junction.clone(),
    };
    let final_pairs = trading_pairs(&probe_junction, &probe);
    let quote = validate_quote_currency(&final_pairs)?;
    if let Some(q) = &quote {
        config_v.insert("quote_currency".to_string(), Value::String(q.clone()));
    }
    let quote_changed = quote.as_deref().unwrap_or("") != original_quote;
    if quote_changed {
        reb_enabled_v = Some(false);
        reb_target_v = Some(0.0);
    }
    auto_correct_market_focus(bot.strategy_type.as_deref().unwrap_or(""), &mut config_v);

    let enable_bi = config_v.get("enable_bidirectional").is_some_and(py_truthy);
    let (reserve_usd, reserve_btc) = if (config_changed || budget_changed) && enable_bi {
        bidirectional_gate(&state, &config_v, bot.account_id).await?
    } else if config_changed && !enable_bi {
        (Some(0.0), Some(0.0))
    } else {
        // Untouched reservations keep their stored values (possibly NULL).
        (bot.reserved_usd_for_longs, bot.reserved_btc_for_shorts)
    };

    let now = utcnow();
    sqlx::query(
        "UPDATE trading.bots SET name = $1, description = $2, market_type = $3, strategy_config = $4, \
         product_id = $5, product_ids = $6, split_budget_across_pairs = $7, reserved_btc_balance = $8, \
         reserved_usd_balance = $9, budget_percentage = $10, bot_rebalancer_enabled = $11, \
         bot_rebalancer_target_pct = $12, reserved_usd_for_longs = $13, reserved_btc_for_shorts = $14, \
         updated_at = $15 WHERE id = $16",
    )
    .bind(&name_v)
    .bind(description_v.as_deref())
    .bind(market_type_v.as_deref())
    .bind(Value::Object(config_v.clone()))
    .bind(product_id_v.as_deref())
    .bind(product_ids_v.clone().unwrap_or(Value::Null))
    .bind(split_v)
    .bind(reserved_btc_v)
    .bind(reserved_usd_v)
    .bind(budget_pct_v)
    .bind(reb_enabled_v)
    .bind(reb_target_v)
    .bind(reserve_usd)
    .bind(reserve_btc)
    .bind(now)
    .bind(bot.id)
    .execute(&state.db)
    .await?;
    if let Some(j) = junction_v {
        // Selected pairs flip deselected off; unselected rows stay as
        // deselection memory (deleting them lets the pair monitor
        // resurrect the pairs as "new" listings).
        let selected: Vec<&str> = j
            .iter()
            .map(String::as_str)
            .filter(|p| !p.is_empty())
            .collect();
        sqlx::query(
            "UPDATE trading.bot_products SET deselected = NOT (product_id = ANY($2)) \
             WHERE bot_id = $1",
        )
        .bind(bot.id)
        .bind(&selected)
        .execute(&state.db)
        .await?;
        for pid in &selected {
            sqlx::query(
                "INSERT INTO trading.bot_products (bot_id, product_id, created_at) VALUES ($1, $2, $3) \
                 ON CONFLICT (bot_id, product_id) DO NOTHING",
            )
            .bind(bot.id)
            .bind(pid)
            .bind(now)
            .execute(&state.db)
            .await?;
        }
    }

    let updated: BotRow = sqlx::query_as(&format!(
        "SELECT {BOT_COLUMNS} FROM trading.bots WHERE id = $1"
    ))
    .bind(bot.id)
    .fetch_one(&state.db)
    .await?;
    let junction_now = bot_junction_pairs(&state, bot.id).await?;
    let _ = quote_changed;
    Ok(Json(bot_response(
        &updated,
        &junction_now,
        0,
        0,
        0,
        0,
        false,
        None,
    )?))
}

/// DELETE /api/bots/{bot_id} (delete_bot): only with no open positions.
async fn delete_bot(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, BOTS_DELETE)?;
    let mut p = Params::new(None);
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    p.finish()?;
    let bot_id = bot_id.expect("validated");
    let bot = writable_bot(&state, user.user.id, bot_id)
        .await?
        .ok_or_else(|| ApiError::not_found("Bot not found"))?;

    let open: Option<(i32,)> = sqlx::query_as(
        "SELECT id FROM trading.positions WHERE bot_id = $1 AND status = 'open' LIMIT 1",
    )
    .bind(bot.id)
    .fetch_optional(&state.db)
    .await?;
    if open.is_some() {
        return Err(ApiError::bad_request(
            "Cannot delete bot with open positions. Close positions first.",
        ));
    }

    // Deal-exchange history blocks deletion BEFORE any change: the
    // append-only ledger RESTRICT-references bots as borrower (events)
    // and lender (legs) — reversed loans included — so without this
    // check the DELETE would fail only after the release below had run.
    let as_borrower: Option<(i64,)> = sqlx::query_as(
        "SELECT id FROM trading.deal_exchange_events WHERE borrower_bot_id = $1 LIMIT 1",
    )
    .bind(bot.id)
    .fetch_optional(&state.db)
    .await?;
    let as_lender: Option<(i64,)> = sqlx::query_as(
        "SELECT id FROM trading.deal_exchange_legs WHERE lender_bot_id = $1 LIMIT 1",
    )
    .bind(bot.id)
    .fetch_optional(&state.db)
    .await?;
    if as_borrower.is_some() || as_lender.is_some() {
        return Err(ApiError::new(
            axum::http::StatusCode::CONFLICT,
            "Cannot delete bot with deal-exchange history. \
             Bots that have borrowed or lent deals cannot be deleted.",
        ));
    }

    // Best-effort exchange cancel is a no-op here (no exchange client); the
    // DB rows it would touch are untouched offline in Python too.
    let enable_bi = bot
        .strategy_config
        .as_ref()
        .and_then(|v| v.as_object())
        .and_then(|m| m.get("enable_bidirectional"))
        .is_some_and(py_truthy);
    if enable_bi {
        sqlx::query(
            "UPDATE trading.bots SET reserved_usd_for_longs = 0.0, reserved_btc_for_shorts = 0.0 \
             WHERE id = $1",
        )
        .bind(bot.id)
        .execute(&state.db)
        .await?;
    }
    sqlx::query("DELETE FROM trading.bots WHERE id = $1")
        .bind(bot.id)
        .execute(&state.db)
        .await?;
    Ok(Json(json!({
        "message": format!("Bot '{}' deleted successfully", bot.name.unwrap_or_default())
    })))
}

/// POST /api/bots/{bot_id}/clone (clone_bot) -> 201. Stopped, zeroed capital.
async fn clone_bot(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
) -> ApiResult<Response> {
    require_permission(&user, BOTS_WRITE)?;
    let mut p = Params::new(None);
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    p.finish()?;
    let bot_id = bot_id.expect("validated");
    let original = writable_bot(&state, user.user.id, bot_id)
        .await?
        .ok_or_else(|| ApiError::not_found("Bot not found"))?;

    let base = increment_copy_name(original.name.as_deref().unwrap_or(""));
    let existing: Vec<(String,)> =
        sqlx::query_as("SELECT name FROM trading.bots WHERE user_id = $1 AND name LIKE $2")
            .bind(user.user.id)
            .bind(format!("{base}%"))
            .fetch_all(&state.db)
            .await?;
    let taken: std::collections::HashSet<String> = existing.into_iter().map(|(n,)| n).collect();
    let mut new_name = base.clone();
    if taken.contains(&new_name) {
        let mut counter = 2;
        while taken.contains(&format!("{base} {counter}")) {
            counter += 1;
        }
        new_name = format!("{base} {counter}");
    }

    let cloned_webhook = if original.webhook_token.is_some() {
        Some(new_webhook_token())
    } else {
        None
    };
    // ORM column defaults fire for None at flush: check_interval 300,
    // exchange 'cex', product_id 'ETH-BTC'. A NULL strategy_config stays NULL
    // (the response then 500s like Python's model_validate).
    let orig_config: Option<Value> = original.strategy_config.clone();
    let orig_pids = str_list(&original.product_ids);
    let now = utcnow();
    let row: BotRow = sqlx::query_as(&format!(
        "INSERT INTO trading.bots (name, description, account_id, strategy_type, strategy_config, \
         product_id, product_ids, split_budget_across_pairs, budget_percentage, exchange_type, \
         market_type, check_interval_seconds, bot_rebalancer_enabled, bot_rebalancer_target_pct, \
         webhook_token, reserved_btc_balance, reserved_usd_balance, reserved_usd_for_longs, \
         reserved_btc_for_shorts, is_active, seasonality_paused, created_at, updated_at, user_id, \
         total_running_seconds) \
         VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, 0.0, 0.0, 0.0, 0.0, \
         FALSE, FALSE, $16, $17, $18, 0.0) RETURNING {BOT_COLUMNS}"
    ))
    .bind(&new_name)
    .bind(original.description.as_deref())
    .bind(original.account_id)
    .bind(original.strategy_type.clone().unwrap_or_default())
    .bind(orig_config)
    .bind(
        original
            .product_id
            .clone()
            .or(Some("ETH-BTC".to_string())),
    )
    .bind(Value::Array(orig_pids.iter().cloned().map(Value::String).collect()))
    .bind(original.split_budget_across_pairs.unwrap_or(false))
    .bind(original.budget_percentage.unwrap_or(0.0))
    .bind(original.exchange_type.clone().or(Some("cex".to_string())))
    .bind(original.market_type.clone().unwrap_or_else(|| "spot".to_string()))
    .bind(original.check_interval_seconds.unwrap_or(300))
    .bind(original.bot_rebalancer_enabled.unwrap_or(false))
    .bind(original.bot_rebalancer_target_pct.unwrap_or(0.0))
    .bind(cloned_webhook)
    .bind(now)
    .bind(now)
    .bind(user.user.id)
    .fetch_one(&state.db)
    .await?;

    let mut pair_list = str_list(&original.product_ids);
    if pair_list.is_empty()
        && let Some(pid) = original.product_id.clone()
        && !pid.is_empty()
    {
        pair_list.push(pid);
    }
    let mut junction = Vec::new();
    for pid in &pair_list {
        if pid.is_empty() {
            continue;
        }
        sqlx::query(
            "INSERT INTO trading.bot_products (bot_id, product_id, created_at) VALUES ($1, $2, $3)",
        )
        .bind(row.id)
        .bind(pid)
        .bind(now)
        .execute(&state.db)
        .await?;
        junction.push(pid.clone());
    }
    Ok((
        axum::http::StatusCode::CREATED,
        Json(with_default_quote(bot_response(
            &row, &junction, 0, 0, 0, 0, true, None,
        )?)),
    )
        .into_response())
}

/// Clone/copy/webhook responses never assign `quote_currency`, so they carry
/// the schema default "BTC" (unlike get/create/update which compute it).
fn with_default_quote(value: Value) -> Value {
    match value {
        Value::Object(mut m) => {
            m.insert(
                "quote_currency".to_string(),
                Value::String("BTC".to_string()),
            );
            Value::Object(m)
        }
        v => v,
    }
}

/// `"X" -> "X (Copy)"`, `"X (Copy)" -> "X (Copy 2)"`, `"X (Copy N)" -> "X (Copy N+1)"`.
fn increment_copy_name(name: &str) -> String {
    if let Some(base) = name.strip_suffix(')')
        && let Some(open) = base.rfind("(Copy")
    {
        let inner = base[open + "(Copy".len()..].trim();
        if inner.is_empty() {
            return format!("{} (Copy 2)", base[..open].trim_end());
        }
        if let Ok(n) = inner.parse::<i64>() {
            return format!("{} (Copy {})", base[..open].trim_end(), n + 1);
        }
    }
    format!("{name} (Copy)")
}

/// POST /api/bots/{bot_id}/copy-to-account -> 201. Stopped, zeroed capital.
async fn copy_bot_to_account(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
    RawQuery(query): RawQuery,
) -> ApiResult<Response> {
    require_permission(&user, BOTS_WRITE)?;
    let mut errors = Errors::default();
    let mut p = Params::new(None);
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    let map = raw_query_map(query.as_deref());
    let target_account_id = query_req_int(&map, &mut errors, "target_account_id");
    errors.finish()?;
    p.finish()?;
    let bot_id = bot_id.expect("validated");
    let target_account_id = id_i32(target_account_id.expect("validated"))?;

    let original = writable_bot(&state, user.user.id, bot_id)
        .await?
        .ok_or_else(|| ApiError::not_found("Bot not found"))?;

    let target: Option<(String, bool)> = sqlx::query_as(
        "SELECT name, is_paper_trading FROM trading.accounts a WHERE a.id = $1 AND (a.user_id = $2 \
         OR a.id IN (SELECT m.account_id FROM auth.account_memberships m WHERE m.user_id = $2 \
         AND m.role = 'manager' AND (m.expires_at IS NULL \
           OR m.expires_at > (now() AT TIME ZONE 'utc'))))",
    )
    .bind(target_account_id)
    .bind(user.user.id)
    .fetch_optional(&state.db)
    .await?;
    let (target_name, target_paper) = match target {
        Some(t) => t,
        None => {
            return Err(ApiError::not_found(
                "Target account not found or not accessible",
            ));
        }
    };

    let suffix = if target_paper {
        " (Paper)".to_string()
    } else {
        format!(" ({target_name})")
    };
    let stripped = strip_copy_suffix(original.name.as_deref().unwrap_or(""));
    let base_new_name = format!("{stripped}{suffix}");
    let mut new_name = base_new_name.clone();
    let mut counter = 2;
    loop {
        let hit: Option<(i32,)> =
            sqlx::query_as("SELECT id FROM trading.bots WHERE name = $1 AND user_id = $2")
                .bind(&new_name)
                .bind(user.user.id)
                .fetch_optional(&state.db)
                .await?;
        if hit.is_none() {
            break;
        }
        new_name = format!("{base_new_name} {counter}");
        counter += 1;
    }

    // ORM column defaults fire for None at flush (check_interval 300,
    // product_id 'ETH-BTC'); a NULL strategy_config stays NULL.
    let orig_config: Option<Value> = original.strategy_config.clone();
    let orig_pids = str_list(&original.product_ids);
    let now = utcnow();
    let row: BotRow = sqlx::query_as(&format!(
        "INSERT INTO trading.bots (name, description, account_id, strategy_type, strategy_config, \
         product_id, product_ids, split_budget_across_pairs, budget_percentage, \
         reserved_btc_balance, reserved_usd_balance, reserved_usd_for_longs, \
         reserved_btc_for_shorts, is_active, check_interval_seconds, created_at, updated_at, user_id, \
         exchange_type, market_type, total_running_seconds, seasonality_paused, \
         bot_rebalancer_enabled, bot_rebalancer_target_pct) \
         VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, 0.0, 0.0, 0.0, 0.0, FALSE, $10, $11, $12, $13, \
         'cex', 'spot', 0.0, FALSE, FALSE, 0.0) RETURNING {BOT_COLUMNS}"
    ))
    .bind(&new_name)
    .bind(original.description.as_deref())
    .bind(target_account_id)
    .bind(original.strategy_type.clone().unwrap_or_default())
    .bind(orig_config)
    .bind(
        original
            .product_id
            .clone()
            .or(Some("ETH-BTC".to_string())),
    )
    .bind(Value::Array(orig_pids.iter().cloned().map(Value::String).collect()))
    .bind(original.split_budget_across_pairs.unwrap_or(false))
    .bind(original.budget_percentage.unwrap_or(0.0))
    .bind(original.check_interval_seconds.unwrap_or(300))
    .bind(now)
    .bind(now)
    .bind(user.user.id)
    .fetch_one(&state.db)
    .await?;

    let mut pair_list = str_list(&original.product_ids);
    if pair_list.is_empty()
        && let Some(pid) = original.product_id.clone()
        && !pid.is_empty()
    {
        pair_list.push(pid);
    }
    let mut junction = Vec::new();
    for pid in &pair_list {
        if pid.is_empty() {
            continue;
        }
        sqlx::query(
            "INSERT INTO trading.bot_products (bot_id, product_id, created_at) VALUES ($1, $2, $3)",
        )
        .bind(row.id)
        .bind(pid)
        .bind(now)
        .execute(&state.db)
        .await?;
        junction.push(pid.clone());
    }
    Ok((
        axum::http::StatusCode::CREATED,
        Json(with_default_quote(bot_response(
            &row, &junction, 0, 0, 0, 0, false, None,
        )?)),
    )
        .into_response())
}

/// Strip a trailing ` (Paper)` / ` (Copy...)` suffix before re-suffixing.
fn strip_copy_suffix(name: &str) -> String {
    if let Some(base) = name.strip_suffix(')')
        && let Some(open) = base.rfind(" (")
    {
        let inner = &base[open + 2..];
        if inner == "Paper" || inner == "Copy" || inner.starts_with("Copy ") {
            return base[..open].to_string();
        }
    }
    name.to_string()
}

/// GET /api/bots/{bot_id}/stats (get_bot_stats): DB aggregates always, plus
/// the shared budget math (paper accounts resolve a DB-priced aggregate;
/// keyed live accounts fall back, mirroring the offline client failure).
async fn get_bot_stats(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(None);
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    p.finish()?;
    let bot_id = bot_id.expect("validated");
    let bot = readable_bot(&state, user.user.id, bot_id)
        .await?
        .ok_or_else(|| ApiError::not_found("Bot not found"))?;

    let positions: Vec<FullPosition> = if bot.account_id.is_some() {
        sqlx::query_as(&format!(
            "SELECT {FULL_POSITION_COLUMNS} FROM trading.positions \
                 WHERE bot_id = $1 AND account_id = $2 ORDER BY id",
        ))
        .bind(bot.id)
        .bind(bot.account_id)
        .fetch_all(&state.db)
        .await?
    } else {
        sqlx::query_as(&format!(
            "SELECT {FULL_POSITION_COLUMNS} FROM trading.positions \
                 WHERE bot_id = $1 AND account_id IS NULL ORDER BY id",
        ))
        .bind(bot.id)
        .fetch_all(&state.db)
        .await?
    };
    let total = positions.len() as i64;
    let open_count = positions
        .iter()
        .filter(|p| p.status.as_deref() == Some("open"))
        .count() as i64;
    let closed_positions: Vec<&FullPosition> = positions
        .iter()
        .filter(|p| p.status.as_deref() == Some("closed"))
        .collect();
    let closed = closed_positions.len() as i64;
    let total_profit: f64 = closed_positions.iter().filter_map(|p| p.profit_quote).sum();
    let driven: Vec<&&FullPosition> = closed_positions
        .iter()
        .filter(|p| p.exit_reason.as_deref() != Some("manual"))
        .collect();
    let winning = driven
        .iter()
        .filter(|p| p.profit_quote.is_some_and(|v| v > 0.0))
        .count();
    let win_rate = if driven.is_empty() {
        0.0
    } else {
        winning as f64 / driven.len() as f64 * 100.0
    };
    let config_obj: Map<String, Value> = match bot.strategy_config.clone() {
        Some(Value::Object(m)) => m,
        _ => return Err(ApiError::internal("bot row failed BotStats validation")),
    };
    let max_deals = ["max_concurrent_deals", "max_concurrent_positions"]
        .into_iter()
        .filter_map(|k| config_obj.get(k))
        .find(|v| py_truthy(v))
        .and_then(config_int)
        .unwrap_or(1);
    let junction = bot_junction_pairs(&state, bot.id).await?;
    let quote = quote_currency(&trading_pairs(&junction, &bot));
    // Budget via the shared math: paper accounts resolve a DB-priced
    // aggregate (like Python's paper client); keyed live accounts have no
    // fetchable client here, mirroring the offline client-build failure.
    // Python's endpoint wraps client resolution + the budget calc in one
    // try: any failure there marks the budget UNKNOWN (`null`/`null` with
    // `budget_data_available: false`, CQ H3) — never a healthy 0.0/false.
    // Only a resolved paper aggregate reaches `calculate_budget_utilization`
    // (whose own unavailable result keeps the concrete 0.0/false values).
    let aggregate = match bot.account_id {
        Some(aid) => {
            let paper: Option<(i32,)> = sqlx::query_as(
                "SELECT id FROM trading.accounts WHERE id = $1 AND is_paper_trading IS TRUE",
            )
            .bind(aid)
            .fetch_optional(&state.db)
            .await?;
            if paper.is_some() {
                paper_market_budget(&state.db, aid, &quote).await.ok()
            } else {
                None
            }
        }
        None => None,
    };
    let open_refs: Vec<&FullPosition> = positions
        .iter()
        .filter(|p| p.status.as_deref() == Some("open"))
        .collect();
    let prices: HashMap<String, f64> = HashMap::new();
    let (insufficient_funds, budget_utilization, budget_available) = match aggregate {
        Some(value) => {
            let budget =
                calculate_budget_utilization(&bot, &quote, &open_refs, &prices, Some(value))?;
            (
                json!(budget.insufficient),
                json!(budget.utilization),
                budget.available,
            )
        }
        None => (Value::Null, Value::Null, false),
    };
    Ok(Json(json!({
        "total_positions": total,
        "open_positions": open_count,
        "closed_positions": closed,
        "max_concurrent_deals": max_deals,
        "total_profit_btc": no_neg_zero(total_profit),
        "total_profit_quote": no_neg_zero(total_profit),
        "quote_currency": quote,
        "win_rate": no_neg_zero(win_rate),
        "insufficient_funds": insufficient_funds,
        "budget_utilization_percentage": budget_utilization,
        "budget_data_available": budget_available,
    })))
}

/// Lax int for `max_concurrent_deals` (falsy values are filtered by callers).
fn config_int(v: &Value) -> Option<i64> {
    match v {
        Value::Number(n) => {
            if let Some(i) = n.as_i64() {
                Some(i)
            } else if let Some(f) = n.as_f64()
                && f.fract() == 0.0
            {
                Some(f as i64)
            } else {
                None
            }
        }
        Value::String(s) => s.trim().parse::<i64>().ok(),
        Value::Bool(b) => Some(i64::from(*b)),
        _ => None,
    }
}

/// POST /api/bots/{bot_id}/start (start_bot).
async fn start_bot(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, BOTS_WRITE)?;
    let mut p = Params::new(None);
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    p.finish()?;
    let bot_id = bot_id.expect("validated");
    let bot = writable_bot(&state, user.user.id, bot_id)
        .await?
        .ok_or_else(|| ApiError::not_found("Bot not found"))?;
    if bot.is_active.unwrap_or(false) {
        return Ok(Json(json!({
            "message": format!("Bot '{}' is already active", bot.name.unwrap_or_default())
        })));
    }
    // Seasonality gate: unset/disabled in this environment means allowed.
    let setting: Option<(String,)> =
        sqlx::query_as("SELECT value FROM system.settings WHERE key = 'seasonality_enabled'")
            .fetch_optional(&state.db)
            .await?;
    if setting.is_some_and(|(v,)| v == "true") {
        return Err(ApiError::forbidden(
            "Cannot start bot: Blocked by seasonality. Disable seasonality tracking to override.",
        ));
    }
    let now = utcnow();
    sqlx::query(
        "UPDATE trading.bots SET is_active = TRUE, last_started_at = $1, updated_at = $1, \
         seasonality_paused = FALSE WHERE id = $2",
    )
    .bind(now)
    .bind(bot.id)
    .execute(&state.db)
    .await?;
    // BOT_STARTED domain event: best-effort, no-op here.
    Ok(Json(json!({
        "message": format!("Bot '{}' started successfully", bot.name.unwrap_or_default())
    })))
}

/// POST /api/bots/{bot_id}/stop (stop_bot).
async fn stop_bot(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, BOTS_WRITE)?;
    let mut p = Params::new(None);
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    p.finish()?;
    let bot_id = bot_id.expect("validated");
    let bot = writable_bot(&state, user.user.id, bot_id)
        .await?
        .ok_or_else(|| ApiError::not_found("Bot not found"))?;
    if !bot.is_active.unwrap_or(false) {
        return Ok(Json(json!({
            "message": format!("Bot '{}' is already inactive", bot.name.unwrap_or_default())
        })));
    }
    let running: Option<(Option<f64>, Option<NaiveDateTime>)> = sqlx::query_as(
        "SELECT total_running_seconds, last_started_at FROM trading.bots WHERE id = $1",
    )
    .bind(bot.id)
    .fetch_optional(&state.db)
    .await?;
    let now = utcnow();
    let mut total = running.and_then(|(t, _)| t).unwrap_or(0.0);
    let mut started: Option<NaiveDateTime> = running.and_then(|(_, s)| s);
    if let Some(s) = started {
        total += (now - s).num_milliseconds() as f64 / 1000.0;
        started = None;
    }
    let _ = started;
    sqlx::query(
        "UPDATE trading.bots SET is_active = FALSE, total_running_seconds = $1, \
         last_started_at = NULL, updated_at = $2, seasonality_paused = FALSE WHERE id = $3",
    )
    .bind(total)
    .bind(now)
    .bind(bot.id)
    .execute(&state.db)
    .await?;
    // Resting-order cancel needs an exchange client (none here); with no
    // client Python skips it too. BOT_STOPPED event: best-effort no-op.
    Ok(Json(json!({
        "message": format!("Bot '{}' stopped successfully", bot.name.unwrap_or_default())
    })))
}

/// POST /api/bots/{bot_id}/force-run (force_run_bot).
async fn force_run_bot(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, BOTS_WRITE)?;
    let mut p = Params::new(None);
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    p.finish()?;
    let bot_id = bot_id.expect("validated");
    let bot = writable_bot(&state, user.user.id, bot_id)
        .await?
        .ok_or_else(|| ApiError::not_found("Bot not found"))?;
    if !bot.is_active.unwrap_or(false) {
        return Err(ApiError::bad_request(
            "Cannot force run an inactive bot. Start the bot first.",
        ));
    }
    let interval = bot.check_interval_seconds.unwrap_or(0);
    let interval = if interval == 0 { 300 } else { interval };
    let force_time = utcnow() - chrono::Duration::seconds(i64::from(interval) + 60);
    let now = utcnow();
    sqlx::query("UPDATE trading.bots SET last_signal_check = $1, updated_at = $2 WHERE id = $3")
        .bind(force_time)
        .bind(now)
        .bind(bot.id)
        .execute(&state.db)
        .await?;
    Ok(Json(json!({
        "message": format!("Bot '{}' will run on next monitor cycle", bot.name.unwrap_or_default()),
        "note": "Bot will execute within ~10 seconds",
    })))
}

/// POST /api/bots/{bot_id}/cancel-all-positions.
async fn cancel_all_positions(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    require_permission(&user, BOTS_WRITE)?;
    let mut p = Params::new(query.as_deref());
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    let confirm = p.query_bool("confirm", false);
    p.finish()?;
    let bot_id = bot_id.expect("validated");
    if !confirm {
        return Err(ApiError::bad_request("Must confirm with confirm=true"));
    }
    let bot = writable_bot(&state, user.user.id, bot_id)
        .await?
        .ok_or_else(|| ApiError::not_found("Bot not found"))?;

    let positions: Vec<(i32,)> =
        sqlx::query_as("SELECT id FROM trading.positions WHERE bot_id = $1 AND status = 'open'")
            .bind(bot.id)
            .fetch_all(&state.db)
            .await?;
    if positions.is_empty() {
        return Err(ApiError::bad_request("No open positions to cancel"));
    }
    // Exchange cancel is best-effort in Python and skipped with no client.
    let now = utcnow();
    sqlx::query(
        "UPDATE trading.positions SET status = 'cancelled', closed_at = $1 \
         WHERE bot_id = $2 AND status = 'open'",
    )
    .bind(now)
    .bind(bot.id)
    .execute(&state.db)
    .await?;
    let cancelled = positions.len() as i64;
    Ok(Json(json!({
        "message": format!("Cancelled {cancelled} position(s)"),
        "cancelled_count": cancelled,
        "failed_count": 0,
        "errors": [],
    })))
}

/// POST /api/bots/{bot_id}/sell-all-positions: market-sells need a live
/// exchange client, so without one this reports the same 400 as Python.
async fn sell_all_positions(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    require_permission(&user, BOTS_WRITE)?;
    let mut p = Params::new(query.as_deref());
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    let confirm = p.query_bool("confirm", false);
    p.finish()?;
    let bot_id = bot_id.expect("validated");
    if !confirm {
        return Err(ApiError::bad_request("Must confirm with confirm=true"));
    }
    let bot = writable_bot(&state, user.user.id, bot_id)
        .await?
        .ok_or_else(|| ApiError::not_found("Bot not found"))?;

    if !exchange_client_exists(&state.db, bot.account_id).await? {
        return Err(ApiError::bad_request(format!(
            "No exchange client for account {}",
            bot.account_id.map_or("None".to_string(), |a| a.to_string())
        )));
    }
    // The strategy constructor runs unguarded in Python: an unknown strategy
    // raises ValueError into the unhandled 500.
    let stype = bot.strategy_type.as_deref().unwrap_or("");
    if !KNOWN_STRATEGIES.contains(&stype) {
        return Err(ApiError::internal("unknown strategy in sell-all"));
    }
    let open: Vec<(i32, String)> = sqlx::query_as(
        "SELECT id, product_id FROM trading.positions WHERE bot_id = $1 AND status = 'open'",
    )
    .bind(bot.id)
    .fetch_all(&state.db)
    .await?;
    if open.is_empty() {
        return Err(ApiError::bad_request("No open positions to sell"));
    }
    // Offline every price fetch fails, so every position fails with the same
    // message and nothing is written (pending cancels only mark on success).
    let errors: Vec<Value> = open
        .iter()
        .map(|(pid, product)| {
            Value::String(format!(
                "{product} (#{pid}): Could not fetch price for {product}"
            ))
        })
        .collect();
    let failed = errors.len() as i64;
    Ok(Json(json!({
        "message": "Sold 0 position(s)",
        "sold_count": 0,
        "failed_count": failed,
        "total_profit_quote": 0.0,
        "errors": errors,
    })))
}

/// POST /api/bots/{bot_id}/webhook-token (regenerate_webhook_token).
async fn regenerate_webhook_token(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, BOTS_WRITE)?;
    let mut p = Params::new(None);
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    p.finish()?;
    let bot_id = bot_id.expect("validated");
    let bot = writable_bot(&state, user.user.id, bot_id)
        .await?
        .ok_or_else(|| ApiError::not_found("Bot not found"))?;
    let token = new_webhook_token();
    let now = utcnow();
    sqlx::query("UPDATE trading.bots SET webhook_token = $1, updated_at = $2 WHERE id = $3")
        .bind(&token)
        .bind(now)
        .bind(bot.id)
        .execute(&state.db)
        .await?;
    let updated: BotRow = sqlx::query_as(&format!(
        "SELECT {BOT_COLUMNS} FROM trading.bots WHERE id = $1"
    ))
    .bind(bot.id)
    .fetch_one(&state.db)
    .await?;
    let junction = bot_junction_pairs(&state, bot.id).await?;
    Ok(Json(with_default_quote(bot_response(
        &updated, &junction, 0, 0, 0, 0, true, None,
    )?)))
}

/// DELETE /api/bots/{bot_id}/webhook-token (revoke_webhook_token).
async fn revoke_webhook_token(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, BOTS_WRITE)?;
    let mut p = Params::new(None);
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    p.finish()?;
    let bot_id = bot_id.expect("validated");
    let bot = writable_bot(&state, user.user.id, bot_id)
        .await?
        .ok_or_else(|| ApiError::not_found("Bot not found"))?;
    let now = utcnow();
    sqlx::query("UPDATE trading.bots SET webhook_token = NULL, updated_at = $1 WHERE id = $2")
        .bind(now)
        .bind(bot.id)
        .execute(&state.db)
        .await?;
    let updated: BotRow = sqlx::query_as(&format!(
        "SELECT {BOT_COLUMNS} FROM trading.bots WHERE id = $1"
    ))
    .bind(bot.id)
    .fetch_one(&state.db)
    .await?;
    let junction = bot_junction_pairs(&state, bot.id).await?;
    Ok(Json(with_default_quote(bot_response(
        &updated, &junction, 0, 0, 0, 0, false, None,
    )?)))
}

/// POST /api/bots/{bot_id}/logs (create_ai_bot_log) -> 201.
async fn create_ai_bot_log(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
    body: Bytes,
) -> ApiResult<Response> {
    require_permission(&user, BOTS_WRITE)?;
    let mut errors = Errors::default();
    let mut p = Params::new(None);
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    let obj = jbody::parse_object(&body, &mut errors);
    let (thinking, decision, confidence, current_price, position_status, context) = match &obj {
        None => (None, None, None, None, None, None),
        Some(o) => {
            let whole = o.clone();
            (
                jbody::req_str(&mut errors, o, &whole, "thinking"),
                jbody::req_str(&mut errors, o, &whole, "decision"),
                jbody::opt_float_present(&mut errors, o, "confidence", None, None),
                jbody::opt_float_present(&mut errors, o, "current_price", None, None),
                jbody::opt_str(&mut errors, o, "position_status"),
                jbody::opt_dict(&mut errors, o, "context"),
            )
        }
    };
    errors.finish()?;
    p.finish()?;
    let bot_id = bot_id.expect("validated");
    let (thinking, decision, confidence, current_price, position_status, context) = (
        thinking.expect("validated"),
        decision.expect("validated"),
        confidence.expect("validated"),
        current_price.expect("validated"),
        position_status.expect("validated"),
        context.expect("validated"),
    );
    // Write op: owner or manager of the bot's account.
    let mgr_ids = manager_account_ids(&state.db, user.user.id).await?;
    let bot_id_i32 = id_i32(bot_id)?;
    let bot: Option<(i32,)> = sqlx::query_as(
        "SELECT id FROM trading.bots WHERE id = $1 AND (user_id = $2 OR account_id = ANY($3))",
    )
    .bind(bot_id_i32)
    .bind(user.user.id)
    .bind(&mgr_ids)
    .fetch_optional(&state.db)
    .await?;
    if bot.is_none() {
        return Err(ApiError::not_found("Bot not found"));
    }
    let now = utcnow();
    let row: AiBotLogRow = sqlx::query_as(
        "INSERT INTO system.ai_bot_logs (bot_id, thinking, decision, confidence, current_price, \
         position_status, context, timestamp) VALUES ($1, $2, $3, $4, $5, $6, $7, $8) \
         RETURNING id, bot_id, timestamp, thinking, decision, confidence, current_price, \
         position_status, product_id, context",
    )
    .bind(bot_id_i32)
    .bind(&thinking)
    .bind(&decision)
    .bind(confidence)
    .bind(current_price)
    .bind(position_status.as_deref())
    .bind(context.map(Value::Object))
    .bind(now)
    .fetch_one(&state.db)
    .await?;
    Ok((
        axum::http::StatusCode::CREATED,
        Json(json!({
            "id": row.id,
            "bot_id": row.bot_id,
            "timestamp": opt_iso(&row.timestamp),
            "thinking": row.thinking,
            "decision": row.decision,
            "confidence": row.confidence,
            "current_price": row.current_price,
            "position_status": row.position_status,
            "product_id": row.product_id,
            "context": row.context,
        })),
    )
        .into_response())
}

#[derive(sqlx::FromRow)]
struct DecisionLogRow {
    log_type: String,
    id: i32,
    bot_id: Option<i32>,
    timestamp: Option<NaiveDateTime>,
    product_id: Option<String>,
    current_price: Option<f64>,
    thinking: Option<String>,
    decision: Option<String>,
    confidence: Option<f64>,
    position_status: Option<String>,
    position_id: Option<i32>,
    context: Option<Value>,
    phase: Option<String>,
    evaluation_engine: Option<String>,
    candle_start: Option<NaiveDateTime>,
    candle_close: Option<NaiveDateTime>,
    evaluation_latency_ms: Option<f64>,
    conditions_met: Option<bool>,
    conditions_detail: Option<Value>,
    indicators_snapshot: Option<Value>,
}

/// GET /api/bots/{bot_id}/decision-logs: AI + indicator logs, newest first.
async fn get_unified_decision_logs(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    let limit = p.query_int("limit", 50, Some(1), Some(1000));
    let offset = p.query_int("offset", 0, Some(0), None);
    let product_id = p.query_opt_str("product_id");
    let since = p.query_opt_datetime("since");
    p.finish()?;
    let bot_id = bot_id.expect("validated");
    if readable_bot(&state, user.user.id, bot_id).await?.is_none() {
        return Err(ApiError::not_found("Bot not found"));
    }
    let bot_id_i32 = id_i32(bot_id)?;
    let rows: Vec<DecisionLogRow> = decision_logs_query(
        &state,
        bot_id_i32,
        product_id.filter(|s| !s.is_empty()),
        since,
        limit,
        offset,
    )
    .await?;

    Ok(Json(Value::Array(
        rows.into_iter()
            .map(|r| {
                let mut m = Map::new();
                m.insert("log_type".to_string(), Value::String(r.log_type.clone()));
                m.insert("id".to_string(), Value::from(r.id));
                m.insert(
                    "bot_id".to_string(),
                    r.bot_id.map_or(Value::Null, Value::from),
                );
                m.insert("timestamp".to_string(), opt_iso(&r.timestamp));
                m.insert(
                    "product_id".to_string(),
                    r.product_id.map_or(Value::Null, Value::String),
                );
                m.insert(
                    "current_price".to_string(),
                    r.current_price.map_or(Value::Null, Value::from),
                );
                if r.log_type == "ai" {
                    m.insert(
                        "thinking".to_string(),
                        r.thinking.map_or(Value::Null, Value::String),
                    );
                    m.insert(
                        "decision".to_string(),
                        r.decision.map_or(Value::Null, Value::String),
                    );
                    m.insert(
                        "confidence".to_string(),
                        r.confidence.map_or(Value::Null, Value::from),
                    );
                    m.insert(
                        "position_status".to_string(),
                        r.position_status.map_or(Value::Null, Value::String),
                    );
                    m.insert(
                        "position_id".to_string(),
                        r.position_id.map_or(Value::Null, Value::from),
                    );
                    m.insert("context".to_string(), r.context.unwrap_or(Value::Null));
                }
                if r.log_type == "indicator" {
                    m.insert(
                        "phase".to_string(),
                        r.phase.map_or(Value::Null, Value::String),
                    );
                    m.insert(
                        "evaluation_engine".to_string(),
                        r.evaluation_engine.map_or(Value::Null, Value::String),
                    );
                    m.insert("candle_start".to_string(), opt_iso(&r.candle_start));
                    m.insert("candle_close".to_string(), opt_iso(&r.candle_close));
                    m.insert(
                        "evaluation_latency_ms".to_string(),
                        r.evaluation_latency_ms.map_or(Value::Null, Value::from),
                    );
                    m.insert(
                        "conditions_met".to_string(),
                        r.conditions_met.map_or(Value::Null, Value::from),
                    );
                    m.insert(
                        "conditions_detail".to_string(),
                        r.conditions_detail.unwrap_or(Value::Null),
                    );
                    m.insert(
                        "indicators_snapshot".to_string(),
                        r.indicators_snapshot.unwrap_or(Value::Null),
                    );
                }
                Value::Object(m)
            })
            .collect(),
    )))
}

async fn decision_logs_query(
    state: &AppState,
    bot_id: i32,
    product_id: Option<String>,
    since: Option<NaiveDateTime>,
    limit: i64,
    offset: i64,
) -> ApiResult<Vec<DecisionLogRow>> {
    // One UNION ALL with shared positional binds, newest first.
    let mut ai_where = String::from("bot_id = $1");
    let mut ind_where = String::from("bot_id = $1");
    let mut n = 1;
    if product_id.is_some() {
        n += 1;
        ai_where.push_str(&format!(" AND product_id = ${n}"));
        ind_where.push_str(&format!(" AND product_id = ${n}"));
    }
    if since.is_some() {
        n += 1;
        ai_where.push_str(&format!(" AND timestamp >= ${n}"));
        ind_where.push_str(&format!(" AND timestamp >= ${n}"));
    }
    let sql = format!(
        "SELECT * FROM (SELECT 'ai' AS log_type, id, bot_id, timestamp, product_id, current_price, \
         thinking, decision, confidence, position_status, position_id, context, \
         NULL::varchar AS phase, NULL::varchar AS evaluation_engine, \
         NULL::timestamp AS candle_start, NULL::timestamp AS candle_close, \
         NULL::float8 AS evaluation_latency_ms, NULL::boolean AS conditions_met, \
         NULL::json AS conditions_detail, NULL::json AS indicators_snapshot \
         FROM system.ai_bot_logs WHERE {ai_where} UNION ALL \
         SELECT 'indicator' AS log_type, id, bot_id, timestamp, product_id, current_price, \
         NULL, NULL, NULL, NULL, NULL, NULL, phase, evaluation_engine, candle_start, \
         candle_close, evaluation_latency_ms, conditions_met, conditions_detail, \
         indicators_snapshot FROM system.indicator_logs WHERE {ind_where}) u \
         ORDER BY timestamp DESC LIMIT ${} OFFSET ${}",
        n + 1,
        n + 2
    );
    let mut q = sqlx::query_as::<_, DecisionLogRow>(&sql).bind(bot_id);
    if let Some(pid) = &product_id {
        q = q.bind(pid);
    }
    if let Some(s) = since {
        q = q.bind(s);
    }
    Ok(q.bind(limit).bind(offset).fetch_all(&state.db).await?)
}

#[derive(sqlx::FromRow)]
struct IndicatorLogRow {
    id: i32,
    bot_id: Option<i32>,
    timestamp: Option<NaiveDateTime>,
    product_id: Option<String>,
    phase: Option<String>,
    evaluation_engine: Option<String>,
    candle_start: Option<NaiveDateTime>,
    candle_close: Option<NaiveDateTime>,
    evaluation_latency_ms: Option<f64>,
    conditions_met: Option<bool>,
    conditions_detail: Option<Value>,
    indicators_snapshot: Option<Value>,
    current_price: Option<f64>,
}

/// GET /api/bots/{bot_id}/indicator-logs.
async fn get_indicator_logs(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    let limit = p.query_int("limit", 50, Some(1), Some(1000));
    let offset = p.query_int("offset", 0, Some(0), None);
    let product_id = p.query_opt_str("product_id");
    let phase = p.query_opt_str("phase");
    let conditions_met_raw = p.query_opt_str("conditions_met");
    let since = p.query_opt_datetime("since");
    p.finish()?;
    let bot_id = bot_id.expect("validated");
    let conditions_met: Option<bool> = match conditions_met_raw.as_deref() {
        None => None,
        Some(s) => match crate::params::parse_py_bool(s) {
            Some(b) => Some(b),
            None => {
                return Err(ApiError {
                    status: axum::http::StatusCode::UNPROCESSABLE_ENTITY,
                    detail: json!([{
                        "type": "bool_parsing",
                        "loc": ["query", "conditions_met"],
                        "msg": "Input should be a valid boolean, unable to interpret input",
                        "input": s,
                    }]),
                    bearer_challenge: false,
                    retry_after: None,
                });
            }
        },
    };
    if readable_bot(&state, user.user.id, bot_id).await?.is_none() {
        return Err(ApiError::not_found("Bot not found"));
    }
    let bot_id_i32 = id_i32(bot_id)?;
    let mut sql = String::from(
        "SELECT id, bot_id, timestamp, product_id, phase, evaluation_engine, candle_start, \
         candle_close, evaluation_latency_ms, conditions_met, conditions_detail, \
         indicators_snapshot, current_price FROM system.indicator_logs WHERE bot_id = $1",
    );
    let mut n = 1;
    let product_id = product_id.filter(|s| !s.is_empty());
    let phase = phase.filter(|s| !s.is_empty());
    if product_id.is_some() {
        n += 1;
        sql.push_str(&format!(" AND product_id = ${n}"));
    }
    if phase.is_some() {
        n += 1;
        sql.push_str(&format!(" AND phase = ${n}"));
    }
    if conditions_met.is_some() {
        n += 1;
        sql.push_str(&format!(" AND conditions_met = ${n}"));
    }
    if since.is_some() {
        n += 1;
        sql.push_str(&format!(" AND timestamp >= ${n}"));
    }
    sql.push_str(&format!(
        " ORDER BY timestamp DESC LIMIT ${} OFFSET ${}",
        n + 1,
        n + 2
    ));
    let mut q = sqlx::query_as::<_, IndicatorLogRow>(&sql).bind(bot_id_i32);
    if let Some(pid) = &product_id {
        q = q.bind(pid);
    }
    if let Some(ph) = &phase {
        q = q.bind(ph);
    }
    if let Some(cm) = conditions_met {
        q = q.bind(cm);
    }
    if let Some(s) = since {
        q = q.bind(s);
    }
    let rows = q.bind(limit).bind(offset).fetch_all(&state.db).await?;
    Ok(Json(Value::Array(
        rows.into_iter()
            .map(|r| {
                json!({
                    "id": r.id,
                    "bot_id": r.bot_id,
                    "timestamp": opt_iso(&r.timestamp),
                    "product_id": r.product_id,
                    "phase": r.phase,
                    "evaluation_engine": r.evaluation_engine,
                    "candle_start": opt_iso(&r.candle_start),
                    "candle_close": opt_iso(&r.candle_close),
                    "evaluation_latency_ms": r.evaluation_latency_ms,
                    "conditions_met": r.conditions_met,
                    "conditions_detail": r.conditions_detail,
                    "indicators_snapshot": r.indicators_snapshot,
                    "current_price": r.current_price,
                })
            })
            .collect(),
    )))
}

/// GET /api/bots/{bot_id}/indicator-logs/summary.
async fn get_indicator_logs_summary(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    let product_id = p.query_opt_str("product_id");
    let hours = p.query_opt_int("hours").unwrap_or(24);
    p.finish()?;
    let bot_id = bot_id.expect("validated");
    if readable_bot(&state, user.user.id, bot_id).await?.is_none() {
        return Err(ApiError::not_found("Bot not found"));
    }
    let bot_id_i32 = id_i32(bot_id)?;
    let since = utcnow()
        .checked_sub_signed(chrono::Duration::hours(hours))
        .ok_or_else(|| ApiError::internal("time delta out of range"))?;
    let mut sql = String::from(
        "SELECT phase, product_id, conditions_met FROM system.indicator_logs \
         WHERE bot_id = $1 AND timestamp >= $2",
    );
    let product_id = product_id.filter(|s| !s.is_empty());
    if product_id.is_some() {
        sql.push_str(" AND product_id = $3");
    }
    let mut q = sqlx::query_as::<_, (Option<String>, Option<String>, Option<bool>)>(&sql)
        .bind(bot_id_i32)
        .bind(since);
    if let Some(pid) = &product_id {
        q = q.bind(pid);
    }
    let rows = q.fetch_all(&state.db).await?;
    let mut by_phase: Map<String, Value> = Map::new();
    let mut by_product: Map<String, Value> = Map::new();
    for (phase, product, met) in &rows {
        let entry = by_phase
            .entry(phase.clone().unwrap_or_default())
            .or_insert(json!({"total": 0, "met": 0, "not_met": 0}));
        bump_summary(entry, met);
        let entry = by_product
            .entry(product.clone().unwrap_or_default())
            .or_insert(json!({"total": 0, "met": 0, "not_met": 0}));
        bump_summary(entry, met);
    }
    Ok(Json(json!({
        "total_evaluations": rows.len(),
        "time_period_hours": hours,
        "by_phase": by_phase,
        "by_product": by_product,
    })))
}

fn bump_summary(entry: &mut Value, met: &Option<bool>) {
    if let Value::Object(m) = entry {
        let total = m.get("total").and_then(Value::as_i64).unwrap_or(0);
        m.insert("total".to_string(), Value::from(total + 1));
        let key = if met.unwrap_or(false) {
            "met"
        } else {
            "not_met"
        };
        let n = m.get(key).and_then(Value::as_i64).unwrap_or(0);
        m.insert(key.to_string(), Value::from(n + 1));
    }
}

/// `stream_account_eligible`: the exact account, active and stream-supported.
async fn stream_account_eligible(db: &sqlx::PgPool, account_id: i32) -> ApiResult<bool> {
    let row: Option<(i32,)> = sqlx::query_as(
        "SELECT id FROM trading.accounts WHERE id = $1 AND is_active IS TRUE \
         AND type = 'cex' AND (exchange = 'coinbase' OR is_paper_trading IS TRUE)",
    )
    .bind(account_id)
    .fetch_optional(db)
    .await?;
    Ok(row.is_some())
}

/// GET /api/bots/{bot_id}/indicator-logs/scan-telemetry: the latest monitor
/// pass counts from Redis (`bot_scan_telemetry`), plus the evaluation-engine
/// fields and stream telemetry exactly like Python. Redis/parse failures
/// yield null, mirroring the swallowed-exception reads.
async fn get_indicator_scan_telemetry(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(None);
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    p.finish()?;
    let bot_id = bot_id.expect("validated");
    let bot = readable_bot(&state, user.user.id, bot_id)
        .await?
        .ok_or_else(|| ApiError::not_found("Bot not found"))?;
    let account_id = bot.account_id.map(i64::from);
    let redis_url = state.settings.redis_url.clone();
    let telemetry = match bot_telemetry::scan_telemetry_key(account_id, i64::from(bot.id)) {
        None => None,
        Some(key) => match bot_telemetry::redis_get(&redis_url, &key).await {
            None => None,
            Some(raw) => serde_json::from_str::<Value>(&raw)
                .ok()
                .filter(|v| bot_telemetry::valid_scan_payload(v, account_id, i64::from(bot.id)))
                .and_then(|v| v.as_object().cloned()),
        },
    };
    // Engine resolution only applies to account-backed bots (the endpoint
    // passes `bot.account_id` straight through; `None` stays REST).
    let mut engine = bot_telemetry::EvalEngine::Rest;
    let mut stream: Option<Map<String, Value>> = None;
    if let Some(aid) = account_id {
        let eligible = stream_account_eligible(&state.db, aid as i32).await?;
        let strategy_config = bot.strategy_config.as_ref().and_then(Value::as_object);
        let market = match bot.market_type.as_deref() {
            Some(m) if !m.is_empty() => m,
            _ => "spot",
        };
        let canary = bot_telemetry::parse_canary_routes(&state.settings.stream_canary_routes)
            .map_err(|_| ApiError::internal("stream canary routes are invalid"))?;
        let user_id = bot
            .user_id
            .map(i64::from)
            .ok_or_else(|| ApiError::internal("bot row failed BotTelemetry validation"))?;
        engine = bot_telemetry::evaluation_engine(&bot_telemetry::EngineInputs {
            enabled: state.settings.stream_market_data_enabled,
            shadow_mode: state.settings.stream_shadow_mode,
            shadow_evaluation_enabled: state.settings.stream_shadow_evaluation_enabled,
            execution_enabled: state.settings.stream_execution_enabled,
            canary_routes: &canary,
            account_eligible: eligible,
            bot_market_type: Some(market),
            bot_exchange_type: bot.exchange_type.as_deref().unwrap_or(""),
            strategy_type: bot.strategy_type.as_deref(),
            strategy_config,
            account_id: aid,
            bot_id: i64::from(bot.id),
            category_user_id: user_id,
        })
        .map_err(|_| ApiError::internal("bot evaluation engine is invalid"))?;
        if engine != bot_telemetry::EvalEngine::Rest {
            let key = format!(
                "zenith:market-stream:bot-telemetry:account:{aid}:bot:{}",
                bot.id
            );
            if let Some(raw) = bot_telemetry::redis_get(&redis_url, &key).await
                && let Ok(value) = serde_json::from_str::<Value>(&raw)
                && bot_telemetry::valid_stream_payload(
                    &value,
                    raw.len(),
                    aid,
                    i64::from(bot.id),
                    user_id,
                )
                && let Some(obj) = value.as_object().cloned()
            {
                stream = Some(obj);
            }
        }
    }
    if telemetry.is_none() && stream.is_none() {
        return Ok(Json(Value::Null));
    }
    let mut obj = match telemetry {
        Some(m) => m,
        None => {
            // Stream-only fallback: synthesized zero pass shaped exactly
            // like Python's (counts zeroed, `started_at` from the stream).
            let stream_obj = stream.clone().expect("stream present");
            let junction = bot_junction_pairs(&state, bot.id).await?;
            let configured = trading_pairs(&junction, &bot).len() as i64;
            let started = stream_obj.get("updated_at").cloned().unwrap_or(Value::Null);
            Map::from_iter(
                [
                    (
                        "account_id",
                        bot.account_id.map(Value::from).unwrap_or(Value::Null),
                    ),
                    ("bot_id", Value::from(bot.id)),
                    ("configured_pairs", Value::from(configured)),
                    ("eligible_pairs", Value::from(0)),
                    ("selected_pairs", Value::from(0)),
                    ("completed_pairs", Value::from(0)),
                    ("timed_out_pairs", Value::from(0)),
                    ("error_pairs", Value::from(0)),
                    ("not_completed_pairs", Value::from(0)),
                    ("deferred_pairs", Value::from(0)),
                    ("started_at", started),
                    ("finished_at", Value::Null),
                ]
                .into_iter()
                .map(|(k, v)| (k.to_string(), v)),
            )
        }
    };
    obj.insert(
        "entry_engine".to_string(),
        Value::String(
            if engine == bot_telemetry::EvalEngine::Stream {
                "stream"
            } else {
                "rest"
            }
            .to_string(),
        ),
    );
    obj.insert(
        "observation_engine".to_string(),
        if engine == bot_telemetry::EvalEngine::StreamShadow {
            Value::String("stream_shadow".to_string())
        } else {
            Value::Null
        },
    );
    obj.insert(
        "position_engine".to_string(),
        Value::String("rest".to_string()),
    );
    obj.insert(
        "stream".to_string(),
        stream.map(Value::Object).unwrap_or(Value::Null),
    );
    Ok(Json(Value::Object(obj)))
}

#[derive(sqlx::FromRow)]
struct ScannerLogRow {
    id: i32,
    bot_id: Option<i32>,
    timestamp: Option<NaiveDateTime>,
    product_id: Option<String>,
    scan_type: Option<String>,
    decision: Option<String>,
    reason: Option<String>,
    current_price: Option<f64>,
    volume_ratio: Option<f64>,
    pattern_data: Option<Value>,
}

/// POST /api/bots/{bot_id}/scanner-logs -> 201.
async fn create_scanner_log(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
    body: Bytes,
) -> ApiResult<Response> {
    require_permission(&user, BOTS_WRITE)?;
    let mut errors = Errors::default();
    let mut p = Params::new(None);
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    let obj = jbody::parse_object(&body, &mut errors);
    let (product_id, scan_type, decision, reason, current_price, volume_ratio, pattern_data) =
        match &obj {
            None => (None, None, None, None, None, None, None),
            Some(o) => {
                let whole = o.clone();
                (
                    jbody::req_str(&mut errors, o, &whole, "product_id"),
                    jbody::req_str(&mut errors, o, &whole, "scan_type"),
                    jbody::req_str(&mut errors, o, &whole, "decision"),
                    jbody::req_str(&mut errors, o, &whole, "reason"),
                    jbody::opt_float_present(&mut errors, o, "current_price", None, None),
                    jbody::opt_float_present(&mut errors, o, "volume_ratio", None, None),
                    jbody::opt_dict(&mut errors, o, "pattern_data"),
                )
            }
        };
    errors.finish()?;
    p.finish()?;
    let bot_id = bot_id.expect("validated");
    let (product_id, scan_type, decision, reason, current_price, volume_ratio, pattern_data) = (
        product_id.expect("validated"),
        scan_type.expect("validated"),
        decision.expect("validated"),
        reason.expect("validated"),
        current_price.expect("validated"),
        volume_ratio.expect("validated"),
        pattern_data.expect("validated"),
    );
    let mgr_ids = manager_account_ids(&state.db, user.user.id).await?;
    let bot_id_i32 = id_i32(bot_id)?;
    let bot: Option<(i32,)> = sqlx::query_as(
        "SELECT id FROM trading.bots WHERE id = $1 AND (user_id = $2 OR account_id = ANY($3))",
    )
    .bind(bot_id_i32)
    .bind(user.user.id)
    .bind(&mgr_ids)
    .fetch_optional(&state.db)
    .await?;
    if bot.is_none() {
        return Err(ApiError::not_found("Bot not found"));
    }
    let now = utcnow();
    let row: ScannerLogRow = sqlx::query_as(
        "INSERT INTO system.scanner_logs (bot_id, product_id, scan_type, decision, reason, \
         current_price, volume_ratio, pattern_data, timestamp) \
         VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9) RETURNING id, bot_id, timestamp, product_id, \
         scan_type, decision, reason, current_price, volume_ratio, pattern_data",
    )
    .bind(bot_id_i32)
    .bind(&product_id)
    .bind(&scan_type)
    .bind(&decision)
    .bind(&reason)
    .bind(current_price)
    .bind(volume_ratio)
    .bind(pattern_data.map(Value::Object))
    .bind(now)
    .fetch_one(&state.db)
    .await?;
    Ok((
        axum::http::StatusCode::CREATED,
        Json(json!({
            "id": row.id,
            "bot_id": row.bot_id,
            "timestamp": opt_iso(&row.timestamp),
            "product_id": row.product_id,
            "scan_type": row.scan_type,
            "decision": row.decision,
            "reason": row.reason,
            "current_price": row.current_price,
            "volume_ratio": row.volume_ratio,
            "pattern_data": row.pattern_data,
        })),
    )
        .into_response())
}

/// GET /api/bots/{bot_id}/scanner-logs.
async fn get_scanner_logs(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    let limit = p.query_int("limit", 100, Some(1), Some(1000));
    let offset = p.query_int("offset", 0, Some(0), None);
    let product_id = p.query_opt_str("product_id");
    let scan_type = p.query_opt_str("scan_type");
    let decision = p.query_opt_str("decision");
    let since = p.query_opt_datetime("since");
    p.finish()?;
    let bot_id = bot_id.expect("validated");
    if readable_bot(&state, user.user.id, bot_id).await?.is_none() {
        return Err(ApiError::not_found("Bot not found"));
    }
    let bot_id_i32 = id_i32(bot_id)?;
    let mut sql = String::from(
        "SELECT id, bot_id, timestamp, product_id, scan_type, decision, reason, current_price, \
         volume_ratio, pattern_data FROM system.scanner_logs WHERE bot_id = $1",
    );
    let mut n = 1;
    let product_id = product_id.filter(|s| !s.is_empty());
    let scan_type = scan_type.filter(|s| !s.is_empty());
    let decision = decision.filter(|s| !s.is_empty());
    if product_id.is_some() {
        n += 1;
        sql.push_str(&format!(" AND product_id = ${n}"));
    }
    if scan_type.is_some() {
        n += 1;
        sql.push_str(&format!(" AND scan_type = ${n}"));
    }
    if decision.is_some() {
        n += 1;
        sql.push_str(&format!(" AND decision = ${n}"));
    }
    if since.is_some() {
        n += 1;
        sql.push_str(&format!(" AND timestamp >= ${n}"));
    }
    sql.push_str(&format!(
        " ORDER BY timestamp DESC OFFSET ${} LIMIT ${}",
        n + 1,
        n + 2
    ));
    let mut q = sqlx::query_as::<_, ScannerLogRow>(&sql).bind(bot_id_i32);
    if let Some(pid) = &product_id {
        q = q.bind(pid);
    }
    if let Some(st) = &scan_type {
        q = q.bind(st);
    }
    if let Some(d) = &decision {
        q = q.bind(d);
    }
    if let Some(s) = since {
        q = q.bind(s);
    }
    let rows = q.bind(offset).bind(limit).fetch_all(&state.db).await?;
    Ok(Json(Value::Array(
        rows.into_iter()
            .map(|r| {
                json!({
                    "id": r.id,
                    "bot_id": r.bot_id,
                    "timestamp": opt_iso(&r.timestamp),
                    "product_id": r.product_id,
                    "scan_type": r.scan_type,
                    "decision": r.decision,
                    "reason": r.reason,
                    "current_price": r.current_price,
                    "volume_ratio": r.volume_ratio,
                    "pattern_data": r.pattern_data,
                })
            })
            .collect(),
    )))
}

/// DELETE /api/bots/{bot_id}/scanner-logs.
async fn clear_scanner_logs(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    require_permission(&user, BOTS_WRITE)?;
    let mut p = Params::new(query.as_deref());
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    let older_than_hours = p.query_opt_int("older_than_hours");
    p.finish()?;
    let bot_id = bot_id.expect("validated");
    // Delete op: owner or manager of the bot's account.
    let mgr_ids = manager_account_ids(&state.db, user.user.id).await?;
    let bot_id_i32 = id_i32(bot_id)?;
    let bot: Option<(i32,)> = sqlx::query_as(
        "SELECT id FROM trading.bots WHERE id = $1 AND (user_id = $2 OR account_id = ANY($3))",
    )
    .bind(bot_id_i32)
    .bind(user.user.id)
    .bind(&mgr_ids)
    .fetch_optional(&state.db)
    .await?;
    if bot.is_none() {
        return Err(ApiError::not_found("Bot not found"));
    }
    let deleted: i64 = if older_than_hours.unwrap_or(0) != 0 {
        // Python's timedelta raises OverflowError (500) on huge values.
        let cutoff = utcnow()
            .checked_sub_signed(chrono::Duration::hours(older_than_hours.unwrap_or(0)))
            .ok_or_else(|| ApiError::internal("time delta out of range"))?;
        let r = sqlx::query("DELETE FROM system.scanner_logs WHERE bot_id = $1 AND timestamp < $2")
            .bind(bot_id_i32)
            .bind(cutoff)
            .execute(&state.db)
            .await?;
        r.rows_affected() as i64
    } else {
        let r = sqlx::query("DELETE FROM system.scanner_logs WHERE bot_id = $1")
            .bind(bot_id_i32)
            .execute(&state.db)
            .await?;
        r.rows_affected() as i64
    };
    Ok(Json(json!({ "deleted": deleted })))
}

/// Port of `safety_order_calculator` helpers + `build_so_condition_preview`
/// (bot_validation_service.py:231, pure no-DB) for validate-config.
/// Inheritance is resolved backend-side so the UI only renders: every order
/// 1..ceiling gets {order_number, source, summary, inherited, fills}.
/// Grace-range orders without their own entry report source `grace`.
fn so_parse_count(config: &Map<String, Value>, key: &str, default: i64) -> Result<i64, ApiError> {
    let raw = match config.get(key) {
        None => return Ok(default),
        Some(v) if !py_truthy(v) => return Ok(0),
        Some(v) => v,
    };
    let n = crate::engine::pyconfig::py_int(raw).map_err(|_| {
        ApiError::bad_request(
            "[SO_PREVIEW_INVALID_CONFIG] max_safety_orders and grace_safety_orders must be integers",
        )
    })?;
    if n < 0 {
        return Err(ApiError::bad_request(
            "[SO_PREVIEW_INVALID_CONFIG] max_safety_orders and grace_safety_orders must be >= 0",
        ));
    }
    Ok(n)
}

fn so_flatten_conditions(expr: &Value) -> Vec<&Value> {
    match expr {
        Value::Array(items) => items.iter().filter(|v| v.is_object()).collect(),
        Value::Object(obj) => {
            let Some(groups) = obj.get("groups") else {
                return Vec::new();
            };
            let Value::Array(groups) = groups else {
                return Vec::new();
            };
            let mut out = Vec::new();
            for group in groups {
                let Some(gobj) = group.as_object() else {
                    continue;
                };
                let Some(conds) = gobj.get("conditions") else {
                    continue;
                };
                let Value::Array(conds) = conds else {
                    continue;
                };
                for cond in conds {
                    if cond.is_object() {
                        out.push(cond);
                    }
                }
            }
            out
        }
        _ => Vec::new(),
    }
}

fn so_count_conditions(expr: &Value) -> usize {
    match expr {
        Value::Array(items) => items.len(),
        Value::Object(obj) => {
            let Some(groups) = obj.get("groups") else {
                return 0;
            };
            let Value::Array(groups) = groups else {
                return 0;
            };
            let mut n = 0;
            for group in groups {
                let Some(gobj) = group.as_object() else {
                    continue;
                };
                let Some(conds) = gobj.get("conditions") else {
                    continue;
                };
                match conds {
                    Value::Array(a) => n += a.len(),
                    Value::String(s) if !s.is_empty() => n += s.chars().count(),
                    Value::Object(o) if !o.is_empty() => n += o.len(),
                    v if !py_truthy(v) => {}
                    _ => {}
                }
            }
            n
        }
        _ => 0,
    }
}

fn so_timeframes(expr: &Value) -> Vec<String> {
    let mut set = BTreeSet::new();
    for cond in so_flatten_conditions(expr) {
        if let Some(obj) = cond.as_object()
            && let Some(tf) = obj.get("timeframe")
            && py_truthy(tf)
        {
            if let Some(s) = tf.as_str() {
                set.insert(s.to_string());
            } else {
                set.insert(py_str(tf));
            }
        }
    }
    set.into_iter().collect()
}

fn so_index_overrides(overrides: Option<&Value>, ceiling: i64) -> HashMap<i64, &Value> {
    let mut map = HashMap::new();
    let Some(Value::Array(items)) = overrides else {
        return map;
    };
    for entry in items {
        let Some(obj) = entry.as_object() else {
            continue;
        };
        let Some(num_val) = obj.get("order_number") else {
            continue;
        };
        if num_val.is_boolean() {
            continue;
        }
        let Some(n) = num_val.as_i64() else {
            continue;
        };
        if n <= 0 || n > ceiling || map.contains_key(&n) {
            continue;
        }
        map.insert(n, entry);
    }
    map
}

fn so_resolve_sets<'a>(
    config: &'a Map<String, Value>,
    ceiling: i64,
    global_conditions: &'a Value,
) -> HashMap<i64, (String, &'a Value)> {
    let mut resolved = HashMap::new();
    if ceiling <= 0 {
        return resolved;
    }
    let by_order = so_index_overrides(config.get("safety_order_overrides"), ceiling);
    if by_order.is_empty() {
        return resolved;
    }
    let mut cur_source = "global".to_string();
    let mut cur_conds: &'a Value = global_conditions;
    for order in 1..=ceiling {
        if let Some(entry) = by_order.get(&order)
            && let Some(obj) = entry.as_object()
        {
            let mode = obj.get("mode").and_then(|v| v.as_str()).unwrap_or("");
            if (mode == "custom" || mode == "escalate")
                && let Some(conds) = obj.get("conditions")
                && so_count_conditions(conds) > 0
            {
                cur_source = if mode == "custom" {
                    "custom".to_string()
                } else {
                    "escalated".to_string()
                };
                cur_conds = conds;
            }
        }
        resolved.insert(order, (cur_source.clone(), cur_conds));
    }
    resolved
}

/// Generation guard for the SO preview: each count is capped at its
/// declared strategy maximum (`indicator_based` declares `max_value` 100
/// for both fields, mirrored in `bot_strategy_data.json`). The preview is
/// strategy-agnostic, so the shared declared max bounds every row the loop
/// below can generate — a hostile or corrupt config cannot make preview
/// generation unbounded.
const SO_PREVIEW_MAX_COUNT: i64 = 100;

fn build_so_condition_preview(config: &Map<String, Value>) -> Result<Value, ApiError> {
    let configured = so_parse_count(config, "max_safety_orders", 5)?.min(SO_PREVIEW_MAX_COUNT);
    let grace = so_parse_count(config, "grace_safety_orders", 0)?.min(SO_PREVIEW_MAX_COUNT);
    let ceiling = configured + grace.max(0);
    let empty = Value::Array(Vec::new());
    let global_conditions: &Value = config.get("safety_order_conditions").unwrap_or(&empty);
    let by_order = so_index_overrides(config.get("safety_order_overrides"), ceiling);
    let resolved = so_resolve_sets(config, ceiling, global_conditions);
    let mut orders = Vec::new();
    let mut last_explicit: Option<i64> = None;
    for order in 1..=ceiling {
        let explicit = by_order.contains_key(&order);
        let (set_source, conditions) = match resolved.get(&order) {
            Some((src, cond)) => (src.clone(), *cond),
            None => ("global".to_string(), global_conditions),
        };
        let (source, inherited) = if explicit {
            let src = set_source.clone();
            last_explicit = Some(order);
            (src, false)
        } else if order > configured {
            ("grace".to_string(), true)
        } else {
            (set_source.clone(), last_explicit.is_some())
        };
        let flat = so_flatten_conditions(conditions);
        let timeframes = so_timeframes(conditions);
        let mut fills = Vec::new();
        for (index, cond) in flat.iter().enumerate() {
            let obj = cond.as_object().expect("flatten only dicts");
            let timeframe_val = if obj.contains_key("timeframe") {
                obj.get("timeframe").cloned().unwrap_or(Value::Null)
            } else {
                Value::String("FIVE_MINUTE".to_string())
            };
            let get_str = |key: &str| -> String {
                match obj.get(key) {
                    None => "?".to_string(),
                    Some(v) => py_str(v),
                }
            };
            let label = format!(
                "{} {} {} @ {}",
                get_str("type"),
                get_str("operator"),
                get_str("value"),
                py_str(&timeframe_val)
            );
            fills.push(json!({
                "label": label,
                "index": index as i64,
                "id": obj.get("id").cloned().unwrap_or(Value::Null),
                "type": obj.get("type").cloned().unwrap_or(Value::Null),
                "operator": obj.get("operator").cloned().unwrap_or(Value::Null),
                "value": obj.get("value").cloned().unwrap_or(Value::Null),
                "timeframe": timeframe_val,
            }));
        }
        let mut summary = format!("SO{order} - {source} - {} condition(s)", flat.len());
        if !timeframes.is_empty() {
            summary.push_str(&format!(" [{}]", timeframes.join(", ")));
        }
        if inherited && let Some(le) = last_explicit {
            summary.push_str(&format!(" - inherits SO{le}"));
        }
        orders.push(json!({
            "order_number": order,
            "source": source,
            "summary": summary,
            "inherited": inherited,
            "fills": fills,
        }));
    }
    Ok(json!({"orders": orders}))
}

/// POST /api/bots/validate-config: minimum-order-size validation. Without a
/// usable exchange client both backends report 400; the offline paper path
/// below mirrors Python with the network blocked.
async fn validate_bot_config(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let (product_ids, strategy_config, quote_balance) = match &obj {
        None => (None, None, None),
        Some(o) => {
            let whole = o.clone();
            (
                jbody::req_list_of_str(&mut errors, o, &whole, "product_ids"),
                jbody::req_dict(&mut errors, o, &whole, "strategy_config"),
                jbody::opt_float_present(&mut errors, o, "quote_balance", None, None),
            )
        }
    };
    errors.finish()?;
    let (product_ids, strategy_config, quote_balance) = (
        product_ids.expect("validated"),
        strategy_config.expect("validated"),
        quote_balance.expect("validated"),
    );
    // Real CEX account with keys first, else the user's paper account.
    let cex: Option<(i32, Option<String>, Option<String>, bool)> = sqlx::query_as(
        "SELECT id, api_key_name, api_private_key, is_paper_trading FROM trading.accounts \
         WHERE type = 'cex' AND is_active AND is_paper_trading IS NOT TRUE AND user_id = $1 \
         ORDER BY is_default DESC, created_at LIMIT 1",
    )
    .bind(user.user.id)
    .fetch_optional(&state.db)
    .await?;
    let cex_usable = cex.as_ref().is_some_and(|(_, k, s, _)| {
        k.as_deref().is_some_and(|v| !v.is_empty()) && s.as_deref().is_some_and(|v| !v.is_empty())
    });
    let paper: Option<(i32, Option<String>)> = sqlx::query_as(
        "SELECT id, paper_balances FROM trading.accounts WHERE user_id = $1 AND is_active \
         AND is_paper_trading ORDER BY is_default DESC, created_at LIMIT 1",
    )
    .bind(user.user.id)
    .fetch_optional(&state.db)
    .await?;
    if !cex_usable && paper.is_none() {
        return Err(ApiError::bad_request(
            "No active exchange or paper trading account found.",
        ));
    }
    let is_paper = !cex_usable;

    let mut balance = quote_balance;
    if balance.is_none() {
        if product_ids.is_empty() {
            return Err(ApiError::bad_request("No product_ids provided"));
        }
        let first = &product_ids[0];
        let quote = first.split('-').nth(1).unwrap_or("BTC").to_uppercase();
        if is_paper {
            // Paper clients start from virtual defaults when the account
            // stores none (the constructor writes them back onto the ORM row,
            // so the later read sees them — mirrored here without the write).
            let mut balances = Map::new();
            balances.insert("BTC".to_string(), Value::from(1.0));
            balances.insert("ETH".to_string(), Value::from(10.0));
            balances.insert("USD".to_string(), Value::from(100000.0));
            balances.insert("USDC".to_string(), Value::from(0.0));
            balances.insert("USDT".to_string(), Value::from(0.0));
            if let Some((_, stored)) = paper.as_ref()
                && let Some(s) = stored.as_deref().filter(|s| !s.is_empty())
            {
                // A corrupt stored blob raises in Python (500); a non-object
                // parses but then `.get` raises (500).
                match serde_json::from_str::<Value>(s) {
                    Ok(Value::Object(extra)) => {
                        for (k, v) in extra {
                            balances.insert(k, v);
                        }
                    }
                    _ => return Err(ApiError::internal("bad paper balances")),
                }
            }
            balance = balances.get(&quote).and_then(as_f64);
        } else {
            // Live balance lookups need the network; offline they fail and
            // Python reports no balance available.
            balance = None;
        }
    }
    // Mirror of Python's `build_so_condition_preview` (drift 06e62f7):
    // malformed max_safety_orders/grace_safety_orders are a 400 naming
    // SO_PREVIEW_INVALID_CONFIG, never silently ignored. `int(x or 0)` with
    // key defaults 5/0, so a missing key takes the default while any other
    // falsy value reads as 0. The preview block rides on every response.
    let so_preview = build_so_condition_preview(&strategy_config)?;
    if balance.unwrap_or(0.0) <= 0.0 {
        return Ok(Json(json!({
            "is_valid": false,
            "warnings": [],
            "message": "No quote currency balance available. Cannot validate.",
            "so_condition_preview": so_preview,
        })));
    }
    let balance = balance.expect("positive");
    let order_pct = [
        "base_order_percentage",
        "safety_order_percentage",
        "initial_budget_percentage",
    ]
    .into_iter()
    .filter_map(|k| strategy_config.get(k))
    .filter_map(|v| match v {
        Value::Number(n) => n.as_f64(),
        Value::Bool(b) => Some(f64::from(*b as u8)),
        _ => None,
    })
    .fold(0.0, f64::max);
    if order_pct <= 0.0 {
        return Ok(Json(json!({
            "is_valid": false,
            "warnings": [],
            "message": "No order percentage configured. Please set base_order_percentage, \
             safety_order_percentage, or initial_budget_percentage.",
            "so_condition_preview": so_preview,
        })));
    }
    // Per-product minimums: offline every lookup falls back (paper: {} has no
    // quote_min_size so 0.0001; live clients: quote defaults), then
    // min_pct = round(quote_min / balance * 100 * 10) / 10.
    let mut warnings = Vec::new();
    for pid in &product_ids {
        let quote_min = if is_paper {
            0.0001
        } else {
            let quote = pid.split('-').nth(1).unwrap_or("BTC").to_uppercase();
            match quote.as_str() {
                "USD" => 1.0,
                "USDT" => 10.0,
                _ => 0.0001,
            }
        };
        let min_pct = crate::pyfmt::py_round(quote_min / balance * 100.0 * 10.0, 0) / 10.0;
        if order_pct < min_pct {
            warnings.push(json!({
                "product_id": pid,
                "issue": "Order size will be below Coinbase minimum",
                "suggested_minimum_pct": min_pct,
                "current_pct": order_pct,
            }));
        }
    }
    let is_valid = warnings.is_empty();
    Ok(Json(json!({
        "is_valid": is_valid,
        "warnings": warnings,
        "message": if is_valid {
            "Bot configuration is valid. All orders meet minimum size requirements.".to_string()
        } else {
            format!(
                "Warning: {} product(s) may fail due to minimum order size requirements.",
                warnings.len()
            )
        },
        "so_condition_preview": so_preview,
    })))
}

/// POST /api/bots/get-worst-case-minimum: largest minimum order size across
/// the products. Offline every product lookup falls back (paper: 0.0001 per
/// product; live clients: quote defaults); with no client both report 400.
async fn get_worst_case_minimum(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let product_ids = match &obj {
        None => None,
        Some(o) => {
            let whole = o.clone();
            jbody::req_list_of_str(&mut errors, o, &whole, "product_ids")
        }
    };
    errors.finish()?;
    let product_ids = product_ids.unwrap_or_default();

    let cex: Option<(Option<String>, Option<String>)> = sqlx::query_as(
        "SELECT api_key_name, api_private_key FROM trading.accounts \
         WHERE type = 'cex' AND is_active AND is_paper_trading IS NOT TRUE AND user_id = $1 \
         ORDER BY is_default DESC, created_at LIMIT 1",
    )
    .bind(user.user.id)
    .fetch_optional(&state.db)
    .await?;
    let cex_usable = cex.as_ref().is_some_and(|(k, s)| {
        k.as_deref().is_some_and(|v| !v.is_empty()) && s.as_deref().is_some_and(|v| !v.is_empty())
    });
    let paper: Option<(i32,)> = sqlx::query_as(
        "SELECT id FROM trading.accounts WHERE user_id = $1 AND is_active \
         AND is_paper_trading ORDER BY is_default DESC, created_at LIMIT 1",
    )
    .bind(user.user.id)
    .fetch_optional(&state.db)
    .await?;
    if !cex_usable && paper.is_none() {
        return Err(ApiError::bad_request(
            "No active exchange or paper trading account found.",
        ));
    }
    // Offline every product lookup falls back: paper products carry no
    // quote_min_size so 0.0001 each; live clients fall back to quote defaults.
    let mut max_min_quote = 0.0;
    for pid in &product_ids {
        let quote_min = if cex_usable {
            let quote = pid.split('-').nth(1).unwrap_or("BTC").to_uppercase();
            match quote.as_str() {
                "USD" => 1.0,
                "USDT" => 10.0,
                _ => 0.0001,
            }
        } else {
            0.0001
        };
        if quote_min > max_min_quote {
            max_min_quote = quote_min;
        }
    }
    if max_min_quote <= 0.0 {
        max_min_quote = 1.0;
    }
    Ok(Json(json!({ "max_min_quote": max_min_quote })))
}

#[derive(sqlx::FromRow)]
struct RebalancerGroupRow {
    id: i32,
    base_currency: String,
    max_total_pct: f64,
    overweight_tolerance_pct: f64,
    enabled: bool,
    adaptive_enabled: bool,
    adaptive_intensity: String,
    // Dynamic max allocation (migrations 109/110): stored config plus the
    // last computed pass status (dm_*). The trader pass stamps dm_* every
    // run; GETs serve them when all five are non-NULL, else the same
    // cold-start defaults Python serves with no pass history (effective =
    // ceiling, stress 0, streak 0, holding). No hysteresis is recomputed
    // here — that would split-brain the trader's (one-source-of-truth
    // rule, backend/app/services/rebalance/dynamic_max.py).
    max_floor_pct: Option<f64>,
    dynamic_max_enabled: bool,
    dynamic_max_suggest_only: bool,
    // Persisted dynamic-max pass status (migration 110): the trader pass
    // stamps these every run it computes them. All five non-NULL = serve
    // the stored values; any NULL = the pass never ran, serve the same
    // cold defaults Python serves (effective = ceiling, stress 0, streak
    // 0, holding). Mirrors resolve_visible_dynamic_max_status.
    dm_effective_max_pct: Option<f64>,
    dm_stress: Option<f64>,
    dm_calm_streak: Option<i32>,
    dm_state: Option<String>,
    dm_computed_at: Option<NaiveDateTime>,
    // Deal-exchange flag (migration 121): served on the GET alongside the
    // per-bot derived figures (see derive_exchange_states).
    deal_exchange_enabled: bool,
}

/// Zero blocked ids, scale survivors pro-rata to preserve the total.
/// Mirrors `apply_soft_block_redistribution` (soft_block_weights.py): no
/// blocked ids among the targets, or no survivors at all, returns the
/// targets unchanged; a single survivor takes the full total exactly.
fn apply_soft_block_redistribution(
    targets: &HashMap<i32, f64>,
    blocked_ids: &HashSet<i32>,
) -> HashMap<i32, f64> {
    let relevant: HashSet<i32> = blocked_ids
        .intersection(&targets.keys().copied().collect())
        .copied()
        .collect();
    if relevant.is_empty() {
        return targets.clone();
    }
    let survivors: Vec<i32> = targets
        .keys()
        .filter(|bid| !relevant.contains(bid))
        .copied()
        .collect();
    if survivors.is_empty() {
        return targets.clone();
    }
    let total: f64 = targets.values().sum();
    if survivors.len() == 1 {
        let sole = survivors[0];
        return targets
            .keys()
            .map(|bid| (*bid, if *bid == sole { total } else { 0.0 }))
            .collect();
    }
    let survivor_total: f64 = survivors.iter().map(|bid| targets[bid]).sum();
    if survivor_total <= 0.0 {
        return targets.clone();
    }
    let scale = total / survivor_total;
    targets
        .iter()
        .map(|(bid, target)| {
            (
                *bid,
                if survivors.contains(bid) {
                    target * scale
                } else {
                    0.0
                },
            )
        })
        .collect()
}

/// Effective rebalancer weights for one (account, currency) group. Mirrors
/// `get_effective_rebalancer_weights`: participants are rebalancer-enabled,
/// non-grid bots with a positive target whose quote matches `currency`;
/// a bot counts as blocked only when it has at least one configured pair
/// and ALL of them are soft-blocked. Fails open to an empty map on DB
/// error (callers then serve soft_blocked=false / effective_pct=None),
/// and to target == effective when only the blocked-pair lookup fails —
/// exactly like the Python inner/outer fail-open pair.
async fn effective_rebalancer_weights(
    state: &AppState,
    account_id: i32,
    currency: &str,
    bots: &[&BotRow],
    junctions: &HashMap<i32, Vec<String>>,
) -> HashMap<i32, (bool, f64)> {
    let mut targets: HashMap<i32, f64> = HashMap::new();
    let mut pairs_by_bot: HashMap<i32, Vec<String>> = HashMap::new();
    for bot in bots {
        if bot.bot_rebalancer_enabled != Some(true) {
            continue;
        }
        let target = match bot.bot_rebalancer_target_pct {
            Some(t) if t > 0.0 => t,
            _ => continue,
        };
        if bot.strategy_type.as_deref() == Some("grid") {
            continue;
        }
        let junction = junctions.get(&bot.id).cloned().unwrap_or_default();
        let pairs = trading_pairs(&junction, bot);
        if quote_currency(&pairs) != currency {
            continue;
        }
        targets.insert(bot.id, target);
        pairs_by_bot.insert(bot.id, pairs);
    }
    if targets.is_empty() {
        return HashMap::new();
    }
    // Inner fail-open: a blocked-pair lookup error behaves as "nothing
    // blocked", so effective == target with soft_blocked=false.
    let blocked_pairs: HashSet<String> =
        soft_block::blocked_product_ids(&state.db, account_id as i64)
            .await
            .unwrap_or_default();
    let blocked_ids: HashSet<i32> = targets
        .keys()
        .filter(|bid| {
            pairs_by_bot.get(bid).is_some_and(|pairs| {
                !pairs.is_empty() && pairs.iter().all(|p| blocked_pairs.contains(p))
            })
        })
        .copied()
        .collect();
    let effective = apply_soft_block_redistribution(&targets, &blocked_ids);
    targets
        .keys()
        .map(|bid| {
            let eff = effective.get(bid).copied().unwrap_or(targets[bid]);
            (*bid, (blocked_ids.contains(bid), eff))
        })
        .collect()
}

// ---------------------------------------------------------------------------
// Deal-exchange derivation (Step 1d): exact mirror of
// app/services/rebalance/deal_exchange.py::derive_state, fed by the same
// account+group-scoped ledger read as deal_exchange_db.load_exchange_events.
//
// Point values are exact rationals (committee Q6, migration 122): the
// ledger's *_frac columns carry the canonical str(Fraction) text and are
// the derivation's source; the numeric(12,6) columns are rounded display
// copies, read only for pre-122 rows whose *_frac is NULL. Arithmetic is
// a reduced i128 rational (Frac below), so this replay produces exactly
// the rationals Python's Fraction replay produces — no decimal or float
// drift. The derivation replays the full append-only ledger: borrows add,
// giveback_reversals subtract exactly what their legs record as restored,
// unknown kinds are ignored (forward-compat, like Python). Any parse or
// arithmetic failure fails soft: the whole derivation returns None and
// callers serve nulls, never a fabricated number.
// ---------------------------------------------------------------------------

/// Reduced exact rational, denominator > 0. Addition cross-cancels by
/// gcd BEFORE multiplying, so intermediates stay near the reduced
/// result; all ops are checked and return None on overflow (ledger
/// values are <= a few hundred points with denominators from decimal
/// target strings, so i128 headroom is several orders of magnitude —
/// the checked ops exist so the theoretical case fails soft, never
/// wraps).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct Frac {
    num: i128,
    den: i128,
}

impl Default for Frac {
    fn default() -> Self {
        Frac { num: 0, den: 1 }
    }
}

fn gcd_i128(a: i128, b: i128) -> i128 {
    let (mut a, mut b) = (a.unsigned_abs(), b.unsigned_abs());
    while b != 0 {
        let r = a % b;
        a = b;
        b = r;
    }
    a as i128
}

impl Frac {
    fn new(num: i128, den: i128) -> Option<Frac> {
        if den == 0 {
            return None;
        }
        if num == 0 {
            return Some(Frac::default());
        }
        let g = gcd_i128(num, den);
        let (mut n, mut d) = (num / g, den / g);
        if d < 0 {
            n = n.checked_neg()?;
            d = -d;
        }
        Some(Frac { num: n, den: d })
    }

    /// Parse the canonical str(Fraction) text: "n" or "n/d".
    fn parse(text: &str) -> Option<Frac> {
        match text.split_once('/') {
            Some((n, d)) => Frac::new(n.trim().parse().ok()?, d.trim().parse().ok()?),
            None => Frac::new(text.trim().parse().ok()?, 1),
        }
    }

    /// Exact value of a Decimal: mantissa / 10^scale.
    fn from_decimal(d: Decimal) -> Option<Frac> {
        let den = 10i128.checked_pow(d.scale())?;
        Frac::new(d.mantissa(), den)
    }

    /// The stored value of one ledger field (Q6): the *_frac text when
    /// present, else the Numeric column's text (pre-122 rows).
    fn from_stored(frac: &Option<String>, numeric_text: &str) -> Option<Frac> {
        match frac {
            Some(text) => Frac::parse(text),
            None => Frac::from_decimal(dec_from_text(numeric_text)),
        }
    }

    fn add(self, other: Frac) -> Option<Frac> {
        let g = gcd_i128(self.den, other.den);
        let (d1, d2) = (self.den / g, other.den / g);
        let n = self
            .num
            .checked_mul(d2)?
            .checked_add(other.num.checked_mul(d1)?)?;
        let d = d1.checked_mul(other.den)?;
        Frac::new(n, d)
    }

    fn sub(self, other: Frac) -> Option<Frac> {
        self.add(Frac {
            num: other.num.checked_neg()?,
            den: other.den,
        })
    }

    fn to_f64(self) -> f64 {
        self.num as f64 / self.den as f64
    }
}

/// One ledger field as an f64 for a display response: the exact stored
/// value (Q6), converted only at the response edge.
fn stored_to_f64(frac: &Option<String>, numeric_text: &str) -> f64 {
    Frac::from_stored(frac, numeric_text).map_or(0.0, Frac::to_f64)
}

#[derive(sqlx::FromRow)]
struct ExchangeEventRow {
    id: i64,
    kind: String,
    borrower_bot_id: i32,
    borrower_points: String,
    borrower_points_frac: Option<String>,
}

#[derive(sqlx::FromRow)]
struct ExchangeLegRow {
    event_id: i64,
    lender_bot_id: i32,
    slots: i32,
    points: String,
    dust_spent: String,
    dust_created: String,
    points_frac: Option<String>,
    dust_spent_frac: Option<String>,
    dust_created_frac: Option<String>,
}

#[derive(Clone, Default)]
struct ExchangeDerived {
    net_borrowed_slots: i64,
    points_gained: Frac,
    points_surrendered: Frac,
    dust_balance: Frac,
    effective_pct: Frac,
}

fn dec_from_text(text: &str) -> Decimal {
    text.parse::<Decimal>().unwrap_or(Decimal::ZERO)
}

fn dec_to_f64(d: Decimal) -> f64 {
    d.to_string().parse::<f64>().unwrap_or(0.0)
}

/// Replay the group's ledger events over `bots` (the derivation's
/// participants: target % via Python's str(float) repr, like the counting
/// resolver). Bots with no ledger rows derive to their configured values.
fn derive_exchange_states(
    events: &[ExchangeEventRow],
    legs: &[ExchangeLegRow],
    bots: &[&BotRow],
) -> Option<HashMap<i32, ExchangeDerived>> {
    let mut legs_by_event: HashMap<i64, Vec<&ExchangeLegRow>> = HashMap::new();
    for leg in legs {
        legs_by_event.entry(leg.event_id).or_default().push(leg);
    }
    let mut gained: HashMap<i32, Frac> = HashMap::new();
    let mut surrendered: HashMap<i32, Frac> = HashMap::new();
    let mut dust: HashMap<i32, Frac> = HashMap::new();
    let mut net: HashMap<i32, i64> = HashMap::new();
    for event in events {
        let sign: i64 = match event.kind.as_str() {
            "borrow" => 1,
            "giveback_reversal" => -1,
            _ => continue,
        };
        let borrower_points =
            Frac::from_stored(&event.borrower_points_frac, &event.borrower_points)?;
        let gained_entry = gained.entry(event.borrower_bot_id).or_default();
        *gained_entry = if sign > 0 {
            gained_entry.add(borrower_points)?
        } else {
            gained_entry.sub(borrower_points)?
        };
        *net.entry(event.borrower_bot_id).or_default() += sign;
        if let Some(event_legs) = legs_by_event.get(&event.id) {
            for leg in event_legs {
                let points = Frac::from_stored(&leg.points_frac, &leg.points)?;
                let surrendered_entry = surrendered.entry(leg.lender_bot_id).or_default();
                *surrendered_entry = if sign > 0 {
                    surrendered_entry.add(points)?
                } else {
                    surrendered_entry.sub(points)?
                };
                let dust_delta = Frac::from_stored(&leg.dust_created_frac, &leg.dust_created)?
                    .sub(Frac::from_stored(&leg.dust_spent_frac, &leg.dust_spent)?)?;
                let dust_entry = dust.entry(leg.lender_bot_id).or_default();
                *dust_entry = if sign > 0 {
                    dust_entry.add(dust_delta)?
                } else {
                    dust_entry.sub(dust_delta)?
                };
                *net.entry(leg.lender_bot_id).or_default() -= sign * i64::from(leg.slots);
            }
        }
    }
    let mut out = HashMap::new();
    for bot in bots {
        let target = match bot.bot_rebalancer_target_pct {
            Some(t) => Frac::from_decimal(dec_from_text(&py_repr_float(t)))?,
            None => Frac::default(),
        };
        let g = gained.get(&bot.id).copied().unwrap_or_default();
        let s = surrendered.get(&bot.id).copied().unwrap_or_default();
        out.insert(
            bot.id,
            ExchangeDerived {
                net_borrowed_slots: net.get(&bot.id).copied().unwrap_or(0),
                points_gained: g,
                points_surrendered: s,
                dust_balance: dust.get(&bot.id).copied().unwrap_or_default(),
                effective_pct: target.add(g)?.sub(s)?,
            },
        );
    }
    Some(out)
}

/// Load the group's full ledger (events + legs), oldest first, scoped by
/// account_id AND group_id in the query itself. None on any read failure:
/// the GET then serves nulls for the derived figures ("not computable"),
/// never fabricated identity numbers.
async fn load_exchange_states(
    state: &AppState,
    account_id: i32,
    group_id: i32,
    bots: &[&BotRow],
) -> Option<HashMap<i32, ExchangeDerived>> {
    let events: Vec<ExchangeEventRow> = sqlx::query_as(
        "SELECT id, kind, borrower_bot_id, borrower_points::text AS borrower_points, \
         borrower_points_frac \
         FROM trading.deal_exchange_events WHERE account_id = $1 AND group_id = $2 \
         ORDER BY id",
    )
    .bind(account_id)
    .bind(group_id)
    .fetch_all(&state.db)
    .await
    .ok()?;
    let ids: Vec<i64> = events.iter().map(|e| e.id).collect();
    let legs: Vec<ExchangeLegRow> = sqlx::query_as(
        "SELECT event_id, lender_bot_id, slots, points::text AS points, \
         dust_spent::text AS dust_spent, dust_created::text AS dust_created, \
         points_frac, dust_spent_frac, dust_created_frac \
         FROM trading.deal_exchange_legs WHERE event_id = ANY($1) ORDER BY id",
    )
    .bind(&ids)
    .fetch_all(&state.db)
    .await
    .ok()?;
    derive_exchange_states(&events, &legs, bots)
}

#[cfg(test)]
mod deal_exchange_frac_tests {
    use super::*;

    fn bot(id: i32, target: Option<f64>) -> BotRow {
        BotRow {
            id,
            user_id: None,
            name: None,
            description: None,
            account_id: None,
            exchange_type: None,
            market_type: None,
            strategy_type: None,
            strategy_config: None,
            product_id: None,
            product_ids: None,
            split_budget_across_pairs: None,
            is_active: None,
            check_interval_seconds: None,
            reserved_btc_balance: None,
            reserved_usd_balance: None,
            budget_percentage: None,
            created_at: None,
            updated_at: None,
            last_signal_check: None,
            bot_rebalancer_enabled: None,
            bot_rebalancer_target_pct: target,
            reserved_usd_for_longs: None,
            reserved_btc_for_shorts: None,
            soft_ceiling_effective_max: None,
            soft_ceiling_dynamic_max: None,
            webhook_token: None,
            total_running_seconds: None,
            last_started_at: None,
            link_group_id: None,
        }
    }

    fn borrow_event(frac: bool) -> (ExchangeEventRow, ExchangeLegRow) {
        // The Q6 case's first event: A borrows 1/3 from B; B surrenders
        // one slot worth 2/3 and holds 1/3 dust. Numeric columns carry
        // the rounded copies (0.333333 / 0.666667).
        let f = |s: &str| if frac { Some(s.to_string()) } else { None };
        (
            ExchangeEventRow {
                id: 1,
                kind: "borrow".to_string(),
                borrower_bot_id: 1,
                borrower_points: "0.333333".to_string(),
                borrower_points_frac: f("1/3"),
            },
            ExchangeLegRow {
                event_id: 1,
                lender_bot_id: 2,
                slots: 1,
                points: "0.666667".to_string(),
                dust_spent: "0.000000".to_string(),
                dust_created: "0.333333".to_string(),
                points_frac: f("2/3"),
                dust_spent_frac: f("0"),
                dust_created_frac: f("1/3"),
            },
        )
    }

    #[test]
    fn frac_parse_and_arithmetic_are_exact() {
        let third = Frac::parse("1/3").expect("parse 1/3");
        assert_eq!(third.add(Frac::parse("1/6").unwrap()), Frac::parse("1/2"));
        assert_eq!(third.sub(third), Some(Frac::default()));
        assert_eq!(Frac::parse("2"), Frac::new(2, 1));
        assert_eq!(Frac::parse("-1/3").unwrap().num, -1);
        // from_stored prefers the frac text; NULL falls back to the
        // Numeric value with its stored (rounded) semantics intact.
        assert_eq!(
            Frac::from_stored(&Some("1/3".to_string()), "0.333333"),
            Frac::parse("1/3")
        );
        assert_eq!(
            Frac::from_stored(&None, "0.333333"),
            Frac::new(333333, 1000000)
        );
    }

    #[test]
    fn derive_uses_frac_columns_for_thirds() {
        let bots = [bot(1, Some(1.0)), bot(2, Some(2.0)), bot(3, Some(1.0))];
        let refs: Vec<&BotRow> = bots.iter().collect();
        let (event, leg) = borrow_event(true);
        let states = derive_exchange_states(&[event], &[leg], &refs).expect("derive");
        assert_eq!(states[&2].dust_balance, Frac::parse("1/3").unwrap());
        assert_eq!(states[&2].effective_pct, Frac::parse("4/3").unwrap());
        assert_eq!(states[&1].effective_pct, Frac::parse("4/3").unwrap());
        assert_eq!(states[&1].net_borrowed_slots, 1);
        assert_eq!(states[&2].net_borrowed_slots, -1);
        // Conservation, exact: sum(eff) + sum(dust) == sum(targets) == 4.
        let total = states.values().fold(Frac::default(), |acc, s| {
            acc.add(s.effective_pct)
                .unwrap()
                .add(s.dust_balance)
                .unwrap()
        });
        assert_eq!(total, Frac::new(4, 1).unwrap());
    }

    #[test]
    fn derive_without_frac_columns_keeps_stored_semantics() {
        let bots = [bot(1, Some(1.0)), bot(2, Some(2.0)), bot(3, Some(1.0))];
        let refs: Vec<&BotRow> = bots.iter().collect();
        let (event, leg) = borrow_event(false);
        let states = derive_exchange_states(&[event], &[leg], &refs).expect("derive");
        assert_eq!(states[&2].dust_balance, Frac::new(333333, 1000000).unwrap());
    }

    #[test]
    fn derive_survives_adversarial_targets() {
        // 17-significant-digit float targets (API-reachable, not
        // slider-reachable) and coprime max_deals denominators: the
        // checked, cross-cancelled i128 arithmetic must not overflow
        // or fail — Python's Fraction handles these exactly, so the
        // mirror must derive, not fail soft.
        let bots = [
            bot(1, Some(0.30000000000000004)),
            bot(2, Some(0.7000000000000001)),
            bot(3, Some(0.12345678901234567)),
        ];
        let refs: Vec<&BotRow> = bots.iter().collect();
        let (event, mut leg) = borrow_event(true);
        leg.points_frac = Some("7500000000000001/25000000000000000".to_string());
        leg.dust_created_frac = Some("1/7".to_string());
        let mut events = vec![event];
        for i in 0..12 {
            events.push(ExchangeEventRow {
                id: 10 + i,
                kind: "borrow".to_string(),
                borrower_bot_id: 2,
                borrower_points: "0.000000".to_string(),
                borrower_points_frac: Some("12345678901234567/100000000000000000".to_string()),
            });
        }
        let states = derive_exchange_states(&events, &[leg], &refs);
        assert!(states.is_some(), "adversarial derivation must not fail");
    }
}

/// `get_configured_max_concurrent_deals` (soft_ceiling_config.py): the
/// first truthy of max_concurrent_deals / max_concurrent_positions, else 1.
/// None when the stored config cannot yield an int (Python raises; the
/// Python GET's helper reports None the same way).
fn configured_max_deals(bot: &BotRow) -> Option<i64> {
    let Some(cfg) = &bot.strategy_config else {
        return Some(1);
    };
    let obj = cfg.as_object()?;
    for key in ["max_concurrent_deals", "max_concurrent_positions"] {
        if let Some(v) = obj.get(key).filter(|v| py_truthy(v)) {
            return match v {
                Value::Bool(b) => Some(i64::from(*b)),
                Value::Number(n) => n.as_i64().or_else(|| n.as_f64().map(|f| f as i64)),
                Value::String(s) => s.trim().parse::<i64>().ok(),
                _ => None,
            };
        }
    }
    Some(1)
}

/// The per-bot deal-exchange response fields. `states` None = the group's
/// derivation failed: every derived figure is null ("not computable",
/// synthesis §9), never a fabricated number. With a state, a bot with no
/// configured target still gets null for the effective % (no basis).
fn exchange_fields(
    bot: &BotRow,
    states: Option<&HashMap<i32, ExchangeDerived>>,
) -> Vec<(&'static str, Value)> {
    let configured = configured_max_deals(bot);
    let configured_json = configured.map_or(Value::Null, |m| json!(m));
    let Some(st) = states.and_then(|map| map.get(&bot.id)) else {
        return vec![
            ("configured_max_deals", configured_json),
            ("effective_max_deals", Value::Null),
            ("deal_exchange_net_slots", Value::Null),
            ("deal_exchange_points_gained", Value::Null),
            ("deal_exchange_points_surrendered", Value::Null),
            ("deal_exchange_dust_balance", Value::Null),
            ("deal_exchange_effective_pct", Value::Null),
        ];
    };
    vec![
        ("configured_max_deals", configured_json),
        (
            "effective_max_deals",
            configured.map_or(Value::Null, |m| json!((m + st.net_borrowed_slots).max(0))),
        ),
        ("deal_exchange_net_slots", json!(st.net_borrowed_slots)),
        (
            "deal_exchange_points_gained",
            json!(st.points_gained.to_f64()),
        ),
        (
            "deal_exchange_points_surrendered",
            json!(st.points_surrendered.to_f64()),
        ),
        (
            "deal_exchange_dust_balance",
            json!(st.dust_balance.to_f64()),
        ),
        (
            "deal_exchange_effective_pct",
            if bot.bot_rebalancer_target_pct.is_some() {
                json!(st.effective_pct.to_f64())
            } else {
                Value::Null
            },
        ),
    ]
}

/// GET /api/bots/rebalancer: currency groups for an accessible account.
async fn get_rebalancer_state(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let map = raw_query_map(query.as_deref());
    let mut errors = Errors::default();
    let account_id = query_req_int(&map, &mut errors, "account_id");
    errors.finish()?;
    let account_id = id_i32(account_id.expect("validated"))?;

    let accessible = accessible_account_ids(&state.db, user.user.id).await?;
    if !accessible.contains(&account_id) {
        return Err(ApiError::not_found("Account not found"));
    }
    let bots: Vec<BotRow> = sqlx::query_as(&format!(
        "SELECT {BOT_COLUMNS} FROM trading.bots WHERE account_id = $1"
    ))
    .bind(account_id)
    .fetch_all(&state.db)
    .await?;
    let groups: Vec<RebalancerGroupRow> = sqlx::query_as(
        "SELECT id, base_currency, max_total_pct, overweight_tolerance_pct, enabled, adaptive_enabled, \
         adaptive_intensity, max_floor_pct, dynamic_max_enabled, dynamic_max_suggest_only, \
         dm_effective_max_pct, dm_stress, dm_calm_streak, dm_state, dm_computed_at, \
         deal_exchange_enabled \
         FROM trading.bot_rebalancer_groups WHERE account_id = $1",
    )
    .bind(account_id)
    .fetch_all(&state.db)
    .await?;
    let group_map: HashMap<&str, &RebalancerGroupRow> = groups
        .iter()
        .map(|g| (g.base_currency.as_str(), g))
        .collect();

    let mut by_currency: HashMap<String, Vec<&BotRow>> = HashMap::new();
    let mut junction_cache: HashMap<i32, Vec<String>> = HashMap::new();
    for bot in &bots {
        let junction = bot_junction_pairs(&state, bot.id).await?;
        let quote = quote_currency(&trading_pairs(&junction, bot));
        junction_cache.insert(bot.id, junction);
        by_currency.entry(quote).or_default().push(bot);
    }
    let mut currencies: Vec<String> = by_currency.keys().cloned().collect();
    currencies.sort();
    let mut out = Vec::new();
    for currency in currencies {
        let group = group_map.get(currency.as_str());
        // Soft-block v1.1: server-authoritative effective weights (zero-weight
        // redistribution). Fails open to soft_blocked=false / effective_pct=None.
        let weights = effective_rebalancer_weights(
            &state,
            account_id,
            &currency,
            &by_currency[&currency],
            &junction_cache,
        )
        .await;
        // Deal-exchange derived figures for this group (Step 1d): one
        // derivation over the group's scoped ledger; identity for bots
        // with no exchange activity, nulls if the derivation failed. No
        // group row = identity by definition (empty-ledger derivation).
        let exchange_states: Option<HashMap<i32, ExchangeDerived>> = match group {
            Some(g) => {
                load_exchange_states(&state, account_id, g.id, &by_currency[&currency]).await
            }
            None => derive_exchange_states(&[], &[], &by_currency[&currency]),
        };
        let mut bot_list = Vec::new();
        for bot in &by_currency[&currency] {
            let junction = junction_cache.get(&bot.id).cloned().unwrap_or_default();
            let mut dumped = bot_response(bot, &junction, 0, 0, 0, 0, false, None)?;
            if let Value::Object(map) = &mut dumped {
                match weights.get(&bot.id) {
                    Some((soft_blocked, effective_pct)) => {
                        map.insert("soft_blocked".to_string(), json!(*soft_blocked));
                        map.insert("effective_pct".to_string(), json!(*effective_pct));
                    }
                    None => {
                        map.insert("soft_blocked".to_string(), json!(false));
                        map.insert("effective_pct".to_string(), Value::Null);
                    }
                }
                for (key, value) in exchange_fields(bot, exchange_states.as_ref()) {
                    map.insert(key.to_string(), value);
                }
            }
            bot_list.push(dumped);
        }
        // Mirror app/bot_routers/bot_rebalancer_router.py::get_rebalancer_state:
        // floor falls back to the ceiling unless it is a finite number > 0.
        let ceiling = group.map_or(100.0, |g| g.max_total_pct);
        let floor = group
            .and_then(|g| g.max_floor_pct)
            .filter(|f| f.is_finite() && *f > 0.0)
            .unwrap_or(ceiling);
        // Stored pass status when all five dm_* columns are non-NULL, else
        // the same cold defaults Python serves with no pass history.
        let stored: Option<(f64, f64, i32, String)> = group.and_then(|g| {
            match (
                g.dm_effective_max_pct,
                g.dm_stress,
                g.dm_calm_streak,
                g.dm_state.clone(),
                g.dm_computed_at,
            ) {
                (Some(eff), Some(stress), Some(streak), Some(state), Some(_)) => {
                    Some((eff, stress, streak, state))
                }
                _ => None,
            }
        });
        out.push(json!({
            "base_currency": currency,
            "max_total_pct": ceiling,
            "overweight_tolerance_pct": group.map_or(5.0, |g| g.overweight_tolerance_pct),
            "enabled": group.is_none_or(|g| g.enabled),
            "adaptive_enabled": group.is_some_and(|g| g.adaptive_enabled),
            "deal_exchange_enabled": group.is_some_and(|g| g.deal_exchange_enabled),
            "adaptive_intensity": group.map_or("medium".to_string(), |g| g.adaptive_intensity.clone()),
            "max_floor_pct": floor,
            "dynamic_max_enabled": group.is_some_and(|g| g.dynamic_max_enabled),
            "dynamic_max_suggest_only": group.is_none_or(|g| g.dynamic_max_suggest_only),
            "effective_max_pct": stored.as_ref().map_or(ceiling, |(eff, _, _, _)| *eff),
            "stress": stored.as_ref().map_or(0.0, |(_, stress, _, _)| *stress),
            "calm_streak": stored.as_ref().map_or(0, |(_, _, streak, _)| *streak),
            "dynamic_max_state": stored.as_ref().map_or("holding".to_string(), |(_, _, _, s)| s.clone()),
            "bots": bot_list,
        }));
    }
    Ok(Json(Value::Array(out)))
}

#[derive(sqlx::FromRow)]
struct LedgerEventRow {
    id: i64,
    group_id: i32,
    base_currency: Option<String>,
    kind: String,
    cycle_key: String,
    borrower_bot_id: i32,
    borrower_points: String,
    borrower_points_frac: Option<String>,
    dust_after: Option<String>,
    reverses_event_id: Option<i64>,
    created_at: Option<NaiveDateTime>,
}

#[derive(sqlx::FromRow)]
struct LedgerLegRow {
    event_id: i64,
    lender_bot_id: i32,
    slots: i32,
    points: String,
    dust_spent: String,
    dust_created: String,
    points_frac: Option<String>,
    dust_spent_frac: Option<String>,
    dust_created_frac: Option<String>,
}

/// GET /api/bots/rebalancer/ledger: paginated deal-exchange ledger for one
/// account, newest first, events with their lender legs. Mirror of
/// bot_rebalancer_router.get_deal_exchange_ledger (Step 1d: born dual-stack
/// so the audit panel reads the same shape whichever stack serves it).
/// Every query is scoped by account_id in the query itself — another
/// account's events never load, even when their group_id points at this
/// account's group (the group join is account-matched too).
async fn get_deal_exchange_ledger(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let account_id = p.query_req_int("account_id");
    let group_id = p.query_opt_int("group_id");
    let limit = p.query_int("limit", 50, Some(1), Some(200));
    let offset = p.query_int("offset", 0, Some(0), None);
    p.finish()?;
    let account_id = id_i32(account_id.expect("validated"))?;
    let group_id = group_id.map(id_i32).transpose()?;

    let accessible = accessible_account_ids(&state.db, user.user.id).await?;
    if !accessible.contains(&account_id) {
        return Err(ApiError::not_found("Account not found"));
    }

    let mut count_sql =
        String::from("SELECT COUNT(*) FROM trading.deal_exchange_events WHERE account_id = $1");
    if group_id.is_some() {
        count_sql.push_str(" AND group_id = $2");
    }
    let mut count_q = sqlx::query_as::<_, (i64,)>(&count_sql).bind(account_id);
    if let Some(g) = group_id {
        count_q = count_q.bind(g);
    }
    let (total,) = count_q.fetch_one(&state.db).await?;

    let mut sql = String::from(
        "SELECT e.id, e.group_id, g.base_currency, e.kind, e.cycle_key, \
         e.borrower_bot_id, e.borrower_points::text AS borrower_points, \
         e.borrower_points_frac, \
         e.dust_after::text AS dust_after, e.reverses_event_id, e.created_at \
         FROM trading.deal_exchange_events e \
         LEFT JOIN trading.bot_rebalancer_groups g \
         ON g.id = e.group_id AND g.account_id = e.account_id \
         WHERE e.account_id = $1",
    );
    let mut n = 1;
    if group_id.is_some() {
        n += 1;
        sql.push_str(&format!(" AND e.group_id = ${n}"));
    }
    sql.push_str(&format!(
        " ORDER BY e.id DESC LIMIT ${} OFFSET ${}",
        n + 1,
        n + 2
    ));
    let mut q = sqlx::query_as::<_, LedgerEventRow>(&sql).bind(account_id);
    if let Some(g) = group_id {
        q = q.bind(g);
    }
    let rows = q.bind(limit).bind(offset).fetch_all(&state.db).await?;

    let ids: Vec<i64> = rows.iter().map(|r| r.id).collect();
    let legs: Vec<LedgerLegRow> = sqlx::query_as(
        "SELECT event_id, lender_bot_id, slots, points::text AS points, \
         dust_spent::text AS dust_spent, dust_created::text AS dust_created, \
         points_frac, dust_spent_frac, dust_created_frac \
         FROM trading.deal_exchange_legs WHERE event_id = ANY($1) ORDER BY id",
    )
    .bind(&ids)
    .fetch_all(&state.db)
    .await?;
    let mut legs_by_event: HashMap<i64, Vec<Value>> = HashMap::new();
    for leg in legs {
        legs_by_event.entry(leg.event_id).or_default().push(json!({
            "lender_bot_id": leg.lender_bot_id,
            "slots": leg.slots,
            "points": stored_to_f64(&leg.points_frac, &leg.points),
            "dust_spent": stored_to_f64(&leg.dust_spent_frac, &leg.dust_spent),
            "dust_created": stored_to_f64(&leg.dust_created_frac, &leg.dust_created),
        }));
    }
    let events: Vec<Value> = rows
        .into_iter()
        .map(|r| {
            json!({
                "id": r.id,
                "group_id": r.group_id,
                "base_currency": r.base_currency,
                "kind": r.kind,
                "cycle_key": r.cycle_key,
                "borrower_bot_id": r.borrower_bot_id,
                "borrower_points": stored_to_f64(&r.borrower_points_frac, &r.borrower_points),
                "dust_after": r.dust_after.as_deref().map(|t| dec_to_f64(dec_from_text(t))),
                "reverses_event_id": r.reverses_event_id,
                "created_at": r.created_at.map(|d| isoformat(&d)),
                "legs": legs_by_event.remove(&r.id).unwrap_or_default(),
            })
        })
        .collect();
    Ok(Json(json!({
        "events": events,
        "total": total,
        "limit": limit,
        "offset": offset,
    })))
}

/// PUT /api/bots/rebalancer: upsert the group, apply slot budgets.
async fn save_rebalancer(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    struct Slot {
        bot_id: i64,
        enabled: bool,
        target_pct: f64,
    }
    let (
        account_id,
        base_currency,
        max_total_pct,
        overweight_tol,
        adaptive_enabled,
        deal_exchange_enabled,
        adaptive_intensity,
        max_floor_pct,
        dynamic_max_enabled,
        dynamic_max_suggest_only,
        slots,
    ) = match &obj {
        None => (
            None, None, None, None, None, None, None, None, None, None, None,
        ),
        Some(o) => {
            let whole = o.clone();
            let account_id = jbody::req_int(&mut errors, o, &whole, "account_id", None, None);
            let base_currency = jbody::req_str(&mut errors, o, &whole, "base_currency");
            let max_total_pct =
                jbody::req_float(&mut errors, o, &whole, "max_total_pct", None, None);
            let overweight_tol = jbody::opt_float_default(
                &mut errors,
                o,
                "overweight_tolerance_pct",
                5.0,
                None,
                None,
            );
            let adaptive_enabled = jbody::opt_bool_present(&mut errors, o, "adaptive_enabled");
            // Deal exchange opt-in (Step 1f): None = leave unchanged,
            // mirrors BotRebalancerSaveRequest.deal_exchange_enabled.
            let deal_exchange_enabled =
                jbody::opt_bool_present(&mut errors, o, "deal_exchange_enabled");
            let adaptive_intensity = jbody::opt_str(&mut errors, o, "adaptive_intensity");
            // Dynamic max allocation (migration 109): all optional, None =
            // leave unchanged — mirrors BotRebalancerSaveRequest.
            let max_floor_pct =
                jbody::opt_float_present(&mut errors, o, "max_floor_pct", None, None);
            let dynamic_max_enabled =
                jbody::opt_bool_present(&mut errors, o, "dynamic_max_enabled");
            let dynamic_max_suggest_only =
                jbody::opt_bool_present(&mut errors, o, "dynamic_max_suggest_only");
            let slots: Option<Vec<Slot>> = match o.get("bots") {
                None => {
                    errors.push(json!({"type": "missing", "loc": ["body", "bots"],
                        "msg": "Field required", "input": whole}));
                    None
                }
                Some(Value::Array(items)) => {
                    let mut out = Vec::new();
                    let mut ok = true;
                    for (i, item) in items.iter().enumerate() {
                        match item.as_object() {
                            None => {
                                errors.push(json!({"type": "model_attributes_type",
                                    "loc": ["body", "bots", i],
                                    "msg": "Input should be a valid dictionary or object to extract fields from",
                                    "input": item}));
                                ok = false;
                            }
                            Some(slot) => {
                                let bot_id = jbody::req_int(
                                    &mut errors,
                                    slot,
                                    item.as_object().expect("object"),
                                    "bot_id",
                                    None,
                                    None,
                                );
                                // NOTE: nested loc shapes below mirror pydantic;
                                // the suite only sends valid slots here.
                                let enabled = match slot.get("enabled") {
                                    Some(v) => match jbody::parse_lax_bool(v) {
                                        Ok(b) => Some(b),
                                        Err(_) => {
                                            errors.push(json!({"type": "bool_parsing",
                                                "loc": ["body", "bots", i, "enabled"],
                                                "msg": "Input should be a valid boolean, unable to interpret input",
                                                "input": v}));
                                            ok = false;
                                            None
                                        }
                                    },
                                    None => {
                                        errors.push(json!({"type": "missing",
                                            "loc": ["body", "bots", i, "enabled"],
                                            "msg": "Field required", "input": item}));
                                        ok = false;
                                        None
                                    }
                                };
                                let target_pct = match slot.get("target_pct") {
                                    Some(v) => match jbody::parse_lax_float(v) {
                                        Ok(f) => Some(f),
                                        Err(_) => {
                                            errors.push(json!({"type": "float_parsing",
                                                "loc": ["body", "bots", i, "target_pct"],
                                                "msg": "Input should be a valid number, unable to parse string as a number",
                                                "input": v}));
                                            ok = false;
                                            None
                                        }
                                    },
                                    None => {
                                        errors.push(json!({"type": "missing",
                                            "loc": ["body", "bots", i, "target_pct"],
                                            "msg": "Field required", "input": item}));
                                        ok = false;
                                        None
                                    }
                                };
                                match (bot_id, enabled, target_pct) {
                                    (Some(b), Some(e), Some(t)) => out.push(Slot {
                                        bot_id: b,
                                        enabled: e,
                                        target_pct: t,
                                    }),
                                    _ => {
                                        ok = false;
                                    }
                                }
                            }
                        }
                    }
                    ok.then_some(out)
                }
                Some(v) => {
                    errors.push(json!({"type": "list_type", "loc": ["body", "bots"],
                        "msg": "Input should be a valid list", "input": v}));
                    None
                }
            };
            (
                account_id,
                base_currency,
                max_total_pct,
                overweight_tol,
                adaptive_enabled,
                deal_exchange_enabled,
                adaptive_intensity,
                max_floor_pct,
                dynamic_max_enabled,
                dynamic_max_suggest_only,
                slots,
            )
        }
    };
    errors.finish()?;
    let (
        account_id,
        base_currency,
        max_total_pct,
        overweight_tol,
        adaptive_enabled,
        deal_exchange_enabled,
        adaptive_intensity,
        max_floor_pct,
        dynamic_max_enabled,
        dynamic_max_suggest_only,
        slots,
    ) = (
        account_id.expect("validated"),
        base_currency.expect("validated"),
        max_total_pct.expect("validated"),
        overweight_tol.expect("validated"),
        adaptive_enabled.expect("validated"),
        deal_exchange_enabled.expect("validated"),
        adaptive_intensity.expect("validated"),
        max_floor_pct.expect("validated"),
        dynamic_max_enabled.expect("validated"),
        dynamic_max_suggest_only.expect("validated"),
        slots.expect("validated"),
    );
    let account_id = id_i32(account_id)?;

    let owned: Option<(i32,)> =
        sqlx::query_as("SELECT id FROM trading.accounts WHERE id = $1 AND user_id = $2")
            .bind(account_id)
            .bind(user.user.id)
            .fetch_optional(&state.db)
            .await?;
    if owned.is_none() {
        return Err(ApiError::forbidden("Not your account"));
    }
    if !(max_total_pct > 0.0 && max_total_pct <= 300.0) {
        return Err(ApiError::bad_request(
            "max_total_pct must be between 1 and 300",
        ));
    }
    let total: f64 = slots
        .iter()
        .filter(|s| s.enabled)
        .map(|s| s.target_pct)
        .sum();
    if total > max_total_pct + 0.01 {
        return Err(ApiError::bad_request(format!(
            "Total allocation {total:.1}% exceeds max_total_pct {max_total_pct:.1}%"
        )));
    }
    // Mirror save_rebalancer: floor range, then floor <= ceiling. Called in
    // each branch after the intensity check so multi-fault precedence matches
    // Python (intensity 400 before floor 400 before bot-ownership 403).
    let validate_floor = |floor: f64| -> Result<(), ApiError> {
        if !(floor > 0.0 && floor <= 300.0) {
            return Err(ApiError::bad_request(
                "max_floor_pct must be between 1 and 300",
            ));
        }
        if floor > max_total_pct {
            return Err(ApiError::bad_request(
                "max_floor_pct must be less than or equal to max_total_pct",
            ));
        }
        Ok(())
    };

    // Mirror Python's single-commit save: everything below runs in one
    // transaction so a rejected request persists nothing (Python validates
    // pre-commit and rolls back). Dropping tx without commit rolls back.
    let mut tx = state.db.begin().await?;
    let group: Option<(i32,)> = sqlx::query_as(
        "SELECT id FROM trading.bot_rebalancer_groups WHERE account_id = $1 AND base_currency = $2",
    )
    .bind(account_id)
    .bind(&base_currency)
    .fetch_optional(&mut *tx)
    .await?;
    if let Some((gid,)) = group {
        sqlx::query(
            "UPDATE trading.bot_rebalancer_groups SET max_total_pct = $1, \
             overweight_tolerance_pct = $2, enabled = TRUE WHERE id = $3",
        )
        .bind(max_total_pct)
        .bind(overweight_tol)
        .bind(gid)
        .execute(&mut *tx)
        .await?;
        if let Some(ae) = adaptive_enabled {
            sqlx::query(
                "UPDATE trading.bot_rebalancer_groups SET adaptive_enabled = $1 WHERE id = $2",
            )
            .bind(ae)
            .bind(gid)
            .execute(&mut *tx)
            .await?;
        }
        if let Some(dx) = deal_exchange_enabled {
            sqlx::query(
                "UPDATE trading.bot_rebalancer_groups SET deal_exchange_enabled = $1 WHERE id = $2",
            )
            .bind(dx)
            .bind(gid)
            .execute(&mut *tx)
            .await?;
        }
        if let Some(ai) = adaptive_intensity.as_deref() {
            let intensity = ai.trim().to_lowercase();
            if !ADAPTIVE_INTENSITIES.contains(&intensity.as_str()) {
                return Err(ApiError::bad_request(format!(
                    "adaptive_intensity must be one of {}",
                    ADAPTIVE_INTENSITIES.join(", ")
                )));
            }
            sqlx::query(
                "UPDATE trading.bot_rebalancer_groups SET adaptive_intensity = $1 WHERE id = $2",
            )
            .bind(&intensity)
            .bind(gid)
            .execute(&mut *tx)
            .await?;
        }
        // Dynamic max: absent fields leave the row unchanged (None = unchanged).
        if let Some(floor) = max_floor_pct {
            validate_floor(floor)?;
            sqlx::query(
                "UPDATE trading.bot_rebalancer_groups SET max_floor_pct = $1 WHERE id = $2",
            )
            .bind(floor)
            .bind(gid)
            .execute(&mut *tx)
            .await?;
        }
        if let Some(dme) = dynamic_max_enabled {
            sqlx::query(
                "UPDATE trading.bot_rebalancer_groups SET dynamic_max_enabled = $1 WHERE id = $2",
            )
            .bind(dme)
            .bind(gid)
            .execute(&mut *tx)
            .await?;
        }
        if let Some(dms) = dynamic_max_suggest_only {
            sqlx::query(
                "UPDATE trading.bot_rebalancer_groups SET dynamic_max_suggest_only = $1 WHERE id = $2",
            )
            .bind(dms)
            .bind(gid)
            .execute(&mut *tx)
            .await?;
        }
    } else {
        if let Some(ai) = adaptive_intensity.as_deref() {
            let intensity = ai.trim().to_lowercase();
            if !ADAPTIVE_INTENSITIES.contains(&intensity.as_str()) {
                return Err(ApiError::bad_request(format!(
                    "adaptive_intensity must be one of {}",
                    ADAPTIVE_INTENSITIES.join(", ")
                )));
            }
        }
        let intensity = adaptive_intensity
            .as_deref()
            .map(|s| s.trim().to_lowercase())
            .unwrap_or_else(|| "medium".to_string());
        // Unset dynamic fields fall back to the column defaults Python's
        // insert path gets (floor NULL, disabled, suggest-only on).
        if let Some(floor) = max_floor_pct {
            validate_floor(floor)?;
        }
        sqlx::query(
            "INSERT INTO trading.bot_rebalancer_groups (account_id, base_currency, max_total_pct, \
             overweight_tolerance_pct, enabled, adaptive_enabled, deal_exchange_enabled, adaptive_intensity, \
             max_floor_pct, dynamic_max_enabled, dynamic_max_suggest_only) \
             VALUES ($1, $2, $3, $4, TRUE, $5, $6, $7, $8, $9, $10)",
        )
        .bind(account_id)
        .bind(&base_currency)
        .bind(max_total_pct)
        .bind(overweight_tol)
        .bind(adaptive_enabled.unwrap_or(false))
        .bind(deal_exchange_enabled.unwrap_or(false))
        .bind(&intensity)
        .bind(max_floor_pct)
        .bind(dynamic_max_enabled.unwrap_or(false))
        .bind(dynamic_max_suggest_only.unwrap_or(true))
        .execute(&mut *tx)
        .await?;
    }

    let mut bot_ids: Vec<i32> = Vec::with_capacity(slots.len());
    for s in &slots {
        bot_ids.push(id_i32(s.bot_id)?);
    }
    if !bot_ids.is_empty() {
        let found: Vec<(i32,)> = sqlx::query_as(
            "SELECT id FROM trading.bots WHERE id = ANY($1) AND account_id = $2 AND user_id = $3",
        )
        .bind(&bot_ids)
        .bind(account_id)
        .bind(user.user.id)
        .fetch_all(&mut *tx)
        .await?;
        if found.len() != bot_ids.len() {
            return Err(ApiError::forbidden(
                "One or more bots not found or not yours",
            ));
        }
        for slot in &slots {
            let bid = id_i32(slot.bot_id)?;
            if slot.enabled {
                sqlx::query(
                    "UPDATE trading.bots SET bot_rebalancer_enabled = TRUE, \
                     bot_rebalancer_target_pct = $1 WHERE id = $2",
                )
                .bind(slot.target_pct)
                .bind(bid)
                .execute(&mut *tx)
                .await?;
            } else {
                sqlx::query(
                    "UPDATE trading.bots SET bot_rebalancer_enabled = FALSE, \
                     bot_rebalancer_target_pct = $1 WHERE id = $2",
                )
                .bind(slot.target_pct)
                .bind(bid)
                .execute(&mut *tx)
                .await?;
            }
        }
    }
    tx.commit().await?;
    Ok(Json(json!({ "ok": true })))
}

/// Required query int (`target_account_id`, rebalancer `account_id`).
fn query_req_int(map: &HashMap<String, String>, errors: &mut Errors, name: &str) -> Option<i64> {
    match map.get(name) {
        None => {
            errors.push(json!({"type": "missing", "loc": ["query", name],
                "msg": "Field required", "input": null}));
            None
        }
        Some(raw) => match jbody::parse_strict_int(raw) {
            jbody::StrictInt::Small(v) => Some(v),
            jbody::StrictInt::Big => Some(i64::MAX),
            jbody::StrictInt::Invalid => {
                errors.push(json!({"type": "int_parsing", "loc": ["query", name],
                    "msg": "Input should be a valid integer, unable to parse string as an integer",
                    "input": raw}));
                None
            }
        },
    }
}

#[cfg(test)]
mod so_preview_cap_tests {
    use super::*;
    use serde_json::json;

    fn config_with_counts(max_so: i64, grace: i64) -> Map<String, Value> {
        let mut config = Map::new();
        config.insert("max_safety_orders".to_string(), json!(max_so));
        config.insert("grace_safety_orders".to_string(), json!(grace));
        config
    }

    #[test]
    fn preview_caps_huge_counts_at_declared_max() {
        // Each field is capped at its declared strategy maximum (100), so
        // generation stays bounded at 200 rows no matter the input.
        let preview = build_so_condition_preview(&config_with_counts(5000, 5000))
            .expect("huge counts preview");
        let orders = preview
            .get("orders")
            .and_then(Value::as_array)
            .expect("orders array");
        assert_eq!(orders.len(), 200);
        assert_eq!(orders[0].get("order_number"), Some(&json!(1)));
        assert_eq!(orders[199].get("order_number"), Some(&json!(200)));
    }
}

#[cfg(test)]
mod junction_order_tests {
    use super::*;

    fn bot_row(product_ids: Option<Value>, product_id: Option<&str>) -> BotRow {
        BotRow {
            id: 1,
            user_id: None,
            name: None,
            description: None,
            account_id: None,
            exchange_type: None,
            market_type: None,
            strategy_type: None,
            strategy_config: None,
            product_id: product_id.map(str::to_string),
            product_ids,
            split_budget_across_pairs: None,
            is_active: None,
            check_interval_seconds: None,
            reserved_btc_balance: None,
            reserved_usd_balance: None,
            budget_percentage: None,
            created_at: None,
            updated_at: None,
            last_signal_check: None,
            bot_rebalancer_enabled: None,
            bot_rebalancer_target_pct: None,
            reserved_usd_for_longs: None,
            reserved_btc_for_shorts: None,
            soft_ceiling_effective_max: None,
            soft_ceiling_dynamic_max: None,
            webhook_token: None,
            total_running_seconds: None,
            last_started_at: None,
            link_group_id: None,
        }
    }

    #[test]
    fn ownerless_link_reports_only_authorized_account() {
        let mut bot = bot_row(None, None);
        bot.account_id = Some(10);
        bot.link_group_id = Some("legacy-group".into());
        let links = HashMap::from([((9, "legacy-group".into()), (vec![20], false))]);
        let response = add_bot_link_metadata(json!({"linked_account_ids": []}), &bot, &links);
        assert_eq!(response["linked_account_ids"], json!([10]));
        assert_eq!(response["in_sync"], json!(true));
    }

    #[test]
    fn junction_order_passes_through_unchanged() {
        // Junction rows arrive in product_id order (ORDER BY in the SQL);
        // the function must not reorder — Python reads heap order, which
        // is undefined, so the live smoke compares product_ids unordered.
        let junction = vec!["SOL-BTC".to_string(), "ETH-BTC".to_string()];
        let row = bot_row(Some(json!(["ETH-BTC", "SOL-BTC"])), Some("ETH-BTC"));
        assert_eq!(trading_pairs(&junction, &row), vec!["SOL-BTC", "ETH-BTC"]);
    }

    #[test]
    fn legacy_single_product_keeps_db_order() {
        // No JSON config: legacy bots keep junction DB order, like Python.
        let junction = vec!["SOL-USD".to_string(), "ETH-USD".to_string()];
        let row = bot_row(None, Some("ETH-USD"));
        assert_eq!(trading_pairs(&junction, &row), vec!["SOL-USD", "ETH-USD"]);
    }
}
