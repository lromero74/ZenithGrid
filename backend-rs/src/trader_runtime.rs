//! Startup safety boundary for the dev/test-only Rust trader skeleton.

use std::net::IpAddr;
use std::str::FromStr;
use std::time::Duration;

use crate::trader_leader_lease::{LeaseConfig, TRADING_LEADER_KEY};
use axum::extract::State;
use axum::routing::get;
use axum::{Json, Router};

const DEVELOPMENT_LEASE_PREFIX: &str = "zenith:trading-leader:dev:";
const TEST_LEASE_PREFIX: &str = "zenith:trading-leader:test:";
const DEFAULT_DEVELOPMENT_LEASE_KEY: &str = "zenith:trading-leader:dev:local";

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
