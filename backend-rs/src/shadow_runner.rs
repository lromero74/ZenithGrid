//! Guards for the read-only shadow decision runner
//! (T-rust-shadow-decision-runner): paper-account scoping and the
//! development-environment fence. Pure decision functions; the thin
//! environment reader is covered by subprocess tests of the real binary,
//! never by mutating the test process's environment.

/// Paper demo accounts the runner may evaluate. Anything else refuses.
pub const PAPER_ACCOUNTS: [i32; 3] = [7, 8, 9];

/// Why the runner refused to proceed.
#[derive(Debug, Clone, PartialEq)]
pub enum RunnerRefusal {
    /// The account is outside the paper allowlist (includes live accounts).
    OutOfScopeAccount(i32),
    /// `ENVIRONMENT` is missing or not in the development allowlist
    /// (`development`/`dev`/`test` after trim + case-fold). Carries the
    /// trimmed value, or `None` when unset or blank: anything the runner
    /// cannot prove is a dev value refuses, production included.
    NonDevelopmentEnvironment(Option<String>),
    /// The account row is missing or not flagged `is_paper_trading`.
    /// Fail closed: the runner only evaluates accounts it can prove are paper.
    NotPaperAccount(i32),
}

/// The runner evaluates only paper demo accounts 7/8/9.
pub fn validate_account_scope(account_id: i32) -> Result<(), RunnerRefusal> {
    if PAPER_ACCOUNTS.contains(&account_id) {
        Ok(())
    } else {
        Err(RunnerRefusal::OutOfScopeAccount(account_id))
    }
}

/// Pure core of [`require_development`]: an explicit allowlist that must
/// accept exactly `development`, `dev`, or `test` (after trim +
/// ASCII case-fold). Everything else — missing, blank, `staging`,
/// `production` (however padded or cased), and anything unknown —
/// refuses before any connection is made.
pub fn require_development_from(environment: Option<&str>) -> Result<(), RunnerRefusal> {
    let normalized = environment
        .map(str::trim)
        .filter(|name| !name.is_empty())
        .map(|name| name.to_ascii_lowercase());
    match normalized.as_deref() {
        Some("development" | "dev" | "test") => Ok(()),
        other => Err(RunnerRefusal::NonDevelopmentEnvironment(
            other.map(str::to_string),
        )),
    }
}

/// Refuse anything outside the development allowlist before connecting
/// anywhere: the runner only ever runs against a dev snapshot.
pub fn require_development() -> Result<(), RunnerRefusal> {
    require_development_from(std::env::var("ENVIRONMENT").ok().as_deref())
}

/// Build the runner's database pool: every connection starts with
/// `default_transaction_read_only=on` (a `-c` startup flag, so it holds
/// for every pooled connection before any query runs). Any write through
/// this pool errors at the database instead of landing; the runner only
/// ever reads, so enforcement costs it nothing.
pub async fn connect_shadow_db(database_url: &str) -> Result<sqlx::PgPool, sqlx::Error> {
    let options = crate::db::connect_options(database_url)
        .map_err(|e| sqlx::Error::Configuration(e.into()))?
        .options([("default_transaction_read_only", "on")]);
    sqlx::PgPool::connect_with(options).await
}

/// Why one shadow cycle failed. Refusals are the expected stop path, never
/// silent drops: the caller reports them and exits non-zero.
#[derive(Debug)]
pub enum ShadowRunError {
    /// A guard refused the run before any state was read.
    Refused(RunnerRefusal),
    /// The dev-snapshot database could not be read.
    Db(sqlx::Error),
    /// The persisted market-history read failed.
    CandleHistory(crate::stream::candle_history_reader::CandleHistoryReadError),
    /// The canonical decision core refused or could not evaluate a pair.
    Decision(crate::trader_runtime::RuntimeDecisionError),
    /// The journal append failed (lock held, serialization, or I/O).
    Journal(crate::shadow_diff::journal::JournalWriteError),
}

impl std::fmt::Display for ShadowRunError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            ShadowRunError::Refused(r) => write!(f, "shadow run refused: {r:?}"),
            ShadowRunError::Db(e) => write!(f, "shadow run database read failed: {e}"),
            ShadowRunError::CandleHistory(e) => {
                write!(f, "shadow run candle-history read failed: {e}")
            }
            ShadowRunError::Decision(e) => write!(f, "shadow run decision failed: {e}"),
            ShadowRunError::Journal(e) => write!(f, "shadow run journal append failed: {e}"),
        }
    }
}

impl std::error::Error for ShadowRunError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            ShadowRunError::Refused(_) => None,
            ShadowRunError::Db(e) => Some(e),
            ShadowRunError::CandleHistory(e) => Some(e),
            ShadowRunError::Decision(e) => Some(e),
            ShadowRunError::Journal(e) => Some(e),
        }
    }
}

fn closed_candles_through_boundary<'a>(
    window: &'a crate::stream::candle_history_reader::SeriesWindow,
    timeframe: &str,
    boundary: i64,
) -> Result<Vec<&'a crate::stream::models::ClosedCandle>, String> {
    let interval = crate::stream::timeframes::seconds(timeframe)
        .ok_or_else(|| format!("unregistered timeframe for closed-row filtering: {timeframe}"))?;
    Ok(window
        .candles
        .iter()
        .filter(|candle| {
            candle
                .start
                .checked_add(interval)
                .is_some_and(|closed_at| closed_at <= boundary)
        })
        .collect())
}

fn select_fresh_closed_candle(
    window: &crate::stream::candle_history_reader::SeriesWindow,
    now: chrono::DateTime<chrono::Utc>,
) -> Result<&crate::stream::models::ClosedCandle, String> {
    let minute_seconds = crate::stream::timeframes::seconds("ONE_MINUTE")
        .ok_or_else(|| "ONE_MINUTE is not a registered timeframe".to_string())?;
    let now_ts = now.timestamp();
    let current_minute_start = now_ts - now_ts.rem_euclid(minute_seconds);
    let max_age = chrono::Duration::seconds(180);
    let selected = closed_candles_through_boundary(window, "ONE_MINUTE", current_minute_start)?
        .into_iter()
        .filter(|candle| {
            chrono::DateTime::from_timestamp(candle.start + minute_seconds, 0)
                .is_some_and(|closed_at| now.signed_duration_since(closed_at) <= max_age)
        })
        .max_by_key(|candle| candle.start)
        .ok_or_else(|| "no fresh closed ONE_MINUTE candle".to_string())?;
    if window.rejected_starts.iter().any(|start| {
        let rejected_closed_at = start + minute_seconds;
        rejected_closed_at <= current_minute_start && *start > selected.start
    }) {
        return Err("newer closed ONE_MINUTE candle was rejected".to_string());
    }
    Ok(selected)
}

#[derive(Debug)]
enum ShadowIndicatorFrameOutcome {
    Unsupported,
    NeedsHistory { required: usize, actual: usize },
    Frame(serde_json::Value),
}

/// Build the supported RSI-14 take-profit snapshot from the exact closed
/// FIFTEEN_MINUTE rows passed by the runner. Python's calculator treats the
/// final supplied row as in-progress, so with closed-only inputs the indicator
/// values intentionally end at the second-newest closed candle. Do not append
/// a fabricated forming candle: the one-bar lag is recorded in provenance.
fn build_shadow_indicator_signal_frame(
    raw_config: &serde_json::Map<String, serde_json::Value>,
    candles: &[crate::engine::indicators::Candle],
    current_price: f64,
) -> Result<ShadowIndicatorFrameOutcome, String> {
    use crate::engine::phase_conditions::IndicatorValues;
    use crate::engine::strategy::signal::{build_signal_response, evaluate_phase_conditions};
    use crate::engine::strategy::types::DecisionConfig;
    use crate::engine::strategy_indicators::{PhaseExpressions, traditional_indicators};
    use serde_json::Value;

    let mut config = DecisionConfig::from_config(raw_config).map_err(|error| error.0)?;
    if config
        .base_order_conditions
        .as_array()
        .is_none_or(|items| !items.is_empty())
        || config
            .safety_order_conditions
            .as_array()
            .is_none_or(|items| !items.is_empty())
    {
        return Ok(ShadowIndicatorFrameOutcome::Unsupported);
    }
    // This slice deliberately supports one exact indicator profile. Other
    // profiles retain the runner's existing empty-signal behavior for now.
    let Some(conditions) = config.take_profit_conditions.as_array() else {
        return Ok(ShadowIndicatorFrameOutcome::Unsupported);
    };
    if conditions.len() != 1
        || config
            .config
            .get("enable_bidirectional")
            .and_then(Value::as_bool)
            .unwrap_or(false)
    {
        return Ok(ShadowIndicatorFrameOutcome::Unsupported);
    }
    let condition = &conditions[0];
    if condition.get("type").and_then(Value::as_str) != Some("rsi")
        || condition.get("period").and_then(Value::as_i64) != Some(14)
        || condition.get("timeframe").and_then(Value::as_str) != Some("FIFTEEN_MINUTE")
    {
        return Ok(ShadowIndicatorFrameOutcome::Unsupported);
    }
    if candles.len() < 30 {
        return Ok(ShadowIndicatorFrameOutcome::NeedsHistory {
            required: 30,
            actual: candles.len(),
        });
    }
    let empty = Value::Array(Vec::new());
    let expressions = PhaseExpressions {
        base_order: &config.base_order_conditions,
        safety_order: &config.safety_order_conditions,
        take_profit: &config.take_profit_conditions,
        short_base_order: &empty,
        short_take_profit: &empty,
        enable_bidirectional: false,
    };
    let candles_by_timeframe =
        std::collections::BTreeMap::from([("FIFTEEN_MINUTE".to_string(), Some(candles.to_vec()))]);
    let indicators = traditional_indicators(&candles_by_timeframe, candles, 30, &expressions)
        .map_err(|error| format!("indicator calculation failed: {error:?}"))?;
    let indicator_values: IndicatorValues = indicators
        .iter()
        .map(|(key, value)| (key.clone(), value.clone()))
        .collect();
    let signals = evaluate_phase_conditions(
        &config,
        &indicator_values,
        current_price,
        None,
        Some("long"),
    )
    .map_err(|error| error.0)?;
    Ok(ShadowIndicatorFrameOutcome::Frame(build_signal_response(
        &mut config,
        &indicator_values,
        current_price,
        None,
        &signals,
    )))
}

/// One read-only shadow cycle for `account_id`.
///
/// Order is the contract: environment fence, account allowlist, then one
/// `REPEATABLE READ READ ONLY` cycle snapshot (paper-flag proof, bots, open
/// positions) that every pair reuses; candle history still reads per pair on
/// the pool, outside the snapshot (next increment). Nothing is connected, read,
/// or written before the guards pass. Each unique scoped open-position pair is evaluated
/// by the canonical runtime core and becomes one `Signal` record appended to
/// `journal_path`; positions without a bot or product are skipped (a
/// `DecisionRecord` names both). For each attributed pair, the newest fresh
/// closed ONE_MINUTE candle supplies the current price; absent or stale frames
/// fail the cycle closed. The supported RSI-14/FIFTEEN_MINUTE profile receives
/// the latest 40 exchange-scoped closed rows; because Python treats the final
/// supplied row as in-progress, its signal frame has a deliberate one-bar lag.
/// Balance remains zero and no order, lease, or Redis path is used.
/// Returns the number of records appended.
pub async fn run_shadow_snapshot(
    db: &sqlx::PgPool,
    account_id: i32,
    journal_path: &std::path::Path,
) -> Result<usize, ShadowRunError> {
    require_development().map_err(ShadowRunError::Refused)?;
    validate_account_scope(account_id).map_err(ShadowRunError::Refused)?;
    // One REPEATABLE READ READ ONLY snapshot serves every pair of this cycle
    // (paper flag, bots, open positions): no per-pair state re-query.
    let cycle = crate::trader_state_loaders::load_cycle_snapshot(db, account_id)
        .await
        .map_err(ShadowRunError::Db)?;
    if !cycle.is_paper {
        return Err(ShadowRunError::Refused(RunnerRefusal::NotPaperAccount(
            account_id,
        )));
    }
    let now = chrono::Utc::now();
    let now_ts = now.timestamp();
    let minute_seconds = crate::stream::timeframes::seconds("ONE_MINUTE").ok_or_else(|| {
        ShadowRunError::Decision(crate::trader_runtime::RuntimeDecisionError::Configuration(
            "ONE_MINUTE is not a registered timeframe".into(),
        ))
    })?;
    let now_naive = now.naive_utc();
    let mut records = Vec::new();
    for position in &cycle.open_positions {
        let (Some(bot_id), Some(product_id)) = (position.bot_id, position.product_id.as_deref())
        else {
            continue;
        };
        let lookbacks = std::collections::BTreeMap::from([(
            (product_id.to_owned(), "ONE_MINUTE".to_string()),
            4,
        )]);
        let windows = crate::stream::candle_history_reader::load_history_windows(
            db,
            &lookbacks,
            &position.exchange_type,
            Some(now_ts),
        )
        .await
        .map_err(ShadowRunError::CandleHistory)?;
        let frame = windows
            .get(&(product_id.to_owned(), "ONE_MINUTE".to_string()))
            .ok_or_else(|| {
                ShadowRunError::Decision(
                    crate::trader_runtime::RuntimeDecisionError::Configuration(format!(
                        "open position {} has no fresh closed ONE_MINUTE candle for {} on {}",
                        position.id, product_id, position.exchange_type
                    )),
                )
            })?;
        let frame = select_fresh_closed_candle(frame, now).map_err(|reason| {
            ShadowRunError::Decision(crate::trader_runtime::RuntimeDecisionError::Configuration(
                format!(
                    "open position {} {} for {} on {}",
                    position.id, reason, product_id, position.exchange_type
                ),
            ))
        })?;
        let current_price = rust_decimal::prelude::ToPrimitive::to_f64(&frame.close)
            .filter(|price| price.is_finite() && *price > 0.0)
            .ok_or_else(|| {
                ShadowRunError::Decision(
                    crate::trader_runtime::RuntimeDecisionError::Configuration(format!(
                        "closed candle for {} has no positive finite close",
                        product_id
                    )),
                )
            })?;
        let bot = cycle.bots.iter().find(|bot| bot.id == bot_id);
        let config_value = position
            .strategy_config_snapshot
            .as_ref()
            .filter(|value| !value.is_null())
            .or_else(|| bot.and_then(|row| row.strategy_config.as_ref()));
        let config = match config_value {
            Some(serde_json::Value::Object(config)) => Some(config),
            Some(serde_json::Value::Null) | None => None,
            Some(other) => {
                return Err(ShadowRunError::Decision(
                    crate::trader_runtime::RuntimeDecisionError::Configuration(format!(
                        "strategy config must be an object, found {other}"
                    )),
                ));
            }
        };
        let indicator_frame = if bot.and_then(|row| row.strategy_type.as_deref())
            == Some("indicator_based")
        {
            if let Some(config) = config {
                match build_shadow_indicator_signal_frame(config, &[], current_price).map_err(
                    |reason| {
                        ShadowRunError::Decision(
                            crate::trader_runtime::RuntimeDecisionError::Configuration(reason),
                        )
                    },
                )? {
                    ShadowIndicatorFrameOutcome::Unsupported => None,
                    ShadowIndicatorFrameOutcome::NeedsHistory { required, .. } => {
                        let indicator_lookbacks = std::collections::BTreeMap::from([(
                            (product_id.to_owned(), "FIFTEEN_MINUTE".to_string()),
                            42,
                        )]);
                        let indicator_windows =
                            crate::stream::candle_history_reader::load_history_windows(
                                db,
                                &indicator_lookbacks,
                                &position.exchange_type,
                                Some(now_ts),
                            )
                            .await
                            .map_err(ShadowRunError::CandleHistory)?;
                        let key = (product_id.to_owned(), "FIFTEEN_MINUTE".to_string());
                        let window = indicator_windows.get(&key).ok_or_else(|| {
                        ShadowRunError::Decision(
                            crate::trader_runtime::RuntimeDecisionError::Configuration(format!(
                                "open position {} has no FIFTEEN_MINUTE indicator history for {} on {}",
                                position.id, product_id, position.exchange_type
                            )),
                        )
                    })?;
                        let interval = crate::stream::timeframes::seconds("FIFTEEN_MINUTE")
                            .ok_or_else(|| {
                                ShadowRunError::Decision(
                                    crate::trader_runtime::RuntimeDecisionError::Configuration(
                                        "FIFTEEN_MINUTE is not a registered timeframe".into(),
                                    ),
                                )
                            })?;
                        let boundary = now_ts - now_ts.rem_euclid(interval);
                        // This is shared with the captured-close selector: only rows
                        // whose end is at or before the current timeframe boundary
                        // enter the closed-only indicator window.
                        let mut closed_history =
                            closed_candles_through_boundary(window, "FIFTEEN_MINUTE", boundary)
                                .map_err(|reason| {
                                    ShadowRunError::Decision(
                                        crate::trader_runtime::RuntimeDecisionError::Configuration(
                                            reason,
                                        ),
                                    )
                                })?;
                        if closed_history.len() > 40 {
                            let keep_from = closed_history.len() - 40;
                            closed_history.drain(..keep_from);
                        }
                        let newest_closed = closed_history.last().copied();
                        if window.rejected_starts.iter().any(|start| {
                            start
                                .checked_add(interval)
                                .is_some_and(|closed_at| closed_at <= boundary)
                                && newest_closed.is_none_or(|newest| *start > newest.start)
                        }) {
                            return Err(ShadowRunError::Decision(
                                crate::trader_runtime::RuntimeDecisionError::Configuration(
                                    "newer FIFTEEN_MINUTE indicator candle was rejected".into(),
                                ),
                            ));
                        }
                        if closed_history.len() < required {
                            return Err(ShadowRunError::Decision(
                                crate::trader_runtime::RuntimeDecisionError::Configuration(
                                    format!(
                                        "FIFTEEN_MINUTE RSI-14 requires at least {required} closed input candles, got {}",
                                        closed_history.len()
                                    ),
                                ),
                            ));
                        }
                        use rust_decimal::prelude::ToPrimitive;
                        let candles = closed_history
                            .iter()
                            .map(|candle| {
                                let converted = crate::engine::indicators::Candle {
                                    high: candle.high.to_f64().ok_or("non-finite candle high")?,
                                    low: candle.low.to_f64().ok_or("non-finite candle low")?,
                                    close: candle
                                        .close
                                        .to_f64()
                                        .ok_or("non-finite candle close")?,
                                    volume: candle
                                        .volume
                                        .to_f64()
                                        .ok_or("non-finite candle volume")?,
                                    synthetic: candle.synthetic,
                                    synthetic_count: candle.synthetic_count,
                                    synthetic_total: candle.synthetic_total,
                                };
                                if [
                                    converted.high,
                                    converted.low,
                                    converted.close,
                                    converted.volume,
                                ]
                                .iter()
                                .any(|number| !number.is_finite())
                                {
                                    return Err("non-finite FIFTEEN_MINUTE candle".to_string());
                                }
                                Ok(converted)
                            })
                            .collect::<Result<Vec<_>, _>>()
                            .map_err(|error| {
                                ShadowRunError::Decision(
                                    crate::trader_runtime::RuntimeDecisionError::Configuration(
                                        error,
                                    ),
                                )
                            })?;
                        match build_shadow_indicator_signal_frame(config, &candles, current_price)
                            .map_err(|error| {
                            ShadowRunError::Decision(
                                crate::trader_runtime::RuntimeDecisionError::Configuration(error),
                            )
                        })? {
                            ShadowIndicatorFrameOutcome::Frame(signal) => Some((
                                signal,
                                closed_history.len(),
                                closed_history[closed_history.len() - 2].start,
                            )),
                            ShadowIndicatorFrameOutcome::Unsupported => None,
                            ShadowIndicatorFrameOutcome::NeedsHistory { actual, .. } => {
                                return Err(ShadowRunError::Decision(
                                    crate::trader_runtime::RuntimeDecisionError::Configuration(
                                        format!(
                                            "unexpected short indicator history after validation: {actual}"
                                        ),
                                    ),
                                ));
                            }
                        }
                    }
                    ShadowIndicatorFrameOutcome::Frame(_) => {
                        return Err(ShadowRunError::Decision(
                            crate::trader_runtime::RuntimeDecisionError::Configuration(
                                "empty history cannot produce an indicator frame".into(),
                            ),
                        ));
                    }
                }
            } else {
                None
            }
        } else {
            None
        };
        let mut snapshot = crate::trader_runtime::CapturedDecisionSnapshot {
            account_id,
            bot_id,
            product_id: product_id.to_owned(),
            signal_data: indicator_frame
                .as_ref()
                .and_then(|(signal, _, _)| signal.as_object().cloned())
                .unwrap_or_default(),
            inputs: Default::default(),
            balance: 0.0,
            current_price,
            now_epoch: now_ts as f64,
        };
        let intent = crate::trader_runtime::evaluate_account_bot_product(
            &cycle,
            bot_id,
            product_id,
            &mut snapshot,
        )
        .map_err(ShadowRunError::Decision)?;
        let decision = match intent {
            crate::engine::strategy::intent::TraderIntent::Buy { amount, reason } => {
                serde_json::json!({"action": "buy", "amount": amount, "reason": reason})
            }
            crate::engine::strategy::intent::TraderIntent::Sell { reason } => {
                serde_json::json!({"action": "sell", "reason": reason})
            }
            crate::engine::strategy::intent::TraderIntent::Hold { reason } => {
                serde_json::json!({"action": "hold", "reason": reason})
            }
            crate::engine::strategy::intent::TraderIntent::NoAction { reason } => {
                serde_json::json!({"action": "no_action", "reason": reason})
            }
        };
        records.push(crate::shadow_diff::DecisionRecord {
            day: now_naive.date(),
            account_id,
            bot_id,
            product_id: product_id.to_string(),
            category: crate::shadow_diff::DecisionCategory::Signal,
            timestamp: now_naive,
            payload: serde_json::json!({
                "observation": "open_position",
                "position_id": position.id,
                "direction": position.direction,
                "exchange_type": position.exchange_type,
                "snapshot_source": "captured_closed_candle",
                "indicator_frame": indicator_frame.map(|(signal, candle_count, cutoff_start)| {
                    serde_json::json!({
                        "provenance": "closed_only_python_calculator_last_row_is_in_progress",
                        "history_exchange": position.exchange_type,
                        "history_timeframe": "FIFTEEN_MINUTE",
                        "input_candle_count": candle_count,
                        "last_supplied_candle_treated_as_in_progress": true,
                        "indicator_cutoff_start": cutoff_start,
                        "indicators": signal["indicators"],
                        "base_order_signal": signal["base_order_signal"],
                        "safety_order_signal": signal["safety_order_signal"],
                        "take_profit_signal": signal["take_profit_signal"],
                        "condition_details": signal["condition_details"],
                    })
                }),
                "market_frame": {
                    "exchange": position.exchange_type,
                    "timeframe": frame.timeframe,
                    "start": frame.start,
                    "closed_at": frame.start + minute_seconds,
                    "close": current_price,
                },
                "decision": decision,
            }),
        });
    }
    crate::shadow_diff::journal::append_records(journal_path, &records)
        .map_err(ShadowRunError::Journal)?;
    Ok(records.len())
}

#[cfg(test)]
mod captured_candle_selection_tests {
    use super::select_fresh_closed_candle;
    use crate::stream::candle_history_reader::SeriesWindow;
    use crate::stream::models::ClosedCandle;
    use chrono::{DateTime, Utc};
    use rust_decimal::Decimal;

    fn window_with_candle(start: i64) -> SeriesWindow {
        SeriesWindow {
            candles: vec![ClosedCandle {
                product_id: "BTC-USD".into(),
                timeframe: "ONE_MINUTE".into(),
                start,
                open: Decimal::ONE,
                high: Decimal::ONE,
                low: Decimal::ONE,
                close: Decimal::ONE,
                volume: Decimal::ZERO,
                trade_count: 0,
                synthetic: false,
                synthetic_count: 0,
                synthetic_total: 0,
            }],
            rejected: 0,
            rejected_starts: Vec::new(),
        }
    }

    #[test]
    fn closed_candle_exactly_180_seconds_old_is_accepted() {
        let now = DateTime::<Utc>::from_timestamp(12_000, 0).expect("valid test timestamp");
        let candle = window_with_candle(11_760);
        assert!(select_fresh_closed_candle(&candle, now).is_ok());
    }

    #[test]
    fn closed_candle_more_than_180_seconds_old_is_refused_with_subsecond_precision() {
        let now = DateTime::<Utc>::from_timestamp(12_000, 1_000_000).expect("valid test timestamp");
        let candle = window_with_candle(11_760);
        assert!(select_fresh_closed_candle(&candle, now).is_err());
    }

    #[test]
    fn candle_closed_60_to_119_seconds_ago_is_accepted() {
        let now =
            DateTime::<Utc>::from_timestamp(12_000, 500_000_000).expect("valid test timestamp");
        let candle = window_with_candle(11_880);
        assert!(select_fresh_closed_candle(&candle, now).is_ok());
    }

    #[test]
    fn candle_closed_240_to_299_seconds_ago_is_refused() {
        let now =
            DateTime::<Utc>::from_timestamp(12_000, 500_000_000).expect("valid test timestamp");
        let candle = window_with_candle(11_700);
        assert!(select_fresh_closed_candle(&candle, now).is_err());
    }

    #[test]
    fn candle_closed_exactly_240_seconds_ago_is_refused() {
        let now = DateTime::<Utc>::from_timestamp(12_000, 0).expect("valid test timestamp");
        let candle = window_with_candle(11_700);
        assert!(select_fresh_closed_candle(&candle, now).is_err());
    }

    #[test]
    fn newer_rejected_closed_candle_refuses_older_valid_fallback() {
        let now = DateTime::<Utc>::from_timestamp(12_000, 0).expect("valid test timestamp");
        let mut window = window_with_candle(11_760);
        window.rejected = 1;
        window.rejected_starts.push(11_820);
        assert!(
            select_fresh_closed_candle(&window, now)
                .expect_err("newest invalid close must fail")
                .contains("newer closed ONE_MINUTE candle was rejected")
        );
    }
}

#[cfg(test)]
mod shadow_indicator_frame_tests {
    use super::ShadowIndicatorFrameOutcome;
    use super::build_shadow_indicator_signal_frame;
    use crate::engine::indicators::Candle;
    use serde_json::{Map, Value};

    fn fixture() -> (Map<String, Value>, Vec<Candle>) {
        let oracle: Value = serde_json::from_str(include_str!(
            "../../parity/golden/shadow_indicator_signal.json"
        ))
        .expect("Python oracle fixture parses");
        let source: Value =
            serde_json::from_str(include_str!("../../parity/golden/strategy_helpers.json"))
                .expect("Python candle source fixture parses");
        let config = oracle["config"].as_object().expect("oracle config").clone();
        let candles = source["traditional"][14]["candles_by_timeframe"]["FIFTEEN_MINUTE"]
            .as_array()
            .expect("oracle candle array")
            .iter()
            .map(|value| Candle::from_json(value).expect("valid oracle candle"))
            .collect();
        (config, candles)
    }

    #[test]
    fn rsi_frame_refuses_29_candles_and_accepts_the_30_candle_minimum() {
        let (config, candles) = fixture();
        // The empty probe the production cycle runs must take the NeedsHistory
        // arm (never Frame, never a panic) for a supported config.
        assert!(matches!(
            build_shadow_indicator_signal_frame(&config, &[], 10.0),
            Ok(ShadowIndicatorFrameOutcome::NeedsHistory {
                required: 30,
                actual: 0
            })
        ));
        assert!(matches!(
            build_shadow_indicator_signal_frame(&config, &candles[..29], 10.0),
            Ok(ShadowIndicatorFrameOutcome::NeedsHistory {
                required: 30,
                actual: 29
            })
        ));
        assert!(matches!(
            build_shadow_indicator_signal_frame(&config, &candles[..30], 10.0),
            Ok(ShadowIndicatorFrameOutcome::Frame(_))
        ));
        assert!(matches!(
            build_shadow_indicator_signal_frame(&Map::new(), &candles, 10.0),
            Ok(ShadowIndicatorFrameOutcome::Unsupported)
        ));
    }

    #[test]
    fn closed_only_rsi_golden_uses_the_python_last_row_cutoff() {
        let fixture_value: Value = serde_json::from_str(include_str!(
            "../../parity/golden/shadow_indicator_signal.json"
        ))
        .expect("Python oracle fixture parses");
        let (config, candles) = fixture();
        assert_eq!(
            candles.len(),
            fixture_value["expected"]["input_candle_count"]
        );
        let ShadowIndicatorFrameOutcome::Frame(response) =
            build_shadow_indicator_signal_frame(&config, &candles, 105.0)
                .expect("supported golden config")
        else {
            panic!("supported RSI frame")
        };
        for key in [
            "FIFTEEN_MINUTE_rsi_14",
            "prev_FIFTEEN_MINUTE_rsi_14",
            "FIFTEEN_MINUTE_price",
        ] {
            let actual = response["indicators"][key]
                .as_f64()
                .expect("numeric output");
            let expected = fixture_value["expected"]["indicators"][key]
                .as_f64()
                .expect("numeric oracle");
            assert!(
                (actual - expected).abs() <= 1e-12,
                "{key}: {actual} != {expected}"
            );
        }
        assert_eq!(
            response["take_profit_signal"],
            fixture_value["expected"]["take_profit_signal"]
        );
        assert_eq!(
            response["condition_details"]["take_profit"],
            fixture_value["expected"]["take_profit_details"]
        );
        assert_eq!(
            fixture_value["expected"]["indicator_cutoff_start_index"],
            candles.len() - 2,
            "closed-only mode treats the last supplied closed row as in-progress"
        );
    }

    #[test]
    fn python_golden_generator_reproduces_the_committed_fixture() {
        let status = std::process::Command::new("python3")
            .args(["../parity/golden/gen_shadow_indicator_signal.py", "--check"])
            .status()
            .expect("launch Python oracle generator");
        assert!(status.success(), "Python oracle generator --check failed");
    }
}
