//! Pure routing from position state to the existing entry or exit evaluator.

use serde_json::{Map, Value};

use super::entry::should_buy;
use super::exits::should_sell;
use super::types::{DecisionConfig, Position};
use crate::engine::pyconfig::PyResult;

/// Runtime identity carried alongside a position record loaded from storage.
#[derive(Debug, Clone)]
pub struct ScopedPosition {
    pub account_id: Option<i64>,
    pub bot_id: Option<i64>,
    pub product_id: Option<String>,
    pub status: Option<String>,
    pub position: Position,
}

/// The complete scope required to select one strategy's open position.
#[derive(Debug, Clone, Copy)]
pub struct PositionScope<'a> {
    pub account_id: Option<i64>,
    pub bot_id: Option<i64>,
    pub product_id: &'a str,
}

/// Selects the first matching open position from records already ordered by
/// newest `opened_at`. Missing account identity fails closed.
pub fn select_scoped_position<'a>(
    positions: &'a mut [ScopedPosition],
    scope: PositionScope<'_>,
) -> Option<&'a mut Position> {
    let account_id = scope.account_id?;
    let bot_id = scope.bot_id?;
    if scope.product_id.is_empty() {
        return None;
    }
    positions
        .iter_mut()
        .find(|row| {
            row.account_id == Some(account_id)
                && row.bot_id == Some(bot_id)
                && row.product_id.as_deref() == Some(scope.product_id)
                && row.status.as_deref() == Some("open")
        })
        .map(|row| &mut row.position)
}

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
            let (buy, amount, reason) =
                should_buy(cfg, signal_data, Some(position), balance, inputs)?;
            if buy {
                return Ok(TraderIntent::Buy { amount, reason });
            }
            let (sell, reason) = should_sell(cfg, signal_data, position, current_price, now_epoch)?;
            if sell {
                Ok(TraderIntent::Sell { reason })
            } else {
                Ok(TraderIntent::Hold { reason })
            }
        }
    }
}

/// Applies the exact account/bot/product/open-position filter before dispatch.
/// `positions` must be ordered newest first, matching Python's active-position
/// query. Incomplete scope or a possibly matching row with missing identity or
/// status fails closed instead of falling through to base-entry evaluation.
#[allow(clippy::too_many_arguments)]
pub fn evaluate_scoped_intent(
    cfg: &DecisionConfig,
    signal_data: &mut Map<String, Value>,
    positions: &mut [ScopedPosition],
    scope: PositionScope<'_>,
    balance: f64,
    inputs: &Map<String, Value>,
    current_price: f64,
    now_epoch: f64,
) -> PyResult<TraderIntent> {
    if scope.account_id.is_none() || scope.bot_id.is_none() || scope.product_id.is_empty() {
        return Ok(TraderIntent::NoAction {
            reason: "Position scope is incomplete".into(),
        });
    }
    if positions.iter().any(|row| {
        let potentially_open = row.status.as_deref() != Some("closed");
        potentially_open
            && ((row.product_id.as_deref() == Some(scope.product_id)
                && (row.account_id.is_none() || row.bot_id.is_none() || row.status.is_none()))
                || (row.account_id == scope.account_id
                    && row.bot_id == scope.bot_id
                    && row
                        .product_id
                        .as_deref()
                        .is_none_or(|product_id| product_id.is_empty())))
    }) {
        return Ok(TraderIntent::NoAction {
            reason: "Position scope has an ambiguous open row".into(),
        });
    }
    let position = select_scoped_position(positions, scope);
    evaluate_intent(
        cfg,
        signal_data,
        position,
        balance,
        inputs,
        current_price,
        now_epoch,
    )
}
