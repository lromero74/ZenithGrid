//! Golden parity for the stream port: Python parsing + candle building on
//! recorded live Coinbase frames and crafted edge cases
//! (parity/stream/gen_candle_golden.py).

use serde_json::Value;
use serde_json::json;
use zenith::stream::candle_builder::OneMinuteCandleBuilder;
use zenith::stream::models::TradeEvent;
use zenith::stream::protocol::{Parsed, parse_message, parse_timestamp};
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

fn dec(d: &rust_decimal::Decimal) -> Value {
    Value::String(py_str(d))
}

/// Every ParsedProtocolMessage field in the generator's frame_json shape.
fn frame_json(raw: &str, p: &Parsed) -> Value {
    let envelope: Value = serde_json::from_str(raw).unwrap();
    let wall_clock = envelope.get("channel").is_none()
        && !matches!(
            envelope.get("type").and_then(Value::as_str),
            Some("match" | "last_match" | "heartbeat")
        );
    let at = |d: &chrono::DateTime<chrono::Utc>| {
        if wall_clock {
            Value::Null
        } else {
            json!(iso(d))
        }
    };
    json!({
        "raw": raw,
        "channel": p.channel,
        "sequence_num": p.sequence_num,
        "published_at": at(&p.published_at),
        "trades": p.trades.iter().map(|t| json!({
            "product_id": t.product_id, "trade_id": t.trade_id, "price": dec(&t.price), "size": dec(&t.size),
            "side": t.side, "event_time": iso(&t.event_time), "sequence_num": t.sequence_num, "snapshot": t.snapshot,
        })).collect::<Vec<_>>(),
        "tickers": p.tickers.iter().map(|t| json!([
            t.product_id, dec(&t.price), t.best_bid.as_ref().map(dec), t.best_ask.as_ref().map(dec)
        ])).collect::<Vec<_>>(),
        "ticker_times": p.tickers.iter().map(|t| at(&t.event_time)).collect::<Vec<_>>(),
        "statuses": p.statuses.iter().map(|s| json!([
            s.product_id, s.status, s.trading_disabled, at(&s.event_time)
        ])).collect::<Vec<_>>(),
        "subscriptions": p.subscriptions.iter().map(|(c, ps)| json!([c, ps])).collect::<Vec<_>>(),
        "heartbeat_trade_ids": p.heartbeat_trade_ids.iter().map(|(p, t)| json!([p, t])).collect::<Vec<_>>(),
        "continuity": p.trade_id_continuity_proven,
        "heartbeat": p.heartbeat,
        "unknown": p.unknown,
    })
}

/// Known divergence: Python's Decimal keeps a positive exponent ("1E+2")
/// while rust_decimal cannot (it prints "100"). Coinbase sends plain decimal
/// strings, so this only affects crafted input; the values must still be equal.
fn positive_exponent_only(got: &Value, want: &Value) -> bool {
    match (got, want) {
        (Value::String(g), Value::String(w)) if w.contains("E+") => {
            let parse = |s: &str| rust_decimal::Decimal::from_scientific(s).or_else(|_| s.parse());
            matches!((parse(g), parse(w)), (Ok(a), Ok(b)) if a == b)
        }
        (Value::Array(g), Value::Array(w)) => {
            g.len() == w.len()
                && g.iter()
                    .zip(w)
                    .all(|(a, b)| a == b || positive_exponent_only(a, b))
        }
        (Value::Object(g), Value::Object(w)) => {
            g.len() == w.len()
                && w.iter().all(|(k, b)| {
                    g.get(k)
                        .is_some_and(|a| a == b || positive_exponent_only(a, b))
                })
        }
        _ => false,
    }
}

fn check_frames(frames: &[Value]) {
    let mut failures = Vec::new();
    for (i, f) in frames.iter().enumerate() {
        let raw = f["raw"].as_str().unwrap();
        match parse_message(raw) {
            Err(e) if f.get("error").is_none() => {
                failures.push(format!("#{i}: Rust rejected ({e}): {raw}"))
            }
            Ok(_) if f.get("error").is_some() => {
                failures.push(format!("#{i}: Python rejected, Rust accepted: {raw}"))
            }
            Err(_) => {}
            Ok(p) => {
                let got = frame_json(raw, &p);
                if &got != f && !positive_exponent_only(&got, f) {
                    failures.push(format!("#{i}: {raw}\n  rust   {got}\n  python {f}"));
                }
            }
        }
    }
    assert!(
        failures.is_empty(),
        "{} mismatches, e.g.\n{}",
        failures.len(),
        failures[..failures.len().min(8)].join("\n")
    );
}

#[test]
fn protocol_parsing_matches_python_on_recorded_frames() {
    let g = golden();
    let frames = g["frames"].as_array().unwrap();
    assert!(frames.len() > 1000);
    check_frames(frames);
}

#[test]
fn protocol_parsing_matches_python_on_crafted_frames() {
    let g = golden();
    let frames = g["crafted_frames"].as_array().unwrap();
    assert!(frames.len() > 60);
    check_frames(frames);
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
                    .close_ready(&now, None)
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
