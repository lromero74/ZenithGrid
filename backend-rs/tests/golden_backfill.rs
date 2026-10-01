//! Golden parity for the REST candle backfill
//! (parity/stream/gen_backfill_golden.py). Each case replays multi-run
//! sessions against one backfill (cursors and learned seeds persist), serving
//! the exact recorded Coinbase responses; any request Python did not make fails.

use std::collections::{BTreeMap, HashMap, HashSet};
use std::sync::{Arc, Mutex};

use serde_json::{Map, Value, json};
use zenith::stream::backfill::{BoundedCandleBackfill, FetchError, Fetcher, Owner, Window};
use zenith::stream::checkpoint::{decode_candle, encode_candle};
use zenith::stream::models::ClosedCandle;

const ROW_KEYS: [&str; 6] = ["start", "open", "high", "low", "close", "volume"];

fn golden() -> Value {
    let path = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../parity/stream/backfill_golden.json.gz"
    );
    let file = std::fs::File::open(path).expect("golden fixture");
    serde_json::from_reader(std::io::BufReader::new(flate2::read::GzDecoder::new(file))).unwrap()
}

fn s(v: &Value) -> String {
    v.as_str().unwrap().to_string()
}

fn key(v: &Value) -> (String, String) {
    (s(&v[0]), s(&v[1]))
}

fn window(v: &Value) -> Window {
    (
        s(&v[0]),
        v[1].as_i64().unwrap(),
        v[2].as_i64().unwrap(),
        s(&v[3]),
    )
}

/// Compact array rows back to Coinbase's object rows.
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

fn enc(c: &ClosedCandle) -> Value {
    json!({"product_id": c.product_id, "timeframe": c.timeframe, "encoded": encode_candle(c).unwrap()})
}

type Responses = Arc<Mutex<HashMap<Window, Result<Vec<Value>, FetchError>>>>;

#[tokio::test]
async fn backfill_matches_python_golden() {
    let cases = golden();
    let (mut runs_checked, mut completed) = (0, 0);
    for (ci, case) in cases.as_array().unwrap().iter().enumerate() {
        let responses: Responses = Arc::default();
        let requested: Arc<Mutex<Vec<Window>>> = Arc::default();
        let (r, q) = (responses.clone(), requested.clone());
        let fetcher: Fetcher = Arc::new(move |w: Window| {
            let (r, q) = (r.clone(), q.clone());
            Box::pin(async move {
                q.lock().unwrap().push(w.clone());
                r.lock()
                    .unwrap()
                    .get(&w)
                    .cloned()
                    .unwrap_or_else(|| panic!("Rust requested a window Python did not: {w:?}"))
            })
        });
        let c = &case["constructor"];
        let owner = match c["request_owner"].as_str().unwrap() {
            "repair" => Owner::Repair,
            "canonical" => Owner::Canonical,
            _ => Owner::Parity,
        };
        let mut backfill = BoundedCandleBackfill::new(
            fetcher,
            c["max_concurrency"].as_u64().unwrap() as usize,
            c["max_requests_per_run"].as_i64().unwrap(),
            c.get("max_requests_per_batch").and_then(Value::as_i64),
            owner,
        )
        .unwrap();
        let transports: Vec<(String, String)> = case["transports"]
            .as_array()
            .unwrap()
            .iter()
            .map(key)
            .collect();
        if !transports.is_empty() {
            backfill.configure_product_transports(&transports).unwrap();
        }
        for (ri, run) in case["runs"].as_array().unwrap().iter().enumerate() {
            let ctx = format!("case {ci} run {ri}");
            {
                let mut table = responses.lock().unwrap();
                table.clear();
                for req in run["requests"].as_array().unwrap() {
                    let resp = &req[4];
                    let value = match resp.get("error").and_then(Value::as_str) {
                        Some("rate_limited") => Err(FetchError::RateLimited),
                        Some(e) => Err(FetchError::Failed(e.to_string())),
                        None => Ok(resp["rows"].as_array().unwrap().iter().map(row).collect()),
                    };
                    table.insert(window(req), value);
                }
            }
            requested.lock().unwrap().clear();
            let requirements: BTreeMap<_, _> = run["requirements"]
                .as_array()
                .unwrap()
                .iter()
                .map(|r| (key(r), r[2].as_i64().unwrap()))
                .collect();
            let anchors: HashMap<_, _> = run["gap_anchors"]
                .as_array()
                .unwrap()
                .iter()
                .map(|r| (key(r), r[2].as_i64().unwrap()))
                .collect();
            let windows: HashMap<_, _> = run["gap_windows"]
                .as_array()
                .unwrap()
                .iter()
                .map(|r| (key(r), (r[2].as_i64().unwrap(), r[3].as_i64().unwrap())))
                .collect();
            let priors: HashMap<_, _> = run["priors"]
                .as_array()
                .unwrap()
                .iter()
                .map(|r| {
                    let e = &r[2];
                    (
                        key(r),
                        decode_candle(
                            e["product_id"].as_str().unwrap(),
                            e["timeframe"].as_str().unwrap(),
                            e["encoded"].as_str().unwrap(),
                        )
                        .unwrap(),
                    )
                })
                .collect();
            let keyset = |v: &Value| -> HashSet<(String, String)> {
                v.as_array().unwrap().iter().map(key).collect()
            };
            let result = backfill
                .backfill_requirements(
                    &requirements,
                    run["end"].as_i64().unwrap(),
                    &anchors,
                    &windows,
                    &priors,
                    &keyset(&run["priority"]),
                    &keyset(&run["secondary"]),
                    run["request_limit"].as_i64(),
                    run["batch_limit"].as_i64(),
                )
                .await;
            let mut got_requests: Vec<Window> = requested.lock().unwrap().clone();
            got_requests.sort();
            let mut want_requests: Vec<Window> = run["requests"]
                .as_array()
                .unwrap()
                .iter()
                .map(window)
                .collect();
            want_requests.sort();
            assert_eq!(got_requests, want_requests, "{ctx}: requests");
            match (result, run.get("raised")) {
                (Err(_), Some(_)) => {}
                (Err(e), None) => panic!("{ctx}: Rust raised {e}, Python did not"),
                (Ok(_), Some(e)) => panic!("{ctx}: Python raised {e}, Rust did not"),
                (Ok(r), None) => {
                    let w = &run["result"];
                    let pair = |(p, t): &(String, String)| json!([p, t]);
                    let got = json!({
                        "completed": r.completed.iter().map(|(k, cs)| json!([k.0, k.1, cs.iter().map(enc).collect::<Vec<_>>()])).collect::<Vec<_>>(),
                        "deferred": r.deferred.iter().map(pair).collect::<Vec<_>>(),
                        "errors": r.errors.keys().map(pair).collect::<Vec<_>>(),
                        "request_count": r.request_count,
                        "coverage_windows": r.coverage_windows.iter().map(|(k, w)| json!([k.0, k.1, w.0, w.1])).collect::<Vec<_>>(),
                        "empty_starts": r.authoritative_empty_starts.iter().map(|(k, s)| json!([k.0, k.1, s])).collect::<Vec<_>>(),
                        "quiet_windows": r.quiet_windows.iter().map(|(k, w)| json!([k.0, k.1, w.0, w.1])).collect::<Vec<_>>(),
                    });
                    for field in [
                        "completed",
                        "deferred",
                        "errors",
                        "request_count",
                        "coverage_windows",
                        "empty_starts",
                        "quiet_windows",
                    ] {
                        assert_eq!(got[field], w[field], "{ctx}: {field}");
                    }
                    completed += r.completed.len();
                }
            }
            runs_checked += 1;
        }
    }
    assert!(
        runs_checked > 600 && completed > 500,
        "fixture shrank: {runs_checked} runs, {completed} completed"
    );
}
