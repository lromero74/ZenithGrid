//! Golden parity for the shared stream REST budget
//! (parity/stream/gen_rest_budget_golden.py) on a fake clock where waiting
//! advances time: every grant time and snapshot must match Python.

use serde_json::Value;
use zenith::stream::rest_budget::{BudgetConfig, StreamRestRequestBudget};

fn golden() -> Value {
    let path = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../parity/stream/rest_budget_golden.json.gz"
    );
    let file = std::fs::File::open(path).expect("golden fixture");
    serde_json::from_reader(std::io::BufReader::new(flate2::read::GzDecoder::new(file))).unwrap()
}

fn config(c: &Value) -> BudgetConfig {
    let mut cfg = BudgetConfig::new(c["max_requests_per_minute"].as_i64().unwrap());
    cfg.min_interval_seconds = c["min_interval_seconds"].as_f64().unwrap();
    cfg.rate_limit_cooldown_seconds = c["rate_limit_cooldown_seconds"].as_f64().unwrap();
    cfg.recovery_interval_seconds = c["recovery_interval_seconds"].as_f64().unwrap();
    cfg.replay_requests_per_minute = c["replay_requests_per_minute"].as_i64().unwrap();
    cfg.min_requests_per_minute = c.get("min_requests_per_minute").and_then(Value::as_i64);
    cfg.repair_requests_per_minute = c.get("repair_requests_per_minute").and_then(Value::as_i64);
    cfg.parity_requests_per_minute = c.get("parity_requests_per_minute").and_then(Value::as_i64);
    cfg.canonical_requests_per_minute = c
        .get("canonical_requests_per_minute")
        .and_then(Value::as_i64)
        .unwrap_or(0);
    cfg
}

#[test]
fn rest_budget_matches_python_golden() {
    let (mut reserves, mut rejected) = (0, 0);
    for (ci, case) in golden().as_array().unwrap().iter().enumerate() {
        let built = StreamRestRequestBudget::new(&config(&case["constructor"]));
        if case.get("rejected").is_some() {
            assert!(
                built.is_err(),
                "case {ci}: Python rejected the configuration"
            );
            rejected += 1;
            continue;
        }
        let mut b = built.unwrap_or_else(|e| panic!("case {ci}: {e}"));
        let mut t = 1000.0_f64;
        for (oi, op) in case["ops"].as_array().unwrap().iter().enumerate() {
            let ctx = format!("case {ci} op {oi} ({})", op["op"]);
            match op["op"].as_str().unwrap() {
                "reserve" => {
                    let owner = op["owner"].as_str().unwrap();
                    // Python: `await sleep(wait)` then re-check, until granted.
                    while let Err(wait) = b.try_reserve(owner, t).unwrap() {
                        t += wait;
                    }
                    assert_eq!(t, op["granted_at"].as_f64().unwrap(), "{ctx}: granted_at");
                    reserves += 1;
                }
                "rate_limit" => b.record_rate_limit(t),
                "set_limits" => {
                    let l: Vec<i64> = op["limits"]
                        .as_array()
                        .unwrap()
                        .iter()
                        .map(|v| v.as_i64().unwrap())
                        .collect();
                    let r = b.set_owner_limits(l[0], l[1], l[2], l[3]);
                    assert_eq!(r.is_err(), op.get("rejected").is_some(), "{ctx}");
                }
                "advance" => t += op["seconds"].as_f64().unwrap(),
                other => panic!("unknown op {other}"),
            }
            assert_eq!(b.snapshot(t), op["snapshot"], "{ctx}: snapshot");
        }
    }
    assert!(
        reserves > 10_000 && rejected > 10,
        "fixture shrank: {reserves} reserves, {rejected} rejected"
    );
}
