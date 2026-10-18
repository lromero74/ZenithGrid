//! Golden parity: the indicator-based strategy DECISION logic vs outputs
//! generated from the authoritative Python implementation
//! (parity/golden/gen_strategy_decisions.py).
//!
//! Floats are compared bit-exactly (`f64::to_bits`) and raised errors assert
//! that Rust raises where Python raised, without pinning the exception type
//! across languages.

use serde_json::{Map, Value};
use std::collections::BTreeMap;
use zenith::engine::condition_mirror::mirror_condition_group;
use zenith::engine::phase_conditions::IndicatorValues;
use zenith::engine::strategy::dca::{
    check_dca_conditions, dca_reference_price, entry_trades_for_position,
    evaluate_dca_price_condition,
};
use zenith::engine::strategy::entry::{
    calculate_bidirectional_order_amount, check_base_order_conditions, check_entry_conditions,
    should_buy,
};
use zenith::engine::strategy::exits::{
    check_pattern_exit, check_percentage_exit, check_speculative_max_hold, should_sell,
};
use zenith::engine::strategy::signal::{
    PhaseSignals, build_signal_response, evaluate_phase_conditions,
};
use zenith::engine::strategy::types::{DecisionConfig, Position};

fn load() -> Value {
    let path = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../parity/golden/strategy_decisions.json"
    );
    serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap()
}

fn bits(a: f64, b: f64) -> bool {
    a.to_bits() == b.to_bits()
}

/// Exact structural equality with bit-exact floats (and int/float kind).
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
                (Some(x), Some(y)) => bits(x, y),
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

fn cases<'a>(golden: &'a Value, name: &str) -> &'a Vec<Value> {
    golden[name].as_array().unwrap()
}

fn obj(v: &Value) -> &Map<String, Value> {
    v.as_object().unwrap()
}

fn configs(golden: &Value) -> Vec<DecisionConfig> {
    cases(golden, "configs")
        .iter()
        .map(|c| DecisionConfig::from_config(obj(c)).unwrap())
        .collect()
}

fn position(golden: &Value, case: &Value) -> Option<Position> {
    match &case["position"] {
        Value::Null => None,
        other => Some(
            Position::from_json(&golden["positions"][other.as_u64().unwrap() as usize]).unwrap(),
        ),
    }
}

fn indicator_set(golden: &Value, case: &Value) -> IndicatorValues {
    let idx = case["current_indicators"].as_u64().unwrap() as usize;
    golden["indicator_sets"][idx]
        .as_object()
        .unwrap()
        .iter()
        .map(|(k, v)| (k.clone(), v.clone()))
        .collect()
}

fn prev_indicators(v: &Value) -> Option<IndicatorValues> {
    v.as_object().map(|m| {
        m.iter()
            .map(|(k, val)| (k.clone(), val.clone()))
            .collect::<BTreeMap<_, _>>()
    })
}

/// A `IndicatorValues` (BTreeMap) back to a JSON object, Python-dict order being
/// irrelevant to `json_eq`.
fn indicators_value(m: &IndicatorValues) -> Value {
    let mut out = Map::new();
    for (k, v) in m {
        out.insert(k.clone(), v.clone());
    }
    Value::Object(out)
}

/// The Python fixture's post-call snapshot of the mutable position fields.
fn snapshot(p: &Position) -> Value {
    serde_json::json!({
        "max_quote_allowed": p.max_quote_allowed,
        "highest_price_since_entry": p.highest_price_since_entry,
        "trailing_stop_loss_price": p.trailing_stop_loss_price,
        "trailing_tp_active": p.trailing_tp_active,
        "highest_price_since_tp": p.highest_price_since_tp,
        "tp_condition_armed": p.tp_condition_armed,
        "previous_indicators":
            p.previous_indicators.clone().map(Value::Object).unwrap_or(Value::Null),
    })
}

fn tuple3(got: &(bool, f64, String), expected: &Value) -> bool {
    match expected.as_array() {
        Some(a) if a.len() == 3 => {
            got.0 == a[0].as_bool().unwrap()
                && a[1].as_f64().is_some_and(|x| bits(got.1, x))
                && got.2 == a[2].as_str().unwrap()
        }
        _ => false,
    }
}

fn tuple2(got: &(bool, String), expected: &Value) -> bool {
    match expected.as_array() {
        Some(a) if a.len() == 2 => {
            got.0 == a[0].as_bool().unwrap() && got.1 == a[1].as_str().unwrap()
        }
        _ => false,
    }
}

fn opt_tuple2(got: &Option<(bool, String)>, expected: &Value) -> bool {
    match (got, expected) {
        (None, Value::Null) => true,
        (Some(v), _) => tuple2(v, expected),
        _ => false,
    }
}

fn opt_f64(got: &Option<f64>, expected: &Value) -> bool {
    match (got, expected) {
        (None, Value::Null) => true,
        (Some(f), Value::Number(n)) => n.as_f64().is_some_and(|x| bits(*f, x)),
        _ => false,
    }
}

fn err_ok<T>(got: &zenith::engine::pyconfig::PyResult<T>) -> bool {
    got.is_err()
}

fn signal_map(case: &Value) -> Map<String, Value> {
    obj(&case["signal_data"]).clone()
}

fn inputs(case: &Value) -> Map<String, Value> {
    case["inputs"].as_object().cloned().unwrap_or_default()
}

#[test]
fn validate_config_matches_python_golden() {
    let golden = load();
    let resolved = cases(&golden, "resolved_configs");
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "validate_config").iter().enumerate() {
        let raw = &golden["configs"][case["config"].as_u64().unwrap() as usize];
        let cfg = match DecisionConfig::from_config(obj(raw)) {
            Ok(c) => c,
            Err(e) => {
                failures.push(format!("#{i}: Rust failed: {e:?}"));
                continue;
            }
        };
        let expected = &case["expected"];
        if !json_eq(
            &Value::Object(cfg.config.clone()),
            &resolved[expected["config"].as_u64().unwrap() as usize],
        ) {
            failures.push(format!(
                "#{i}: resolved config mismatch: {}",
                Value::Object(cfg.config.clone())
            ));
        }
        for (name, got) in [
            ("base_order_conditions", &cfg.base_order_conditions),
            ("safety_order_conditions", &cfg.safety_order_conditions),
            ("take_profit_conditions", &cfg.take_profit_conditions),
        ] {
            if !json_eq(got, &expected[name]) {
                failures.push(format!("#{i}: {name} {got} != {}", expected[name]));
            }
        }
        for (name, got) in [
            ("base_order_logic", &cfg.base_order_logic),
            ("safety_order_logic", &cfg.safety_order_logic),
            ("take_profit_logic", &cfg.take_profit_logic),
        ] {
            if !json_eq(got, &expected[name]) {
                failures.push(format!("#{i}: {name} {got} != {}", expected[name]));
            }
        }
        match cfg.needs() {
            Ok(needs) => {
                let got = serde_json::to_value(needs).unwrap();
                if !json_eq(&got, &expected["needs"]) {
                    failures.push(format!("#{i}: needs {got} != {}", expected["needs"]));
                }
            }
            Err(e) => failures.push(format!("#{i}: needs failed: {e:?}")),
        }
    }
    report("validate_config", failures);
}

#[test]
fn dca_reference_matches_python_golden() {
    let golden = load();
    let cfgs = configs(&golden);
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "dca_reference").iter().enumerate() {
        let cfg = &cfgs[case["config"].as_u64().unwrap() as usize];
        let pos = position(&golden, case).unwrap();
        let trades = entry_trades_for_position(&pos);
        match dca_reference_price(cfg, &pos, &trades) {
            Ok(got) => {
                if !opt_f64(&got, &case["expected"]) {
                    failures.push(format!("#{i}: {got:?} != {} case={case}", case["expected"]));
                }
            }
            Err(e) => {
                if case.get("error").is_none() {
                    failures.push(format!("#{i}: Rust failed: {e:?}"));
                }
            }
        }
    }
    report("dca_reference", failures);
}

#[test]
fn conditions_for_direction_matches_python_golden() {
    let golden = load();
    let cfgs = configs(&golden);
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "conditions_for_direction")
        .iter()
        .enumerate()
    {
        let cfg = &cfgs[case["config"].as_u64().unwrap() as usize];
        let got = cfg.conditions_for_direction(
            case["phase"].as_str().unwrap(),
            case["direction"].as_str().unwrap(),
        );
        if case.get("error").is_some() {
            if !err_ok(&got) {
                failures.push(format!("#{i}: Python raised, Rust did not"));
            }
            continue;
        }
        match got {
            Ok(v) => {
                if !json_eq(&v, &case["expected"]) {
                    failures.push(format!("#{i}: {v} != {} case={case}", case["expected"]));
                }
            }
            Err(e) => failures.push(format!("#{i}: Rust failed: {e:?}")),
        }
    }
    report("conditions_for_direction", failures);
}

#[test]
fn mirror_matches_python_golden() {
    let golden = load();
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "mirror").iter().enumerate() {
        let got = mirror_condition_group(&case["expression"]);
        if case.get("error").is_some() {
            if !err_ok(&got) {
                failures.push(format!("#{i}: Python raised, Rust did not"));
            }
            continue;
        }
        match got {
            Ok(v) => {
                if !json_eq(&v, &case["expected"]) {
                    failures.push(format!("#{i}: {v} != {} case={case}", case["expected"]));
                }
            }
            Err(e) => failures.push(format!("#{i}: Rust failed: {e:?}")),
        }
    }
    report("mirror", failures);
}

#[test]
fn bidirectional_amount_matches_python_golden() {
    let golden = load();
    let cfgs = configs(&golden);
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "bidirectional_amount").iter().enumerate() {
        let cfg = &cfgs[case["config"].as_u64().unwrap() as usize];
        let got = calculate_bidirectional_order_amount(
            cfg,
            case["direction"].as_str().unwrap(),
            case["balance"].as_f64().unwrap(),
            &inputs(case),
        );
        if case.get("error").is_some() {
            if !err_ok(&got) {
                failures.push(format!("#{i}: Python raised, Rust did not"));
            }
            continue;
        }
        match got {
            Ok(v) => {
                if !case["expected"].as_f64().is_some_and(|x| bits(v, x)) {
                    failures.push(format!("#{i}: {v} != {} case={case}", case["expected"]));
                }
            }
            Err(e) => failures.push(format!("#{i}: Rust failed: {e:?}")),
        }
    }
    report("bidirectional_amount", failures);
}

#[test]
fn entry_conditions_match_python_golden() {
    let golden = load();
    let cfgs = configs(&golden);
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "entry_conditions").iter().enumerate() {
        let cfg = &cfgs[case["config"].as_u64().unwrap() as usize];
        let got = check_entry_conditions(
            cfg,
            obj(&case["signal_data"]),
            case["direction"].as_str().unwrap(),
        );
        if Value::Bool(got) != case["expected"] {
            failures.push(format!("#{i}: {got} != {} case={case}", case["expected"]));
        }
    }
    report("entry_conditions", failures);
}

#[test]
fn base_order_matches_python_golden() {
    let golden = load();
    let cfgs = configs(&golden);
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "base_order").iter().enumerate() {
        let cfg = &cfgs[case["config"].as_u64().unwrap() as usize];
        let mut signal = signal_map(case);
        let got = check_base_order_conditions(
            cfg,
            &mut signal,
            case["balance"].as_f64().unwrap(),
            &inputs(case),
        );
        if case.get("error").is_some() {
            if !err_ok(&got) {
                failures.push(format!("#{i}: Python raised, Rust did not: {case}"));
            }
            continue;
        }
        match got {
            Ok(v) => {
                let signal_value = Value::Object(signal);
                if !tuple3(&v, &case["expected"]) {
                    failures.push(format!("#{i}: {v:?} != {} case={case}", case["expected"]));
                } else if !json_eq(&signal_value, &case["signal_data_after"]) {
                    failures.push(format!(
                        "#{i}: signal after {signal_value} != {}",
                        case["signal_data_after"]
                    ));
                }
            }
            Err(e) => failures.push(format!("#{i}: Rust failed: {e:?}")),
        }
    }
    report("base_order", failures);
}

#[test]
fn dca_matches_python_golden() {
    let golden = load();
    let cfgs = configs(&golden);
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "dca").iter().enumerate() {
        let cfg = &cfgs[case["config"].as_u64().unwrap() as usize];
        let mut signal = signal_map(case);
        let mut pos = position(&golden, case).unwrap();
        let got = check_dca_conditions(
            cfg,
            &mut signal,
            &mut pos,
            case["balance"].as_f64().unwrap(),
            case["dca_rounding_tolerance"].as_f64().unwrap(),
            case["quote_increment"].as_f64().unwrap(),
        );
        if case.get("error").is_some() {
            if !err_ok(&got) {
                failures.push(format!("#{i}: Python raised, Rust did not: {case}"));
            }
            continue;
        }
        match got {
            Ok(v) => {
                if !tuple3(&v, &case["expected"]) {
                    failures.push(format!("#{i}: {v:?} != {} case={case}", case["expected"]));
                } else {
                    let signal_value = Value::Object(signal);
                    if !json_eq(&signal_value, &case["signal_data_after"]) {
                        failures.push(format!(
                            "#{i}: signal after {signal_value} != {}",
                            case["signal_data_after"]
                        ));
                    }
                    let snap = snapshot(&pos);
                    if !json_eq(&snap, &case["position_after"]) {
                        failures.push(format!(
                            "#{i}: position after {snap} != {} case={case}",
                            case["position_after"]
                        ));
                    }
                }
            }
            Err(e) => failures.push(format!("#{i}: Rust failed: {e:?}")),
        }
    }
    report("dca", failures);
}

#[test]
fn dca_price_condition_matches_python_golden() {
    let golden = load();
    let cfgs = configs(&golden);
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "dca_price_condition").iter().enumerate() {
        let cfg = &cfgs[case["config"].as_u64().unwrap() as usize];
        let pos = position(&golden, case).unwrap();
        let mut details = Vec::new();
        let got = evaluate_dca_price_condition(
            cfg,
            &pos,
            case["current_price"].as_f64().unwrap(),
            case["indicator_signal"].as_bool().unwrap(),
            &mut details,
        );
        match got {
            Ok(v) => {
                if Value::Bool(v) != case["expected"] {
                    failures.push(format!("#{i}: {v} != {} case={case}", case["expected"]));
                } else if !json_eq(&Value::Array(details), &case["details"]) {
                    failures.push(format!("#{i}: details mismatch case={case}"));
                }
            }
            Err(e) => failures.push(format!("#{i}: Rust failed: {e:?}")),
        }
    }
    report("dca_price_condition", failures);
}

#[test]
fn speculative_max_hold_matches_python_golden() {
    let golden = load();
    let cfgs = configs(&golden);
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "speculative_max_hold").iter().enumerate() {
        let cfg = &cfgs[case["config"].as_u64().unwrap() as usize];
        let pos = position(&golden, case).unwrap();
        let got = check_speculative_max_hold(cfg, &pos, case["now_epoch"].as_f64().unwrap());
        if case.get("error").is_some() {
            if !err_ok(&got) {
                failures.push(format!("#{i}: Python raised, Rust did not: {case}"));
            }
            continue;
        }
        match got {
            Ok(v) => {
                if !opt_tuple2(&v, &case["expected"]) {
                    failures.push(format!("#{i}: {v:?} != {} case={case}", case["expected"]));
                }
            }
            Err(e) => failures.push(format!("#{i}: Rust failed: {e:?}")),
        }
    }
    report("speculative_max_hold", failures);
}

#[test]
fn pattern_exit_matches_python_golden() {
    let golden = load();
    let cfgs = configs(&golden);
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "pattern_exit").iter().enumerate() {
        let cfg = &cfgs[case["config"].as_u64().unwrap() as usize];
        let mut pos = position(&golden, case).unwrap();
        let got = check_pattern_exit(
            cfg,
            &mut pos,
            case["current_price"].as_f64().unwrap(),
            case["avg_price"].as_f64().unwrap(),
            case["profit_pct"].as_f64().unwrap(),
        );
        if case.get("error").is_some() {
            if !err_ok(&got) {
                failures.push(format!("#{i}: Python raised, Rust did not: {case}"));
            }
            continue;
        }
        match got {
            Ok(v) => {
                if !opt_tuple2(&v, &case["expected"]) {
                    failures.push(format!("#{i}: {v:?} != {} case={case}", case["expected"]));
                } else {
                    let snap = snapshot(&pos);
                    if !json_eq(&snap, &case["position_after"]) {
                        failures.push(format!(
                            "#{i}: position after {snap} != {} case={case}",
                            case["position_after"]
                        ));
                    }
                }
            }
            Err(e) => failures.push(format!("#{i}: Rust failed: {e:?}")),
        }
    }
    report("pattern_exit", failures);
}

#[test]
fn percentage_exit_matches_python_golden() {
    let golden = load();
    let cfgs = configs(&golden);
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "percentage_exit").iter().enumerate() {
        let cfg = &cfgs[case["config"].as_u64().unwrap() as usize];
        let mut pos = position(&golden, case).unwrap();
        let got = check_percentage_exit(
            cfg,
            &mut pos,
            case["current_price"].as_f64().unwrap(),
            case["avg_price"].as_f64().unwrap(),
            case["profit_pct"].as_f64().unwrap(),
            case["direction"].as_str().unwrap(),
            case["take_profit_signal"].as_bool().unwrap(),
        );
        if case.get("error").is_some() {
            if !err_ok(&got) {
                failures.push(format!("#{i}: Python raised, Rust did not: {case}"));
            }
            continue;
        }
        match got {
            Ok(v) => {
                if !tuple2(&v, &case["expected"]) {
                    failures.push(format!("#{i}: {v:?} != {} case={case}", case["expected"]));
                } else {
                    let snap = snapshot(&pos);
                    if !json_eq(&snap, &case["position_after"]) {
                        failures.push(format!(
                            "#{i}: position after {snap} != {} case={case}",
                            case["position_after"]
                        ));
                    }
                }
            }
            Err(e) => failures.push(format!("#{i}: Rust failed: {e:?}")),
        }
    }
    report("percentage_exit", failures);
}

#[test]
fn phase_conditions_match_python_golden() {
    let golden = load();
    let cfgs = configs(&golden);
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "phase_conditions").iter().enumerate() {
        let mut cfg = cfgs[case["config"].as_u64().unwrap() as usize].clone();
        cfg.previous_indicators = prev_indicators(&case["previous_indicators"]);
        let indicators = indicator_set(&golden, case);
        let mut pos = position(&golden, case);
        let direction = case["direction"].as_str();
        let got = evaluate_phase_conditions(
            &cfg,
            &indicators,
            case["current_price"].as_f64().unwrap(),
            pos.as_mut(),
            direction,
        );
        if case.get("error").is_some() {
            if !err_ok(&got) {
                failures.push(format!("#{i}: Python raised, Rust did not: {case}"));
            }
            continue;
        }
        match got {
            Ok(s) => {
                let got = serde_json::json!([
                    s.base_order_signal,
                    s.base_order_details,
                    s.safety_order_signal,
                    s.safety_order_details,
                    s.take_profit_signal,
                    s.take_profit_details,
                ]);
                if !json_eq(&got, &case["expected"]) {
                    failures.push(format!("#{i}: {got} != {} case={case}", case["expected"]));
                } else if let Some(ref p) = pos {
                    let snap = snapshot(p);
                    if !json_eq(&snap, &case["position_after"]) {
                        failures.push(format!(
                            "#{i}: position after {snap} != {} case={case}",
                            case["position_after"]
                        ));
                    }
                }
            }
            Err(e) => failures.push(format!("#{i}: Rust failed: {e:?}")),
        }
    }
    report("phase_conditions", failures);
}

#[test]
fn build_signal_response_matches_python_golden() {
    let golden = load();
    let cfgs = configs(&golden);
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "build_signal_response").iter().enumerate() {
        let mut cfg = cfgs[case["config"].as_u64().unwrap() as usize].clone();
        let indicators = indicator_set(&golden, case);
        let mut pos = position(&golden, case);
        let signals = PhaseSignals {
            base_order_signal: case["base_order_signal"].as_bool().unwrap(),
            base_order_details: case["base_order_details"].as_array().unwrap().clone(),
            safety_order_signal: case["safety_order_signal"].as_bool().unwrap(),
            safety_order_details: case["safety_order_details"].as_array().unwrap().clone(),
            take_profit_signal: case["take_profit_signal"].as_bool().unwrap(),
            take_profit_details: case["take_profit_details"].as_array().unwrap().clone(),
        };
        let got = build_signal_response(
            &mut cfg,
            &indicators,
            case["current_price"].as_f64().unwrap(),
            pos.as_mut(),
            &signals,
        );
        if !json_eq(&got, &case["expected"]) {
            failures.push(format!("#{i}: {got} != {} case={case}", case["expected"]));
        }
        let prev: Value = cfg
            .previous_indicators
            .as_ref()
            .map(indicators_value)
            .unwrap_or(Value::Null);
        if !json_eq(&prev, &case["strategy_previous_after"]) {
            failures.push(format!(
                "#{i}: strategy previous {prev} != {}",
                case["strategy_previous_after"]
            ));
        }
        if let Some(p) = pos {
            let after = p
                .previous_indicators
                .map(Value::Object)
                .unwrap_or(Value::Null);
            if !json_eq(&after, &case["previous_indicators_after"]) {
                failures.push(format!(
                    "#{i}: position previous {after} != {}",
                    case["previous_indicators_after"]
                ));
            }
        }
    }
    report("build_signal_response", failures);
}

#[test]
fn should_buy_matches_python_golden() {
    let golden = load();
    let cfgs = configs(&golden);
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "should_buy").iter().enumerate() {
        let cfg = &cfgs[case["config"].as_u64().unwrap() as usize];
        let mut signal = signal_map(case);
        let mut pos = position(&golden, case);
        let got = should_buy(
            cfg,
            &mut signal,
            pos.as_mut(),
            case["balance"].as_f64().unwrap(),
            &inputs(case),
        );
        if case.get("error").is_some() {
            if !err_ok(&got) {
                failures.push(format!("#{i}: Python raised, Rust did not: {case}"));
            }
            continue;
        }
        match got {
            Ok(v) => {
                let signal_value = Value::Object(signal);
                if !tuple3(&v, &case["expected"]) {
                    failures.push(format!("#{i}: {v:?} != {} case={case}", case["expected"]));
                } else if !json_eq(&signal_value, &case["signal_data_after"]) {
                    failures.push(format!(
                        "#{i}: signal after {signal_value} != {}",
                        case["signal_data_after"]
                    ));
                }
                if let Some(ref p) = pos {
                    let snap = snapshot(p);
                    if !json_eq(&snap, &case["position_after"]) {
                        failures.push(format!(
                            "#{i}: position after {snap} != {} case={case}",
                            case["position_after"]
                        ));
                    }
                }
            }
            Err(e) => failures.push(format!("#{i}: Rust failed: {e:?}")),
        }
    }
    report("should_buy", failures);
}

#[test]
fn should_sell_matches_python_golden() {
    let golden = load();
    let cfgs = configs(&golden);
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "should_sell").iter().enumerate() {
        let cfg = &cfgs[case["config"].as_u64().unwrap() as usize];
        let mut pos = position(&golden, case).unwrap();
        let got = should_sell(
            cfg,
            obj(&case["signal_data"]),
            &mut pos,
            case["current_price"].as_f64().unwrap(),
            case["now_epoch"].as_f64().unwrap(),
        );
        if case.get("error").is_some() {
            if !err_ok(&got) {
                failures.push(format!("#{i}: Python raised, Rust did not: {case}"));
            }
            continue;
        }
        match got {
            Ok(v) => {
                if !tuple2(&v, &case["expected"]) {
                    failures.push(format!("#{i}: {v:?} != {} case={case}", case["expected"]));
                } else {
                    let snap = snapshot(&pos);
                    if !json_eq(&snap, &case["position_after"]) {
                        failures.push(format!(
                            "#{i}: position after {snap} != {} case={case}",
                            case["position_after"]
                        ));
                    }
                }
            }
            Err(e) => failures.push(format!("#{i}: Rust failed: {e:?}")),
        }
    }
    report("should_sell", failures);
}
