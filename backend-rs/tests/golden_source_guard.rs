//! Golden parity for the per-source coverage guards
//! (parity/stream/gen_source_guard_golden.py): the exact pipeline quarantine
//! calls Python's supervisor makes, op by op.

use serde_json::{Value, json};
use zenith::stream::protocol::{parse_message, parse_timestamp};
use zenith::stream::source_guard::{GuardAction, SourceGuard};

fn golden() -> Value {
    let path = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../parity/stream/source_guard_golden.json.gz"
    );
    let file = std::fs::File::open(path).expect("golden fixture");
    serde_json::from_reader(std::io::BufReader::new(flate2::read::GzDecoder::new(file))).unwrap()
}

fn strings(v: &Value) -> Vec<String> {
    v.as_array()
        .unwrap()
        .iter()
        .map(|s| s.as_str().unwrap().to_string())
        .collect()
}

fn call(a: &GuardAction) -> Value {
    match a {
        GuardAction::BeginObservation {
            products,
            restart,
            planned_restart,
        } => {
            json!(["begin_observation", products, restart, planned_restart])
        }
        GuardAction::QuarantineBuckets { buckets, restart } => json!([
            "quarantine_buckets",
            buckets
                .iter()
                .map(|(p, b)| json!([p, b]))
                .collect::<Vec<_>>(),
            restart
        ]),
        GuardAction::QuarantineProducts {
            products,
            reconnect_recovery,
        } => {
            json!(["quarantine_products", products, reconnect_recovery])
        }
    }
}

#[test]
fn source_guard_matches_python_supervisor() {
    let cases = golden();
    let mut total_calls = 0;
    for (ci, case) in cases.as_array().unwrap().iter().enumerate() {
        let mut g = SourceGuard::default();
        for (oi, op) in case["ops"].as_array().unwrap().iter().enumerate() {
            let ctx = format!("case {ci} op {oi} ({})", op["op"]);
            let key = || {
                (
                    op["key"][0].as_i64().unwrap(),
                    op["key"][1].as_i64().unwrap(),
                )
            };
            let actions = match op["op"].as_str().unwrap() {
                "startup" => {
                    g.startup(&strings(&op["products"]));
                    Vec::new()
                }
                "connect" => g.connected(key(), &strings(&op["products"])),
                "disconnect" => g.disconnected(key()),
                "message" => {
                    let parsed = parse_message(op["raw"].as_str().unwrap()).unwrap();
                    let (actions, reconnect) = g.message(
                        key(),
                        &parsed,
                        &parse_timestamp(&op["received_at"]).unwrap(),
                    );
                    assert_eq!(!reconnect, op["ok"].as_bool().unwrap(), "{ctx}: reconnect");
                    actions
                }
                other => panic!("unknown op {other}"),
            };
            let got: Vec<Value> = actions.iter().map(call).collect();
            assert_eq!(Value::Array(got), op["calls"], "{ctx}");
            total_calls += actions.len();
        }
    }
    assert!(total_calls > 3000, "fixture shrank: {total_calls} calls");
}
