//! Golden parity: Rust condition evaluators vs outputs generated from the
//! authoritative Python implementations (parity/golden/gen_conditions.py).
//!
//! Booleans are compared exactly; captured `details` dicts are compared as JSON
//! values (floats are produced by mirroring Python's `round(x, 8)`).

use serde_json::Value;
use std::collections::{BTreeMap, BTreeSet};
use zenith::engine::conditions::{Condition, ConditionEvaluator, ConditionGroup};
use zenith::engine::phase_conditions::{IndicatorValues, PhaseConditionEvaluator};

fn load() -> Value {
    let path = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../parity/golden/conditions.json"
    );
    serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap()
}

fn to_indicators(v: &Value) -> BTreeMap<String, Option<f64>> {
    v.as_object()
        .unwrap()
        .iter()
        .map(|(k, val)| (k.clone(), val.as_f64()))
        .collect()
}

fn to_indicator_values(v: &Value) -> IndicatorValues {
    v.as_object()
        .unwrap()
        .iter()
        .map(|(k, val)| (k.clone(), val.clone()))
        .collect()
}

fn report(name: &str, failures: Vec<String>) {
    assert!(
        failures.is_empty(),
        "{name}: {} mismatches:\n{}",
        failures.len(),
        failures[..failures.len().min(25)].join("\n")
    );
}

#[test]
fn condition_cases_match_python_golden() {
    let golden = load();
    let cases = golden["condition"].as_array().unwrap();
    assert!(cases.len() > 100);
    let evaluator = ConditionEvaluator::new();
    let mut failures = Vec::new();
    for (i, case) in cases.iter().enumerate() {
        let parsed: Result<Condition, _> = serde_json::from_value(case["config"].clone());
        if case.get("error").is_some() {
            if parsed.is_ok() {
                failures.push(format!(
                    "#{i}: Python raised {}, Rust did not",
                    case["error"]
                ));
            }
            continue;
        }
        let condition = match parsed {
            Ok(c) => c,
            Err(e) => {
                failures.push(format!("#{i}: Rust parse failed: {e}"));
                continue;
            }
        };
        let current = to_indicators(&case["current"]);
        let previous = if case["previous"].is_null() {
            None
        } else {
            Some(to_indicators(&case["previous"]))
        };
        let got = evaluator.evaluate_condition(&condition, &current, previous.as_ref());
        let expected = case["expected"].as_bool().unwrap();
        if got != expected {
            failures.push(format!("#{i}: got {got}, expected {expected}"));
        }
    }
    report("condition", failures);
}

#[test]
fn group_cases_match_python_golden() {
    let golden = load();
    let cases = golden["group"].as_array().unwrap();
    assert!(cases.len() > 20);
    let evaluator = ConditionEvaluator::new();
    let mut failures = Vec::new();
    for (i, case) in cases.iter().enumerate() {
        let parsed: Result<ConditionGroup, _> = serde_json::from_value(case["config"].clone());
        if case.get("error").is_some() {
            if parsed.is_ok() {
                failures.push(format!(
                    "#{i}: Python raised {}, Rust did not",
                    case["error"]
                ));
            }
            continue;
        }
        let group = match parsed {
            Ok(g) => g,
            Err(e) => {
                failures.push(format!("#{i}: Rust parse failed: {e}"));
                continue;
            }
        };
        let current = to_indicators(&case["current"]);
        let previous = if case["previous"].is_null() {
            None
        } else {
            Some(to_indicators(&case["previous"]))
        };
        let got = evaluator.evaluate_group(&group, &current, previous.as_ref());
        let expected = case["expected"].as_bool().unwrap();
        if got != expected {
            failures.push(format!("#{i}: got {got}, expected {expected}"));
        }
    }
    report("group", failures);
}

#[test]
fn phase_cases_match_python_golden() {
    let golden = load();
    let cases = golden["phase"].as_array().unwrap();
    assert!(cases.len() > 200);
    let mut failures = Vec::new();
    for (i, case) in cases.iter().enumerate() {
        let direction = case["direction"].as_str().map(str::to_string);
        let evaluator = PhaseConditionEvaluator::new(direction);
        let expression = &case["expression"];
        let current = to_indicator_values(&case["current"]);
        let previous = if case["previous"].is_null() {
            None
        } else {
            Some(to_indicator_values(&case["previous"]))
        };
        let legacy_logic = case["legacy_logic"].as_str().unwrap();
        let capture = case["capture_details"].as_bool().unwrap();
        let (got, details) = if case["mode"] == "as_state" {
            evaluator.evaluate_expression_as_state(expression, &current, capture, legacy_logic)
        } else {
            evaluator.evaluate_expression(
                expression,
                &current,
                previous.as_ref(),
                legacy_logic,
                capture,
            )
        };
        let expected = case["expected"].as_bool().unwrap();
        if got != expected {
            failures.push(format!("#{i}: got {got}, expected {expected}"));
            continue;
        }
        if capture {
            let expected_details = &case["details"];
            let got_details = Value::Array(details);
            if got_details != *expected_details {
                failures.push(format!(
                    "#{i}: details {got_details:?} != {expected_details}"
                ));
            }
        }
    }
    report("phase", failures);
}

#[test]
fn required_indicators_match_python_golden() {
    let golden = load();
    let cases = golden["required"].as_array().unwrap();
    assert!(cases.len() > 10);
    let evaluator = PhaseConditionEvaluator::new(None);
    for (i, case) in cases.iter().enumerate() {
        let got = evaluator.get_required_indicators_from_expression(&case["expression"]);
        if case.get("error").is_some() {
            // No required-indicator case is expected to raise in Python; be
            // explicit rather than silently skipping.
            panic!("#{i}: Python raised {}", case["error"]);
        }
        let expected: BTreeSet<String> = case["expected"]
            .as_array()
            .unwrap()
            .iter()
            .map(|k| k.as_str().unwrap().to_string())
            .collect();
        assert_eq!(got, expected, "#{i} expression={}", case["expression"]);
    }
}
