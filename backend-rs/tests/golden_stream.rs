//! Golden parity for the stream port: Python parsing + candle building on
//! recorded live Coinbase frames and crafted edge cases
//! (parity/stream/gen_candle_golden.py).

use serde_json::Value;
use zenith::stream::candle_builder::OneMinuteCandleBuilder;
use zenith::stream::models::TradeEvent;
use zenith::stream::protocol::{parse_message, parse_timestamp};
use zenith::stream::pydecimal::{parse_py_decimal, py_str};

fn golden() -> Value {
    let path = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../parity/stream/candle_golden.json.gz"
    );
    let file = std::fs::File::open(path).expect("golden fixture");
    serde_json::from_reader(std::io::BufReader::new(flate2::read::GzDecoder::new(file))).unwrap()
}

fn iso(dt: &chrono::DateTime<chrono::Utc>) -> String {
    // Python isoformat(): microseconds only when non-zero, "+00:00" offset.
    let base = dt.format("%Y-%m-%dT%H:%M:%S").to_string();
    let micros = dt.timestamp_subsec_micros();
    if micros == 0 {
        format!("{base}+00:00")
    } else {
        format!("{base}.{micros:06}+00:00")
    }
}

fn trade_from(j: &Value) -> TradeEvent {
    TradeEvent {
        product_id: j["product_id"].as_str().unwrap().into(),
        trade_id: j["trade_id"].as_str().unwrap().into(),
        price: parse_py_decimal(&j["price"]).unwrap(),
        size: parse_py_decimal(&j["size"]).unwrap(),
        side: j["side"].as_str().unwrap().into(),
        event_time: parse_timestamp(&j["event_time"]).unwrap(),
        sequence_num: j["sequence_num"].as_i64(),
        snapshot: j["snapshot"].as_bool().unwrap(),
    }
}

#[test]
fn protocol_parsing_matches_python_on_recorded_frames() {
    let g = golden();
    let frames = g["frames"].as_array().unwrap();
    assert!(frames.len() > 1000);
    let mut failures = Vec::new();
    for (i, f) in frames.iter().enumerate() {
        let parsed = parse_message(f["raw"].as_str().unwrap());
        if f.get("error").is_some() {
            if parsed.is_ok() {
                failures.push(format!("#{i}: Python rejected, Rust accepted"));
            }
            continue;
        }
        let Ok(p) = parsed else {
            failures.push(format!("#{i}: Rust rejected: {parsed:?}"));
            continue;
        };
        if p.channel != f["channel"].as_str().unwrap()
            || p.sequence_num != f["sequence_num"].as_i64()
            || p.heartbeat != f["heartbeat"].as_bool().unwrap()
            || p.unknown != f["unknown"].as_bool().unwrap()
        {
            failures.push(format!("#{i}: envelope differs"));
        }
        if let Some(pub_at) = f["published_at"].as_str()
            && p.published_at.map(|d| iso(&d)).as_deref() != Some(pub_at)
        {
            failures.push(format!(
                "#{i}: published_at {:?} != {pub_at}",
                p.published_at
            ));
        }
        let want: Vec<&Value> = f["trades"].as_array().unwrap().iter().collect();
        if want.len() != p.trades.len() {
            failures.push(format!("#{i}: trade count"));
            continue;
        }
        for (w, t) in want.iter().zip(&p.trades) {
            let got = (
                t.product_id.as_str(),
                t.trade_id.as_str(),
                py_str(&t.price),
                py_str(&t.size),
                t.side.as_str(),
                iso(&t.event_time),
                t.snapshot,
            );
            let exp = (
                w["product_id"].as_str().unwrap(),
                w["trade_id"].as_str().unwrap(),
                w["price"].as_str().unwrap().to_string(),
                w["size"].as_str().unwrap().to_string(),
                w["side"].as_str().unwrap(),
                w["event_time"].as_str().unwrap().to_string(),
                w["snapshot"].as_bool().unwrap(),
            );
            if got != exp {
                failures.push(format!("#{i}: trade {got:?} != {exp:?}"));
            }
        }
        let tickers: Vec<(String, String, Option<String>, Option<String>)> = p
            .tickers
            .iter()
            .map(|t| {
                (
                    t.product_id.clone(),
                    py_str(&t.price),
                    t.best_bid.map(|d| py_str(&d)),
                    t.best_ask.map(|d| py_str(&d)),
                )
            })
            .collect();
        let want_t: Vec<(String, String, Option<String>, Option<String>)> =
            serde_json::from_value(f["tickers"].clone()).unwrap();
        if tickers != want_t {
            failures.push(format!("#{i}: tickers differ"));
        }
    }
    assert!(
        failures.is_empty(),
        "{} mismatches, e.g.\n{}",
        failures.len(),
        failures[..failures.len().min(8)].join("\n")
    );
}

fn replay(section: &Value) {
    let mut b = OneMinuteCandleBuilder::new(golden()["allowed_lateness_seconds"].as_f64().unwrap());
    let mut failures = Vec::new();
    for (i, step) in section["steps"].as_array().unwrap().iter().enumerate() {
        match step["op"].as_str().unwrap() {
            "ingest" => {
                let received = parse_timestamp(&step["received_at"]).unwrap();
                let published = step["published_at"]
                    .as_str()
                    .map(|s| parse_timestamp(&Value::String(s.into())).unwrap());
                let r = b.ingest_trade(trade_from(&step["trade"]), &received, published.as_ref());
                let got = serde_json::json!([
                    r.accepted,
                    r.duplicate,
                    r.late_after_close,
                    r.future_skew,
                    r.bucket_start
                ]);
                if got != step["result"] {
                    failures.push(format!("step {i}: ingest {got} != {}", step["result"]));
                }
            }
            _ => {
                let now = parse_timestamp(&step["now"]).unwrap();
                let got: Vec<(String, String, String)> = b
                    .close_ready(&now)
                    .iter()
                    .map(|c| (c.product_id.clone(), c.timeframe.clone(), c.encode()))
                    .collect();
                let want: Vec<(String, String, String)> = step["closed"]
                    .as_array()
                    .unwrap()
                    .iter()
                    .map(|c| {
                        (
                            c["product_id"].as_str().unwrap().into(),
                            c["timeframe"].as_str().unwrap().into(),
                            c["encoded"].as_str().unwrap().into(),
                        )
                    })
                    .collect();
                if got != want {
                    failures.push(format!("step {i}: closed {got:?}\n  != {want:?}"));
                }
            }
        }
    }
    let t = &section["telemetry"];
    let counters = [
        ("duplicate_trades", b.duplicate_count),
        ("late_after_close", b.late_after_close_count),
        (
            "late_published_source_timely",
            b.late_published_source_timely_count,
        ),
        (
            "late_published_source_late",
            b.late_published_source_late_count,
        ),
        ("late_deadline", b.late_deadline_count),
        ("closed_dedup_trade_ids", b.closed_dedup_trade_ids() as u64),
        (
            "closed_dedup_capacity_evictions",
            b.closed_dedup_capacity_evictions,
        ),
    ];
    for (k, v) in counters {
        if t[k].as_u64() != Some(v) {
            failures.push(format!("telemetry {k}: {v} != {}", t[k]));
        }
    }
    let repairs: Vec<Value> = b
        .drain_repair_events()
        .iter()
        .map(|e| serde_json::json!([e.product_id, e.trade_id, e.bucket_start, e.reason]))
        .collect();
    if Value::Array(repairs) != section["repairs"] {
        failures.push("repair events differ".into());
    }
    assert!(
        failures.is_empty(),
        "{} mismatches, e.g.\n{}",
        failures.len(),
        failures[..failures.len().min(8)].join("\n")
    );
}

#[test]
fn candle_builder_matches_python_on_recorded_trades() {
    replay(&golden()["recorded"]);
}

#[test]
fn candle_builder_matches_python_on_crafted_edge_cases() {
    replay(&golden()["crafted"]);
}

#[test]
fn rollups_match_python_golden_cases() {
    use zenith::stream::models::ClosedCandle;
    use zenith::stream::rollups::rollup_closed_candles;

    let path = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../parity/stream/rollup_golden.json.gz"
    );
    let cases: Vec<Value> = serde_json::from_reader(std::io::BufReader::new(
        flate2::read::GzDecoder::new(std::fs::File::open(path).expect("rollup golden")),
    ))
    .unwrap();
    assert!(cases.len() >= 700);
    let dec = |v: &Value| parse_py_decimal(v).unwrap();
    let mut failures = Vec::new();
    for (i, case) in cases.iter().enumerate() {
        let src_tf = case["source_timeframe"].as_str().unwrap();
        let source: Vec<ClosedCandle> = case["source"]
            .as_array()
            .unwrap()
            .iter()
            .map(|c| ClosedCandle {
                product_id: "ETH-USD".into(),
                timeframe: src_tf.into(),
                start: c["start"].as_i64().unwrap(),
                open: dec(&c["open"]),
                high: dec(&c["high"]),
                low: dec(&c["low"]),
                close: dec(&c["close"]),
                volume: dec(&c["volume"]),
                trade_count: c["trade_count"].as_i64().unwrap(),
                synthetic: c["synthetic"].as_bool().unwrap(),
                synthetic_count: c["synthetic_count"].as_i64().unwrap(),
                synthetic_total: c["synthetic_total"].as_i64().unwrap(),
            })
            .collect();
        let k = &case["kwargs"];
        let got = rollup_closed_candles(
            &source,
            case["target"].as_str().unwrap(),
            k["source_start"].as_i64(),
            k["source_end"].as_i64(),
            k.get("prior_close").map(dec),
            k["product_id"].as_str(),
            k["source_timeframe"].as_str(),
        );
        match (got, case.get("error")) {
            (Err(_), Some(_)) => {}
            (Ok(c), None) => {
                let got: Vec<(String, String, String)> = c
                    .iter()
                    .map(|c| (c.product_id.clone(), c.timeframe.clone(), c.encode()))
                    .collect();
                let want: Vec<(String, String, String)> = case["result"]
                    .as_array()
                    .unwrap()
                    .iter()
                    .map(|c| {
                        (
                            c["product_id"].as_str().unwrap().into(),
                            c["timeframe"].as_str().unwrap().into(),
                            c["encoded"].as_str().unwrap().into(),
                        )
                    })
                    .collect();
                if got != want {
                    failures.push(format!("#{i}: {got:?}\n  != {want:?}"));
                }
            }
            (got, want) => failures.push(format!(
                "#{i}: rust {:?} vs python error {:?}",
                got.map(|v| v.len()),
                want
            )),
        }
    }
    assert!(
        failures.is_empty(),
        "{} mismatches, e.g.\n{}",
        failures.len(),
        failures[..failures.len().min(6)].join("\n")
    );
}
