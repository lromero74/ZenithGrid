//! analyze_signal helpers (phase-condition evaluation + response building).

use serde_json::{Map, Value, json};

use super::dca::evaluate_dca_price_condition;
use super::types::{DecisionConfig, Position, logic_arg};
use crate::engine::phase_conditions::{IndicatorValues, PhaseConditionEvaluator};
use crate::engine::pyconfig::{PyResult, truthy};

/// The six phase signals + captured details.
#[derive(Debug, Clone, Default)]
pub struct PhaseSignals {
    pub base_order_signal: bool,
    pub base_order_details: Vec<Value>,
    pub safety_order_signal: bool,
    pub safety_order_details: Vec<Value>,
    pub take_profit_signal: bool,
    pub take_profit_details: Vec<Value>,
}

/// Port of `_evaluate_phase_conditions`.
pub fn evaluate_phase_conditions(
    cfg: &DecisionConfig,
    current_indicators: &IndicatorValues,
    current_price: f64,
    mut position: Option<&mut Position>,
    direction: Option<&str>,
) -> PyResult<PhaseSignals> {
    let direction = direction
        .filter(|d| !d.is_empty())
        .or_else(|| {
            position
                .as_ref()
                .and_then(|p| p.direction.as_deref())
                .filter(|d| !d.is_empty())
        })
        .unwrap_or("long")
        .to_string();
    let evaluator = PhaseConditionEvaluator::new(Some(direction.clone()));
    let base_conditions = cfg.conditions_for_direction("base_order", &direction)?;
    let safety_conditions = cfg.conditions_for_direction("safety_order", &direction)?;
    let tp_conditions = cfg.conditions_for_direction("take_profit", &direction)?;

    let short_base = cfg
        .config
        .get("short_base_order_conditions")
        .cloned()
        .unwrap_or_else(|| json!([]));
    let mut out = PhaseSignals {
        base_order_signal: cfg.truthy_cfg("enable_bidirectional", false)
            && !truthy(&cfg.base_order_conditions)
            && !truthy(&short_base),
        ..Default::default()
    };
    if truthy(&base_conditions) {
        let (signal, details) = evaluator.evaluate_expression(
            &base_conditions,
            current_indicators,
            cfg.previous_indicators.as_ref(),
            logic_arg(&cfg.base_order_logic),
            true,
        );
        out.base_order_signal = signal;
        out.base_order_details = details;
    }

    if truthy(&safety_conditions) {
        let (indicator_signal, indicator_details) = evaluator.evaluate_expression(
            &safety_conditions,
            current_indicators,
            cfg.previous_indicators.as_ref(),
            logic_arg(&cfg.safety_order_logic),
            true,
        );
        out.safety_order_details = indicator_details;
        out.safety_order_signal = match position.as_deref() {
            Some(p) => evaluate_dca_price_condition(
                cfg,
                p,
                current_price,
                indicator_signal,
                &mut out.safety_order_details,
            )?,
            // No position means DCA not applicable.
            None => indicator_signal,
        };
    }

    if truthy(&tp_conditions) {
        let (signal, details) = evaluator.evaluate_expression(
            &tp_conditions,
            current_indicators,
            cfg.previous_indicators.as_ref(),
            logic_arg(&cfg.take_profit_logic),
            true,
        );
        out.take_profit_signal = signal;
        out.take_profit_details = details;
    }

    // Armed TP: a prior crossing armed the position; drop the crossing
    // requirement and only require the indicator to stay on the same side.
    let armed = position.as_ref().is_some_and(|p| p.tp_condition_armed);
    if !out.take_profit_signal && armed && truthy(&tp_conditions) {
        let (armed_signal, armed_details) = evaluator.evaluate_expression_as_state(
            &tp_conditions,
            current_indicators,
            true,
            logic_arg(&cfg.take_profit_logic),
        );
        if armed_signal {
            out.take_profit_signal = true;
            out.take_profit_details = armed_details;
        } else if let Some(p) = position.as_mut() {
            p.tp_condition_armed = false;
        }
    }
    Ok(out)
}

fn indicators_to_value(m: &IndicatorValues) -> Value {
    let mut out = Map::new();
    for (k, v) in m {
        out.insert(k.clone(), v.clone());
    }
    Value::Object(out)
}

/// Port of `_build_signal_response`: stores the indicators as previous and
/// builds the response dict.
pub fn build_signal_response(
    cfg: &mut DecisionConfig,
    current_indicators: &IndicatorValues,
    current_price: f64,
    position: Option<&mut Position>,
    signals: &PhaseSignals,
) -> Value {
    cfg.previous_indicators = Some(current_indicators.clone());
    if let Some(p) = position
        && p.has_previous_indicators
    {
        let mut copy = Map::new();
        for (k, v) in current_indicators {
            copy.insert(k.clone(), v.clone());
        }
        p.previous_indicators = Some(copy);
    }
    json!({
        "signal_type": "indicator_based_check",
        "base_order_signal": signals.base_order_signal,
        "safety_order_signal": signals.safety_order_signal,
        "take_profit_signal": signals.take_profit_signal,
        "indicators": indicators_to_value(current_indicators),
        "price": current_price,
        "condition_details": {
            "base_order": signals.base_order_details,
            "safety_order": signals.safety_order_details,
            "take_profit": signals.take_profit_details,
        },
    })
}
