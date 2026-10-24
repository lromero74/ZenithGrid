//! Independent stream clients share one real Redis rolling window and pacer.

mod common;

use common::start_redis;
use tokio::time::{Duration, timeout};
use zenith::stream::rest_budget::{BudgetConfig, SharedBudget, StreamRestRequestBudget};

fn budget() -> StreamRestRequestBudget {
    let mut config = BudgetConfig::new(10);
    config.repair_requests_per_minute = Some(10);
    config.canonical_requests_per_minute = 0;
    config.parity_requests_per_minute = Some(0);
    StreamRestRequestBudget::new(&config).unwrap()
}

#[tokio::test]
async fn independent_stream_budgets_share_atomic_redis_cap_and_spacing() {
    let server = start_redis();
    let url = format!("redis://127.0.0.1:{}/", server.port);
    let first_connection = redis::Client::open(url.as_str())
        .unwrap()
        .get_multiplexed_async_connection()
        .await
        .unwrap();
    let second_connection = redis::Client::open(url.as_str())
        .unwrap()
        .get_multiplexed_async_connection()
        .await
        .unwrap();
    let first = SharedBudget::with_shared_redis(
        budget(),
        first_connection,
        2,
        0.05,
        "test:cross-process-rest-budget",
    )
    .unwrap();
    let second = SharedBudget::with_shared_redis(
        budget(),
        second_connection,
        2,
        0.05,
        "test:cross-process-rest-budget",
    )
    .unwrap();

    let (first_result, second_result) =
        tokio::join!(first.reserve("repair"), second.reserve("repair"));
    first_result.unwrap();
    second_result.unwrap();
    assert_eq!(first.snapshot().await["owner_limits"]["repair"], 10);
    assert_eq!(second.snapshot().await["owner_limits"]["repair"], 10);
    let mut inspect = redis::Client::open(url.as_str())
        .unwrap()
        .get_multiplexed_async_connection()
        .await
        .unwrap();
    let scores: Vec<String> = redis::cmd("ZRANGE")
        .arg("test:cross-process-rest-budget:requests")
        .arg(0)
        .arg(-1)
        .arg("WITHSCORES")
        .query_async(&mut inspect)
        .await
        .unwrap();
    assert_eq!(scores.len(), 4);
    let first_score = scores[1].parse::<f64>().unwrap();
    let second_score = scores[3].parse::<f64>().unwrap();
    assert!(second_score - first_score >= 50.0);

    assert!(
        timeout(Duration::from_millis(20), first.reserve("repair"))
            .await
            .is_err()
    );
    let count: i64 = redis::cmd("ZCARD")
        .arg("test:cross-process-rest-budget:requests")
        .query_async(&mut inspect)
        .await
        .unwrap();
    assert_eq!(count, 2);
}

#[tokio::test]
async fn a_429_cooldown_is_shared_with_the_other_stream_budget() {
    let server = start_redis();
    let url = format!("redis://127.0.0.1:{}/", server.port);
    let first_connection = redis::Client::open(url.as_str())
        .unwrap()
        .get_multiplexed_async_connection()
        .await
        .unwrap();
    let second_connection = redis::Client::open(url.as_str())
        .unwrap()
        .get_multiplexed_async_connection()
        .await
        .unwrap();
    let first = SharedBudget::with_shared_redis(
        budget(),
        first_connection,
        10,
        0.001,
        "test:cross-process-rest-cooldown",
    )
    .unwrap();
    let second = SharedBudget::with_shared_redis(
        budget(),
        second_connection,
        10,
        0.001,
        "test:cross-process-rest-cooldown",
    )
    .unwrap();

    first.record_rate_limit().await;
    assert!(
        timeout(
            Duration::from_millis(20),
            second.reserve_shared_rest_request()
        )
        .await
        .is_err()
    );
}
