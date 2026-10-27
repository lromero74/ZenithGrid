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

fn select_fresh_closed_candle(
    window: &crate::stream::candle_history_reader::SeriesWindow,
    now: chrono::DateTime<chrono::Utc>,
) -> Result<&crate::stream::models::ClosedCandle, String> {
    let minute_seconds = crate::stream::timeframes::seconds("ONE_MINUTE")
        .expect("ONE_MINUTE is a registered timeframe");
    let now_ts = now.timestamp();
    let current_minute_start = now_ts - now_ts.rem_euclid(minute_seconds);
    let max_age = chrono::Duration::seconds(180);
    let selected = window
        .candles
        .iter()
        .filter(|candle| {
            let closed_at = chrono::DateTime::from_timestamp(candle.start + minute_seconds, 0)
                .expect("validated candle timestamp is representable");
            closed_at.timestamp() <= current_minute_start
                && now.signed_duration_since(closed_at) <= max_age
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

/// One read-only shadow cycle for `account_id`.
///
/// Order is the contract: environment fence, account allowlist, paper-flag
/// proof, and only then state reads. Nothing is connected, read, or written
/// before the guards pass. Each unique scoped open-position pair is evaluated
/// by the canonical runtime core and becomes one `Signal` record appended to
/// `journal_path`; positions without a bot or product are skipped (a
/// `DecisionRecord` names both). For each attributed pair, the newest fresh
/// closed ONE_MINUTE candle supplies the current price; absent or stale frames
/// fail the cycle closed. Signal/indicator inputs remain empty and available
/// balance remains zero, so this is not a live-signal parity sample.
/// Returns the number of records appended.
pub async fn run_shadow_snapshot(
    db: &sqlx::PgPool,
    account_id: i32,
    journal_path: &std::path::Path,
) -> Result<usize, ShadowRunError> {
    require_development().map_err(ShadowRunError::Refused)?;
    validate_account_scope(account_id).map_err(ShadowRunError::Refused)?;
    if !crate::trader_state_loaders::load_paper_flag(db, account_id)
        .await
        .map_err(ShadowRunError::Db)?
    {
        return Err(ShadowRunError::Refused(RunnerRefusal::NotPaperAccount(
            account_id,
        )));
    }
    let positions = crate::trader_state_loaders::load_open_positions(db, account_id)
        .await
        .map_err(ShadowRunError::Db)?;
    let now = chrono::Utc::now();
    let now_ts = now.timestamp();
    let minute_seconds = crate::stream::timeframes::seconds("ONE_MINUTE")
        .expect("ONE_MINUTE is a registered timeframe");
    let now_naive = now.naive_utc();
    let mut records = Vec::new();
    for position in &positions {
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
        // This slice intentionally supplies no live signal/indicator inputs or
        // account balance. It does supply a real closed-candle market mark.
        let mut snapshot = crate::trader_runtime::CapturedDecisionSnapshot {
            account_id,
            bot_id,
            product_id: product_id.to_owned(),
            signal_data: Default::default(),
            inputs: Default::default(),
            balance: 0.0,
            current_price,
            now_epoch: now_ts as f64,
        };
        let intent = crate::trader_runtime::evaluate_account_bot_product(
            db,
            account_id,
            bot_id,
            product_id,
            &mut snapshot,
        )
        .await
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
