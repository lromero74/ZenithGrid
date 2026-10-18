//! End-to-end test of the shadow stream service against a fake Coinbase
//! (REST product list + websocket replaying recorded live frames) and a real
//! throwaway redis-server. Nothing leaves localhost.

mod common;

use std::collections::HashMap;
use std::io::BufRead;
use std::net::SocketAddr;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use common::start_redis;
use futures_util::{SinkExt, StreamExt};
use serde_json::{Value, json};
use tokio_tungstenite::tungstenite::Message;
use zenith::stream::checkpoint::{Namespace, decode_candle};
use zenith::stream::connection::{
    build_product_subscription_plan, build_subscription_messages, channels_for_source,
    shard_logical_products,
};
use zenith::stream::service::{
    Clock, REQUIREMENTS_KEY, SHADOW_HEALTH_KEY, StreamConfig, parse_requirements, run,
};

fn recorded_frames() -> Vec<String> {
    let path = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../parity/stream/recording.jsonl.gz"
    );
    let file = std::fs::File::open(path).unwrap();
    std::io::BufReader::new(flate2::read::GzDecoder::new(file))
        .lines()
        .map(|l| {
            serde_json::from_str::<Value>(&l.unwrap()).unwrap()["raw"]
                .as_str()
                .unwrap()
                .to_string()
        })
        .collect()
}

fn traded_products(frames: &[String]) -> Vec<String> {
    let mut set = std::collections::BTreeSet::new();
    for f in frames {
        if let Ok(p) = zenith::stream::protocol::parse_message(f) {
            set.extend(p.trades.into_iter().map(|t| t.product_id));
        }
    }
    set.into_iter().collect()
}

type Subscriptions = Arc<Mutex<Vec<Vec<String>>>>;

/// Market time running 60x faster than the wall clock, shared by the fake
/// exchange and the service, so candles close in seconds.
#[derive(Clone, Copy)]
struct SimClock {
    base: chrono::DateTime<chrono::Utc>,
    start: std::time::Instant,
}

impl SimClock {
    /// Starts 2s into a minute, so the service's startup minute reliably
    /// receives trades (the case the startup quarantine exists for).
    fn new() -> Self {
        let now = chrono::Utc::now().timestamp();
        let base = chrono::DateTime::from_timestamp(now.div_euclid(60) * 60 + 2, 0).unwrap();
        Self {
            base,
            start: std::time::Instant::now(),
        }
    }

    fn now(&self) -> chrono::DateTime<chrono::Utc> {
        let sim = self.start.elapsed().mul_f64(60.0);
        self.base + chrono::Duration::from_std(sim).unwrap()
    }
}

fn iso(dt: chrono::DateTime<chrono::Utc>) -> String {
    dt.to_rfc3339_opts(chrono::SecondsFormat::Micros, true)
}

/// Stamp a recorded frame as if it were published now (trades 200ms earlier).
fn restamp(raw: &str, now: chrono::DateTime<chrono::Utc>) -> String {
    let mut v: Value = serde_json::from_str(raw).unwrap();
    if v.get("timestamp").is_some() {
        v["timestamp"] = json!(iso(now));
    }
    if let Some(events) = v.get_mut("events").and_then(Value::as_array_mut) {
        for event in events {
            if event.get("current_time").is_some() {
                event["current_time"] = json!(iso(now));
            }
            if let Some(trades) = event.get_mut("trades").and_then(Value::as_array_mut) {
                for t in trades {
                    t["time"] = json!(iso(now - chrono::Duration::milliseconds(200)));
                }
            }
        }
    }
    v.to_string()
}

/// Fake Coinbase websocket: records each connection's subscribe messages,
/// replays the recording, and drops the first connection of every shard
/// once to exercise reconnect.
async fn fake_ws(frames: Arc<Vec<String>>, subs: Subscriptions, clock: SimClock) -> SocketAddr {
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    tokio::spawn(async move {
        let mut n = 0usize;
        while let Ok((tcp, _)) = listener.accept().await {
            n += 1;
            let (frames, subs) = (frames.clone(), subs.clone());
            let drop_after_replay = n <= 2;
            tokio::spawn(async move {
                let mut ws = tokio_tungstenite::accept_async(tcp).await.unwrap();
                let mut mine = Vec::new();
                // Subscriptions arrive first; the last one is the heartbeats (shard 0) or ticker.
                while let Ok(Some(Ok(Message::Text(t)))) =
                    tokio::time::timeout(Duration::from_millis(100), ws.next()).await
                {
                    mine.push(t.to_string());
                }
                subs.lock().unwrap().push(mine);
                for chunk in frames.chunks(10) {
                    for f in chunk {
                        if ws
                            .send(Message::text(restamp(f, clock.now())))
                            .await
                            .is_err()
                        {
                            return;
                        }
                    }
                    tokio::time::sleep(Duration::from_millis(1)).await;
                }
                if drop_after_replay {
                    let _ = ws.close(None).await;
                    return;
                }
                loop {
                    let now = iso(clock.now());
                    let hb = json!({"channel": "heartbeats", "timestamp": now,
                                    "events": [{"current_time": now, "heartbeat_counter": 1}]});
                    if ws.send(Message::text(hb.to_string())).await.is_err() {
                        return;
                    }
                    tokio::time::sleep(Duration::from_millis(200)).await;
                }
            });
        }
    });
    addr
}

/// The canonical REST price every fake candle carries: distinct from any
/// recorded trade, so a finalized minute is recognizable in the store.
const CANONICAL_PRICE: &str = "12345.6";

async fn fake_rest(products: Vec<String>) -> SocketAddr {
    let body = json!({"products": products.iter().map(|p| json!({
        "product_id": p, "status": "online", "trading_disabled": false})).collect::<Vec<_>>()});
    // Public candles: one flat candle per bucket of the requested
    // granularity within the window, newest first. Candle-history repair
    // (FIVE_MINUTE, etc.) requests other granularities alongside the
    // canonical finalizer's ONE_MINUTE, so this must serve any valid one.
    let candles = |axum::extract::Query(q): axum::extract::Query<HashMap<String, String>>| async move {
        let start: i64 = q["start"].parse().unwrap();
        let end: i64 = q["end"].parse().unwrap();
        let interval = zenith::stream::timeframes::seconds(&q["granularity"])
            .expect("candles request used a supported granularity");
        let rows: Vec<Value> = (start.div_euclid(interval)..end.div_euclid(interval))
            .rev()
            .map(|m| json!({"start": (m * interval).to_string(), "low": CANONICAL_PRICE, "high": CANONICAL_PRICE,
                           "open": CANONICAL_PRICE, "close": CANONICAL_PRICE, "volume": "1"}))
            .collect();
        axum::Json(json!({"candles": rows}))
    };
    let app = axum::Router::new()
        .route(
            "/api/v3/brokerage/market/products",
            axum::routing::get(move || {
                let body = body.clone();
                async move { axum::Json(body) }
            }),
        )
        .route(
            "/api/v3/brokerage/market/products/{product}/candles",
            axum::routing::get(candles),
        );
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    tokio::spawn(async move { axum::serve(listener, app).await.unwrap() });
    addr
}

async fn keys(conn: &mut redis::aio::MultiplexedConnection, pattern: &str) -> Vec<String> {
    redis::cmd("KEYS")
        .arg(pattern)
        .query_async(conn)
        .await
        .unwrap()
}

#[tokio::test(flavor = "multi_thread")]
async fn shadow_service_streams_recorded_frames_into_its_own_namespace() {
    let _ = rustls::crypto::ring::default_provider().install_default();
    let redis_server = start_redis();
    let frames = Arc::new(recorded_frames());
    let products = traded_products(&frames);
    assert!(products.len() >= 3, "recording has too few traded products");
    let subs: Subscriptions = Arc::default();
    let clock = SimClock::new();
    let ws = fake_ws(frames.clone(), subs.clone(), clock).await;
    let rest = fake_rest(products.clone()).await;

    let redis_url = format!("redis://127.0.0.1:{}/", redis_server.port);
    let mut conn = redis::Client::open(redis_url.as_str())
        .unwrap()
        .get_multiplexed_async_connection()
        .await
        .unwrap();
    let requirements: Vec<Value> = products
        .iter()
        .flat_map(|p| [json!([p, "FIVE_MINUTE", 3]), json!([p, "ONE_MINUTE", 10])])
        .collect();
    let doc = json!({"version": "test-v1", "updated_at": "2026-09-26T00:00:00+00:00", "requirements": requirements});
    let _: () = redis::cmd("SET")
        .arg(REQUIREMENTS_KEY)
        .arg(doc.to_string())
        .query_async(&mut conn)
        .await
        .unwrap();

    let env = |k: &str| -> Option<String> {
        match k {
            "ZENITH_STREAM_WS_URL" => Some(format!("ws://{ws}")),
            "ZENITH_STREAM_API_URL" => Some(format!("http://{rest}")),
            "ZENITH_STREAM_SHARDS" => Some("2".into()),
            "ZENITH_STREAM_SUBSCRIBE_DELAY_SECONDS" => Some("0.01".into()),
            "ZENITH_STREAM_HEALTH_SECONDS" => Some("0.2".into()),
            "ZENITH_STREAM_CHECKPOINT_SECONDS" => Some("0.1".into()),
            "ZENITH_STREAM_STALE_AFTER_SECONDS" => Some("3".into()),
            "ZENITH_STREAM_RECONNECT_MAX_SECONDS" => Some("1".into()),
            // The REST budget paces in real seconds; the sim clock runs 60x.
            "ZENITH_STREAM_CANONICAL_CLOSE_REQUESTS_PER_MINUTE" => Some("360".into()),
            "ZENITH_STREAM_FINALIZE_SECONDS" => Some("0.05".into()),
            "ZENITH_STREAM_REPAIR_INTERVAL_SECONDS" => Some("1".into()),
            // "standard" spends spare capacity on warming histories instead
            // of the conservative default's single request/minute, so the
            // fake REST server's history repair can finish inside the test's
            // real-time budget.
            "ZENITH_STREAM_REST_PROFILE" => Some("standard".into()),
            _ => None,
        }
    };
    let mut cfg = StreamConfig::from_env(redis_url.clone(), env).unwrap();
    cfg.clock = Clock(Arc::new(move || clock.now()));
    let restart_cfg = cfg.clone();
    let (stop_tx, stop_rx) = tokio::sync::oneshot::channel::<()>();
    let service = tokio::spawn(run(cfg, async {
        let _ = stop_rx.await;
    }));

    // Wait for reconnects (each shard's first socket is dropped after replay) and checkpoints.
    let mut health = Value::Null;
    // Wait on observable progress, not a wall-clock budget. The shared REST
    // budget meters per-owner requests in 60 REAL-second windows (that is the
    // exchange's real rate limit, so it must not follow the 60x sim clock).
    // Whether the startup repair job also covers the reconnect gaps is a race
    // with the scheduler; when it doesn't, the next repair job blocks until
    // the owner's 60 s window rolls, and under load that can repeat for a
    // few windows (observed: runs healing at ~65 s, and runs still all-gap at
    // 120 s with the second repair job blocked on the budget window). So: succeed as soon as the condition holds; fail only
    // if the service makes no progress for several budget windows (stall), or
    // on a generous hang-guard ceiling.
    const STALL_LIMIT: Duration = Duration::from_secs(150); // > 2 budget windows
    const HANG_GUARD: Duration = Duration::from_secs(600);
    let started = std::time::Instant::now();
    let mut last_progress = (std::time::Instant::now(), String::new());
    loop {
        if started.elapsed() > HANG_GUARD || last_progress.0.elapsed() > STALL_LIMIT {
            break;
        }
        tokio::time::sleep(Duration::from_millis(100)).await;
        let raw: Option<String> = redis::cmd("GET")
            .arg(SHADOW_HEALTH_KEY)
            .query_async(&mut conn)
            .await
            .unwrap();
        if let Some(raw) = raw {
            health = serde_json::from_str(&raw).unwrap();
            let signature = format!(
                "{}|{}|{}|{}|{}|{}",
                health["repair"]["jobs"],
                health["repair"]["series_completed"],
                health["repair"]["in_flight"],
                health["canonical"]["finalized"],
                health["series_health"],
                health["guard_actions"],
            );
            if signature != last_progress.1 {
                last_progress = (std::time::Instant::now(), signature);
            }
            let reconnects: u64 = health["shards"]
                .as_array()
                .unwrap()
                .iter()
                .map(|s| s["reconnects"].as_u64().unwrap())
                .sum();
            let connected = health["shards"]
                .as_array()
                .unwrap()
                .iter()
                .all(|s| s["connected"] == json!(true));
            let published = health["published"]["ONE_MINUTE"].as_u64().unwrap_or(0);
            let finalized = health["canonical"]["finalized"].as_u64().unwrap_or(0);
            // Repair must have warmed a series before the assertions below run.
            let repaired = health["repair"]["jobs"].as_u64().unwrap_or(0);
            let healthy = health["series_health"]["healthy"].as_u64().unwrap_or(0);
            let repair_jobs = health["repair"]["jobs"].as_u64().unwrap_or(0);
            let healthy_series = health["series_health"]["healthy"].as_u64().unwrap_or(0);
            if reconnects >= 2
                && connected
                && published > 0
                && finalized > 0
                && repaired > 0
                && healthy > 0
                && repair_jobs > 0
                && healthy_series > 0
                && !keys(&mut conn, "zenith:market-stream-rs:candle:*")
                    .await
                    .is_empty()
            {
                break;
            }
        }
    }
    let _ = stop_tx.send(());
    tokio::time::timeout(Duration::from_secs(10), service)
        .await
        .unwrap()
        .unwrap()
        .unwrap();

    // Health: frames flowed, candles published, both shards reconnected once.
    assert!(health["messages"].as_u64().unwrap() > 1000, "{health:#}");
    assert!(
        health["published"]["ONE_MINUTE"].as_u64().unwrap_or(0) > 0,
        "{health:#}"
    );
    assert_eq!(health["parse_failures"], json!(0), "{health:#}");
    assert_eq!(health["pipeline_errors"], json!(0), "{health:#}");
    assert_eq!(health["requirements_version"], json!("test-v1"));
    assert_eq!(
        health["series"].as_u64().unwrap() as usize,
        products.len() * 2
    );

    // Candle-history repair backfilled the warming FIVE_MINUTE/ONE_MINUTE
    // histories through the fake REST server: jobs ran, series reached
    // "healthy", and nothing errored.
    let repair = &health["repair"];
    assert!(repair["enabled"].as_bool().unwrap(), "{repair}");
    assert!(repair["jobs"].as_u64().unwrap() > 0, "{repair}");
    assert_eq!(repair["recent_errors"], json!([]), "{repair}");
    assert!(
        health["series_health"]["healthy"].as_u64().unwrap_or(0) > 0,
        "{health:#}"
    );

    // Shadow namespace only: Python's keys are never touched.
    let shadow = keys(&mut conn, "zenith:market-stream-rs:candle:*").await;
    assert!(!shadow.is_empty());
    assert!(
        keys(&mut conn, "zenith:market-stream:candle*")
            .await
            .is_empty(),
        "wrote Python's namespace"
    );
    for key in keys(&mut conn, "zenith:market-stream-rs:candle:*").await {
        let rest = key.trim_start_matches("zenith:market-stream-rs:candle:");
        let (p, t) = rest.rsplit_once(':').unwrap();
        let raw: String = redis::cmd("GET")
            .arg(&key)
            .query_async(&mut conn)
            .await
            .unwrap();
        decode_candle(p, t, &raw).expect("valid shadow checkpoint");
    }
    // The coverage guards are wired in (their logic is golden-pinned in
    // golden_source_guard.rs / golden_pipeline.rs): the first connect
    // observes every product, the startup minute and the subscribe snapshot
    // are quarantined, and a dropped socket quarantines what it alone covered.
    let guard = &health["guard_actions"];
    for kind in [
        "begin_observation_planned",
        "quarantine_buckets_startup",
        "quarantine_buckets_snapshot",
        "quarantine_products_disconnect",
    ] {
        assert!(
            guard[kind].as_u64().unwrap_or(0) > 0,
            "{kind} never applied: {guard}"
        );
    }
    let history = keys(&mut conn, "zenith:market-stream-rs:candle-history:*").await;
    assert!(
        !history.is_empty(),
        "history lists are written for registered series"
    );

    // Canonical finalization: settled live minutes were replaced by the REST
    // reference and persisted, with no REST or apply errors.
    let canonical = &health["canonical"];
    assert_eq!(canonical["enabled"], json!(true), "{canonical}");
    assert!(canonical["finalized"].as_u64().unwrap() > 0, "{canonical}");
    assert_eq!(canonical["errors"], json!(0), "{canonical}");
    assert_eq!(canonical["rest_errors"], json!(0), "{canonical}");
    let mut canonical_minutes = 0;
    for key in keys(
        &mut conn,
        "zenith:market-stream-rs:candle-history:*:ONE_MINUTE",
    )
    .await
    {
        let rest = key.trim_start_matches("zenith:market-stream-rs:candle-history:");
        let (p, t) = rest.rsplit_once(':').unwrap();
        let rows: Vec<String> = redis::cmd("LRANGE")
            .arg(&key)
            .arg(0)
            .arg(-1)
            .query_async(&mut conn)
            .await
            .unwrap();
        canonical_minutes += rows
            .iter()
            .map(|raw| decode_candle(p, t, raw).unwrap())
            .filter(|c| c.close.to_string() == CANONICAL_PRICE)
            .count();
    }
    assert!(canonical_minutes > 0, "no canonical minute was persisted");

    // Close feed: ordered close/amend entries, contiguous seq per process
    // generation, candle bytes as the history lists encode them.
    assert!(
        health["close_feed_appended"].as_u64().unwrap() > 0,
        "{health:#}"
    );
    assert_eq!(health["close_feed_failures"], json!(0), "{health:#}");
    let feed: Vec<(String, HashMap<String, String>)> = redis::cmd("XRANGE")
        .arg("zenith:market-stream-rs:closes")
        .arg("-")
        .arg("+")
        .query_async(&mut conn)
        .await
        .unwrap();
    assert!(!feed.is_empty());
    let mut history_rows = std::collections::HashSet::new();
    let mut list_keys = keys(
        &mut conn,
        "zenith:market-stream-rs:candle-history:*:ONE_MINUTE",
    )
    .await;
    list_keys.extend(
        keys(
            &mut conn,
            "zenith:market-stream-rs:candle-history:*:FIVE_MINUTE",
        )
        .await,
    );
    for key in list_keys {
        let rows: Vec<String> = redis::cmd("LRANGE")
            .arg(&key)
            .arg(0)
            .arg(-1)
            .query_async(&mut conn)
            .await
            .unwrap();
        history_rows.extend(rows);
    }
    let (mut closes, mut amends, mut identical) = (0, 0, 0);
    let mut last_seq: HashMap<String, u64> = HashMap::new();
    for (_, f) in &feed {
        assert_eq!(f["v"], "1");
        match f["kind"].as_str() {
            "close" => closes += 1,
            "amend" => amends += 1,
            other => panic!("unknown kind {other}"),
        }
        decode_candle(&f["product"], &f["timeframe"], &f["candle"]).expect("feed candle decodes");
        if history_rows.contains(&f["candle"]) {
            identical += 1;
        }
        let seq: u64 = f["seq"].parse().unwrap();
        let prev = last_seq.insert(f["gen"].clone(), seq).unwrap_or(0);
        assert_eq!(seq, prev + 1, "seq gap within gen {}", f["gen"]);
    }
    assert!(closes > 0 && amends > 0, "closes={closes} amends={amends}");
    assert!(identical > 0, "no feed candle matches a history entry");

    // Each socket subscribed exactly the planned messages for its shard.
    let rest_products: Vec<Value> = products
        .iter()
        .map(|p| json!({"product_id": p, "status": "online", "trading_disabled": false}))
        .collect();
    let plan = build_product_subscription_plan(&rest_products);
    let shards = shard_logical_products(&plan, &products, 2).unwrap();
    let expected: Vec<Vec<String>> = shards
        .iter()
        .enumerate()
        .map(|(i, shard)| {
            let transports = plan.transport_products(shard.iter().map(String::as_str));
            build_subscription_messages(
                &transports,
                50,
                &channels_for_source(i as i64, 0).unwrap(),
                true,
                None,
            )
            .unwrap()
        })
        .collect();
    let seen = subs.lock().unwrap().clone();
    assert!(
        seen.len() >= 4,
        "expected an initial and a reconnect socket per shard, saw {}",
        seen.len()
    );
    for s in &seen {
        assert!(
            expected.contains(s),
            "unexpected subscription sequence {s:?}"
        );
    }
    for e in &expected {
        assert!(
            seen.iter().filter(|s| *s == e).count() >= 2,
            "shard did not resubscribe after reconnect"
        );
    }

    // Restart: the service restores its own shadow histories (with the
    // restart quarantine) instead of warming from nothing.
    let first_started = health["started_at"].clone();
    let (stop_tx, stop_rx) = tokio::sync::oneshot::channel::<()>();
    let service = tokio::spawn(run(restart_cfg, async {
        let _ = stop_rx.await;
    }));
    let mut restarted = Value::Null;
    for _ in 0..100 {
        tokio::time::sleep(Duration::from_millis(100)).await;
        let raw: Option<String> = redis::cmd("GET")
            .arg(SHADOW_HEALTH_KEY)
            .query_async(&mut conn)
            .await
            .unwrap();
        if let Some(raw) = raw {
            let h: Value = serde_json::from_str(&raw).unwrap();
            if h["started_at"] != first_started {
                restarted = h;
                break;
            }
        }
    }
    let _ = stop_tx.send(());
    tokio::time::timeout(Duration::from_secs(10), service)
        .await
        .unwrap()
        .unwrap()
        .unwrap();
    assert!(
        restarted["restored_series"].as_u64().unwrap_or(0) > 0,
        "{restarted:#}"
    );
    assert_eq!(restarted["restore_failures"], json!(0), "{restarted:#}");
    assert!(
        keys(&mut conn, "zenith:market-stream:candle*")
            .await
            .is_empty()
    );
}

#[test]
fn primary_namespace_requires_explicit_opt_in() {
    let env = |pairs: &'static [(&'static str, &'static str)]| {
        move |k: &str| {
            pairs
                .iter()
                .find(|(key, _)| *key == k)
                .map(|(_, v)| v.to_string())
        }
    };
    let shadow = StreamConfig::from_env("redis://x/".into(), env(&[])).unwrap();
    assert_eq!(shadow.namespace, Namespace::shadow());
    assert!(
        StreamConfig::from_env(
            "redis://x/".into(),
            env(&[("ZENITH_STREAM_NAMESPACE", "primary")])
        )
        .is_err()
    );
    let primary = StreamConfig::from_env(
        "redis://x/".into(),
        env(&[
            ("ZENITH_STREAM_NAMESPACE", "primary"),
            ("ZENITH_STREAM_ALLOW_PRIMARY", "1"),
        ]),
    )
    .unwrap();
    assert_eq!(primary.namespace, Namespace::python());
    assert!(
        StreamConfig::from_env(
            "redis://x/".into(),
            env(&[("ZENITH_STREAM_NAMESPACE", "other")])
        )
        .is_err()
    );
    assert!(
        StreamConfig::from_env("redis://x/".into(), env(&[("ZENITH_STREAM_SHARDS", "0")])).is_err()
    );
}

#[test]
fn requirements_document_parses_strictly() {
    let ok = parse_requirements(r#"{"version":"v","requirements":[["ETH-USD","ONE_MINUTE",5]]}"#)
        .unwrap();
    assert_eq!(
        ok.requirements,
        vec![(("ETH-USD".into(), "ONE_MINUTE".into()), 5)]
    );
    for bad in [
        r#"{"requirements":[]}"#,
        r#"{"version":"v"}"#,
        r#"{"version":"v","requirements":[["ETH-USD","NINE_MINUTE",5]]}"#,
        r#"{"version":"v","requirements":[["ETH-USD","ONE_MINUTE",0]]}"#,
        r#"{"version":"v","requirements":[["ETH-USD","ONE_MINUTE"]]}"#,
        "nope",
    ] {
        assert!(parse_requirements(bad).is_err(), "{bad}");
    }
}
