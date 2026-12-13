//! Golden parity for the stream CandleStore
//! (parity/stream/gen_store_golden.py): 300 random op sequences, full
//! observable state compared after every op.

use std::collections::{BTreeSet, HashMap};

use chrono::{TimeZone, Utc};
use serde_json::{Value, json};
use zenith::stream::candle_store::{CandleStore, StoreError};
use zenith::stream::checkpoint::{decode_candle, encode_candle};
use zenith::stream::models::ClosedCandle;
use zenith::stream::timeframes::seconds;

const SERIES: [(&str, &str); 3] = [
    ("ETH-USD", "ONE_MINUTE"),
    ("ETH-USD", "FIVE_MINUTE"),
    ("BTC-USD", "ONE_MINUTE"),
];
const BASE: i64 = 1_790_006_400;

fn golden() -> Value {
    let path = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../parity/stream/store_golden.json.gz"
    );
    let file = std::fs::File::open(path).expect("golden fixture");
    serde_json::from_reader(std::io::BufReader::new(flate2::read::GzDecoder::new(file))).unwrap()
}

fn candle(j: &Value) -> ClosedCandle {
    decode_candle(
        j["product_id"].as_str().unwrap(),
        j["timeframe"].as_str().unwrap(),
        j["encoded"].as_str().unwrap(),
    )
    .unwrap()
}

fn starts(v: &Value) -> Option<BTreeSet<i64>> {
    v.as_array()
        .map(|a| a.iter().map(|s| s.as_i64().unwrap()).collect())
}

fn state(store: &mut CandleStore) -> Value {
    let mut out = serde_json::Map::new();
    for (p, t) in SERIES {
        let interval = seconds(t).unwrap();
        let history: Vec<String> = store
            .history(p, t)
            .iter()
            .map(|c| encode_candle(c).unwrap())
            .collect();
        let bounds: Vec<i64> = store
            .bounds(p, t)
            .map(|(a, b)| vec![a.start, b.start])
            .unwrap_or_default();
        let last_before: Vec<Option<i64>> = [0, 3, 8]
            .iter()
            .map(|k| {
                store
                    .last_before(p, t, BASE + k * interval)
                    .map(|c| c.start)
            })
            .collect();
        out.insert(
            format!("{p}|{t}"),
            json!({
                "history": history,
                "health": store.health(p, t, None, true).as_str(),
                "health_no_parity": store.health(p, t, None, false).as_str(),
                "gap_starts": store.gap_bucket_starts(p, t).unwrap_or_default(),
                "gap_start": store.gap_bucket_start(p, t),
                "gap_window": store.gap_bucket_window(p, t).map(|(a, b)| vec![a, b]),
                "contiguous": store.contiguous_count(p, t, None),
                "contiguous_3": store.contiguous_count(p, t, Some(3)),
                "capacity": store.capacity(p, t),
                "bounds": bounds,
                "last_before": last_before,
            }),
        );
    }
    Value::Object(out)
}

fn config(v: &Value) -> HashMap<(String, String), i64> {
    v.as_array()
        .unwrap()
        .iter()
        .map(|r| {
            (
                (r[0].as_str().unwrap().into(), r[1].as_str().unwrap().into()),
                r[2].as_i64().unwrap(),
            )
        })
        .collect()
}

#[test]
fn candle_store_matches_python_golden() {
    let now = Utc.timestamp_opt(BASE, 0).unwrap();
    let cases = golden();
    let mut total = 0;
    for (ci, case) in cases.as_array().unwrap().iter().enumerate() {
        let mut store = CandleStore::new(
            case["safety_margin"].as_i64().unwrap(),
            case["max_history"].as_i64().unwrap(),
        )
        .unwrap();
        for (oi, op) in case["ops"].as_array().unwrap().iter().enumerate() {
            let (p, t) = (
                op["series"][0].as_str().unwrap(),
                op["series"][1].as_str().unwrap(),
            );
            let result: Result<Option<bool>, StoreError> = match op["op"].as_str().unwrap() {
                "configure" => store
                    .replace_configuration(config(&op["requirements"]), config(&op["retention"]))
                    .map(|_| None),
                "append" => store.append(candle(&op["candle"]), now).map(Some),
                "replace" => {
                    let cands: Vec<ClosedCandle> = op["candles"]
                        .as_array()
                        .unwrap()
                        .iter()
                        .map(candle)
                        .collect();
                    let window = op
                        .get("repaired_window")
                        .map(|w| (w[0].as_i64().unwrap(), w[1].as_i64().unwrap()));
                    let repaired = op.get("repaired_starts").and_then(starts);
                    let empty = op.get("authoritative_empty_starts").and_then(starts);
                    store
                        .replace_history(&cands, now, repaired.as_ref(), window, empty.as_ref())
                        .map(|_| None)
                }
                "mark_gap" => store
                    .mark_gap(
                        p,
                        t,
                        op["bucket_start"].as_i64(),
                        op["require_change"].as_bool().unwrap(),
                    )
                    .map(|_| None),
                "parity_quarantine" => store
                    .set_parity_quarantine(p, t, op["quarantined"].as_bool().unwrap())
                    .map(|_| None),
                "repair_window" => store
                    .record_repair_window(
                        p,
                        t,
                        (
                            op["window"][0].as_i64().unwrap(),
                            op["window"][1].as_i64().unwrap(),
                        ),
                    )
                    .map(|_| None),
                other => panic!("unknown op {other}"),
            };
            let ctx = format!("case {ci} op {oi} ({})", op["op"]);
            match (&result, op.get("error").and_then(Value::as_str)) {
                (Ok(r), None) => {
                    if let Some(want) = op.get("result") {
                        assert_eq!(json!(r), *want, "{ctx}: result");
                    }
                }
                (Err(StoreError::Conflict(_)), Some("conflict"))
                | (Err(StoreError::Invalid(_)), Some("invalid")) => {}
                (got, want) => panic!("{ctx}: rust {got:?}, python error {want:?}"),
            }
            let got = state(&mut store);
            if got != op["state"] {
                for (series, want) in op["state"].as_object().unwrap() {
                    for (field, w) in want.as_object().unwrap() {
                        let g = &got[series][field];
                        assert_eq!(g, w, "{ctx}: {series} {field}\nop: {op:#}");
                    }
                }
            }
            total += 1;
        }
    }
    assert!(total > 7000, "fixture shrank: {total} ops");
}

#[test]
fn replay_long_history() {
    const N: i64 = 10_000;
    let mut store = CandleStore::new(0, N).unwrap();
    store.set_requirement("BTC-USD", "ONE_MINUTE", N).unwrap();
    let now = Utc::now();
    let mut candle = ClosedCandle {
        product_id: "BTC-USD".into(),
        timeframe: "ONE_MINUTE".into(),
        start: 0,
        open: 1.into(),
        high: 1.into(),
        low: 1.into(),
        close: 1.into(),
        volume: 1.into(),
        trade_count: 1,
        synthetic: false,
        synthetic_count: 0,
        synthetic_total: 1,
    };
    for index in 0..N {
        candle.start = index * 120;
        assert!(store.append(candle.clone(), now).unwrap());
    }
    let started = std::time::Instant::now();
    for index in (0..N).rev() {
        candle.start = index * 120;
        assert!(!store.append(candle.clone(), now).unwrap());
    }
    eprintln!("Replayed {N} candles in {:?}", started.elapsed());
    // Neither a hole nor a revised value may silently overwrite published history.
    for start in [60, 0, N / 2 * 120, (N - 1) * 120] {
        candle.start = start;
        candle.volume = 2.into();
        assert!(matches!(
            store.append(candle.clone(), now),
            Err(StoreError::Conflict(_))
        ));
    }
    assert_eq!(store.history("BTC-USD", "ONE_MINUTE").len(), N as usize);
}
