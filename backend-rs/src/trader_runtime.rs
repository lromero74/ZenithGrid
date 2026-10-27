//! Startup safety boundary for the dev/test-only Rust trader skeleton.

use std::net::IpAddr;
use std::str::FromStr;
use std::time::Duration;

use axum::extract::State;
use axum::routing::get;
use axum::{Json, Router};
use serde_json::{Map, Value, json};

use crate::engine::pyconfig::TypeError;
use crate::engine::strategy::intent::{
    PositionScope, ScopedPosition, TraderIntent, evaluate_scoped_intent,
};
use crate::engine::strategy::types::{DecisionConfig, Position, Trade};
use crate::trader_leader_lease::{LeaseConfig, TRADING_LEADER_KEY};
use crate::trader_state_loaders::{load_bots, load_open_positions};

const DEVELOPMENT_LEASE_PREFIX: &str = "zenith:trading-leader:dev:";
const TEST_LEASE_PREFIX: &str = "zenith:trading-leader:test:";
const DEFAULT_DEVELOPMENT_LEASE_KEY: &str = "zenith:trading-leader:dev:local";

/// One caller-captured set of market and indicator inputs for exactly one
/// account, bot, and product. `balance` must already be scoped to the account.
#[derive(Debug, Clone)]
pub struct CapturedDecisionSnapshot {
    pub account_id: i32,
    pub bot_id: i32,
    pub product_id: String,
    pub signal_data: Map<String, Value>,
    pub inputs: Map<String, Value>,
    pub balance: f64,
    pub current_price: f64,
    pub now_epoch: f64,
}

/// Fail-closed errors from loading scoped state and evaluating one strategy.
#[derive(Debug)]
pub enum RuntimeDecisionError {
    Database(sqlx::Error),
    Scope(String),
    Configuration(String),
    Dispatch(TypeError),
}

impl std::fmt::Display for RuntimeDecisionError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Database(error) => write!(f, "runtime decision database read failed: {error}"),
            Self::Scope(reason) => write!(f, "runtime decision scope refused: {reason}"),
            Self::Configuration(reason) => write!(f, "runtime decision config refused: {reason}"),
            Self::Dispatch(error) => write!(f, "runtime decision evaluation failed: {}", error.0),
        }
    }
}

impl std::error::Error for RuntimeDecisionError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            Self::Database(error) => Some(error),
            Self::Scope(_) | Self::Configuration(_) | Self::Dispatch(_) => None,
        }
    }
}

/// Load one bot and its account-scoped open positions, then route the supplied
/// captured input through the canonical pure intent dispatcher. This function
/// reads only; it never schedules work, writes state, or submits an order.
pub async fn evaluate_account_bot_product(
    db: &sqlx::PgPool,
    account_id: i32,
    bot_id: i32,
    product_id: &str,
    snapshot: &mut CapturedDecisionSnapshot,
) -> Result<TraderIntent, RuntimeDecisionError> {
    if account_id <= 0 || bot_id <= 0 || product_id.trim().is_empty() {
        return Err(RuntimeDecisionError::Scope(
            "account, bot, and product are required".into(),
        ));
    }
    if snapshot.account_id != account_id
        || snapshot.bot_id != bot_id
        || snapshot.product_id != product_id
    {
        return Err(RuntimeDecisionError::Scope(
            "captured decision snapshot does not match the requested account, bot, and product"
                .into(),
        ));
    }

    let bots = load_bots(db, account_id)
        .await
        .map_err(RuntimeDecisionError::Database)?;
    let bot = bots
        .into_iter()
        .find(|row| row.id == bot_id)
        .ok_or_else(|| RuntimeDecisionError::Scope("bot is not owned by this account".into()))?;
    if bot.is_active != Some(true) {
        return Err(RuntimeDecisionError::Scope(
            "bot is not active for decision evaluation".into(),
        ));
    }
    match bot.strategy_type.as_deref() {
        Some("indicator_based" | "conditional_dca") => {}
        Some(strategy_type) => {
            return Err(RuntimeDecisionError::Configuration(format!(
                "unsupported strategy type: {strategy_type}"
            )));
        }
        None => {
            return Err(RuntimeDecisionError::Configuration(
                "strategy type is missing".into(),
            ));
        }
    }
    if !bot_targets_product(&bot, product_id) {
        return Err(RuntimeDecisionError::Scope(
            "product is not configured on this bot".into(),
        ));
    }

    let has_unscoped_matching_position: bool = sqlx::query_scalar(
        "SELECT EXISTS (
            SELECT 1
            FROM trading.positions AS p
            JOIN trading.bots AS b ON b.id = p.bot_id
            WHERE b.account_id = $1
              AND p.bot_id = $2
              AND p.account_id IS NULL
              AND p.status = 'open'
              AND (p.product_id = $3 OR p.product_id IS NULL OR btrim(p.product_id) = '')
        )",
    )
    .bind(account_id)
    .bind(bot_id)
    .bind(product_id)
    .fetch_one(db)
    .await
    .map_err(RuntimeDecisionError::Database)?;
    if has_unscoped_matching_position {
        return Err(RuntimeDecisionError::Scope(
            "open position has no account scope".into(),
        ));
    }
    let has_matching_position_without_product: bool = sqlx::query_scalar(
        "SELECT EXISTS (
            SELECT 1
            FROM trading.positions AS p
            WHERE p.account_id = $1
              AND p.bot_id = $2
              AND p.status = 'open'
              AND (p.product_id IS NULL OR btrim(p.product_id) = '')
        )",
    )
    .bind(account_id)
    .bind(bot_id)
    .fetch_one(db)
    .await
    .map_err(RuntimeDecisionError::Database)?;
    if has_matching_position_without_product {
        return Err(RuntimeDecisionError::Scope(
            "open position has no product scope".into(),
        ));
    }
    let rows = load_open_positions(db, account_id)
        .await
        .map_err(RuntimeDecisionError::Database)?;
    let matching_open_positions = rows
        .iter()
        .filter(|row| {
            row.account_id == Some(account_id)
                && row.bot_id == Some(bot_id)
                && row.product_id.as_deref() == Some(product_id)
                && row.status.as_deref() == Some("open")
        })
        .count();
    if matching_open_positions > 1 {
        return Err(RuntimeDecisionError::Scope(
            "ambiguous open positions".into(),
        ));
    }
    let frozen_config = rows
        .iter()
        .find(|row| {
            row.account_id == Some(account_id)
                && row.bot_id == Some(bot_id)
                && row.product_id.as_deref() == Some(product_id)
                && row.status.as_deref() == Some("open")
        })
        .and_then(|row| row.strategy_config_snapshot.as_ref())
        .filter(|value| !value.is_null());
    // Match build_effective_strategy_config: a present snapshot, even `{}`, is
    // authoritative for position decisions. Python's pair_processor.py also
    // uses `snapshot or bot config` to gate DCA-slot eligibility, so its empty-
    // snapshot behavior is inconsistent; this core follows the authoritative
    // resolver for the strategy config. Budget-stage reserved-balance division
    // is separate in buy_budget::allocate_budget (split flag + deals_for_split);
    // it is not the resolver's percentage-key normalization.
    let config_value = frozen_config.or(bot.strategy_config.as_ref());
    let config = match config_value {
        None | Some(Value::Null) => Map::new(),
        Some(Value::Object(config)) => config.clone(),
        Some(other) => {
            return Err(RuntimeDecisionError::Configuration(format!(
                "strategy config must be an object, found {other}"
            )));
        }
    };
    let config = DecisionConfig::from_config(&config)
        .map_err(|error| RuntimeDecisionError::Configuration(error.0))?;

    let mut positions = rows.into_iter().map(scoped_position).collect::<Vec<_>>();
    evaluate_scoped_intent(
        &config,
        &mut snapshot.signal_data,
        &mut positions,
        PositionScope {
            account_id: Some(i64::from(account_id)),
            bot_id: Some(i64::from(bot_id)),
            product_id,
        },
        snapshot.balance,
        &snapshot.inputs,
        snapshot.current_price,
        snapshot.now_epoch,
    )
    .map_err(RuntimeDecisionError::Dispatch)
}

fn bot_targets_product(bot: &crate::trader_state_loaders::BotRow, product_id: &str) -> bool {
    bot.product_id.as_deref() == Some(product_id)
        || bot
            .product_ids
            .as_ref()
            .and_then(Value::as_array)
            .is_some_and(|products| {
                products
                    .iter()
                    .any(|value| value.as_str() == Some(product_id))
            })
}

fn scoped_position(row: crate::trader_state_loaders::PositionRow) -> ScopedPosition {
    let trades = row
        .trades
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(Value::as_object)
        .map(|trade| Trade {
            side: trade.get("side").and_then(Value::as_str).map(str::to_owned),
            timestamp: trade.get("timestamp").and_then(Value::as_f64),
            price: trade.get("price").and_then(Value::as_f64),
            quote_amount: trade.get("quote_amount").cloned(),
            dca_levels: trade.get("dca_levels").cloned(),
        })
        .collect();
    let position = Position {
        id: Some(json!(row.id)),
        product_id: row.product_id.clone().map(Value::String),
        direction: row.direction.clone(),
        average_buy_price: row.average_buy_price,
        short_average_sell_price: row.short_average_sell_price,
        total_quote_spent: row.total_quote_spent,
        total_base_acquired: row.total_base_acquired,
        short_total_sold_quote: row.short_total_sold_quote,
        short_total_sold_base: row.short_total_sold_base,
        entry_fees_quote: row.entry_fees_quote,
        exit_fees_quote: row.exit_fees_quote,
        total_quote_received: row.total_quote_received,
        profit_quote: row.profit_quote,
        max_quote_allowed: row.max_quote_allowed,
        entry_stop_loss: row.entry_stop_loss,
        entry_take_profit_target: row.entry_take_profit_target,
        trailing_stop_loss_price: row.trailing_stop_loss_price,
        trailing_tp_active: row.trailing_tp_active,
        has_trailing_tp_active: true,
        highest_price_since_tp: row.highest_price_since_tp,
        highest_price_since_entry: row.highest_price_since_entry,
        tp_condition_armed: row.tp_condition_armed.unwrap_or(false),
        previous_indicators: row
            .previous_indicators
            .as_ref()
            .and_then(Value::as_object)
            .cloned(),
        has_previous_indicators: true,
        opened_at: row
            .opened_at
            .map(|timestamp| timestamp.and_utc().timestamp_millis() as f64 / 1_000.0),
        safety_order_plan: row.safety_order_plan.clone(),
        trades,
    };
    ScopedPosition {
        account_id: row.account_id.map(i64::from),
        bot_id: row.bot_id.map(i64::from),
        product_id: row.product_id,
        status: row.status,
        position,
    }
}

#[derive(Clone)]
struct TraderHealthState {
    process_role: String,
}

/// Build the minimal health router. The binary starts serving it only after its
/// database pool is connected and its token-checked lease is held.
pub fn trader_health_router(process_role: impl Into<String>) -> Router {
    Router::new()
        .route("/health", get(trader_health_handler))
        .with_state(TraderHealthState {
            process_role: process_role.into(),
        })
}

async fn trader_health_handler(State(state): State<TraderHealthState>) -> Json<serde_json::Value> {
    Json(serde_json::json!({
        "status": "ok",
        "ready": true,
        "process_role": state.process_role,
        "orders_enabled": false,
    }))
}

/// Validate the runtime environment before opening any database or Redis connection, then
/// construct the lease config for the permitted environment.
pub fn validated_trader_lease_config(
    environment: &str,
    redis_url: &str,
    configured_key: Option<&str>,
    handover_enabled: bool,
) -> Result<LeaseConfig, String> {
    let environment = environment.trim().to_ascii_lowercase();
    let parsed = redis::parse_redis_url(redis_url)
        .ok_or_else(|| "invalid Redis URL for trader runtime".to_owned())?;
    let host = parsed
        .host_str()
        .ok_or_else(|| "trader runtime requires a TCP Redis endpoint".to_owned())?;
    let is_loopback = is_loopback_redis_host(host);
    let key = configured_key
        .map(str::trim)
        .filter(|key| !key.is_empty())
        .map(str::to_owned);

    let key = match (environment.as_str(), handover_enabled) {
        ("development", false) => {
            if !is_loopback {
                return Err("dev trader refuses non-loopback Redis without handover".into());
            }
            let key = key.unwrap_or_else(|| DEFAULT_DEVELOPMENT_LEASE_KEY.to_owned());
            if !key.starts_with(DEVELOPMENT_LEASE_PREFIX) || key == TRADING_LEADER_KEY {
                return Err("dev trader lease key must use the development namespace".into());
            }
            key
        }
        ("test", false) => {
            if !is_loopback {
                return Err("test trader requires a throwaway loopback Redis endpoint".into());
            }
            let key = key.ok_or_else(|| "test trader requires a throwaway lease key".to_owned())?;
            if !key.starts_with(TEST_LEASE_PREFIX) || key == TRADING_LEADER_KEY {
                return Err("test trader lease key must use the test namespace".into());
            }
            key
        }
        ("production", true) => {
            if !key.as_deref().is_some_and(|key| key == TRADING_LEADER_KEY) {
                return Err("production handover requires the canonical trading lease key".into());
            }
            key.unwrap_or_default()
        }
        ("production", false) => {
            return Err("production trader requires an explicit Louis-authorized handover".into());
        }
        (_, true) => {
            return Err("handover flag is only valid for the production environment".into());
        }
        _ => return Err("trader skeleton supports only development or test".into()),
    };

    Ok(LeaseConfig {
        key,
        ttl: Duration::from_secs(30),
        renew_interval: Duration::from_secs(10),
    })
}

fn is_loopback_redis_host(host: &str) -> bool {
    let host = host.trim_start_matches('[').trim_end_matches(']');
    host.eq_ignore_ascii_case("localhost")
        || IpAddr::from_str(host).is_ok_and(|address| address.is_loopback())
}
