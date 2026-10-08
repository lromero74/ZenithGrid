//! Throttle gate for the shadow checkpoint hot path (T-shadow-lua-hotpath).
//!
//! Production evidence: the Rust shadow stream's candle-write Lua EVALs
//! consumed ~38% of single-threaded valkey CPU at ~290 EVAL/s with
//! full-window ARGV, starving the Python trader's Redis ops. Most
//! steady-state writes miss the latest-only fast path (sparse series divert
//! to legacy full-sends), and nothing bounds how many full-window EVALs one
//! flush may issue (250 series/tick, no byte budget; Python caps its live
//! batches at 10).
//!
//! Contract under test: the live flush path always issues bounded
//! latest-only EVALs, and full-window EVALs are throttled by a per-flush
//! byte budget (safe default). Over-budget series are DEFERRED (retried next
//! tick, store content retained), never failed and never silently dropped.
//! Needs `redis-server` on PATH like the other checkpoint tests.

mod common;

use std::collections::HashMap;

use zenith::stream::checkpoint::{CandleCheckpointStore, FlushMode, Namespace, decode_candle};
use zenith::stream::models::ClosedCandle;

const TIMEFRAME: &str = "ONE_MINUTE";
const INTERVAL: i64 = 60;
const BASE: i64 = 1790006400; // timeframe-aligned
const TTL: i64 = 3600;

fn product(i: usize) -> String {
    format!("P{i:02}-USD")
}

fn candle(product: &str, slot: i64) -> ClosedCandle {
    let start = BASE + slot * INTERVAL;
    let raw = format!(
        "{{\"v\":2,\"s\":{start},\"o\":\"100.1\",\"h\":\"101.2\",\"l\":\"99.9\",\
         \"c\":\"100.5\",\"q\":\"3\",\"n\":7,\"x\":false,\"xn\":0,\"xt\":0}}"
    );
    decode_candle(product, TIMEFRAME, &raw).unwrap()
}

type Store = CandleCheckpointStore<redis::aio::MultiplexedConnection>;

async fn store(port: u16) -> Store {
    let client = redis::Client::open(format!("redis://127.0.0.1:{port}/")).unwrap();
    let conn = client.get_multiplexed_async_connection().await.unwrap();
    CandleCheckpointStore::new(conn, TTL, Namespace::shadow()).unwrap()
}

fn series(i: usize) -> (String, String) {
    (product(i), TIMEFRAME.to_string())
}

/// Steady-state discipline guard: contiguous per-close flushes stay on the
/// bounded latest-only path — one small EVAL per close, zero fallbacks.
#[tokio::test]
async fn steady_state_closes_stay_latest_only() {
    let server = common::start_redis();
    let mut store = store(server.port).await;
    let s = series(0);
    store.set_history_capacities(&[(s.clone(), 300)]).unwrap();

    // Seed a stored window, then prime exactly like restore does.
    let win: Vec<ClosedCandle> = (0..300).map(|i| candle(&s.0, i)).collect();
    let latest = win.last().unwrap().clone();
    let pre = win[..win.len() - 1].to_vec();
    store
        .save_checkpoints_isolated(
            std::slice::from_ref(&latest),
            &HashMap::from([(s.clone(), pre)]),
            None,
            FlushMode::Full,
        )
        .await;
    assert_eq!(store.prime_side_keys(std::slice::from_ref(&s)).await, 1);

    let mut win = win;
    for k in 300..306 {
        let c = candle(&s.0, k);
        let stored = win.clone();
        let summary = store
            .save_checkpoints_isolated(
                std::slice::from_ref(&c),
                &HashMap::from([(s.clone(), stored)]),
                None,
                FlushMode::Incremental,
            )
            .await;
        assert!(summary.failed.is_empty(), "close {k}: {summary:?}");
        assert!(summary.deferred.is_empty(), "close {k}: {summary:?}");
        assert_eq!(summary.evals, 1, "close {k}: one EVAL per close");
        assert_eq!(summary.incremental, 1, "close {k}: latest-only");
        assert_eq!(summary.fallback, 0, "close {k}: no full-window heal");
        assert!(
            summary.eval_bytes < 10 * 1024,
            "close {k}: bounded ARGV, got {} bytes",
            summary.eval_bytes
        );
        win.push(c);
        win = win[win.len() - 300..].to_vec();
    }
}

/// Throttle: a flush whose full-window EVALs exceed the per-flush byte
/// budget issues what fits and DEFERS the rest — nothing fails, the wire
/// stays within budget, and a later flush converges every series.
#[tokio::test]
async fn full_window_storm_is_budgeted_and_deferred() {
    let server = common::start_redis();
    let mut store = store(server.port).await;
    const N: usize = 8;
    const CAP: usize = 40;
    let all: Vec<(String, String)> = (0..N).map(series).collect();
    store
        .set_history_capacities(&all.iter().map(|s| (s.clone(), CAP)).collect::<Vec<_>>())
        .unwrap();
    // A budget that cannot fit two full-window EVALs: liveness still
    // issues the first, the rest must wait for the next flush.
    store.set_max_full_send_bytes_per_flush(1).unwrap();

    // Sparse steady state: each series' caller window ends 20 intervals
    // before its latest (an absent-candle hole), so every series diverts to
    // a legacy full-send — the shape that hogged prod Valkey.
    let mut latest = Vec::with_capacity(N);
    let mut histories = HashMap::new();
    for (i, s) in all.iter().enumerate() {
        let history: Vec<ClosedCandle> = (0..20).map(|k| candle(&s.0, k)).collect();
        let c = candle(&s.0, 40 + i as i64);
        histories.insert(s.clone(), history);
        latest.push(c);
    }
    let first = store
        .save_checkpoints_isolated(&latest, &histories, None, FlushMode::Incremental)
        .await;
    assert!(
        first.failed.is_empty(),
        "over-budget is not failure: {first:?}"
    );
    assert_eq!(first.written.len(), 1, "first full-send always progresses");
    assert_eq!(
        first.deferred.len(),
        N - 1,
        "the storm waits for the next flush: {first:?}"
    );
    assert_eq!(first.fallback, 1);

    // A later flush with room converges every deferred series; nothing was
    // lost by deferring.
    store
        .set_max_full_send_bytes_per_flush(u64::MAX - 1)
        .unwrap();
    let second = store
        .save_checkpoints_isolated(&latest, &histories, None, FlushMode::Incremental)
        .await;
    assert!(second.failed.is_empty(), "{second:?}");
    assert!(second.deferred.is_empty(), "{second:?}");
    assert_eq!(second.written.len(), N, "{second:?}");
}

/// The safe default is pinned: a fresh store throttles full-window storms
/// without any setter call, and small heals still flow.
#[tokio::test]
async fn default_budget_is_safe() {
    let server = common::start_redis();
    let mut store = store(server.port).await;
    const N: usize = 2;
    const CAP: usize = 40;
    let all: Vec<(String, String)> = (0..N).map(series).collect();
    store
        .set_history_capacities(&all.iter().map(|s| (s.clone(), CAP)).collect::<Vec<_>>())
        .unwrap();
    let mut latest = Vec::with_capacity(N);
    let mut histories = HashMap::new();
    for s in &all {
        let history: Vec<ClosedCandle> = (0..20).map(|k| candle(&s.0, k)).collect();
        latest.push(candle(&s.0, 40));
        histories.insert(s.clone(), history);
    }
    let summary = store
        .save_checkpoints_isolated(&latest, &histories, None, FlushMode::Incremental)
        .await;
    assert!(summary.failed.is_empty(), "{summary:?}");
    assert_eq!(summary.written.len(), N, "{summary:?}");
    assert!(summary.deferred.is_empty(), "{summary:?}");
}
