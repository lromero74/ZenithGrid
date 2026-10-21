//! Parity: Rust ATR / efficiency-ratio phase conditions vs the authoritative
//! Python (`IndicatorCalculator` + `PhaseConditionEvaluator`).
//!
//! Expected values were produced by the real Python implementations, e.g.
//! `er_flat: 0.0`, `er_straight: 1.0`, `er_chop: 0.2857142857142857`,
//! `er_short: None`, `atr_small: 2.5`, `atr_expand: 6.219538630843308`.

use serde_json::{Value, json};
use std::collections::BTreeMap;
use zenith::engine::indicators as ind;
use zenith::engine::phase_conditions::{IndicatorValues, PhaseConditionEvaluator};

fn candle(high: f64, low: f64, close: f64) -> ind::Candle {
    ind::Candle {
        high,
        low,
        close,
        volume: 100.0,
        synthetic: false,
        synthetic_count: 0,
        synthetic_total: 0,
    }
}

/// 39 closed trend candles + 1 live candle (excluded from calculations).
fn straight_candles() -> Vec<ind::Candle> {
    let mut out: Vec<ind::Candle> = (0..39)
        .map(|i| {
            let c = 100.0 + i as f64;
            candle(c + 0.1, c - 0.1, c)
        })
        .collect();
    out.push(candle(9999.1, 9998.9, 9999.0));
    out
}

fn flat_candles() -> Vec<ind::Candle> {
    let mut out: Vec<ind::Candle> = (0..39).map(|_| candle(100.1, 99.9, 100.0)).collect();
    out.push(candle(100.1, 99.9, 100.0));
    out
}

/// 39 closed expanding-range candles + 1 live candle (mirrors the Python ATR
/// fixture: price 100 + i*0.5, range 0.5 + i*0.1).
fn expanding_candles() -> Vec<ind::Candle> {
    let mut out: Vec<ind::Candle> = (0..39)
        .map(|i| {
            let price = 100.0 + i as f64 * 0.5;
            let rng = 0.5 + i as f64 * 0.1;
            candle(price + rng, price - rng, price)
        })
        .collect();
    out.push(candle(200.1, 199.9, 200.0));
    out
}

fn chop_closes() -> Vec<f64> {
    let mut closes = vec![100.0];
    for step in [1.0; 7].into_iter().chain([-1.0; 5]).chain([1.0; 2]) {
        closes.push(closes.last().unwrap() + step);
    }
    closes
}

fn values(pairs: &[(&str, f64)]) -> IndicatorValues {
    pairs
        .iter()
        .map(|(k, v)| (k.to_string(), json!(v)))
        .collect::<BTreeMap<_, _>>()
}

// --- calculate_efficiency_ratio ---

#[test]
fn er_flat_series_is_zero_not_nan() {
    assert_eq!(
        ind::calculate_efficiency_ratio(&vec![100.0; 30], 14).unwrap(),
        Some(0.0)
    );
}

#[test]
fn er_straight_series_is_one() {
    let closes: Vec<f64> = (0..30).map(|i| 100.0 + i as f64).collect();
    assert_eq!(
        ind::calculate_efficiency_ratio(&closes, 14).unwrap(),
        Some(1.0)
    );
}

#[test]
fn er_chop_is_below_point_three() {
    let er = ind::calculate_efficiency_ratio(&chop_closes(), 14)
        .unwrap()
        .unwrap();
    assert!((er - 4.0 / 14.0).abs() < 1e-15, "er = {er}");
    assert!((0.0..0.3).contains(&er), "er = {er}");
}

#[test]
fn er_short_series_is_none() {
    assert_eq!(
        ind::calculate_efficiency_ratio(&[100.0, 101.0], 14).unwrap(),
        None
    );
}

#[test]
fn er_routes_through_calculator_closed_candles_only() {
    let req: std::collections::BTreeSet<String> =
        ["efficiency_ratio_14".to_string()].into_iter().collect();
    // Live candle (9999.0) must not affect the value.
    let got = ind::calculate_all_indicators(&straight_candles(), &req, false).unwrap();
    assert_eq!(got["efficiency_ratio_14"], Some(1.0));
    let got = ind::calculate_all_indicators(&flat_candles(), &req, false).unwrap();
    assert_eq!(got["efficiency_ratio_14"], Some(0.0));
}

// --- calculate_atr (Wilder) ---

#[test]
fn atr_wilder_small_fixture() {
    let atr = ind::calculate_atr(
        &[101.0, 103.0, 102.0],
        &[99.0, 101.0, 100.0],
        &[100.0, 102.0, 101.0],
        2,
    )
    .unwrap();
    assert_eq!(atr, Some(2.5));
}

#[test]
fn atr_wilder_expanding_fixture() {
    let candles = expanding_candles();
    let closed = &candles[..39];
    let (h, l, c): (Vec<f64>, Vec<f64>, Vec<f64>) = (
        closed.iter().map(|x| x.high).collect(),
        closed.iter().map(|x| x.low).collect(),
        closed.iter().map(|x| x.close).collect(),
    );
    assert_eq!(
        ind::calculate_atr(&h, &l, &c, 14).unwrap(),
        Some(6.219538630843308)
    );
}

// --- phase-condition wiring ---

#[test]
fn required_indicators_for_atr() {
    let ev = PhaseConditionEvaluator::new(None);
    let conds = vec![json!({"type": "atr", "period": 14})];
    assert_eq!(
        ev.get_required_indicators(&conds),
        ["FIVE_MINUTE_atr_14".to_string()].into_iter().collect()
    );
    // Defaults: period 14, timeframe FIVE_MINUTE.
    let conds = vec![json!({"type": "atr"})];
    assert_eq!(
        ev.get_required_indicators(&conds),
        ["FIVE_MINUTE_atr_14".to_string()].into_iter().collect()
    );
}

#[test]
fn required_indicators_for_efficiency_ratio() {
    let ev = PhaseConditionEvaluator::new(None);
    let conds = vec![json!({"type": "efficiency_ratio", "timeframe": "FIVE_MINUTE", "period": 14})];
    assert_eq!(
        ev.get_required_indicators(&conds),
        ["FIVE_MINUTE_efficiency_ratio_14".to_string()]
            .into_iter()
            .collect()
    );
    let conds = vec![json!({"type": "efficiency_ratio", "timeframe": "ONE_HOUR"})];
    assert_eq!(
        ev.get_required_indicators(&conds),
        ["ONE_HOUR_efficiency_ratio_14".to_string()]
            .into_iter()
            .collect()
    );
}

#[test]
fn indicator_values_current_and_previous() {
    let ev = PhaseConditionEvaluator::new(None);
    let cur = values(&[
        ("FIVE_MINUTE_atr_14", 6.25),
        ("FIVE_MINUTE_efficiency_ratio_14", 0.2),
    ]);
    let prev = values(&[
        ("prev_FIVE_MINUTE_atr_14", 6.0),
        ("prev_FIVE_MINUTE_efficiency_ratio_14", 0.25),
    ]);
    let atr = json!({"type": "atr", "timeframe": "FIVE_MINUTE", "period": 14});
    let er = json!({"type": "efficiency_ratio", "timeframe": "FIVE_MINUTE", "period": 14});
    assert_eq!(ev.get_indicator_value("atr", &atr, &cur), Some(6.25));
    assert_eq!(
        ev.get_previous_indicator_value("atr", &atr, &prev),
        Some(6.0)
    );
    assert_eq!(
        ev.get_indicator_value("efficiency_ratio", &er, &cur),
        Some(0.2)
    );
    assert_eq!(
        ev.get_previous_indicator_value("efficiency_ratio", &er, &prev),
        Some(0.25)
    );
}

#[test]
fn evaluate_atr_end_to_end() {
    let ev = PhaseConditionEvaluator::new(None);
    let req: std::collections::BTreeSet<String> = ["atr_14".to_string()].into_iter().collect();
    let raw = ind::calculate_all_indicators(&expanding_candles(), &req, true).unwrap();
    let mut cur = IndicatorValues::new();
    for (k, v) in raw {
        let key = if let Some(rest) = k.strip_prefix("prev_") {
            format!("prev_FIVE_MINUTE_{rest}")
        } else {
            format!("FIVE_MINUTE_{k}")
        };
        cur.insert(key, v.map_or(Value::Null, Value::from));
    }
    assert!(cur["FIVE_MINUTE_atr_14"].as_f64().unwrap() > 0.0);

    let cond = vec![json!({"type": "atr", "operator": "greater_than", "value": 0, "period": 14})];
    assert!(
        ev.evaluate_phase_conditions(&cond, "and", &cur, None, false)
            .0
    );
    let cond = vec![json!({"type": "atr", "operator": "less_than", "value": 0, "period": 14})];
    assert!(
        !ev.evaluate_phase_conditions(&cond, "and", &cur, None, false)
            .0
    );
}

#[test]
fn evaluate_atr_crossing_uses_previous_candle() {
    let ev = PhaseConditionEvaluator::new(None);
    let candles = expanding_candles();
    let slice = |n: usize| -> (Vec<f64>, Vec<f64>, Vec<f64>) {
        (
            candles[..n].iter().map(|x| x.high).collect(),
            candles[..n].iter().map(|x| x.low).collect(),
            candles[..n].iter().map(|x| x.close).collect(),
        )
    };
    let (h, l, c) = slice(39);
    let (ph, pl, pc) = slice(38);
    let atr = ind::calculate_atr(&h, &l, &c, 14).unwrap().unwrap();
    let prev_atr = ind::calculate_atr(&ph, &pl, &pc, 14).unwrap().unwrap();
    assert_ne!(atr, prev_atr);
    let cur = values(&[
        ("FIVE_MINUTE_atr_14", atr),
        ("prev_FIVE_MINUTE_atr_14", prev_atr),
    ]);
    let midpoint = (atr + prev_atr) / 2.0;
    let crossing =
        vec![json!({"type": "atr", "operator": "crossing_above", "value": midpoint, "period": 14})];
    let expected =
        (prev_atr < midpoint && midpoint < atr) || (prev_atr > midpoint && midpoint > atr);
    assert_eq!(
        ev.evaluate_phase_conditions(&crossing, "and", &cur, None, false)
            .0,
        expected
    );
    // A line outside [prev, current] is never a fresh cross.
    let low = atr.min(prev_atr) - 1.0;
    let high = atr.max(prev_atr) + 1.0;
    let cond =
        vec![json!({"type": "atr", "operator": "crossing_below", "value": low, "period": 14})];
    assert!(
        !ev.evaluate_phase_conditions(&cond, "and", &cur, None, false)
            .0
    );
    let cond =
        vec![json!({"type": "atr", "operator": "crossing_above", "value": high, "period": 14})];
    assert!(
        !ev.evaluate_phase_conditions(&cond, "and", &cur, None, false)
            .0
    );
}

#[test]
fn evaluate_er_chop_vs_trend() {
    let ev = PhaseConditionEvaluator::new(None);
    let chop_er = ind::calculate_efficiency_ratio(&chop_closes(), 14)
        .unwrap()
        .unwrap();
    let trend: Vec<f64> = (0..30).map(|i| 100.0 + i as f64).collect();
    let trend_er = ind::calculate_efficiency_ratio(&trend, 14)
        .unwrap()
        .unwrap();
    let chop = values(&[("FIVE_MINUTE_efficiency_ratio_14", chop_er)]);
    let trending = values(&[("FIVE_MINUTE_efficiency_ratio_14", trend_er)]);
    let is_chop = vec![
        json!({"type": "efficiency_ratio", "timeframe": "FIVE_MINUTE", "period": 14, "operator": "less_than", "value": 0.3}),
    ];
    let is_trend = vec![
        json!({"type": "efficiency_ratio", "timeframe": "FIVE_MINUTE", "period": 14, "operator": "greater_than", "value": 0.7}),
    ];
    assert!(
        ev.evaluate_phase_conditions(&is_chop, "and", &chop, None, false)
            .0
    );
    assert!(
        !ev.evaluate_phase_conditions(&is_chop, "and", &trending, None, false)
            .0
    );
    assert!(
        ev.evaluate_phase_conditions(&is_trend, "and", &trending, None, false)
            .0
    );
}
