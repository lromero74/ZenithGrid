//! Python-oracle coverage for the pure entry/exit intent router.

use serde_json::{Map, Value};
use zenith::engine::strategy::intent::{TraderIntent, evaluate_intent};
use zenith::engine::strategy::types::{DecisionConfig, Position};

fn oracle() -> Value {
    let path = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../parity/golden/strategy_decisions.json"
    );
    serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap()
}

fn case(golden: &Value, phase: &str, index: usize) -> Value {
    golden[phase][index].clone()
}

fn config(golden: &Value, c: &Value) -> DecisionConfig {
    let idx = c["config"].as_u64().unwrap() as usize;
    DecisionConfig::from_config(golden["configs"][idx].as_object().unwrap()).unwrap()
}

fn position(golden: &Value, c: &Value) -> Option<Position> {
    match &c["position"] {
        Value::Null => None,
        idx => {
            Some(Position::from_json(&golden["positions"][idx.as_u64().unwrap() as usize]).unwrap())
        }
    }
}

fn map(v: &Value) -> Map<String, Value> {
    v.as_object().unwrap().clone()
}

fn evaluate(golden: &Value, c: &Value) -> zenith::engine::pyconfig::PyResult<TraderIntent> {
    let cfg = config(golden, c);
    let mut signal = map(&c["signal_data"]);
    let mut pos = position(golden, c);
    let inputs = c["inputs"].as_object().cloned().unwrap_or_default();
    evaluate_intent(
        &cfg,
        &mut signal,
        pos.as_mut(),
        c["balance"].as_f64().unwrap_or_default(),
        &inputs,
        c["current_price"].as_f64().unwrap_or_default(),
        c["now_epoch"].as_f64().unwrap_or_default(),
    )
}

#[test]
fn no_position_dispatches_successful_entry_as_buy() {
    let g = oracle();
    let c = case(&g, "should_buy", 0);
    let result = evaluate(&g, &c).unwrap();
    match result {
        TraderIntent::Buy { amount, reason } => {
            assert_eq!(
                amount.to_bits(),
                c["expected"][1].as_f64().unwrap().to_bits()
            );
            assert_eq!(reason, c["expected"][2].as_str().unwrap());
        }
        other => panic!("expected buy intent, got {other:?}"),
    }
}

#[test]
fn open_position_dispatches_exit_as_sell() {
    let g = oracle();
    let c = case(&g, "should_sell", 8);
    match evaluate(&g, &c).unwrap() {
        TraderIntent::Sell { reason } => assert_eq!(reason, c["expected"][1].as_str().unwrap()),
        other => panic!("expected sell intent, got {other:?}"),
    }
}

#[test]
fn open_position_without_exit_condition_dispatches_hold() {
    let g = oracle();
    let c = case(&g, "should_sell", 0);
    let expected = c["expected"][1].as_str().unwrap();
    match evaluate(&g, &c).unwrap() {
        TraderIntent::Hold { reason } => assert_eq!(reason, expected),
        other => panic!("expected hold intent, got {other:?}"),
    }
}

#[test]
fn refused_entry_dispatches_no_action() {
    let g = oracle();
    let c = case(&g, "should_buy", 2);
    match evaluate(&g, &c).unwrap() {
        TraderIntent::NoAction { reason } => assert_eq!(reason, c["expected"][2].as_str().unwrap()),
        other => panic!("expected no-action intent, got {other:?}"),
    }
}

#[test]
fn exit_evaluation_error_is_preserved() {
    let g = oracle();
    let c = case(&g, "should_sell", 60);
    assert!(evaluate(&g, &c).is_err());
}
