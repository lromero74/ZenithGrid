//! Read-only port of the resume-read half of market_stream/candle_history_store.py.
//!
//! Loads the newest persisted closed-candle window per (product, timeframe) from
//! `trading.stream_candle_history`. Market data is account-independent, so the
//! query carries no account filter; it is exchange-scoped (migration 108) and
//! bounded per series by `lookback + 1` (the forming candle). Every statement
//! runs inside a `READ ONLY` transaction, so this module cannot write.
//!
//! Stored rows are untrusted input: each one must pass the same source guard the
//! Python resume path applies, and corrupt, future or absurdly old rows are
//! rejected and counted, never resumed from.

use std::collections::BTreeMap;
use std::str::FromStr;

use rust_decimal::Decimal;
use sqlx::{PgPool, Row};

use super::models::{ClosedCandle, is_valid_product_id};
use super::timeframes::seconds;

/// Venue used when the caller does not name one (Python DEFAULT_HISTORY_EXCHANGE).
pub const DEFAULT_HISTORY_EXCHANGE: &str = "coinbase";

/// Python RESUME_ANCIENT_SLACK_INTERVALS.
pub const RESUME_ANCIENT_SLACK_INTERVALS: i64 = 8;

#[derive(Debug, thiserror::Error)]
pub enum CandleHistoryReadError {
    #[error("history lookback must be a positive integer, got {0}")]
    InvalidLookback(i64),
    #[error("candle history exchange must be a non-empty string")]
    InvalidExchange,
    #[error("candle history resume requires a known timeframe, got {0:?}")]
    UnknownTimeframe(String),
    #[error("candle history read failed: {0}")]
    Database(#[from] sqlx::Error),
}

/// Newest rows kept per series: the lookback plus the forming candle.
/// Python history_window_limit.
pub fn history_window_limit(lookback: i64) -> Result<i64, CandleHistoryReadError> {
    if lookback <= 0 {
        return Err(CandleHistoryReadError::InvalidLookback(lookback));
    }
    Ok(lookback + 1)
}

/// One series' validated window, oldest first, plus rejected row metadata.
#[derive(Debug, Clone, PartialEq)]
pub struct SeriesWindow {
    pub candles: Vec<ClosedCandle>,
    pub rejected: usize,
    /// Starts for structurally decoded rows rejected by validation. Keeping
    /// these lets callers fail closed when the newest closed mark is corrupt.
    pub rejected_starts: Vec<i64>,
}

/// Python _validate_stored_row plus the optional `now` guard of load_history_windows.
/// `Err` carries a reason; the caller counts it as a rejected row.
fn validate_stored(
    candle: &ClosedCandle,
    exchange: &str,
    stored_exchange: &str,
    lookback: i64,
    now_ts: Option<i64>,
) -> Result<(), String> {
    if stored_exchange != exchange {
        return Err(format!(
            "stored candle leaks across exchanges: {stored_exchange:?}"
        ));
    }
    if !is_valid_product_id(&candle.product_id) {
        return Err(format!(
            "stored candle has an invalid product id: {:?}",
            candle.product_id
        ));
    }
    let interval = seconds(&candle.timeframe).ok_or_else(|| {
        format!(
            "stored candle has an unsupported timeframe: {:?}",
            candle.timeframe
        )
    })?;
    if candle.start < 0 || candle.start % interval != 0 {
        return Err(format!(
            "stored candle start is not aligned to {}: {}",
            candle.timeframe, candle.start
        ));
    }
    candle.validate()?;
    if let Some(now) = now_ts {
        let newest_close = (now / interval) * interval;
        if candle.start > newest_close + interval {
            return Err(format!(
                "stored candle starts in the future: {}",
                candle.start
            ));
        }
        let ancient_floor = now - (2 * lookback + RESUME_ANCIENT_SLACK_INTERVALS) * interval;
        if candle.start < ancient_floor {
            return Err(format!("stored candle is absurdly old: {}", candle.start));
        }
    }
    Ok(())
}

/// Newest stored window per series, oldest first. Missing series map to an empty window.
///
/// `lookbacks` maps (product_id, timeframe) to its requirement. `now_ts` (unix seconds)
/// enables the future/ancient guard; `None` keeps only the structural guard.
pub async fn load_history_windows(
    db: &PgPool,
    lookbacks: &BTreeMap<(String, String), i64>,
    exchange: &str,
    now_ts: Option<i64>,
) -> Result<BTreeMap<(String, String), SeriesWindow>, CandleHistoryReadError> {
    if exchange.is_empty() {
        return Err(CandleHistoryReadError::InvalidExchange);
    }
    // Validate every requirement before touching the database.
    let mut plan = Vec::with_capacity(lookbacks.len());
    for ((product_id, timeframe), lookback) in lookbacks {
        let limit = history_window_limit(*lookback)?;
        if seconds(timeframe).is_none() {
            return Err(CandleHistoryReadError::UnknownTimeframe(timeframe.clone()));
        }
        plan.push((product_id, timeframe, limit));
    }

    let mut tx = db.begin().await?;
    sqlx::query("SET TRANSACTION READ ONLY")
        .execute(&mut *tx)
        .await?;

    let mut windows = BTreeMap::new();
    for (product_id, timeframe, limit) in plan {
        // Newest first so LIMIT bounds the scan; served by the primary key.
        let rows = sqlx::query(
            "SELECT exchange, product_id, timeframe, start, \
                    open::text AS open, high::text AS high, low::text AS low, \
                    close::text AS close, volume::text AS volume, trade_count, \
                    is_synthetic, synthetic_count, synthetic_total \
             FROM trading.stream_candle_history \
             WHERE exchange = $1 AND product_id = $2 AND timeframe = $3 \
             ORDER BY start DESC LIMIT $4",
        )
        .bind(exchange)
        .bind(product_id)
        .bind(timeframe)
        .bind(limit)
        .fetch_all(&mut *tx)
        .await?;

        let mut candles = Vec::with_capacity(rows.len());
        let mut rejected = 0usize;
        let mut rejected_starts = Vec::new();
        for row in &rows {
            let stored_exchange: String = row.try_get("exchange")?;
            let candle = ClosedCandle {
                product_id: row.try_get("product_id")?,
                timeframe: row.try_get("timeframe")?,
                start: row.try_get("start")?,
                open: decimal(row, "open")?,
                high: decimal(row, "high")?,
                low: decimal(row, "low")?,
                close: decimal(row, "close")?,
                volume: decimal(row, "volume")?,
                trade_count: row.try_get::<i32, _>("trade_count")? as i64,
                synthetic: row.try_get("is_synthetic")?,
                synthetic_count: row
                    .try_get::<Option<i32>, _>("synthetic_count")?
                    .unwrap_or(0) as i64,
                synthetic_total: row
                    .try_get::<Option<i32>, _>("synthetic_total")?
                    .unwrap_or(0) as i64,
            };
            // Python passes the window limit (lookback + 1) to the ancient floor.
            match validate_stored(&candle, exchange, &stored_exchange, limit, now_ts) {
                Ok(()) => candles.push(candle),
                Err(_) => {
                    rejected += 1;
                    rejected_starts.push(candle.start);
                }
            }
        }
        candles.reverse();
        windows.insert(
            (product_id.clone(), timeframe.clone()),
            SeriesWindow {
                candles,
                rejected,
                rejected_starts,
            },
        );
    }
    tx.commit().await?;
    Ok(windows)
}

fn decimal(row: &sqlx::postgres::PgRow, column: &str) -> Result<Decimal, sqlx::Error> {
    let text: String = row.try_get(column)?;
    Decimal::from_str(&text).map_err(|e| sqlx::Error::Decode(Box::new(e)))
}
