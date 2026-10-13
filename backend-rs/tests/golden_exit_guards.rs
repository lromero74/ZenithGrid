//! Golden parity: the bull-flag exit guards and the order-book slippage guard
//! vs outputs generated from the authoritative Python implementation
//! (parity/golden/gen_exit_guards.py).
//!
//! Floats are compared bit-exactly (`f64::to_bits`). Error cases assert Rust
//! raises where Python raised, and that the Rust error kind names the same
//! CPython exception.

use serde_json::{Map, Value};
use zenith::engine::book_depth::{
    GuardResult, calculate_vwap_from_asks, calculate_vwap_from_bids, check_buy_slippage,
    check_sell_slippage,
};
use zenith::engine::pyconfig::Num;
use zenith::engine::strategy::types::Position;
use zenith::engine::trailing_stops::{
    BullFlagStops, StepResult, StopSetup, setup_bull_flag_position_stops,
    step_check_bull_flag_exit, step_update_trailing_stop_loss, step_update_trailing_take_profit,
};

fn load() -> Value {
    let path = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../parity/golden/exit_guards.json"
    );
    serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap()
}

/// Exact structural equality with bit-exact floats (same int/float kind).
fn json_eq(got: &Value, expected: &Value) -> bool {
    match (got, expected) {
        (Value::Number(a), Value::Number(b)) => {
            let a_int = a.is_i64() || a.is_u64();
            let b_int = b.is_i64() || b.is_u64();
            if a_int != b_int {
                return false;
            }
            if a_int {
                return a == b;
            }
            match (a.as_f64(), b.as_f64()) {
                (Some(x), Some(y)) => x.to_bits() == y.to_bits(),
                _ => false,
            }
        }
        (Value::Object(a), Value::Object(b)) => {
            a.len() == b.len()
                && a.iter()
                    .all(|(k, v)| b.get(k).is_some_and(|w| json_eq(v, w)))
        }
        (Value::Array(a), Value::Array(b)) => {
            a.len() == b.len() && a.iter().zip(b).all(|(x, y)| json_eq(x, y))
        }
        _ => got == expected,
    }
}

fn report(name: &str, failures: Vec<String>) {
    assert!(
        failures.is_empty(),
        "{name}: {} mismatches:\n{}",
        failures.len(),
        failures[..failures.len().min(15)].join("\n")
    );
}

fn check_step(got: &StepResult, case: &Value, what: &str, failures: &mut Vec<String>) {
    if let Some(err) = case.get("error") {
        failures.push(format!(
            "{what}: Python raised {err} (the steps never raise)"
        ));
        return;
    }
    let got = serde_json::to_value(got).unwrap();
    if !json_eq(&got, &case["expected"]) {
        failures.push(format!("{what}: got {got} != {}", case["expected"]));
    }
}

fn num_value(n: Num) -> Value {
    match n {
        Num::Int(i) => Value::from(i),
        Num::Float(f) => Value::from(f),
    }
}

fn setup_value(s: &StopSetup) -> Value {
    let mut m = Map::new();
    m.insert("entry_stop_loss".into(), num_value(s.entry_stop_loss));
    m.insert(
        "entry_take_profit_target".into(),
        num_value(s.entry_take_profit_target),
    );
    m.insert(
        "trailing_stop_loss_price".into(),
        num_value(s.trailing_stop_loss_price),
    );
    m.insert(
        "trailing_stop_loss_active".into(),
        Value::Bool(s.trailing_stop_loss_active),
    );
    m.insert(
        "trailing_tp_active".into(),
        Value::Bool(s.trailing_tp_active),
    );
    m.insert(
        "highest_price_since_tp".into(),
        s.highest_price_since_tp
            .map(num_value)
            .unwrap_or(Value::Null),
    );
    m.insert(
        "highest_price_since_entry".into(),
        num_value(s.highest_price_since_entry),
    );
    m.insert("pattern_data".into(), Value::String(s.pattern_data.clone()));
    Value::Object(m)
}

fn check_kind<T: std::fmt::Debug>(
    got: &GuardResult<T>,
    case: &Value,
    what: &str,
    failures: &mut Vec<String>,
) -> bool {
    let Some(want) = case.get("error") else {
        return false;
    };
    match got {
        Err(e) if e.kind.name() == want.as_str().unwrap() => {}
        Err(e) => failures.push(format!("{what}: kind {} != {want}", e.kind.name())),
        Ok(v) => failures.push(format!("{what}: Python raised {want}, Rust returned {v:?}")),
    }
    true
}

fn check_vwap(
    got: GuardResult<(f64, f64, bool)>,
    case: &Value,
    what: &str,
    failures: &mut Vec<String>,
) {
    if check_kind(&got, case, what, failures) {
        return;
    }
    match got {
        Ok((vwap, filled, fully)) => {
            let expected = &case["expected"];
            if vwap.to_bits() != expected["vwap"].as_f64().unwrap().to_bits()
                || filled.to_bits() != expected["filled"].as_f64().unwrap().to_bits()
                || fully != expected["fully_filled"].as_bool().unwrap()
            {
                failures.push(format!(
                    "{what}: got ({vwap}, {filled}, {fully}) != {expected}"
                ));
            }
        }
        Err(e) => failures.push(format!("{what}: Rust failed {e:?}")),
    }
}

fn check_decision(
    got: GuardResult<(bool, Option<String>)>,
    case: &Value,
    what: &str,
    failures: &mut Vec<String>,
) {
    if check_kind(&got, case, what, failures) {
        return;
    }
    match got {
        Ok((proceed, reason)) => {
            let mut m = Map::new();
            m.insert("proceed".into(), Value::Bool(proceed));
            m.insert(
                "reason".into(),
                reason.map(Value::String).unwrap_or(Value::Null),
            );
            let got = Value::Object(m);
            if !json_eq(&got, &case["expected"]) {
                failures.push(format!("{what}: got {got} != {}", case["expected"]));
            }
        }
        Err(e) => failures.push(format!("{what}: Rust failed {e:?}")),
    }
}

#[test]
fn trailing_stop_loss_matches_python_golden() {
    let golden = load();
    let cases = golden["tsl"].as_array().unwrap();
    assert!(cases.len() > 60);
    let mut failures = Vec::new();
    for (i, case) in cases.iter().enumerate() {
        let state: BullFlagStops = serde_json::from_value(case["state"].clone()).unwrap();
        let price = case["current_price"].as_f64().unwrap();
        let got = step_update_trailing_stop_loss(&state, price);
        check_step(&got, case, &format!("tsl#{i}"), &mut failures);
    }
    report("tsl", failures);
}

#[test]
fn trailing_take_profit_matches_python_golden() {
    let golden = load();
    let cases = golden["ttp"].as_array().unwrap();
    assert!(cases.len() > 60);
    let mut failures = Vec::new();
    for (i, case) in cases.iter().enumerate() {
        let state: BullFlagStops = serde_json::from_value(case["state"].clone()).unwrap();
        let price = case["current_price"].as_f64().unwrap();
        let got = step_update_trailing_take_profit(&state, price);
        check_step(&got, case, &format!("ttp#{i}"), &mut failures);
    }
    report("ttp", failures);
}

#[test]
fn bull_flag_exit_matches_python_golden() {
    let golden = load();
    let cases = golden["bull_flag_exit"].as_array().unwrap();
    assert!(cases.len() > 50);
    let mut failures = Vec::new();
    for (i, case) in cases.iter().enumerate() {
        let state: BullFlagStops = serde_json::from_value(case["state"].clone()).unwrap();
        let price = case["current_price"].as_f64().unwrap();
        let got = step_check_bull_flag_exit(&state, price);
        check_step(&got, case, &format!("bull_flag_exit#{i}"), &mut failures);
    }
    report("bull_flag_exit", failures);
}

#[test]
fn setup_bull_flag_stops_matches_python_golden() {
    let golden = load();
    let cases = golden["setup"].as_array().unwrap();
    assert_eq!(cases.len(), 7);
    let mut failures = Vec::new();
    for (i, case) in cases.iter().enumerate() {
        // Stored as [key, value] pairs so the dict's insertion order (which
        // `json.dumps` walks) survives the fixture's sort_keys=True.
        let pattern: Map<String, Value> = case["pattern_data"]
            .as_array()
            .unwrap()
            .iter()
            .map(|p| {
                let pair = p.as_array().unwrap();
                (pair[0].as_str().unwrap().to_string(), pair[1].clone())
            })
            .collect();
        let got = setup_bull_flag_position_stops(&case["average_buy_price"], &pattern);
        if case.get("error").is_some() {
            if got.is_ok() {
                failures.push(format!(
                    "setup#{i}: Python raised {}, Rust did not",
                    case["error"]
                ));
            }
            continue;
        }
        match got {
            Ok(s) => {
                let got = setup_value(&s);
                if !json_eq(&got, &case["expected"]) {
                    failures.push(format!("setup#{i}: got {got} != {}", case["expected"]));
                }
            }
            Err(e) => failures.push(format!("setup#{i}: Rust failed: {e:?}")),
        }
    }
    report("setup", failures);
}

#[test]
fn vwap_from_bids_matches_python_golden() {
    let golden = load();
    let cases = golden["vwap_bids"].as_array().unwrap();
    assert!(cases.len() > 60);
    let mut failures = Vec::new();
    for (i, case) in cases.iter().enumerate() {
        let levels = case["bids"].as_array().unwrap();
        let amount = case["amount"].as_f64().unwrap();
        let got = calculate_vwap_from_bids(levels, amount);
        check_vwap(got, case, &format!("vwap_bids#{i}"), &mut failures);
    }
    report("vwap_bids", failures);
}

#[test]
fn vwap_from_asks_matches_python_golden() {
    let golden = load();
    let cases = golden["vwap_asks"].as_array().unwrap();
    assert!(cases.len() > 60);
    let mut failures = Vec::new();
    for (i, case) in cases.iter().enumerate() {
        let levels = case["asks"].as_array().unwrap();
        let amount = case["amount"].as_f64().unwrap();
        let got = calculate_vwap_from_asks(levels, amount);
        check_vwap(got, case, &format!("vwap_asks#{i}"), &mut failures);
    }
    report("vwap_asks", failures);
}

#[test]
fn sell_slippage_matches_python_golden() {
    let golden = load();
    let cases = golden["sell_slippage"].as_array().unwrap();
    assert!(cases.len() > 60);
    let mut failures = Vec::new();
    for (i, case) in cases.iter().enumerate() {
        let what = format!("sell_slippage#{i}");
        let pos = match Position::from_json(&case["position"]) {
            Ok(p) => p,
            Err(e) => {
                failures.push(format!("{what}: Position::from_json failed: {e:?}"));
                continue;
            }
        };
        let bids = case["bids"].as_array().unwrap();
        let config = case["config"].as_object().unwrap();
        let got = check_sell_slippage(bids, &pos, config);
        check_decision(got, case, &what, &mut failures);
    }
    report("sell_slippage", failures);
}

#[test]
fn buy_slippage_matches_python_golden() {
    let golden = load();
    let cases = golden["buy_slippage"].as_array().unwrap();
    assert!(cases.len() > 60);
    let mut failures = Vec::new();
    for (i, case) in cases.iter().enumerate() {
        let asks = case["asks"].as_array().unwrap();
        let quote_amount = case["quote_amount"].as_f64().unwrap();
        let config = case["config"].as_object().unwrap();
        let got = check_buy_slippage(asks, quote_amount, config);
        check_decision(got, case, &format!("buy_slippage#{i}"), &mut failures);
    }
    report("buy_slippage", failures);
}
