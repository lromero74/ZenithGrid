//! Golden parity for canonical REST finalization of stream closes
//! (parity/stream/gen_finalizer_golden.py): minute-by-minute sessions of
//! queued live and quiet closes and finalize passes over the Rust backfill,
//! serving the recorded Coinbase responses.

use std::collections::{HashMap, HashSet};
use std::sync::{Arc, Mutex};

use serde_json::{Map, Value, json};
use zenith::stream::backfill::{BoundedCandleBackfill, FetchError, Fetcher, Owner, Window};
use zenith::stream::checkpoint::{decode_candle, encode_candle};
use zenith::stream::close_finalizer::CanonicalCloseFinalizer;
use zenith::stream::models::ClosedCandle;
use zenith::stream::protocol::parse_timestamp;

const ROW_KEYS: [&str; 6] = ["start", "open", "high", "low", "close", "volume"];

fn golden() -> Value {
    let path = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../parity/stream/finalizer_golden.json.gz"
    );
    let file = std::fs::File::open(path).expect("golden fixture");
    serde_json::from_reader(std::io::BufReader::new(flate2::read::GzDecoder::new(file))).unwrap()
}

fn s(v: &Value) -> String {
    v.as_str().unwrap().to_string()
}

fn window(v: &Value) -> Window {
    (
        s(&v[0]),
        v[1].as_i64().unwrap(),
        v[2].as_i64().unwrap(),
        s(&v[3]),
    )
}

fn row(v: &Value) -> Value {
    match v {
        Value::Array(cells) => Value::Object(
            ROW_KEYS
                .iter()
                .zip(cells)
                .map(|(k, c)| (k.to_string(), c.clone()))
                .collect::<Map<_, _>>(),
        ),
        other => other.clone(),
    }
}

fn candle(v: &Value) -> ClosedCandle {
    decode_candle(
        v["product_id"].as_str().unwrap(),
        v["timeframe"].as_str().unwrap(),
        v["encoded"].as_str().unwrap(),
    )
    .unwrap()
}

fn enc(c: &ClosedCandle) -> Value {
    json!({"product_id": c.product_id, "timeframe": c.timeframe, "encoded": encode_candle(c).unwrap()})
}

type Table = Arc<Mutex<HashMap<Window, Result<Vec<Value>, FetchError>>>>;

#[tokio::test]
async fn finalizer_matches_python_golden() {
    let (mut passes, mut finalized_total, mut recent_samples) = (0, 0, 0);
    for (ci, case) in golden().as_array().unwrap().iter().enumerate() {
        let table: Table = Arc::default();
        let requested: Arc<Mutex<Vec<Window>>> = Arc::default();
        for op in case["ops"].as_array().unwrap() {
            for req in op
                .get("requests")
                .and_then(Value::as_array)
                .into_iter()
                .flatten()
            {
                let resp = &req[4];
                let value = match resp.get("error").and_then(Value::as_str) {
                    Some("rate_limited") => Err(FetchError::RateLimited),
                    Some(e) => Err(FetchError::Failed(e.to_string())),
                    None => Ok(resp["rows"].as_array().unwrap().iter().map(row).collect()),
                };
                table.lock().unwrap().insert(window(req), value);
            }
        }
        let (t, q) = (table.clone(), requested.clone());
        let fetcher: Fetcher = Arc::new(move |w: Window| {
            let (t, q) = (t.clone(), q.clone());
            Box::pin(async move {
                q.lock().unwrap().push(w.clone());
                t.lock()
                    .unwrap()
                    .get(&w)
                    .cloned()
                    .unwrap_or_else(|| panic!("Rust requested a window Python did not: {w:?}"))
            })
        });
        let b = &case["backfill"];
        let backfill = BoundedCandleBackfill::new(
            fetcher,
            b["max_concurrency"].as_u64().unwrap() as usize,
            b["max_requests_per_run"].as_i64().unwrap(),
            None,
            Owner::Canonical,
        )
        .unwrap();
        let f = &case["finalizer"];
        let mut finalizer = CanonicalCloseFinalizer::new(
            backfill,
            f["settle_delay_seconds"].as_f64().unwrap(),
            f["retry_delay_seconds"].as_f64().unwrap(),
            f["max_requests_per_minute"].as_i64().unwrap(),
            f["max_reference_attempts"].as_u64().unwrap() as u32,
        )
        .unwrap();
        for (oi, op) in case["ops"].as_array().unwrap().iter().enumerate() {
            let ctx = format!("case {ci} op {oi} ({})", op["op"]);
            match op["op"].as_str().unwrap() {
                "seed" => {
                    let candles: Vec<ClosedCandle> = op["candles"]
                        .as_array()
                        .unwrap()
                        .iter()
                        .map(candle)
                        .collect();
                    assert_eq!(
                        json!(finalizer.seed_canonical_priors(&candles)),
                        op["result"],
                        "{ctx}"
                    );
                }
                "queue" => {
                    let candles: Vec<ClosedCandle> = op["candles"]
                        .as_array()
                        .unwrap()
                        .iter()
                        .map(candle)
                        .collect();
                    finalizer
                        .queue_canonical_closes(&candles, parse_timestamp(&op["at"]).unwrap())
                        .unwrap();
                }
                "quiet" => {
                    let products: Vec<String> =
                        op["products"].as_array().unwrap().iter().map(s).collect();
                    let marks: HashMap<String, Option<chrono::DateTime<chrono::Utc>>> =
                        op["watermarks"]
                            .as_array()
                            .unwrap()
                            .iter()
                            .map(|m| {
                                (
                                    s(&m[0]),
                                    (!m[1].is_null()).then(|| parse_timestamp(&m[1]).unwrap()),
                                )
                            })
                            .collect();
                    finalizer
                        .queue_quiet_closes(&products, parse_timestamp(&op["at"]).unwrap(), &marks)
                        .unwrap();
                }
                "finalize" => {
                    requested.lock().unwrap().clear();
                    let now = parse_timestamp(&op["at"]).unwrap();
                    let r = finalizer
                        .finalize_ready_candles(now, op["request_limit"].as_i64())
                        .await
                        .unwrap();
                    let mut got_requests = requested.lock().unwrap().clone();
                    got_requests.sort();
                    let mut want: Vec<Window> = op["requests"]
                        .as_array()
                        .unwrap()
                        .iter()
                        .map(window)
                        .collect();
                    want.sort();
                    assert_eq!(got_requests, want, "{ctx}: requests");
                    let key = |k: &(String, String, i64)| json!([k.0, k.1, k.2]);
                    assert_eq!(
                        Value::Array(r.finalized.iter().map(enc).collect()),
                        op["finalized"],
                        "{ctx}: finalized"
                    );
                    assert_eq!(
                        Value::Array(
                            r.comparisons
                                .iter()
                                .map(|(a, b)| json!([enc(a), enc(b)]))
                                .collect()
                        ),
                        op["comparisons"],
                        "{ctx}: comparisons"
                    );
                    assert_eq!(
                        Value::Array(r.deferred.iter().map(key).collect()),
                        op["deferred"],
                        "{ctx}: deferred"
                    );
                    assert_eq!(
                        Value::Array(r.skipped.iter().map(key).collect()),
                        op["skipped"],
                        "{ctx}: skipped"
                    );
                    let tel = finalizer.telemetry(now);
                    assert_eq!(
                        json!({"pending": tel.pending, "ready": tel.ready, "attempted": tel.attempted,
                               "finalized": tel.finalized, "deferred": tel.deferred,
                               "capacity_deferred": tel.capacity_deferred, "rest_errors": tel.rest_errors,
                               "exact_candle_missing": tel.exact_candle_missing, "requests": tel.requests}),
                        op["telemetry"],
                        "{ctx}: telemetry"
                    );
                    // Diagnostics sample (Rust-only): bounded, and present
                    // whenever a REST error was counted.
                    let recent = finalizer.recent_errors();
                    assert!(recent.len() <= 5, "{ctx}: {recent:?}");
                    assert_eq!(recent.is_empty(), tel.rest_errors == 0, "{ctx}");
                    recent_samples += recent.len();
                    let series: Vec<Value> = finalizer
                        .pending_series()
                        .iter()
                        .map(|(p, t)| json!([p, t]))
                        .collect();
                    assert_eq!(
                        Value::Array(series),
                        op["pending_series"],
                        "{ctx}: pending_series"
                    );
                    let ready_at = finalizer
                        .ready_at()
                        .map(|d| d.format("%Y-%m-%dT%H:%M:%S%:z").to_string());
                    assert_eq!(json!(ready_at), op["ready_at"], "{ctx}: ready_at");
                    finalized_total += r.finalized.len();
                    passes += 1;
                }
                other => panic!("unknown op {other}"),
            }
        }
        let _ = HashSet::<()>::new();
    }
    assert!(
        passes > 1500 && finalized_total > 2000,
        "fixture shrank: {passes} passes, {finalized_total} finalized"
    );
    assert!(recent_samples > 0, "no REST error was ever sampled");
}
