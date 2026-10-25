//! Pure routing from position state to the existing entry or exit evaluator.

use serde_json::{Map, Value};

use super::entry::should_buy;
use super::exits::should_sell;
use super::types::{DecisionConfig, Position};
use crate::engine::pyconfig::PyResult;

/// The action requested by one indicator-based strategy evaluation.
#[derive(Debug, Clone, PartialEq)]
pub enum TraderIntent {
    Buy { amount: f64, reason: String },
    Sell { reason: String },
    Hold { reason: String },
    NoAction { reason: String },
}

/// Routes an unpositioned pair through entry evaluation and an open position
/// through exit evaluation. This stays pure and delegates all trading rules to
/// the existing strategy helpers.
pub fn evaluate_intent(
    cfg: &DecisionConfig,
    signal_data: &mut Map<String, Value>,
    position: Option<&mut Position>,
    balance: f64,
    inputs: &Map<String, Value>,
    current_price: f64,
    now_epoch: f64,
) -> PyResult<TraderIntent> {
    match position {
        None => {
            let (buy, amount, reason) = should_buy(cfg, signal_data, None, balance, inputs)?;
            if buy {
                Ok(TraderIntent::Buy { amount, reason })
            } else {
                Ok(TraderIntent::NoAction { reason })
            }
        }
        Some(position) => {
            let (sell, reason) = should_sell(cfg, signal_data, position, current_price, now_epoch)?;
            if sell {
                Ok(TraderIntent::Sell { reason })
            } else {
                Ok(TraderIntent::Hold { reason })
            }
        }
    }
}
