//! Fault isolation for the shadow checkpoint flush: one poisoned series must
//! not fail the tick. Healthy series persist, only the failed series is
//! reported for retry. Needs `redis-server` on PATH (brew install redis).

mod common;

use std::collections::HashMap;
use std::time::Duration;

use common::start_redis;
use zenith::stream::checkpoint::{
    CandleCheckpointStore, CheckpointError, FlushMode, Namespace, decode_candle,
};
use zenith::stream::models::ClosedCandle;

fn candle(product_id: &str, start: i64) -> ClosedCandle {
    let mut c = decode_candle(
        product_id,
        "ONE_MINUTE",
        r#"{"v":2,"s":1790006400,"o":"1","h":"2","l":"0.5","c":"1.5","q":"3","n":4,"x":false,"xn":0,"xt":0}"#,
    )
    .unwrap();
    c.start = start;
    c
}

/// Three contiguous 1m candles ending at `end`, oldest first.
fn history(product_id: &str, end: i64, n: usize) -> Vec<ClosedCandle> {
    (0..n)
        .map(|i| candle(product_id, end - (n - 1 - i) as i64 * 60))
        .collect()
}

async fn get(conn: &mut redis::aio::MultiplexedConnection, key: &str) -> Option<String> {
    redis::cmd("GET").arg(key).query_async(conn).await.unwrap()
}

#[tokio::test]
async fn poisoned_series_does_not_fail_the_tick() {
    let server = start_redis();
    let client = redis::Client::open(format!("redis://127.0.0.1:{}/", server.port)).unwrap();
    let mut raw = client.get_multiplexed_async_connection().await.unwrap();
    let mut store = CandleCheckpointStore::new(raw.clone(), 600, Namespace::shadow()).unwrap();

    let healthy_hist = history("BTC-USD", 1790006400, 3);
    // Poisoned: 12 candles against a registered capacity of 10.
    let poisoned_hist = history("ETH-USD", 1790006400, 12);
    store
        .set_history_capacities(&[
            (("BTC-USD".into(), "ONE_MINUTE".into()), 10),
            (("ETH-USD".into(), "ONE_MINUTE".into()), 10),
        ])
        .unwrap();
    let latest = vec![
        healthy_hist.last().unwrap().clone(),
        poisoned_hist.last().unwrap().clone(),
    ];
    let histories = HashMap::from([
        (
            ("BTC-USD".to_string(), "ONE_MINUTE".to_string()),
            healthy_hist,
        ),
        (
            ("ETH-USD".to_string(), "ONE_MINUTE".to_string()),
            poisoned_hist,
        ),
    ]);

    // Before: the legacy all-or-nothing save fail-fasts the whole tick on the
    // one bad series and writes nothing (the retry-storm root cause).
    assert!(matches!(
        store
            .save_checkpoints(&latest, &histories, None, FlushMode::Full)
            .await,
        Err(CheckpointError::Invalid(_))
    ));
    let keys: Vec<String> = redis::cmd("KEYS")
        .arg("*")
        .query_async(&mut raw)
        .await
        .unwrap();
    assert!(keys.is_empty(), "legacy save wrote partial state: {keys:?}");

    // After: the isolated flush persists the healthy series and reports only
    // the poisoned one for retry.
    let summary = store
        .save_checkpoints_isolated(
            &latest,
            &histories,
            Some(Duration::from_secs(5)),
            FlushMode::Full,
        )
        .await;
    assert_eq!(
        summary.written,
        vec![("BTC-USD".to_string(), "ONE_MINUTE".to_string())],
        "{summary:?}"
    );
    assert_eq!(summary.failed.len(), 1, "{summary:?}");
    assert_eq!(
        summary.failed[0].0,
        ("ETH-USD".to_string(), "ONE_MINUTE".to_string())
    );

    let btc: Option<String> = get(
        &mut raw,
        "zenith:market-stream-rs:candle:BTC-USD:ONE_MINUTE",
    )
    .await;
    decode_candle(
        "BTC-USD",
        "ONE_MINUTE",
        &btc.expect("healthy series persisted"),
    )
    .unwrap();
    let eth: Option<String> = get(
        &mut raw,
        "zenith:market-stream-rs:candle:ETH-USD:ONE_MINUTE",
    )
    .await;
    assert!(eth.is_none(), "poisoned series must not persist");
}

#[tokio::test]
async fn only_the_failed_series_needs_retry() {
    let server = start_redis();
    let client = redis::Client::open(format!("redis://127.0.0.1:{}/", server.port)).unwrap();
    let mut raw = client.get_multiplexed_async_connection().await.unwrap();
    let mut store = CandleCheckpointStore::new(raw.clone(), 600, Namespace::shadow()).unwrap();

    let eth_hist = history("ETH-USD", 1790006400, 12);
    store
        .set_history_capacities(&[(("ETH-USD".into(), "ONE_MINUTE".into()), 10)])
        .unwrap();
    let latest = std::slice::from_ref(eth_hist.last().unwrap());
    let histories = HashMap::from([(
        ("ETH-USD".to_string(), "ONE_MINUTE".to_string()),
        eth_hist.clone(),
    )]);

    // First attempt fails (over capacity) — this is the only series the flush
    // re-dirties.
    let summary = store
        .save_checkpoints_isolated(
            latest,
            &histories,
            Some(Duration::from_secs(5)),
            FlushMode::Full,
        )
        .await;
    assert!(summary.written.is_empty());
    assert_eq!(summary.failed.len(), 1);

    // Capacity fixed (e.g. re-registered on reconfigure): retrying just the
    // failed series succeeds — no whole-tick replay needed.
    store
        .set_history_capacities(&[(("ETH-USD".into(), "ONE_MINUTE".into()), 12)])
        .unwrap();
    let retry: Vec<(String, String)> = summary.failed.into_iter().map(|(s, _)| s).collect();
    assert_eq!(
        retry,
        vec![("ETH-USD".to_string(), "ONE_MINUTE".to_string())]
    );
    let summary = store
        .save_checkpoints_isolated(
            latest,
            &histories,
            Some(Duration::from_secs(5)),
            FlushMode::Full,
        )
        .await;
    assert_eq!(summary.written.len(), 1);
    assert!(summary.failed.is_empty(), "{summary:?}");
    let eth: Option<String> = get(
        &mut raw,
        "zenith:market-stream-rs:candle:ETH-USD:ONE_MINUTE",
    )
    .await;
    decode_candle(
        "ETH-USD",
        "ONE_MINUTE",
        &eth.expect("retried series persisted"),
    )
    .unwrap();
}

#[tokio::test]
async fn zero_timeout_fails_closed_without_writing() {
    let server = start_redis();
    let client = redis::Client::open(format!("redis://127.0.0.1:{}/", server.port)).unwrap();
    let mut raw = client.get_multiplexed_async_connection().await.unwrap();
    let mut store = CandleCheckpointStore::new(raw.clone(), 600, Namespace::shadow()).unwrap();

    let hist = history("BTC-USD", 1790006400, 3);
    store
        .set_history_capacities(&[(("BTC-USD".into(), "ONE_MINUTE".into()), 10)])
        .unwrap();
    let latest = vec![hist.last().unwrap().clone()];
    let histories = HashMap::from([(("BTC-USD".to_string(), "ONE_MINUTE".to_string()), hist)]);
    let summary = store
        .save_checkpoints_isolated(&latest, &histories, Some(Duration::ZERO), FlushMode::Full)
        .await;
    assert!(summary.written.is_empty());
    assert_eq!(summary.failed.len(), 1);
    let keys: Vec<String> = redis::cmd("KEYS")
        .arg("*")
        .query_async(&mut raw)
        .await
        .unwrap();
    assert!(keys.is_empty(), "{keys:?}");
}
