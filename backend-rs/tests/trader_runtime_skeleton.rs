//! Dev/test-only runtime boundary checks. Redis tests start their own server
//! and use a unique test namespace; they never address the production key.

mod common;

use std::process::Stdio;
use std::sync::Arc;
use std::{net::TcpListener, time::Duration};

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

fn lease_config_error(
    environment: &str,
    redis_url: &str,
    configured_key: Option<&str>,
    handover_enabled: bool,
) -> String {
    validated_trader_lease_config(environment, redis_url, configured_key, handover_enabled)
        .expect_err("invalid runtime configuration must be refused")
}

fn sentinel_listener() -> TcpListener {
    TcpListener::bind("127.0.0.1:0").expect("bind local sentinel listener")
}

fn assert_no_sentinel_connections(listener: &TcpListener, name: &str) {
    listener
        .set_nonblocking(true)
        .expect("set sentinel listener nonblocking");
    match listener.accept() {
        Err(error) if error.kind() == std::io::ErrorKind::WouldBlock => {}
        Ok((_connection, address)) => panic!("binary connected to {name} sentinel at {address}"),
        Err(error) => panic!("checking {name} sentinel failed: {error}"),
    }
}

async fn assert_binary_refuses_before_connect(
    process_role: &str,
    environment: &str,
    handover: Option<&str>,
    expected_error: &str,
) {
    let database = sentinel_listener();
    let redis = sentinel_listener();
    let database_port = database.local_addr().unwrap().port();
    let redis_port = redis.local_addr().unwrap().port();
    let env_dir = tempfile::tempdir().unwrap();
    let env_file = env_dir.path().join("trader.env");
    std::fs::write(
        &env_file,
        format!(
            "PROCESS_ROLE={process_role}\nENVIRONMENT={environment}\nZENITH_TRADER_LEASE_KEY=zenith:trading-leader\nDATABASE_URL=postgresql://127.0.0.1:{database_port}/sentinel\nREDIS_URL=redis://127.0.0.1:{redis_port}/0\n"
        ),
    )
    .unwrap();

    let mut command = tokio::process::Command::new(env!("CARGO_BIN_EXE_zenith-trader"));
    command
        .env_clear()
        .env("ZENITH_ENV_FILE", &env_file)
        .current_dir(env_dir.path())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .kill_on_drop(true);
    if let Some(handover) = handover {
        command.env("ZENITH_TRADER_HANDOVER", handover);
    }
    let child = command.spawn().expect("spawn actual zenith-trader binary");
    let output = timeout(Duration::from_secs(3), child.wait_with_output())
        .await
        .expect("guard refusal must finish within three seconds")
        .expect("wait for zenith-trader");

    assert!(
        !output.status.success(),
        "unsafe startup unexpectedly succeeded"
    );
    let diagnostic = format!(
        "{}\n{}",
        String::from_utf8_lossy(&output.stdout),
        String::from_utf8_lossy(&output.stderr)
    );
    assert!(
        diagnostic.contains(expected_error),
        "expected diagnostic {expected_error:?}; output was {diagnostic:?}"
    );
    assert_no_sentinel_connections(&database, "database");
    assert_no_sentinel_connections(&redis, "Redis");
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
fn lease_configuration_rejections_match_the_specific_guard_reason() {
    let cases = [
        (
            "test",
            "redis://remote.test.internal:6379/0",
            Some("zenith:trading-leader:test:case"),
            false,
            "test trader requires a throwaway loopback Redis endpoint",
        ),
        (
            "development",
            "redis://localhost:6379/0",
            Some("zenith:trading-leader:dev:case"),
            true,
            "handover flag is only valid for the production environment",
        ),
        (
            "test",
            "redis://localhost:6379/0",
            Some("zenith:trading-leader:test:case"),
            true,
            "handover flag is only valid for the production environment",
        ),
        (
            "staging",
            "redis://localhost:6379/0",
            None,
            false,
            "trader skeleton supports only development or test",
        ),
        (
            "",
            "redis://localhost:6379/0",
            None,
            false,
            "trader skeleton supports only development or test",
        ),
        (
            "production",
            "rediss://redis.prod.internal:6379/0",
            None,
            true,
            "production handover requires the canonical trading lease key",
        ),
        (
            "production",
            "rediss://redis.prod.internal:6379/0",
            Some("zenith:trading-leader:dev:unsafe"),
            true,
            "production handover requires the canonical trading lease key",
        ),
        (
            "production",
            "rediss://redis.prod.internal:6379/0",
            Some("zenith:trading-leader:other"),
            true,
            "production handover requires the canonical trading lease key",
        ),
        (
            "development",
            "redis://localhost:6379/0",
            Some("zenith:trading-leader:test:wrong"),
            false,
            "dev trader lease key must use the development namespace",
        ),
        (
            "test",
            "redis://localhost:6379/0",
            Some("zenith:trading-leader:dev:wrong"),
            false,
            "test trader lease key must use the test namespace",
        ),
        (
            " Production ",
            "redis://localhost:6379/0",
            None,
            false,
            "production trader requires an explicit Louis-authorized handover",
        ),
    ];

    for (environment, redis_url, key, handover, expected_error) in cases {
        assert_eq!(
            lease_config_error(environment, redis_url, key, handover),
            expected_error,
            "environment={environment:?}, redis_url={redis_url:?}, key={key:?}, handover={handover}"
        );
    }
}

#[test]
fn loopback_detection_rejects_non_loopback_ips_and_accepts_all_localhost_forms() {
    let key = "zenith:trading-leader:dev:case";
    for ip in ["10.0.0.5", "0.0.0.0", "192.168.1.1"] {
        assert_eq!(
            lease_config_error(
                "development",
                &format!("redis://{ip}:6379/0"),
                Some(key),
                false,
            ),
            "dev trader refuses non-loopback Redis without handover",
            "non-loopback IP {ip} must be refused"
        );
    }

    for url in [
        "redis://127.0.0.1:6379/0",
        "redis://[::1]:6379/0",
        "redis://localhost:6379/0",
        "redis://LOCALHOST:6379/0",
    ] {
        assert!(
            validated_trader_lease_config(" DEVELOPMENT ", url, Some(key), false).is_ok(),
            "loopback endpoint {url:?} must be accepted"
        );
    }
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
    for key in [None, Some("zenith:trading-leader:dev:prod")] {
        assert_eq!(
            lease_config_error(
                "production",
                "rediss://redis.prod.internal:6379/0",
                key,
                true,
            ),
            "production handover requires the canonical trading lease key"
        );
    }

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
    assert_eq!(payload["orders_enabled"], false);
}

#[tokio::test]
async fn real_binary_refuses_unsafe_config_before_connecting_to_either_sentinel() {
    for (process_role, environment, handover, expected_error) in [
        (
            "trader",
            "production",
            None,
            "production trader requires an explicit Louis-authorized handover",
        ),
        (
            "web",
            "development",
            None,
            "zenith-trader requires PROCESS_ROLE=trader",
        ),
        (
            "trader",
            "production",
            Some("banana"),
            "ZENITH_TRADER_HANDOVER must be a boolean",
        ),
    ] {
        assert_binary_refuses_before_connect(process_role, environment, handover, expected_error)
            .await;
    }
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
