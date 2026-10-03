//! Close feed against a real throwaway redis-server: entry encoding, order,
//! seq contiguity, MAXLEN bound, amend, kill switch, failure counting.

mod common;

use std::collections::HashMap;

use common::start_redis;
use zenith::stream::checkpoint::{Namespace, decode_candle, encode_candle};
use zenith::stream::close_feed::{CloseFeed, FeedKind, MAXLEN, repair_amends};
use zenith::stream::models::ClosedCandle;

fn candle(product_id: &str, timeframe: &str, start: i64, close: &str) -> ClosedCandle {
    let mut c = decode_candle(
        product_id,
        timeframe,
        r#"{"v":2,"s":1790006400,"o":"1","h":"2","l":"0.5","c":"1.5","q":"3","n":4,"x":false,"xn":0,"xt":0}"#,
    )
    .unwrap();
    c.start = start;
    c.close = close.parse().unwrap();
    c.high = c.high.max(c.close);
    c
}

async fn conn(port: u16) -> redis::aio::MultiplexedConnection {
    redis::Client::open(format!("redis://127.0.0.1:{port}/"))
        .unwrap()
        .get_multiplexed_async_connection()
        .await
        .unwrap()
}

type Entries = Vec<(String, HashMap<String, String>)>;

async fn read(c: &mut redis::aio::MultiplexedConnection, key: &str) -> Entries {
    redis::cmd("XRANGE")
        .arg(key)
        .arg("-")
        .arg("+")
        .query_async(c)
        .await
        .unwrap()
}

#[tokio::test]
async fn entries_keep_mutation_order_seq_and_history_bytes() {
    let server = start_redis();
    let mut c = conn(server.port).await;
    let mut feed = CloseFeed::new(&Namespace::shadow(), "gen-1".into(), true);
    let a = candle("BTC-USD", "ONE_MINUTE", 1790006400, "1.5");
    let b = candle("ETH-USD", "FIVE_MINUTE", 1790006400, "1.6");
    let a2 = candle("BTC-USD", "ONE_MINUTE", 1790006400, "1.7");
    feed.push(FeedKind::Close, &a);
    feed.push(FeedKind::Close, &b);
    feed.push(FeedKind::Amend, &a2);
    feed.flush(&mut c).await;
    let more = candle("BTC-USD", "ONE_MINUTE", 1790006460, "1.8");
    feed.push(FeedKind::Close, &more);
    feed.flush(&mut c).await;

    let got = read(&mut c, "zenith:market-stream-rs:closes").await;
    let kinds: Vec<&str> = got.iter().map(|(_, f)| f["kind"].as_str()).collect();
    assert_eq!(kinds, ["close", "close", "amend", "close"]);
    let seqs: Vec<&str> = got.iter().map(|(_, f)| f["seq"].as_str()).collect();
    assert_eq!(seqs, ["1", "2", "3", "4"]);
    assert!(
        got.iter()
            .all(|(_, f)| f["v"] == "1" && f["gen"] == "gen-1")
    );
    assert_eq!(got[1].1["product"], "ETH-USD");
    assert_eq!(got[1].1["timeframe"], "FIVE_MINUTE");
    // Same encoder as the candle-history list entries.
    assert_eq!(got[0].1["candle"], encode_candle(&a).unwrap());
    assert_eq!(got[2].1["candle"], encode_candle(&a2).unwrap());
    assert_eq!((feed.appended, feed.failures, feed.last_seq), (4, 0, 4));
}

#[tokio::test]
async fn stream_is_bounded_by_approximate_maxlen() {
    let server = start_redis();
    let mut c = conn(server.port).await;
    let mut feed = CloseFeed::new(&Namespace::shadow(), "g".into(), true);
    let total = MAXLEN + 25_000;
    for i in 0..total {
        feed.push(
            FeedKind::Close,
            &candle("BTC-USD", "ONE_MINUTE", 1790006400 + 60 * i as i64, "1.5"),
        );
        if feed.pending_len() >= 5_000 {
            feed.flush(&mut c).await;
        }
    }
    feed.flush(&mut c).await;
    let len: usize = redis::cmd("XLEN")
        .arg("zenith:market-stream-rs:closes")
        .query_async(&mut c)
        .await
        .unwrap();
    assert!(len >= MAXLEN && len < total, "len={len}");
    assert_eq!(feed.last_seq, total as u64);
}

#[tokio::test]
async fn kill_switch_queues_and_writes_nothing() {
    let server = start_redis();
    let mut c = conn(server.port).await;
    let mut feed = CloseFeed::new(&Namespace::shadow(), "g".into(), false);
    feed.push(
        FeedKind::Close,
        &candle("BTC-USD", "ONE_MINUTE", 1790006400, "1.5"),
    );
    feed.flush(&mut c).await;
    assert_eq!(
        (feed.pending_len(), feed.appended, feed.failures),
        (0, 0, 0)
    );
    let exists: bool = redis::cmd("EXISTS")
        .arg("zenith:market-stream-rs:closes")
        .query_async(&mut c)
        .await
        .unwrap();
    assert!(!exists);
}

#[tokio::test]
async fn redis_down_counts_failures_and_recovery_leaves_a_seq_gap() {
    let server = start_redis();
    let mut c = conn(server.port).await;
    let mut feed = CloseFeed::new(&Namespace::shadow(), "g".into(), true);
    feed.push(
        FeedKind::Close,
        &candle("BTC-USD", "ONE_MINUTE", 1790006400, "1.5"),
    );
    feed.flush(&mut c).await;
    assert_eq!(feed.last_seq, 1);

    // Unencodable (misaligned) candle: counted, no seq burned.
    feed.push(
        FeedKind::Close,
        &candle("BTC-USD", "ONE_MINUTE", 1790006401, "1.5"),
    );
    assert_eq!((feed.failures, feed.pending_len()), (1, 0));

    drop(server); // redis is gone
    feed.push(
        FeedKind::Close,
        &candle("BTC-USD", "ONE_MINUTE", 1790006460, "1.5"),
    );
    feed.push(
        FeedKind::Close,
        &candle("BTC-USD", "ONE_MINUTE", 1790006520, "1.5"),
    );
    feed.flush(&mut c).await; // must not panic or hang
    assert_eq!(feed.failures, 3);
    assert_eq!((feed.appended, feed.last_seq), (1, 1));
    // Next seq continues past the dropped batch: the consumer sees the gap.
    assert_eq!(feed.pending_len(), 0);
}

#[tokio::test]
async fn entries_wait_for_their_history_commit_in_order() {
    use std::collections::HashSet;
    let server = start_redis();
    let mut c = conn(server.port).await;
    let mut feed = CloseFeed::new(&Namespace::shadow(), "g".into(), true);
    feed.push(
        FeedKind::Close,
        &candle("A-USD", "ONE_MINUTE", 1790006400, "1.5"),
    );
    feed.push(
        FeedKind::Close,
        &candle("B-USD", "ONE_MINUTE", 1790006400, "1.5"),
    );
    feed.push(
        FeedKind::Close,
        &candle("A-USD", "ONE_MINUTE", 1790006460, "1.5"),
    );
    let mut committed: HashSet<(String, String)> = HashSet::new();
    feed.flush_ready(&mut c, &committed).await;
    assert_eq!(feed.last_seq, 0, "nothing committed: nothing released");
    // Only B committed: A (first in queue) blocks the prefix.
    committed.insert(("B-USD".into(), "ONE_MINUTE".into()));
    feed.flush_ready(&mut c, &committed).await;
    assert_eq!(feed.last_seq, 0);
    committed.insert(("A-USD".into(), "ONE_MINUTE".into()));
    feed.flush_ready(&mut c, &committed).await;
    let got = read(&mut c, "zenith:market-stream-rs:closes").await;
    let seqs: Vec<&str> = got.iter().map(|(_, f)| f["seq"].as_str()).collect();
    assert_eq!(seqs, ["1", "2", "3"]);
}

#[tokio::test]
async fn repair_hole_fill_emits_amends_in_order_after_history_commit() {
    use std::collections::HashSet;
    let server = start_redis();
    let mut c = conn(server.port).await;
    let t0 = 1790006400;
    let before = vec![
        candle("A-USD", "ONE_MINUTE", t0, "1.5"),
        candle("A-USD", "ONE_MINUTE", t0 + 240, "1.5"),
    ];
    let mut after = before.clone();
    after.insert(1, candle("A-USD", "ONE_MINUTE", t0 + 60, "1.6"));
    after.insert(2, candle("A-USD", "ONE_MINUTE", t0 + 120, "1.7"));
    after.insert(3, candle("A-USD", "ONE_MINUTE", t0 + 180, "1.8"));
    after[4] = candle("A-USD", "ONE_MINUTE", t0 + 240, "1.9"); // changed
    let amends = repair_amends(&before, &after);
    let starts: Vec<i64> = amends.iter().map(|c| c.start).collect();
    assert_eq!(starts, [t0 + 60, t0 + 120, t0 + 180, t0 + 240]);

    let mut feed = CloseFeed::new(&Namespace::shadow(), "g".into(), true);
    feed.push_all(FeedKind::Amend, &amends);
    let mut committed: HashSet<(String, String)> = HashSet::new();
    feed.flush_ready(&mut c, &committed).await;
    assert_eq!(feed.last_seq, 0, "history not committed: nothing released");
    committed.insert(("A-USD".into(), "ONE_MINUTE".into()));
    feed.flush_ready(&mut c, &committed).await;
    let got = read(&mut c, "zenith:market-stream-rs:closes").await;
    assert!(got.iter().all(|(_, f)| f["kind"] == "amend"));
    let fed: Vec<String> = got.iter().map(|(_, f)| f["candle"].clone()).collect();
    let want: Vec<String> = amends.iter().map(|c| encode_candle(c).unwrap()).collect();
    assert_eq!(fed, want);
}
