//! Golden parity: the indicator-based strategy helpers vs outputs generated from
//! the authoritative Python implementations (parity/golden/gen_strategy_helpers.py).
//!
//! Numbers are compared bit-exactly (`f64::to_bits`) *and* for JSON kind (an int
//! where Python has a float is a mismatch). Error cases assert that Rust raises
//! where Python raised, without pinning the exception type across languages.

use serde_json::{Map, Value};
use std::collections::BTreeSet;
use zenith::engine::indicator_params::FearGreedParams;
use zenith::engine::indicators::Candle;
use zenith::engine::pyconfig::{PyConfig, as_num};
use zenith::engine::sizing::{calculate_base_order_size, get_total_multiplier};
use zenith::engine::spacing::{
    calculate_safety_order_price, cumulative_so_deviation_pct, safety_order_price_from_deviation,
    target_price_from_plan,
};
use zenith::engine::strategy_helpers::{
    build_ai_params, build_bull_flag_params, flatten_conditions, needs_aggregate_indicators,
};
use zenith::engine::strategy_indicators::{
    CandlesByTimeframe, PhaseExpressions, attach_daily_atr, qfl_params_for_conditions,
    timeframe_indicator_map, traditional_indicators, vwap_bounce_timeframe,
};
use zenith::engine::strategy_params::indicator_based_definition;

fn load() -> Value {
    let path = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../parity/golden/strategy_helpers.json"
    );
    serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap()
}

/// Exact structural equality with bit-exact floats (and the same int/float kind).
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

fn check(got: &Value, case: &Value, what: &str, failures: &mut Vec<String>) {
    let expected = &case["expected"];
    if !json_eq(got, expected) {
        failures.push(format!("{what}: got {got} != {expected} case={case}"));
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

fn to_value<T: serde::Serialize>(v: &T) -> Value {
    serde_json::to_value(v).unwrap()
}

fn config_of(case: &Value) -> &Map<String, Value> {
    case["config"].as_object().unwrap()
}

fn opt_plan(case: &Value) -> Option<&Value> {
    match &case["plan"] {
        Value::Null => None,
        other => Some(other),
    }
}

/// The five condition lists the aggregate snapshot scans, in strategy order:
/// the short-side resolved expressions first, then the original three phases.
fn lists_from(case: &Value) -> Vec<Value> {
    let e = &case["expressions"];
    ["short_base", "short_tp", "base", "safety", "take_profit"]
        .iter()
        .map(|k| e.get(*k).cloned().unwrap_or(Value::Null))
        .collect()
}

fn candles_by_timeframe(case: &Value) -> CandlesByTimeframe {
    case["candles_by_timeframe"]
        .as_object()
        .unwrap()
        .iter()
        .map(|(tf, v)| {
            let list = match v {
                Value::Null => None,
                Value::Array(items) => Some(
                    items
                        .iter()
                        .map(|c| Candle::from_json(c).unwrap())
                        .collect(),
                ),
                other => panic!("unexpected candle list {other}"),
            };
            (tf.clone(), list)
        })
        .collect()
}

fn candles(v: &Value) -> Vec<Candle> {
    v.as_array()
        .unwrap()
        .iter()
        .map(|c| Candle::from_json(c).unwrap())
        .collect()
}

#[test]
fn definition_matches_python_golden() {
    let golden = load();
    let got = to_value(&indicator_based_definition());
    assert_eq!(got, golden["definition"]);
    let parameters = got["parameters"].as_array().unwrap();
    assert!(
        parameters.len() > 40,
        "expected the full INDICATOR_PARAMS table"
    );
}

#[test]
fn flatten_cases_match_python_golden() {
    let golden = load();
    let cases = golden["flatten"].as_array().unwrap();
    assert!(cases.len() > 10);
    let mut failures = Vec::new();
    for (i, case) in cases.iter().enumerate() {
        let got = flatten_conditions(&case["expression"]);
        if case.get("error").is_some() {
            if got.is_ok() {
                failures.push(format!(
                    "#{i}: Python raised {}, Rust did not",
                    case["error"]
                ));
            }
            continue;
        }
        match got {
            Ok(listed) => {
                let got = Value::Array(listed);
                if !json_eq(&got, &case["expected"]) {
                    failures.push(format!("#{i}: got {got} != {}", case["expected"]));
                }
            }
            Err(e) => failures.push(format!("#{i}: Rust failed: {e:?}")),
        }
    }
    report("flatten", failures);
}

#[test]
fn needs_cases_match_python_golden() {
    let golden = load();
    let cases = golden["needs"].as_array().unwrap();
    assert!(cases.len() > 50);
    let mut failures = Vec::new();
    for (i, case) in cases.iter().enumerate() {
        let got = needs_aggregate_indicators(
            &case["base_order"],
            &case["safety_order"],
            &case["take_profit"],
        );
        if case.get("error").is_some() {
            if got.is_ok() {
                failures.push(format!(
                    "#{i}: Python raised {}, Rust did not",
                    case["error"]
                ));
            }
            continue;
        }
        match got {
            Ok(needs) => check(&to_value(&needs), case, &format!("#{i}"), &mut failures),
            Err(e) => failures.push(format!("#{i}: Rust failed: {e:?}")),
        }
    }
    report("needs", failures);
}

#[test]
fn params_cases_match_python_golden() {
    let golden = load();
    let mut failures = Vec::new();
    for (i, case) in golden["ai_params"].as_array().unwrap().iter().enumerate() {
        let got = to_value(&build_ai_params(config_of(case)));
        check(&got, case, &format!("ai#{i}"), &mut failures);
    }
    for (i, case) in golden["bull_flag_params"]
        .as_array()
        .unwrap()
        .iter()
        .enumerate()
    {
        let got = to_value(&build_bull_flag_params(config_of(case)));
        check(&got, case, &format!("bull_flag#{i}"), &mut failures);
    }
    for (i, case) in golden["fear_greed_params"]
        .as_array()
        .unwrap()
        .iter()
        .enumerate()
    {
        let got = FearGreedParams::from_config(config_of(case));
        if case.get("error").is_some() {
            if got.is_ok() {
                failures.push(format!("#{i}: Python raised, Rust did not"));
            }
            continue;
        }
        match got {
            Ok(params) => check(
                &to_value(&params),
                case,
                &format!("fear_greed#{i}"),
                &mut failures,
            ),
            Err(e) => failures.push(format!("fear_greed#{i}: Rust failed: {e:?}")),
        }
    }
    report("params", failures);
}

#[test]
fn vwap_timeframe_cases_match_python_golden() {
    let golden = load();
    let cases = golden["vwap"].as_array().unwrap();
    assert!(cases.len() > 5);
    let mut failures = Vec::new();
    for (i, case) in cases.iter().enumerate() {
        let lists = lists_from(case);
        let refs: Vec<&Value> = lists.iter().collect();
        let got = match vwap_bounce_timeframe(&refs) {
            Ok(v) => v,
            Err(e) => {
                failures.push(format!("#{i}: Rust failed: {e:?}"));
                continue;
            }
        };
        let expected = &case["expected"];
        let calls = expected.as_array().unwrap();
        if calls.is_empty() {
            failures.push(format!("#{i}: no evaluator call recorded for {case}"));
            continue;
        }
        for call in calls {
            if !json_eq(&got, &call["timeframe"]) {
                failures.push(format!(
                    "#{i}: timeframe {got} != {} (side {})",
                    call["timeframe"], call["side"]
                ));
            }
        }
    }
    report("vwap", failures);
}

#[test]
fn qfl_params_cases_match_python_golden() {
    let golden = load();
    let cases = golden["qfl"].as_array().unwrap();
    assert!(cases.len() > 5);
    let mut failures = Vec::new();
    for (i, case) in cases.iter().enumerate() {
        let lists = lists_from(case);
        let refs: Vec<&Value> = lists.iter().collect();
        let got = qfl_params_for_conditions(config_of(case), &refs);
        let expected = &case["expected"];
        let calls = expected.as_array().unwrap();
        if calls.is_empty() {
            failures.push(format!("#{i}: no evaluator call recorded for {case}"));
            continue;
        }
        match got {
            Ok(params) => {
                for call in calls {
                    if !json_eq(&to_value(&params), &call["params"]) {
                        failures.push(format!(
                            "#{i}: params {} != {}",
                            to_value(&params),
                            call["params"]
                        ));
                    }
                }
            }
            Err(e) => failures.push(format!("#{i}: Rust failed: {e:?}")),
        }
    }
    report("qfl", failures);
}

#[test]
fn timeframe_map_cases_match_python_golden() {
    let golden = load();
    let cases = golden["timeframe_map"].as_array().unwrap();
    assert!(cases.len() > 10);
    let mut failures = Vec::new();
    for (i, case) in cases.iter().enumerate() {
        let required: BTreeSet<String> = case["required"]
            .as_array()
            .unwrap()
            .iter()
            .map(|k| k.as_str().unwrap().to_string())
            .collect();
        let got: Map<String, Value> = timeframe_indicator_map(&required)
            .into_iter()
            .map(|(tf, names)| {
                (
                    tf,
                    Value::Array(names.into_iter().map(Value::String).collect()),
                )
            })
            .collect();
        check(&Value::Object(got), case, &format!("#{i}"), &mut failures);
    }
    report("timeframe_map", failures);
}

#[test]
fn traditional_indicators_match_python_golden() {
    let golden = load();
    let cases = golden["traditional"].as_array().unwrap();
    assert!(cases.len() > 20);
    let mut failures = Vec::new();
    for (i, case) in cases.iter().enumerate() {
        let expressions = PhaseExpressions {
            base_order: &case["base_order"],
            safety_order: &case["safety_order"],
            take_profit: &case["take_profit"],
            short_base_order: &case["short_base_order"],
            short_take_profit: &case["short_take_profit"],
            enable_bidirectional: case["config"]
                .get("enable_bidirectional")
                .is_some_and(truthy_json),
        };
        let fallback = candles(&case["candles"]);
        let got = traditional_indicators(
            &candles_by_timeframe(case),
            &fallback,
            case["min_candles_needed"].as_i64().unwrap(),
            &expressions,
        );
        if case.get("error").is_some() {
            if got.is_ok() {
                failures.push(format!("#{i}: Python raised, Rust did not: {case}"));
            }
            continue;
        }
        match got {
            Ok(map) => check(&Value::Object(map), case, &format!("#{i}"), &mut failures),
            Err(e) => failures.push(format!("#{i}: Rust failed: {e:?}")),
        }
    }
    report("traditional", failures);
}

#[test]
fn daily_atr_cases_match_python_golden() {
    let golden = load();
    let cases = golden["daily_atr"].as_array().unwrap();
    assert!(cases.len() > 5);
    let mut failures = Vec::new();
    for (i, case) in cases.iter().enumerate() {
        let mut current = case["current_indicators"].as_object().unwrap().clone();
        let price = case["current_price"].as_f64();
        let result = attach_daily_atr(&candles_by_timeframe(case), &mut current, price);
        if case.get("error").is_some() {
            if result.is_ok() {
                failures.push(format!("#{i}: Python raised, Rust did not"));
            }
            continue;
        }
        match result {
            Ok(()) => check(
                &Value::Object(current),
                case,
                &format!("#{i}"),
                &mut failures,
            ),
            Err(e) => failures.push(format!("#{i}: Rust failed: {e:?}")),
        }
    }
    report("daily_atr", failures);
}

#[test]
fn total_multiplier_cases_match_python_golden() {
    let golden = load();
    let cases = golden["total_multiplier"].as_array().unwrap();
    assert!(cases.len() > 100);
    let mut failures = Vec::new();
    for (i, case) in cases.iter().enumerate() {
        let got = get_total_multiplier(&PyConfig(config_of(case)));
        if case.get("error").is_some() {
            if got.is_ok() {
                failures.push(format!("#{i}: Python raised, Rust did not: {case}"));
            }
            continue;
        }
        match got {
            Ok(v) => {
                let expected = case["expected"].as_f64().unwrap();
                if v.to_bits() != expected.to_bits() {
                    failures.push(format!("#{i}: {v} != {expected} case={case}"));
                }
            }
            Err(e) => failures.push(format!("#{i}: Rust failed: {e:?}")),
        }
    }
    report("total_multiplier", failures);
}

#[test]
fn base_order_size_cases_match_python_golden() {
    let golden = load();
    let cases = golden["base_order_size"].as_array().unwrap();
    assert!(cases.len() > 100);
    let mut failures = Vec::new();
    for (i, case) in cases.iter().enumerate() {
        let balance = case["balance"].as_f64().unwrap();
        let got = calculate_base_order_size(&PyConfig(config_of(case)), balance);
        if case.get("error").is_some() {
            if got.is_ok() {
                failures.push(format!("#{i}: Python raised, Rust did not: {case}"));
            }
            continue;
        }
        // Known divergence, marked in the fixture: with `base_order_type ==
        // "fixed_btc"` Python returns `base_order_btc` unconverted, so a null or
        // string value comes back as None/str and only blows up at the caller's
        // first arithmetic use. The port converts (Num) and raises here.
        if case.get("non_numeric_python").is_some() {
            if let Ok(v) = got {
                failures.push(format!(
                    "#{i}: Python returned non-numeric {}, Rust returned {v}",
                    case["non_numeric_python"]
                ));
            }
            continue;
        }
        match got {
            Ok(v) => {
                let expected = case["expected"].as_f64().unwrap();
                if v.to_bits() != expected.to_bits() {
                    failures.push(format!("#{i}: {v} != {expected} case={case}"));
                }
            }
            Err(e) => failures.push(format!("#{i}: Rust failed: {e:?}")),
        }
    }
    report("base_order_size", failures);
}

#[test]
fn series_cases_match_python_golden() {
    let golden = load();
    let cases = golden["series"].as_array().unwrap();
    assert!(cases.len() > 100);
    let mut failures = Vec::new();
    for (i, case) in cases.iter().enumerate() {
        let dev = case["deviation"].as_f64().unwrap();
        let scale = as_num(&case["step_scale"], "step_scale").unwrap();
        let order = case["order_number"].as_i64().unwrap();
        let entry = case["entry_price"].as_f64().unwrap();
        let direction = case["direction"].as_str().unwrap();
        let total = cumulative_so_deviation_pct(dev, scale, order);
        let price = safety_order_price_from_deviation(entry, total, direction);
        let expected_total = case["expected_total_deviation"].as_f64().unwrap();
        let expected_price = case["expected_price"].as_f64().unwrap();
        if total.to_bits() != expected_total.to_bits() {
            failures.push(format!(
                "#{i}: total {total} != {expected_total} case={case}"
            ));
        }
        if price.to_bits() != expected_price.to_bits() {
            failures.push(format!(
                "#{i}: price {price} != {expected_price} case={case}"
            ));
        }
        // the same series through the strategy entry point
        let config = Map::from_iter([
            ("price_deviation".to_string(), case["deviation"].clone()),
            (
                "safety_order_step_scale".to_string(),
                case["step_scale"].clone(),
            ),
        ]);
        match calculate_safety_order_price(&config, entry, order, direction, None) {
            Ok(v) if v.to_bits() == expected_price.to_bits() => {}
            Ok(v) => failures.push(format!("#{i}: strategy price {v} != {expected_price}")),
            Err(e) => failures.push(format!("#{i}: strategy price failed: {e:?}")),
        }
    }
    report("series", failures);
}

#[test]
fn safety_order_price_cases_match_python_golden() {
    let golden = load();
    let cases = golden["safety_order_price"].as_array().unwrap();
    assert!(cases.len() > 300);
    let mut failures = Vec::new();
    for (i, case) in cases.iter().enumerate() {
        let entry = case["entry_price"].as_f64().unwrap();
        let order = case["order_number"].as_i64().unwrap();
        let direction = case["direction"].as_str().unwrap();
        let got =
            calculate_safety_order_price(config_of(case), entry, order, direction, opt_plan(case));
        if case.get("error").is_some() {
            if got.is_ok() {
                failures.push(format!("#{i}: Python raised, Rust did not: {case}"));
            }
            continue;
        }
        match got {
            Ok(v) => {
                let expected = case["expected"].as_f64().unwrap();
                if v.to_bits() != expected.to_bits() {
                    failures.push(format!("#{i}: {v} != {expected} case={case}"));
                }
            }
            Err(e) => failures.push(format!("#{i}: Rust failed: {e:?}")),
        }
    }
    report("safety_order_price", failures);
}

#[test]
fn target_price_cases_match_python_golden() {
    let golden = load();
    let cases = golden["target_price"].as_array().unwrap();
    assert!(cases.len() > 1000);
    let mut failures = Vec::new();
    for (i, case) in cases.iter().enumerate() {
        let order = case["order_number"].as_i64().unwrap();
        let entry = case["entry_price"].as_f64();
        let direction = case["direction"].as_str();
        let got = target_price_from_plan(opt_plan(case), order, entry, direction);
        if case.get("error").is_some() {
            if got.is_ok() {
                failures.push(format!("#{i}: Python raised, Rust did not: {case}"));
            }
            continue;
        }
        match got {
            Ok(v) => {
                let expected = &case["expected"];
                let got = match v {
                    Some(f) => Value::from(f),
                    None => Value::Null,
                };
                if !json_eq(&got, expected) {
                    failures.push(format!("#{i}: {got} != {expected} case={case}"));
                }
            }
            Err(e) => failures.push(format!("#{i}: Rust failed: {e:?}")),
        }
    }
    report("target_price", failures);
}

fn truthy_json(v: &Value) -> bool {
    zenith::engine::pyconfig::truthy(v)
}
