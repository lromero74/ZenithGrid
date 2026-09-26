//! End-to-end test of the shadow stream service against a fake Coinbase
//! (REST product list + websocket replaying recorded live frames) and a real
//! throwaway redis-server. Nothing leaves localhost.

mod common;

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
    REQUIREMENTS_KEY, SHADOW_HEALTH_KEY, StreamConfig, parse_requirements, run,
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

/// Fake Coinbase websocket: records each connection's subscribe messages,
/// replays the recording, and drops the first connection of every shard
/// once to exercise reconnect.
async fn fake_ws(frames: Arc<Vec<String>>, subs: Subscriptions) -> SocketAddr {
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
                    tokio::time::timeout(Duration::from_millis(400), ws.next()).await
                {
                    mine.push(t.to_string());
                }
                subs.lock().unwrap().push(mine);
                for f in frames.iter() {
                    if ws.send(Message::text(f.clone())).await.is_err() {
                        return;
                    }
                }
                if drop_after_replay {
                    let _ = ws.close(None).await;
                    return;
                }
                loop {
                    let hb = json!({"channel": "heartbeats", "timestamp": chrono::Utc::now().to_rfc3339(),
                                    "sequence_num": 0, "events": [{"current_time": chrono::Utc::now().to_rfc3339(),
                                    "heartbeat_counter": 1}]});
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

async fn fake_rest(products: Vec<String>) -> SocketAddr {
    let body = json!({"products": products.iter().map(|p| json!({
        "product_id": p, "status": "online", "trading_disabled": false})).collect::<Vec<_>>()});
    let app = axum::Router::new().route(
        "/api/v3/brokerage/market/products",
        axum::routing::get(move || {
            let body = body.clone();
            async move { axum::Json(body) }
        }),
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
    let ws = fake_ws(frames.clone(), subs.clone()).await;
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
            _ => None,
        }
    };
    let cfg = StreamConfig::from_env(redis_url.clone(), env).unwrap();
    let (stop_tx, stop_rx) = tokio::sync::oneshot::channel::<()>();
    let service = tokio::spawn(run(cfg, async {
        let _ = stop_rx.await;
    }));

    // Wait for reconnects (each shard's first socket is dropped after replay) and checkpoints.
    let mut health = Value::Null;
    for _ in 0..150 {
        tokio::time::sleep(Duration::from_millis(100)).await;
        let raw: Option<String> = redis::cmd("GET")
            .arg(SHADOW_HEALTH_KEY)
            .query_async(&mut conn)
            .await
            .unwrap();
        if let Some(raw) = raw {
            health = serde_json::from_str(&raw).unwrap();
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
            if reconnects >= 2
                && connected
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
    let history = keys(&mut conn, "zenith:market-stream-rs:candle-history:*").await;
    assert!(
        !history.is_empty(),
        "history lists are written for registered series"
    );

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
