//! Port of market_stream/checkpoint.py: compact Valkey checkpoints for closed
//! candles (newest-close checkpoint + bounded per-series history list).
//!
//! The history merge runs the exact Lua that Python runs (`save_history.lua`,
//! drift-guarded against `_SAVE_HISTORY_LUA` by parity/test_golden_fixtures.py),
//! so both writers leave byte-identical state. The key namespace is
//! configurable so a shadow Rust stream can write beside Python without
//! touching the keys the trader restores from.

use std::collections::{BTreeMap, HashMap};
use std::time::Duration;

use redis::aio::ConnectionLike;
use serde_json::Value;

use super::models::{ClosedCandle, contiguous_candle_suffix, is_valid_product_id};
use super::pydecimal::parse_py_decimal;
use super::timeframes::seconds;

pub const SAVE_HISTORY_LUA: &str = include_str!("save_history.lua");
const BATCH_SIZE: usize = 250;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Namespace {
    pub checkpoint: String,
    pub history: String,
}

impl Namespace {
    /// The keys the Python stream writes and the trader restores from.
    pub fn python() -> Self {
        Self {
            checkpoint: "zenith:market-stream:candle".into(),
            history: "zenith:market-stream:candle-history".into(),
        }
    }

    /// A side-by-side namespace for shadow runs (compared, never restored from).
    pub fn shadow() -> Self {
        Self {
            checkpoint: "zenith:market-stream-rs:candle".into(),
            history: "zenith:market-stream-rs:candle-history".into(),
        }
    }
}

#[derive(Debug, thiserror::Error)]
pub enum CheckpointError {
    /// Invalid input; nothing was written.
    #[error("{0}")]
    Invalid(String),
    /// A stored checkpoint is malformed or has an unsupported version.
    #[error("invalid candle checkpoint for {product_id} {timeframe}: {reason}")]
    Corrupt {
        product_id: String,
        timeframe: String,
        reason: String,
    },
    /// A batch failed after zero or more prior batches completed.
    #[error("checkpoint pipeline failed with {failed_count} candles remaining")]
    Batch {
        failed_count: usize,
        #[source]
        source: Option<redis::RedisError>,
    },
    #[error(transparent)]
    Redis(#[from] redis::RedisError),
}

fn invalid(msg: &str) -> CheckpointError {
    CheckpointError::Invalid(msg.into())
}

/// checkpoint._encode_candle with its alignment checks.
pub fn encode_candle(candle: &ClosedCandle) -> Result<String, CheckpointError> {
    let interval =
        seconds(&candle.timeframe).ok_or_else(|| invalid("checkpoint timeframe is unsupported"))?;
    if candle.start < 0 || candle.start % interval != 0 {
        return Err(invalid("checkpoint candle start is not timeframe-aligned"));
    }
    Ok(candle.encode())
}

fn strict_int(v: &Value) -> Option<i64> {
    // Python isinstance(x, int) and not bool: JSON floats ("4.0") are rejected.
    match v {
        Value::Number(n) if !n.is_f64() => n.as_i64(),
        _ => None,
    }
}

/// checkpoint._decode_candle: v1/v2 payloads, fail-closed on anything else.
pub fn decode_candle(
    product_id: &str,
    timeframe: &str,
    raw: &str,
) -> Result<ClosedCandle, CheckpointError> {
    decode_inner(product_id, timeframe, raw).map_err(|reason| CheckpointError::Corrupt {
        product_id: product_id.into(),
        timeframe: timeframe.into(),
        reason,
    })
}

fn decode_inner(product_id: &str, timeframe: &str, raw: &str) -> Result<ClosedCandle, String> {
    let payload: Value = serde_json::from_str(raw).map_err(|e| e.to_string())?;
    let obj = payload.as_object();
    let version = obj.and_then(|o| o.get("v")).and_then(strict_int);
    let version = match version {
        Some(v @ (1 | 2)) => v,
        _ => return Err("unsupported checkpoint version".into()),
    };
    let obj = obj.expect("versioned payload is an object");
    let field = |k: &str| obj.get(k).ok_or_else(|| format!("missing {k}"));
    let start = strict_int(field("s")?).ok_or("checkpoint start must be an integer")?;
    let trade_count_raw = field("n")?;
    let interval = seconds(timeframe).ok_or("checkpoint timeframe is unsupported")?;
    if start < 0 || start % interval != 0 {
        return Err("checkpoint start is not timeframe-aligned".into());
    }
    let trade_count =
        strict_int(trade_count_raw).ok_or("checkpoint trade count must be an integer")?;
    let mut prices = [rust_decimal::Decimal::ZERO; 5];
    for (slot, k) in prices.iter_mut().zip(["o", "h", "l", "c", "q"]) {
        let v = field(k)?;
        if !v.is_string() {
            return Err("checkpoint Decimal fields must be strings".into());
        }
        *slot = parse_py_decimal(v)?;
    }
    let (mut synthetic, mut synthetic_count, mut synthetic_total) = (false, 0, 0);
    if version == 2 {
        synthetic = field("x")?
            .as_bool()
            .ok_or("checkpoint synthetic flag must be boolean")?;
        let counts = [field("xn")?, field("xt")?].map(strict_int);
        match counts {
            [Some(c), Some(t)] if c >= 0 && t >= 0 => (synthetic_count, synthetic_total) = (c, t),
            _ => return Err("checkpoint synthetic counts must be non-negative integers".into()),
        }
    }
    let [open, high, low, close, volume] = prices;
    let candle = ClosedCandle {
        product_id: product_id.into(),
        timeframe: timeframe.into(),
        start,
        open,
        high,
        low,
        close,
        volume,
        trade_count,
        synthetic,
        synthetic_count,
        synthetic_total,
    };
    candle.validate()?;
    Ok(candle)
}

pub type Series = (String, String);

/// Per-series outcome of an isolated checkpoint flush.
///
/// Unlike [`CandleCheckpointStore::save_checkpoints`], which fail-fasts the
/// whole batch on one bad series, the isolated flush persists every valid
/// series and reports the failures per series, so the caller retries only
/// what actually failed instead of re-dirtying the tick.
#[derive(Debug, Default)]
pub struct CheckpointFlushSummary {
    /// Series whose checkpoint + history were persisted, in input order.
    pub written: Vec<Series>,
    /// Series that were NOT persisted, with the reason, in input order.
    pub failed: Vec<(Series, String)>,
}

pub struct CandleCheckpointStore<C> {
    conn: C,
    ttl_seconds: i64,
    ns: Namespace,
    capacities: HashMap<Series, usize>,
}

impl<C: ConnectionLike + Send> CandleCheckpointStore<C> {
    pub fn new(conn: C, ttl_seconds: i64, ns: Namespace) -> Result<Self, CheckpointError> {
        if ttl_seconds <= 0 {
            return Err(invalid("checkpoint ttl_seconds must be positive"));
        }
        Ok(Self {
            conn,
            ttl_seconds,
            ns,
            capacities: HashMap::new(),
        })
    }

    fn key(prefix: &str, product_id: &str, timeframe: &str) -> Result<String, CheckpointError> {
        if !is_valid_product_id(product_id) {
            return Err(invalid("checkpoint product_id is invalid"));
        }
        if seconds(timeframe).is_none() {
            return Err(invalid("checkpoint timeframe is unsupported"));
        }
        Ok(format!("{prefix}:{product_id}:{timeframe}"))
    }

    pub fn checkpoint_key(
        &self,
        product_id: &str,
        timeframe: &str,
    ) -> Result<String, CheckpointError> {
        Self::key(&self.ns.checkpoint, product_id, timeframe)
    }

    pub fn history_key(
        &self,
        product_id: &str,
        timeframe: &str,
    ) -> Result<String, CheckpointError> {
        Self::key(&self.ns.history, product_id, timeframe)
    }

    /// Replaces every registered capacity; all-or-nothing.
    pub fn set_history_capacities(
        &mut self,
        capacities: &[(Series, usize)],
    ) -> Result<(), CheckpointError> {
        let mut validated = HashMap::new();
        for ((product_id, timeframe), capacity) in capacities {
            if !is_valid_product_id(product_id) || seconds(timeframe).is_none() {
                return Err(invalid(
                    "history capacity requires a valid product and supported timeframe",
                ));
            }
            if *capacity == 0 {
                return Err(invalid("history capacity must be a positive integer"));
            }
            validated.insert((product_id.clone(), timeframe.clone()), *capacity);
        }
        self.capacities = validated;
        Ok(())
    }

    pub fn history_capacities(&self) -> &HashMap<Series, usize> {
        &self.capacities
    }

    /// Build one series' write command: validate and encode first (the
    /// caller decides what to do with a poisoned series).
    fn checkpoint_command(
        &self,
        candle: &ClosedCandle,
        history: Option<&Vec<ClosedCandle>>,
    ) -> Result<redis::Cmd, CheckpointError> {
        let interval = seconds(&candle.timeframe)
            .ok_or_else(|| invalid("checkpoint timeframe is unsupported"))?;
        let payload = encode_candle(candle)?;
        let series = (candle.product_id.clone(), candle.timeframe.clone());
        let capacity = self.capacities.get(&series).copied();
        let history = history.map(Vec::as_slice).unwrap_or(&[]);
        if !history.is_empty() && capacity.is_none_or(|c| history.len() > c) {
            return Err(invalid("checkpoint history exceeds registered capacity"));
        }
        if history
            .iter()
            .any(|h| h.product_id != series.0 || h.timeframe != series.1 || h.start > candle.start)
        {
            return Err(invalid(
                "checkpoint history does not match its latest candle",
            ));
        }
        let encoded_history = history
            .iter()
            .map(encode_candle)
            .collect::<Result<Vec<_>, _>>()?;
        let key = self.checkpoint_key(&candle.product_id, &candle.timeframe)?;
        let ttl = self.ttl_seconds.max(interval * 2);
        let mut cmd;
        match capacity {
            None => {
                cmd = redis::cmd("SET");
                cmd.arg(key).arg(payload).arg("EX").arg(ttl);
            }
            Some(cap) => {
                let history_key = self.history_key(&candle.product_id, &candle.timeframe)?;
                cmd = redis::cmd("EVAL");
                cmd.arg(SAVE_HISTORY_LUA)
                    .arg(2)
                    .arg(key)
                    .arg(history_key)
                    .arg(cap)
                    .arg(ttl)
                    .arg(payload)
                    .arg(encoded_history);
            }
        }
        Ok(cmd)
    }

    /// save_checkpoints: validate and encode everything first (nothing is
    /// written on invalid input), then pipeline in batches of 250.
    pub async fn save_checkpoints(
        &mut self,
        candles: &[ClosedCandle],
        histories: &HashMap<Series, Vec<ClosedCandle>>,
        timeout: Option<Duration>,
    ) -> Result<(), CheckpointError> {
        if timeout.is_some_and(|t| t.is_zero()) {
            return Err(invalid("checkpoint timeout_seconds must be positive"));
        }
        let deadline = timeout.map(|t| tokio::time::Instant::now() + t);
        let mut cmds = Vec::with_capacity(candles.len());
        for candle in candles {
            let series = (candle.product_id.clone(), candle.timeframe.clone());
            cmds.push(self.checkpoint_command(candle, histories.get(&series))?);
        }
        for (i, batch) in cmds.chunks(BATCH_SIZE).enumerate() {
            let failed_count = cmds.len() - i * BATCH_SIZE;
            let mut pipe = redis::pipe();
            for cmd in batch {
                pipe.add_command(cmd.clone()).ignore();
            }
            let op = pipe.query_async::<()>(&mut self.conn);
            let result = match deadline {
                None => op.await,
                Some(d) => {
                    if tokio::time::Instant::now() >= d {
                        return Err(CheckpointError::Batch {
                            failed_count,
                            source: None,
                        });
                    }
                    match tokio::time::timeout_at(d, op).await {
                        Ok(r) => r,
                        Err(_) => {
                            return Err(CheckpointError::Batch {
                                failed_count,
                                source: None,
                            });
                        }
                    }
                }
            };
            result.map_err(|e| CheckpointError::Batch {
                failed_count,
                source: Some(e),
            })?;
        }
        Ok(())
    }

    /// save_checkpoints_isolated: per-series fault isolation for the flush path.
    ///
    /// Each series is validated independently; the valid ones are still
    /// pipelined in batches of 250 under one shared deadline. A poisoned
    /// series (unregistered capacity, over-capacity or mismatched history,
    /// encode error) fails alone while healthy series persist, and a batch or
    /// timeout failure marks only that batch plus the unattempted remainder
    /// as failed. Never returns `Err`: every outcome lands in the summary.
    pub async fn save_checkpoints_isolated(
        &mut self,
        candles: &[ClosedCandle],
        histories: &HashMap<Series, Vec<ClosedCandle>>,
        timeout: Option<Duration>,
    ) -> CheckpointFlushSummary {
        let mut summary = CheckpointFlushSummary::default();
        if timeout.is_some_and(|t| t.is_zero()) {
            for candle in candles {
                summary.failed.push((
                    (candle.product_id.clone(), candle.timeframe.clone()),
                    "checkpoint timeout_seconds must be positive".to_string(),
                ));
            }
            return summary;
        }
        let deadline = timeout.map(|t| tokio::time::Instant::now() + t);
        // Per-series validation: one command per valid series, poisoned
        // series recorded without touching the rest.
        let mut pending: Vec<(Series, redis::Cmd)> = Vec::with_capacity(candles.len());
        for candle in candles {
            let series = (candle.product_id.clone(), candle.timeframe.clone());
            match self.checkpoint_command(candle, histories.get(&series)) {
                Ok(cmd) => pending.push((series, cmd)),
                Err(e) => summary.failed.push((series, e.to_string())),
            }
        }
        // Pipeline the valid series in batches under the shared deadline.
        for (i, batch) in pending.chunks(BATCH_SIZE).enumerate() {
            if deadline.is_some_and(|d| tokio::time::Instant::now() >= d) {
                for (series, _) in batch {
                    summary.failed.push((
                        series.clone(),
                        "checkpoint flush deadline exceeded".to_string(),
                    ));
                }
                for chunk in pending.chunks(BATCH_SIZE).skip(i + 1) {
                    for (series, _) in chunk {
                        summary.failed.push((
                            series.clone(),
                            "checkpoint flush deadline exceeded".to_string(),
                        ));
                    }
                }
                return summary;
            }
            let mut pipe = redis::pipe();
            for (_, cmd) in batch {
                pipe.add_command(cmd.clone()).ignore();
            }
            let op = pipe.query_async::<()>(&mut self.conn);
            let result = match deadline {
                None => op.await,
                Some(d) => match tokio::time::timeout_at(d, op).await {
                    Ok(r) => r,
                    Err(_) => {
                        for (series, _) in batch {
                            summary.failed.push((
                                series.clone(),
                                "checkpoint flush deadline exceeded".to_string(),
                            ));
                        }
                        for chunk in pending.chunks(BATCH_SIZE).skip(i + 1) {
                            for (series, _) in chunk {
                                summary.failed.push((
                                    series.clone(),
                                    "checkpoint batch skipped after timeout".to_string(),
                                ));
                            }
                        }
                        return summary;
                    }
                },
            };
            match result {
                Ok(()) => {
                    for (series, _) in batch {
                        summary.written.push(series.clone());
                    }
                }
                Err(e) => {
                    let reason = format!("checkpoint pipeline failed: {e}");
                    for (series, _) in batch {
                        summary.failed.push((series.clone(), reason.clone()));
                    }
                    for chunk in pending.chunks(BATCH_SIZE).skip(i + 1) {
                        for (series, _) in chunk {
                            summary.failed.push((
                                series.clone(),
                                "checkpoint batch skipped after earlier batch failure".to_string(),
                            ));
                        }
                    }
                    return summary;
                }
            }
        }
        summary
    }

    pub async fn load_checkpoint(
        &mut self,
        product_id: &str,
        timeframe: &str,
    ) -> Result<Option<ClosedCandle>, CheckpointError> {
        let key = self.checkpoint_key(product_id, timeframe)?;
        let raw: Option<String> = redis::cmd("GET")
            .arg(key)
            .query_async(&mut self.conn)
            .await?;
        raw.map(|r| decode_candle(product_id, timeframe, &r))
            .transpose()
    }

    /// load_history: any malformed entry discards the whole list; duplicate
    /// starts keep the last occurrence; only the longest contiguous aligned
    /// suffix of the newest `capacity` entries is returned.
    pub async fn load_history(
        &mut self,
        product_id: &str,
        timeframe: &str,
        capacity: usize,
    ) -> Result<Vec<ClosedCandle>, CheckpointError> {
        if capacity == 0 {
            return Err(invalid("history capacity must be a positive integer"));
        }
        let key = self.history_key(product_id, timeframe)?;
        let entries: Vec<String> = redis::cmd("LRANGE")
            .arg(key)
            .arg(0)
            .arg(-1)
            .query_async(&mut self.conn)
            .await?;
        let mut by_start = BTreeMap::new();
        for raw in &entries {
            match decode_candle(product_id, timeframe, raw) {
                Ok(c) => {
                    by_start.insert(c.start, c);
                }
                Err(_) => return Ok(Vec::new()),
            }
        }
        let ordered: Vec<ClosedCandle> = by_start.into_values().collect();
        let newest = &ordered[ordered.len().saturating_sub(capacity)..];
        Ok(contiguous_candle_suffix(newest).to_vec())
    }
}
