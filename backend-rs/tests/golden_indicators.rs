//! Golden parity: Rust indicator math vs outputs generated from the Python
//! IndicatorCalculator (parity/golden/gen_indicators.py). Floats are compared
//! bit-for-bit: the port mirrors Python's operation order and its compensated
//! (Neumaier) `sum()`.

use serde_json::Value;
use std::collections::BTreeSet;
use zenith::engine::indicators as ind;

fn floats(v: &Value) -> Vec<f64> {
    v.as_array()
        .unwrap()
        .iter()
        .map(|x| x.as_f64().unwrap())
        .collect()
}

fn same(a: Option<f64>, b: &Value) -> bool {
    match (a, b.as_f64()) {
        (None, None) => b.is_null(),
        (Some(x), Some(y)) => x.to_bits() == y.to_bits(),
        _ => false,
    }
}

fn candle(v: &Value) -> ind::Candle {
    ind::Candle::from_json(v).unwrap()
}

fn load() -> Value {
    let path = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../parity/golden/indicators.json"
    );
    serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap()
}

#[test]
fn calculate_all_indicators_matches_python_golden() {
    let golden = load();
    let cases = golden["calc"].as_array().unwrap();
    assert!(cases.len() > 200);
    let mut failures = Vec::new();
    for (i, case) in cases.iter().enumerate() {
        let candles: Vec<_> = case["candles"]
            .as_array()
            .unwrap()
            .iter()
            .map(candle)
            .collect();
        let required: BTreeSet<String> = case["required"]
            .as_array()
            .unwrap()
            .iter()
            .map(|k| k.as_str().unwrap().to_string())
            .collect();
        let prev = case["calculate_previous"].as_bool().unwrap();
        let got = ind::calculate_all_indicators(&candles, &required, prev);
        if case.get("error").is_some() {
            if got.is_ok() {
                failures.push(format!(
                    "#{i}: Python raised {}, Rust did not",
                    case["error"]
                ));
            }
            continue;
        }
        let Ok(got) = got else {
            failures.push(format!(
                "#{i}: Rust errored {got:?}, required={:?}",
                case["required"]
            ));
            continue;
        };
        let expected = case["expected"].as_object().unwrap();
        let got_keys: BTreeSet<_> = got.keys().cloned().collect();
        let exp_keys: BTreeSet<_> = expected.keys().cloned().collect();
        if got_keys != exp_keys {
            failures.push(format!("#{i}: keys {got_keys:?} != {exp_keys:?}"));
            continue;
        }
        for (k, v) in expected {
            if !same(got[k], v) {
                failures.push(format!("#{i} {k}: {:?} != {v}", got[k]));
            }
        }
    }
    assert!(
        failures.is_empty(),
        "{} mismatches:\n{}",
        failures.len(),
        failures[..failures.len().min(25)].join("\n")
    );
}

fn run_fn(case: &Value) -> Result<Vec<Option<f64>>, ind::IndicatorError> {
    let a = &case["args"];
    let u = |k: &str| a[k].as_u64().unwrap() as usize;
    Ok(match case["fn"].as_str().unwrap() {
        "rsi" => vec![ind::calculate_rsi(&floats(&a["prices"]), u("period"))?],
        "sma" => vec![ind::calculate_sma(&floats(&a["prices"]), u("period"))?],
        "ema" => vec![ind::calculate_ema(&floats(&a["prices"]), u("period"))?],
        "atr" => vec![ind::calculate_atr(
            &floats(&a["highs"]),
            &floats(&a["lows"]),
            &floats(&a["closes"]),
            a["period"].as_i64().unwrap(),
        )?],
        "bb" => {
            let r = ind::calculate_bollinger_bands(
                &floats(&a["prices"]),
                u("period"),
                a["std_dev"].as_f64().unwrap(),
            )?;
            r.map_or(vec![None; 3], |(x, y, z)| vec![Some(x), Some(y), Some(z)])
        }
        "macd" => {
            let r = ind::calculate_macd(
                &floats(&a["prices"]),
                u("fast_period"),
                u("slow_period"),
                u("signal_period"),
            )?;
            r.map_or(vec![None; 3], |(m, s, h)| vec![Some(m), s, h])
        }
        "stoch" => {
            let r = ind::calculate_stochastic(
                &floats(&a["highs"]),
                &floats(&a["lows"]),
                &floats(&a["closes"]),
                u("k_period"),
                u("d_period"),
            )?;
            r.map_or(vec![None; 2], |(k, d)| vec![Some(k), d])
        }
        "vwap" => vec![ind::calculate_vwap(
            &floats(&a["highs"]),
            &floats(&a["lows"]),
            &floats(&a["closes"]),
            &floats(&a["volumes"]),
        )],
        other => panic!("unknown fn {other}"),
    })
}

#[test]
fn indicator_functions_match_python_golden() {
    let golden = load();
    let cases = golden["fn"].as_array().unwrap();
    assert!(cases.len() > 1000);
    let mut failures = Vec::new();
    for (i, case) in cases.iter().enumerate() {
        let got = run_fn(case);
        if case.get("error").is_some() {
            if got.is_ok() {
                failures.push(format!(
                    "#{i} {}: Python raised {}, Rust did not",
                    case["fn"], case["error"]
                ));
            }
            continue;
        }
        let Ok(got) = got else {
            failures.push(format!("#{i} {}: Rust errored {got:?}", case["fn"]));
            continue;
        };
        let expected = &case["expected"];
        // Scalar results are bare values/null; tuple results are arrays.
        let exp: Vec<&Value> = match expected.as_array() {
            Some(items) => items.iter().collect(),
            None => vec![expected],
        };
        // A wholly-None tuple is [null, null(, null)]; a scalar None is null.
        let ok = got.len() == exp.len() && got.iter().zip(&exp).all(|(g, e)| same(*g, e));
        if !ok {
            failures.push(format!("#{i} {}: {got:?} != {expected}", case["fn"]));
        }
    }
    assert!(
        failures.is_empty(),
        "{} mismatches:\n{}",
        failures.len(),
        failures[..failures.len().min(25)].join("\n")
    );
}

#[test]
fn extract_required_indicators_matches_python_golden() {
    let golden = load();
    let cases = golden["extract"].as_array().unwrap();
    for (i, case) in cases.iter().enumerate() {
        let got = ind::extract_required_indicators(&case["config"]);
        if case.get("error").is_some() {
            assert!(got.is_err(), "#{i}: Python raised, Rust did not");
            continue;
        }
        let exp: BTreeSet<String> = case["expected"]
            .as_array()
            .unwrap()
            .iter()
            .map(|k| k.as_str().unwrap().to_string())
            .collect();
        assert_eq!(got.unwrap(), exp, "#{i} config={}", case["config"]);
    }
}
