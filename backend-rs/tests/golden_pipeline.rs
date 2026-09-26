//! Golden parity for the stream pipeline live path
//! (parity/stream/gen_pipeline_golden.py): multi-hour sessions replayed op by
//! op; every published candle, provisional preview, parity invalidation and
//! the final store state must match Python.

use serde_json::{Value, json};
use zenith::stream::checkpoint::encode_candle;
use zenith::stream::models::{ClosedCandle, TradeEvent};
use zenith::stream::pipeline::StreamCandlePipeline;
use zenith::stream::protocol::parse_timestamp;
use zenith::stream::pydecimal::parse_py_decimal;

fn golden() -> Value {
    let path = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../parity/stream/pipeline_golden.json.gz"
    );
    let file = std::fs::File::open(path).expect("golden fixture");
    serde_json::from_reader(std::io::BufReader::new(flate2::read::GzDecoder::new(file))).unwrap()
}

fn s(v: &Value) -> String {
    v.as_str().unwrap().to_string()
}

fn strings(v: &Value) -> Vec<String> {
    v.as_array().unwrap().iter().map(s).collect()
}

fn trade(j: &Value) -> TradeEvent {
    TradeEvent {
        product_id: s(&j["product_id"]),
        trade_id: s(&j["trade_id"]),
        price: parse_py_decimal(&j["price"]).unwrap(),
        size: parse_py_decimal(&j["size"]).unwrap(),
        side: s(&j["side"]),
        event_time: parse_timestamp(&j["event_time"]).unwrap(),
        sequence_num: j["sequence_num"].as_i64(),
        snapshot: j["snapshot"].as_bool().unwrap(),
    }
}

fn enc(c: &ClosedCandle) -> Value {
    json!({"product_id": c.product_id, "timeframe": c.timeframe, "encoded": encode_candle(c).unwrap()})
}

fn encs(cs: &[ClosedCandle]) -> Value {
    Value::Array(cs.iter().map(enc).collect())
}

fn state(p: &mut StreamCandlePipeline) -> Value {
    let mut keys: Vec<(String, String)> = p.requirements().keys().cloned().collect();
    keys.sort();
    let mut out: Vec<Value> = keys
        .into_iter()
        .map(|key| {
            let (prod, tf) = (key.0.clone(), key.1.clone());
            let history: Vec<String> = p
                .store
                .history(&prod, &tf)
                .iter()
                .map(|c| encode_candle(c).unwrap())
                .collect();
            let (inherited, live) = p.reconnect_gap_buckets(&key);
            json!({
                "series": [prod, tf],
                "history": history,
                "health": p.health(&prod, &tf).as_str(),
                "gaps": p.store.gap_bucket_starts(&prod, &tf).unwrap_or_default(),
                "restart_gaps": p.restart_gap_buckets(&key),
                "reconnect_inherited": inherited,
                "reconnect_live": live,
            })
        })
        .collect();
    let [q, rq, cq] = p.quarantine_state();
    out.push(json!({"quarantined": q, "restart_quarantined": rq, "reconnect_quarantined": cq}));
    Value::Array(out)
}

fn requirements(v: &Value) -> Vec<((String, String), i64)> {
    v.as_array()
        .unwrap()
        .iter()
        .map(|r| ((s(&r[0]), s(&r[1])), r[2].as_i64().unwrap()))
        .collect()
}

#[test]
fn pipeline_live_path_matches_python_golden() {
    let cases = golden();
    let (mut published_total, mut rollups) = (0, 0);
    for (ci, case) in cases.as_array().unwrap().iter().enumerate() {
        let mut p = StreamCandlePipeline::new(
            case["lateness"].as_f64().unwrap(),
            case["settle"].as_f64().unwrap(),
        );
        for (oi, op) in case["ops"].as_array().unwrap().iter().enumerate() {
            let ctx = format!("case {ci} op {oi} ({})", op["op"]);
            match op["op"].as_str().unwrap() {
                "configure" => {
                    let result = p
                        .configure_requirements(&requirements(&op["requirements"]))
                        .unwrap();
                    let mut got: Vec<Value> = result
                        .into_iter()
                        .map(|((a, b), n)| json!([a, b, n]))
                        .collect();
                    got.sort_by_key(|v| v.to_string());
                    let mut want = op["result"].as_array().unwrap().clone();
                    want.sort_by_key(|v| v.to_string());
                    assert_eq!(got, want, "{ctx}");
                }
                "transports" => {
                    let mapping: Vec<(String, String)> = op["mapping"]
                        .as_array()
                        .unwrap()
                        .iter()
                        .map(|m| (s(&m[0]), s(&m[1])))
                        .collect();
                    p.configure_product_transports(&mapping).unwrap();
                }
                "source" => {
                    let key = (
                        op["key"][0].as_i64().unwrap(),
                        op["key"][1].as_i64().unwrap(),
                    );
                    p.set_close_source_active(key, op["active"].as_bool().unwrap())
                        .unwrap();
                }
                "quarantine" => {
                    let dropped = p
                        .quarantine_products(
                            &strings(&op["products"]),
                            parse_timestamp(&op["observed_at"]).unwrap(),
                            op["reconnect"].as_bool().unwrap(),
                        )
                        .unwrap();
                    assert_eq!(json!(dropped), op["dropped"], "{ctx}");
                }
                "restore" => {
                    let decode = |v: &Value| {
                        zenith::stream::checkpoint::decode_candle(
                            v["product_id"].as_str().unwrap(),
                            v["timeframe"].as_str().unwrap(),
                            v["encoded"].as_str().unwrap(),
                        )
                        .unwrap()
                    };
                    let loaded: std::collections::HashMap<_, _> = op["loaded"]
                        .as_array()
                        .unwrap()
                        .iter()
                        .map(|row| {
                            let checkpoint = (!row[2].is_null()).then(|| decode(&row[2]));
                            let history = row[3]
                                .as_array()
                                .unwrap()
                                .iter()
                                .map(decode)
                                .collect::<Vec<_>>();
                            ((s(&row[0]), s(&row[1])), (checkpoint, history))
                        })
                        .collect();
                    let restored = p
                        .restore(
                            &strings(&op["products"]),
                            parse_timestamp(&op["started_at"]).unwrap(),
                            &loaded,
                        )
                        .unwrap();
                    assert_eq!(json!(restored), op["result"], "{ctx}");
                }
                "observe" => {
                    p.begin_observation(
                        &strings(&op["products"]),
                        parse_timestamp(&op["observed_at"]).unwrap(),
                        op["restart"].as_bool().unwrap(),
                        op["planned"].as_bool().unwrap(),
                    )
                    .unwrap();
                }
                "quarantine_buckets" => {
                    let buckets: Vec<(String, i64)> = op["buckets"]
                        .as_array()
                        .unwrap()
                        .iter()
                        .map(|b| (s(&b[0]), b[1].as_i64().unwrap()))
                        .collect();
                    let dropped = p
                        .quarantine_buckets(&buckets, op["restart"].as_bool().unwrap())
                        .unwrap();
                    assert_eq!(json!(dropped), op["dropped"], "{ctx}");
                }
                "trades" => {
                    let trades: Vec<TradeEvent> =
                        op["trades"].as_array().unwrap().iter().map(trade).collect();
                    let source = (
                        op["source"][0].as_i64().unwrap(),
                        op["source"][1].as_i64().unwrap(),
                    );
                    let published = p
                        .process_trades(
                            &trades,
                            parse_timestamp(&op["received_at"]).unwrap(),
                            Some(parse_timestamp(&op["published_at"]).unwrap()),
                            Some(source),
                            &strings(&op["products"]),
                            op["sweep"].as_bool().unwrap(),
                        )
                        .unwrap();
                    assert_eq!(encs(&published), op["published"], "{ctx}: published");
                    assert_eq!(
                        encs(&p.drain_provisional_closes()),
                        op["provisional"],
                        "{ctx}: provisional"
                    );
                    let inv: Vec<Value> = p
                        .drain_parity_invalidations()
                        .into_iter()
                        .map(|(a, b, c)| json!([a, b, c]))
                        .collect();
                    assert_eq!(
                        Value::Array(inv),
                        op["invalidations"],
                        "{ctx}: invalidations"
                    );
                    published_total += published.len();
                    rollups += published
                        .iter()
                        .filter(|c| c.timeframe != "ONE_MINUTE")
                        .count();
                }
                "state" => {
                    let got = state(&mut p);
                    for (g, w) in got
                        .as_array()
                        .unwrap()
                        .iter()
                        .zip(op["state"].as_array().unwrap())
                    {
                        assert_eq!(
                            g,
                            w,
                            "{ctx}: {}",
                            w.get("series").unwrap_or(&json!("quarantine"))
                        );
                    }
                    assert_eq!(
                        got.as_array().unwrap().len(),
                        op["state"].as_array().unwrap().len(),
                        "{ctx}"
                    );
                }
                other => panic!("unknown op {other}"),
            }
        }
    }
    assert!(
        published_total > 1500 && rollups > 300,
        "fixture shrank: {published_total}/{rollups}"
    );
}
