//! Golden parity: Rust sizing math vs outputs generated from the Python
//! implementation (parity/golden/gen_sizing.py).

use serde_json::Value;
use zenith::engine::sizing::{calculate_expected_position_budget, compute_resize_budget};

fn close(a: f64, b: f64) -> bool {
    a == b || (a - b).abs() <= 1e-12 * a.abs().max(b.abs())
}

#[test]
fn sizing_matches_python_golden_cases() {
    let path = concat!(env!("CARGO_MANIFEST_DIR"), "/../parity/golden/sizing.json");
    let cases: Vec<Value> = serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap();
    assert!(cases.len() > 2000);
    let mut failures = Vec::new();
    for (i, case) in cases.iter().enumerate() {
        let config = case["config"].as_object().unwrap();
        let aggregate = case["aggregate_value"].as_f64().unwrap();
        let first_buy = case["first_buy_quote_amount"].as_f64();
        let expected = calculate_expected_position_budget(config, aggregate);
        let resize = (aggregate == 0.0)
            .then(|| compute_resize_budget(Some(&case["config"]), None, first_buy));
        if case.get("error").is_some() {
            let errored = expected.is_err() || resize.as_ref().is_some_and(|r| r.is_err());
            if !errored {
                failures.push(format!("#{i}: Python raised, Rust did not: {case}"));
            }
            continue;
        }
        match expected {
            Ok(v) if close(v, case["expected_position_budget"].as_f64().unwrap()) => {}
            other => failures.push(format!(
                "#{i} expected_budget {other:?} != {}",
                case["expected_position_budget"]
            )),
        }
        if let Some(r) = resize {
            match r {
                Ok(v) if close(v, case["resize_budget"].as_f64().unwrap()) => {}
                other => failures.push(format!(
                    "#{i} resize {other:?} != {} config={}",
                    case["resize_budget"], case["config"]
                )),
            }
        }
    }
    assert!(
        failures.is_empty(),
        "{} mismatches:\n{}",
        failures.len(),
        failures[..failures.len().min(10)].join("\n")
    );
}
