//! Golden parity for the Valkey checkpoint store: replays the ops recorded by
//! parity/stream/gen_checkpoint_golden.py against a throwaway redis-server and
//! requires the identical keyspace after every save and identical load results.
//! Needs `redis-server` on PATH (brew install redis).

use std::collections::HashMap;

mod common;

use common::start_redis;
use serde_json::{Value, json};
use zenith::stream::checkpoint::{
    CandleCheckpointStore, CheckpointError, FlushMode, Namespace, decode_candle, encode_candle,
};
use zenith::stream::models::ClosedCandle;

fn golden() -> Value {
    let path = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../parity/stream/checkpoint_golden.json.gz"
    );
    let file = std::fs::File::open(path).expect("golden fixture");
    serde_json::from_reader(std::io::BufReader::new(flate2::read::GzDecoder::new(file))).unwrap()
}

fn candle_json(c: &ClosedCandle) -> Value {
    json!({"product_id": c.product_id, "timeframe": c.timeframe, "encoded": encode_candle(c).unwrap()})
}

fn from_encoded(product_id: &str, timeframe: &str, raw: &str) -> ClosedCandle {
    decode_candle(product_id, timeframe, raw).unwrap()
}

/// Suffix-hash side keys (`:h`) are Rust-protocol metadata: the Python path
/// that recorded this fixture never writes them, and the differential spec
/// pins list-content equality only for the same reason. The golden compares
/// the Python-visible keyspace, so side keys are filtered from the dump —
/// their lifecycle is pinned by the differential (prime/heal/progression),
/// not here.
async fn dump(conn: &mut redis::aio::MultiplexedConnection) -> Value {
    let mut keys: Vec<String> = redis::cmd("KEYS").arg("*").query_async(conn).await.unwrap();
    keys.retain(|k| !k.ends_with(":h"));
    keys.sort();
    let mut out = serde_json::Map::new();
    for key in keys {
        let kind: String = redis::cmd("TYPE")
            .arg(&key)
            .query_async(conn)
            .await
            .unwrap();
        let ttl: i64 = redis::cmd("TTL").arg(&key).query_async(conn).await.unwrap();
        let value = if kind == "string" {
            let v: String = redis::cmd("GET").arg(&key).query_async(conn).await.unwrap();
            json!(v)
        } else {
            let v: Vec<String> = redis::cmd("LRANGE")
                .arg(&key)
                .arg(0)
                .arg(-1)
                .query_async(conn)
                .await
                .unwrap();
            json!(v)
        };
        out.insert(key, json!({"type": kind, "value": value, "ttl": ttl}));
    }
    Value::Object(out)
}

/// Same keys, types and values; TTLs within a couple of seconds (clock ticks).
fn assert_state(i: usize, got: &Value, want: &Value) {
    let (g, w) = (got.as_object().unwrap(), want.as_object().unwrap());
    assert_eq!(
        g.keys().collect::<Vec<_>>(),
        w.keys().collect::<Vec<_>>(),
        "op {i}: key set"
    );
    for (k, wv) in w {
        let gv = &g[k];
        assert_eq!(gv["type"], wv["type"], "op {i}: {k} type");
        assert_eq!(gv["value"], wv["value"], "op {i}: {k} value");
        let (gt, wt) = (gv["ttl"].as_i64().unwrap(), wv["ttl"].as_i64().unwrap());
        assert!(
            (gt - wt).abs() <= 2 || (gt < 0 && gt == wt),
            "op {i}: {k} ttl {gt} vs {wt}"
        );
    }
}

#[tokio::test]
async fn checkpoint_store_matches_python_golden() {
    let server = start_redis();
    let g = golden();
    let client = redis::Client::open(format!("redis://127.0.0.1:{}/", server.port)).unwrap();
    let mut raw = client.get_multiplexed_async_connection().await.unwrap();
    let mut store = CandleCheckpointStore::new(
        raw.clone(),
        g["ttl_seconds"].as_i64().unwrap(),
        Namespace::python(),
    )
    .unwrap();
    let (mut saves, mut loads) = (0, 0);
    for (i, op) in g["ops"].as_array().unwrap().iter().enumerate() {
        let s = |k: &str| op[k].as_str().unwrap().to_string();
        match op["op"].as_str().unwrap() {
            "capacities" => {
                let caps: Vec<_> = op["capacities"]
                    .as_array()
                    .unwrap()
                    .iter()
                    .map(|c| ((s_of(&c[0]), s_of(&c[1])), c[2].as_u64().unwrap() as usize))
                    .collect();
                store.set_history_capacities(&caps).unwrap();
            }
            "save" => {
                let candles: Vec<ClosedCandle> = op["candles_encoded"]
                    .as_array()
                    .unwrap()
                    .iter()
                    .map(|c| {
                        from_encoded(
                            c["product_id"].as_str().unwrap(),
                            c["timeframe"].as_str().unwrap(),
                            c["encoded"].as_str().unwrap(),
                        )
                    })
                    .collect();
                let mut histories = HashMap::new();
                for (series, items) in op["history_encoded"].as_object().unwrap() {
                    let (p, t) = series.split_once('|').unwrap();
                    let h = items
                        .as_array()
                        .unwrap()
                        .iter()
                        .map(|e| from_encoded(p, t, e.as_str().unwrap()))
                        .collect();
                    histories.insert((p.to_string(), t.to_string()), h);
                }
                store
                    .save_checkpoints(&candles, &histories, None, FlushMode::Full)
                    .await
                    .unwrap();
                assert_state(i, &dump(&mut raw).await, &op["state"]);
                saves += 1;
            }
            "raw_set" => {
                let _: () = redis::cmd("SET")
                    .arg(s("key"))
                    .arg(s("value"))
                    .query_async(&mut raw)
                    .await
                    .unwrap();
            }
            "raw_rpush" => {
                let _: () = redis::cmd("RPUSH")
                    .arg(s("key"))
                    .arg(s("value"))
                    .query_async(&mut raw)
                    .await
                    .unwrap();
            }
            "load_checkpoint" => {
                match store
                    .load_checkpoint(&s("product_id"), &s("timeframe"))
                    .await
                {
                    Ok(c) => {
                        assert!(
                            op.get("error").is_none(),
                            "op {i}: Python failed closed, Rust decoded {c:?}"
                        );
                        assert_eq!(
                            c.as_ref().map(candle_json).unwrap_or(Value::Null),
                            op["result"],
                            "op {i}"
                        );
                    }
                    Err(CheckpointError::Corrupt { .. }) => {
                        assert_eq!(
                            op["error"],
                            json!(true),
                            "op {i}: Rust failed closed, Python decoded"
                        )
                    }
                    Err(e) => panic!("op {i}: {e}"),
                }
                loads += 1;
            }
            "load_history" => {
                let h = store
                    .load_history(
                        &s("product_id"),
                        &s("timeframe"),
                        op["capacity"].as_u64().unwrap() as usize,
                    )
                    .await
                    .unwrap();
                assert_eq!(
                    Value::Array(h.iter().map(candle_json).collect()),
                    op["result"],
                    "op {i}"
                );
                loads += 1;
            }
            other => panic!("unknown op {other}"),
        }
    }
    assert_state(usize::MAX, &dump(&mut raw).await, &g["final"]);
    assert!(
        saves >= 50 && loads >= 60,
        "fixture shrank: saves={saves} loads={loads}"
    );
}

fn s_of(v: &Value) -> String {
    v.as_str().unwrap().to_string()
}

#[tokio::test]
async fn shadow_namespace_never_touches_python_keys() {
    let server = start_redis();
    let client = redis::Client::open(format!("redis://127.0.0.1:{}/", server.port)).unwrap();
    let mut raw = client.get_multiplexed_async_connection().await.unwrap();
    let mut store = CandleCheckpointStore::new(raw.clone(), 600, Namespace::shadow()).unwrap();
    store
        .set_history_capacities(&[(("ETH-USD".into(), "ONE_MINUTE".into()), 3)])
        .unwrap();
    let c = from_encoded(
        "ETH-USD",
        "ONE_MINUTE",
        r#"{"v":2,"s":1790006400,"o":"1","h":"2","l":"0.5","c":"1.5","q":"3","n":4,"x":false,"xn":0,"xt":0}"#,
    );
    store
        .save_checkpoints(
            std::slice::from_ref(&c),
            &HashMap::new(),
            None,
            FlushMode::Full,
        )
        .await
        .unwrap();
    let keys: Vec<String> = redis::cmd("KEYS")
        .arg("*")
        .query_async(&mut raw)
        .await
        .unwrap();
    assert!(
        !keys.is_empty()
            && keys
                .iter()
                .all(|k| k.starts_with("zenith:market-stream-rs:")),
        "{keys:?}"
    );
    assert_eq!(
        store
            .load_checkpoint("ETH-USD", "ONE_MINUTE")
            .await
            .unwrap(),
        Some(c)
    );
}

#[tokio::test]
async fn invalid_input_writes_nothing() {
    let server = start_redis();
    let client = redis::Client::open(format!("redis://127.0.0.1:{}/", server.port)).unwrap();
    let mut raw = client.get_multiplexed_async_connection().await.unwrap();
    let mut store = CandleCheckpointStore::new(raw.clone(), 600, Namespace::python()).unwrap();
    let good = from_encoded(
        "ETH-USD",
        "ONE_MINUTE",
        r#"{"v":2,"s":1790006400,"o":"1","h":"2","l":"0.5","c":"1.5","q":"3","n":4,"x":false,"xn":0,"xt":0}"#,
    );
    let mut misaligned = good.clone();
    misaligned.start += 1;
    let mut bad_product = good.clone();
    bad_product.product_id = "eth-usd".into();
    for batch in [
        vec![good.clone(), misaligned],
        vec![good.clone(), bad_product],
    ] {
        assert!(matches!(
            store
                .save_checkpoints(&batch, &HashMap::new(), None, FlushMode::Full)
                .await,
            Err(CheckpointError::Invalid(_))
        ));
    }
    // History without a registered capacity is refused too.
    let hist = HashMap::from([(
        ("ETH-USD".to_string(), "ONE_MINUTE".to_string()),
        vec![good.clone()],
    )]);
    assert!(matches!(
        store
            .save_checkpoints(std::slice::from_ref(&good), &hist, None, FlushMode::Full)
            .await,
        Err(CheckpointError::Invalid(_))
    ));
    let keys: Vec<String> = redis::cmd("KEYS")
        .arg("*")
        .query_async(&mut raw)
        .await
        .unwrap();
    assert!(keys.is_empty(), "{keys:?}");
    assert!(CandleCheckpointStore::new(raw.clone(), 0, Namespace::python()).is_err());
    assert!(
        store
            .set_history_capacities(&[(("ETH-USD".into(), "ONE_MINUTE".into()), 0)])
            .is_err()
    );
}

#[tokio::test]
async fn unreachable_server_reports_the_whole_batch_as_failed() {
    let server = start_redis();
    let client = redis::Client::open(format!("redis://127.0.0.1:{}/", server.port)).unwrap();
    let conn = client.get_multiplexed_async_connection().await.unwrap();
    let mut store = CandleCheckpointStore::new(conn, 600, Namespace::python()).unwrap();
    drop(server);
    let good = from_encoded(
        "ETH-USD",
        "ONE_MINUTE",
        r#"{"v":2,"s":1790006400,"o":"1","h":"2","l":"0.5","c":"1.5","q":"3","n":4,"x":false,"xn":0,"xt":0}"#,
    );
    let err = store
        .save_checkpoints(
            &[good.clone(), good],
            &HashMap::new(),
            Some(std::time::Duration::from_secs(2)),
            FlushMode::Full,
        )
        .await
        .unwrap_err();
    assert!(
        matches!(
            err,
            CheckpointError::Batch {
                failed_count: 2,
                ..
            }
        ),
        "{err:?}"
    );
}
