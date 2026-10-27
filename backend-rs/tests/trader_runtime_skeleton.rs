//! Dev/test-only runtime boundary checks. Redis tests start their own server
//! and use a unique test namespace; they never address the production key.

mod common;

use std::sync::Arc;

use axum::body::Body;
use http_body_util::BodyExt;
use tokio::time::timeout;
use tower::ServiceExt;
use zenith::trader_leader_lease::{
    LeaseClock, LeaseError, RedisLeaseStore, SystemClock, TRADING_LEADER_KEY, TraderLease,
};
use zenith::trader_runtime::{trader_health_router, validated_trader_lease_config};

fn loopback_url(port: u16) -> String {
    format!("redis://127.0.0.1:{port}/")
}

#[test]
fn development_defaults_to_a_separate_token_checked_lease_namespace() {
    let config =
        validated_trader_lease_config("development", "redis://localhost:6379/0", None, false)
            .unwrap();

    assert_eq!(config.key, "zenith:trading-leader:dev:local");
    assert_ne!(config.key, TRADING_LEADER_KEY);
    assert_eq!(config.ttl, std::time::Duration::from_secs(30));
    assert_eq!(config.renew_interval, std::time::Duration::from_secs(10));
}

#[test]
fn development_rejects_production_environment_endpoint_and_key_by_default() {
    let key = "zenith:trading-leader:test:guard";
    assert!(
        validated_trader_lease_config("production", "redis://localhost:6379/0", Some(key), false)
            .is_err()
    );
    assert!(
        validated_trader_lease_config(
            "development",
            "redis://redis.prod.internal:6379/0",
            Some(key),
            false
        )
        .is_err()
    );
    assert!(
        validated_trader_lease_config(
            "development",
            "redis://localhost:6379/0",
            Some(TRADING_LEADER_KEY),
            false
        )
        .is_err()
    );
}

#[test]
fn only_explicit_handover_can_select_the_production_lease() {
    assert!(
        validated_trader_lease_config(
            "production",
            "rediss://redis.prod.internal:6379/0",
            Some(TRADING_LEADER_KEY),
            false,
        )
        .is_err()
    );

    let config = validated_trader_lease_config(
        "production",
        "rediss://redis.prod.internal:6379/0",
        Some(TRADING_LEADER_KEY),
        true,
    )
    .unwrap();
    assert_eq!(config.key, TRADING_LEADER_KEY);
}

#[test]
fn test_environment_requires_a_throwaway_namespace() {
    assert!(
        validated_trader_lease_config("test", "redis://localhost:6379/0", None, false).is_err()
    );
    assert!(
        validated_trader_lease_config(
            "test",
            "redis://localhost:6379/0",
            Some(TRADING_LEADER_KEY),
            false,
        )
        .is_err()
    );
}

#[tokio::test]
async fn health_endpoint_reports_trader_process_role() {
    let response = trader_health_router("trader")
        .oneshot(
            axum::http::Request::builder()
                .uri("/health")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();

    assert_eq!(response.status(), axum::http::StatusCode::OK);
    let body = response.into_body().collect().await.unwrap().to_bytes();
    let payload: serde_json::Value = serde_json::from_slice(&body).unwrap();
    assert_eq!(payload["status"], "ok");
    assert_eq!(payload["process_role"], "trader");
}

#[tokio::test]
async fn throwaway_redis_lease_is_token_checked_and_never_uses_production_key() {
    let server = common::start_redis();
    let key = format!("zenith:trading-leader:test:{}", uuid::Uuid::new_v4());
    let config =
        validated_trader_lease_config("test", &loopback_url(server.port), Some(&key), false)
            .unwrap();
    assert_ne!(config.key, TRADING_LEADER_KEY);

    let store = Arc::new(
        RedisLeaseStore::connect(&loopback_url(server.port))
            .await
            .unwrap(),
    );
    let clock: Arc<dyn LeaseClock> = Arc::new(SystemClock);
    let lease = TraderLease::acquire(store.clone(), clock.clone(), config.clone())
        .await
        .unwrap();
    let token = lease.token().to_owned();
    let contended = TraderLease::acquire(store.clone(), clock.clone(), config.clone()).await;
    assert!(matches!(contended, Err(LeaseError::Contended)));

    let client = redis::Client::open(loopback_url(server.port)).unwrap();
    let mut connection = client.get_multiplexed_async_connection().await.unwrap();
    let owner: Option<String> = redis::cmd("GET")
        .arg(&key)
        .query_async(&mut connection)
        .await
        .unwrap();
    assert_eq!(owner.as_deref(), Some(token.as_str()));

    let _: () = redis::cmd("SET")
        .arg(&key)
        .arg("foreign-owner")
        .query_async(&mut connection)
        .await
        .unwrap();
    assert!(matches!(lease.renew_once().await, Err(LeaseError::Lost)));
    assert!(!lease.release().await.unwrap());

    let remaining: Option<String> = timeout(std::time::Duration::from_secs(2), async {
        redis::cmd("GET")
            .arg(&key)
            .query_async(&mut connection)
            .await
            .unwrap()
    })
    .await
    .expect("test Redis query completes");
    assert_eq!(remaining.as_deref(), Some("foreign-owner"));
}
