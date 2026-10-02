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
pub const SAVE_INCREMENTAL_LUA: &str = include_str!("save_incremental.lua");
/// The incremental script's answer for "not provably incremental": the
/// caller must heal that series with one legacy full-send. Never a real
/// total (the merge always persists at least the incoming candle).
pub const INCREMENTAL_FALLBACK: i64 = -1;
const BATCH_SIZE: usize = 250;

/// Which wire shape a flush uses for a series that carries history.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum FlushMode {
    /// Live path: one latest-only EVAL per series (hundreds of bytes, not
    /// hundreds of kilobytes). The script verifies the stored window
    /// server-side and answers [`INCREMENTAL_FALLBACK`] for anything not
    /// provably incremental, in which case the save heals that series with
    /// one legacy full-send in the same call.
    Incremental,
    /// Repair/resume/backfill only: the legacy full-window EVAL (or a plain
    /// SET when no history capacity is registered), byte-identical to what
    /// Python writes.
    Full,
}

const FNV_BASIS_1: u32 = 0x811C_9DC5;
const FNV_BASIS_2: u32 = 0x1F2B_E47C; // FNV_BASIS_1 ^ 0x9E37_79B9.
const FNV_PRIME: u32 = 0x0100_0193;

fn fnv1a32(mut hash: u32, bytes: &[u8]) -> u32 {
    for byte in bytes {
        hash = (hash ^ u32::from(*byte)).wrapping_mul(FNV_PRIME);
    }
    hash
}

/// Dual length-framed FNV-1a over already-encoded candles, the exact twin of
/// the `save_incremental.lua` prefix check: `<byte-len>:<bytes>` per entry,
/// two bases, lowercase hex. Framing keeps `["ab", "c"]` distinct from
/// `["a", "bc"]`; the script falls back on anything but an exact match, so a
/// (2^-64) collision only costs one full-send, never a divergence.
fn history_hash(entries: &[String]) -> String {
    let (mut first, mut second) = (FNV_BASIS_1, FNV_BASIS_2);
    for raw in entries {
        let frame = format!("{}:", raw.len());
        first = fnv1a32(first, frame.as_bytes());
        first = fnv1a32(first, raw.as_bytes());
        second = fnv1a32(second, frame.as_bytes());
        second = fnv1a32(second, raw.as_bytes());
    }
    format!("{first:08x}{second:08x}")
}

/// Full-window EVAL argv: `EVAL script 2 key history_key cap ttl
/// payload history...` — 8 fixed args plus one per history candle.
fn full_command_args(
    key: String,
    history_key: String,
    capacity: usize,
    ttl: i64,
    payload: String,
    history: Vec<String>,
) -> Vec<String> {
    let mut args = Vec::with_capacity(8 + history.len());
    args.push("EVAL".to_string());
    args.push(SAVE_HISTORY_LUA.to_string());
    args.push("2".to_string());
    args.push(key);
    args.push(history_key);
    args.push(capacity.to_string());
    args.push(ttl.to_string());
    args.push(payload);
    args.extend(history);
    args
}

/// Latest-only EVAL argv: `EVAL script 2 key history_key cap ttl payload
/// interval history_len full_hash prefix_hash` — always 12 args no matter
/// how long the stored window is.
struct IncrementalCommand {
    key: String,
    history_key: String,
    capacity: usize,
    ttl: i64,
    payload: String,
    interval: i64,
    history_len: usize,
    full_hash: String,
    prefix_hash: String,
}

impl IncrementalCommand {
    fn argv(self) -> Vec<String> {
        vec![
            "EVAL".to_string(),
            SAVE_INCREMENTAL_LUA.to_string(),
            "2".to_string(),
            self.key,
            self.history_key,
            self.capacity.to_string(),
            self.ttl.to_string(),
            self.payload,
            self.interval.to_string(),
            self.history_len.to_string(),
            self.full_hash,
            self.prefix_hash,
        ]
    }
}

fn eval_command(args: Vec<String>) -> redis::Cmd {
    let mut cmd = redis::cmd(&args[0]);
    for arg in &args[1..] {
        cmd.arg(arg);
    }
    cmd
}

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
    /// Series applied via the single-candle incremental EVAL.
    pub incremental: usize,
    /// Series sent as a full-send under incremental mode: client-side diverts
    /// plus server-side declines healed by one legacy full-send each.
    pub fallback: usize,
    /// Every checkpoint EVAL issued (incremental + full; plain SETs excluded).
    pub evals: usize,
    /// Packed RESP wire bytes of those EVALs.
    pub eval_bytes: u64,
    /// Per-EVAL client-observed microseconds, batch-attributed (whole-batch
    /// usec / batch size); feeds the health p95 ring.
    pub eval_usecs: Vec<u64>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum SeriesWriteKind {
    Incremental,
    Full,
    /// Incremental mode, but the caller's window failed the client-side
    /// gates (unregistered capacity, empty history, or a latest that does
    /// not close the window): the legacy shape, counted as a fallback.
    Diverted,
    Set,
}

struct SeriesWrite {
    cmd: redis::Cmd,
    kind: SeriesWriteKind,
    /// Packed RESP wire bytes of `cmd`: what crosses to Valkey.
    bytes: u64,
}

fn packed_bytes(cmd: &redis::Cmd) -> u64 {
    cmd.get_packed_command().len() as u64
}

struct PendingWrite {
    series: Series,
    candle: ClosedCandle,
    write: SeriesWrite,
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

    /// Build one series' write: validate and encode first (the caller
    /// decides what to do with a poisoned series). In [`FlushMode::Full`]
    /// this is exactly the legacy shape. In [`FlushMode::Incremental`] it is
    /// the latest-only EVAL whenever the caller's window already proves the
    /// merge is a tail replace or a clean append, else the legacy shape (the
    /// caller counts that divert as a fallback).
    fn checkpoint_command(
        &self,
        candle: &ClosedCandle,
        history: Option<&Vec<ClosedCandle>>,
        mode: FlushMode,
    ) -> Result<SeriesWrite, CheckpointError> {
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
        // The latest must close the caller's window: otherwise the script
        // could accept against a window the payload does not belong to (a
        // gapped local history would read as a clean append of the wrong
        // candle). Anything else diverts to the legacy shape.
        let incremental = mode == FlushMode::Incremental
            && !encoded_history.is_empty()
            && history.last().is_some_and(|h| h.start == candle.start);
        if let Some(cap) = capacity.filter(|_| incremental) {
            let history_key = self.history_key(&candle.product_id, &candle.timeframe)?;
            let hlen = encoded_history.len();
            let cmd = eval_command(
                IncrementalCommand {
                    key,
                    history_key,
                    capacity: cap,
                    ttl,
                    payload,
                    interval,
                    history_len: hlen,
                    full_hash: history_hash(&encoded_history),
                    prefix_hash: history_hash(&encoded_history[..hlen - 1]),
                }
                .argv(),
            );
            return Ok(SeriesWrite {
                bytes: packed_bytes(&cmd),
                cmd,
                kind: SeriesWriteKind::Incremental,
            });
        }
        let mut cmd;
        let mut kind = match mode {
            FlushMode::Full => SeriesWriteKind::Full,
            FlushMode::Incremental => SeriesWriteKind::Diverted,
        };
        match capacity {
            None => {
                cmd = redis::cmd("SET");
                cmd.arg(key).arg(payload).arg("EX").arg(ttl);
                kind = SeriesWriteKind::Set;
            }
            Some(cap) => {
                let history_key = self.history_key(&candle.product_id, &candle.timeframe)?;
                cmd = eval_command(full_command_args(
                    key,
                    history_key,
                    cap,
                    ttl,
                    payload,
                    encoded_history,
                ));
            }
        }
        Ok(SeriesWrite {
            bytes: packed_bytes(&cmd),
            cmd,
            kind,
        })
    }

    /// Issue one pipeline batch. With `values` the per-command EVAL replies
    /// come back (the incremental phase needs the fallback sentinel); without
    /// it replies are discarded. Returns the replies with the batch's
    /// client-observed microseconds. `Err(None)` is a deadline/timeout,
    /// `Err(Some(e))` a server error.
    async fn issue_batch(
        &mut self,
        cmds: &[redis::Cmd],
        values: bool,
        deadline: Option<tokio::time::Instant>,
    ) -> Result<(Vec<i64>, u64), Option<redis::RedisError>> {
        let mut pipe = redis::pipe();
        for cmd in cmds {
            if values {
                pipe.add_command(cmd.clone());
            } else {
                pipe.add_command(cmd.clone()).ignore();
            }
        }
        let start = tokio::time::Instant::now();
        let op = async {
            if values {
                pipe.query_async::<Vec<i64>>(&mut self.conn).await
            } else {
                pipe.query_async::<()>(&mut self.conn)
                    .await
                    .map(|()| Vec::new())
            }
        };
        let replies = match deadline {
            None => op.await.map_err(Some),
            Some(d) => {
                if tokio::time::Instant::now() >= d {
                    return Err(None);
                }
                tokio::time::timeout_at(d, op)
                    .await
                    .map_err(|_| None)?
                    .map_err(Some)
            }
        };
        let usec = u64::try_from(start.elapsed().as_micros()).unwrap_or(u64::MAX);
        replies.map(|replies| (replies, usec))
    }

    /// Rebuild one series' legacy full-send after the incremental EVAL
    /// declined it. Same inputs passed validation moments ago, so this only
    /// fails if the store was reconfigured mid-flush (impossible through
    /// `&mut self`); the error still surfaces instead of panicking.
    fn fallback_command(
        &self,
        candle: &ClosedCandle,
        histories: &HashMap<Series, Vec<ClosedCandle>>,
    ) -> Result<SeriesWrite, CheckpointError> {
        let series = (candle.product_id.clone(), candle.timeframe.clone());
        self.checkpoint_command(candle, histories.get(&series), FlushMode::Full)
    }

    /// save_checkpoints: validate and encode everything first (nothing is
    /// written on invalid input), then pipeline in batches of 250. In
    /// [`FlushMode::Incremental`] each series first tries one latest-only
    /// EVAL; whatever the script declines is healed by one legacy full-send
    /// in the same call, so the end state always matches a full-send flush.
    /// Telemetry for this path is only available through
    /// [`CandleCheckpointStore::save_checkpoints_isolated`].
    pub async fn save_checkpoints(
        &mut self,
        candles: &[ClosedCandle],
        histories: &HashMap<Series, Vec<ClosedCandle>>,
        timeout: Option<Duration>,
        mode: FlushMode,
    ) -> Result<(), CheckpointError> {
        if timeout.is_some_and(|t| t.is_zero()) {
            return Err(invalid("checkpoint timeout_seconds must be positive"));
        }
        let deadline = timeout.map(|t| tokio::time::Instant::now() + t);
        let mut pending: Vec<PendingWrite> = Vec::with_capacity(candles.len());
        for candle in candles {
            let series = (candle.product_id.clone(), candle.timeframe.clone());
            let write = self.checkpoint_command(candle, histories.get(&series), mode)?;
            pending.push(PendingWrite {
                series,
                candle: candle.clone(),
                write,
            });
        }
        let mut done = 0usize;
        // Direct writes: legacy full-sends and plain SETs, replies discarded.
        let direct: Vec<usize> = pending
            .iter()
            .enumerate()
            .filter(|(_, p)| p.write.kind != SeriesWriteKind::Incremental)
            .map(|(i, _)| i)
            .collect();
        for batch in direct.chunks(BATCH_SIZE) {
            let failed_count = pending.len() - done;
            let cmds: Vec<redis::Cmd> = batch
                .iter()
                .map(|&i| pending[i].write.cmd.clone())
                .collect();
            self.issue_batch(&cmds, false, deadline)
                .await
                .map_err(|source| CheckpointError::Batch {
                    failed_count,
                    source,
                })?;
            done += batch.len();
        }
        // Incremental writes: one latest-only EVAL per series, replies kept.
        let incremental: Vec<usize> = pending
            .iter()
            .enumerate()
            .filter(|(_, p)| p.write.kind == SeriesWriteKind::Incremental)
            .map(|(i, _)| i)
            .collect();
        let mut declined: Vec<usize> = Vec::new();
        for batch in incremental.chunks(BATCH_SIZE) {
            let failed_count = pending.len() - done;
            let cmds: Vec<redis::Cmd> = batch
                .iter()
                .map(|&i| pending[i].write.cmd.clone())
                .collect();
            let (replies, _) = self
                .issue_batch(&cmds, true, deadline)
                .await
                .map_err(|source| CheckpointError::Batch {
                    failed_count,
                    source,
                })?;
            for (&i, reply) in batch.iter().zip(replies.iter()) {
                if *reply == INCREMENTAL_FALLBACK {
                    declined.push(i);
                }
            }
            done += batch.len();
        }
        // Heal whatever the script declined with one legacy full-send each.
        for batch in declined.chunks(BATCH_SIZE) {
            let failed_count = pending.len() - done;
            let mut cmds = Vec::with_capacity(batch.len());
            for &i in batch {
                // Same inputs passed validation above; surfaces if not.
                let write = self.fallback_command(&pending[i].candle, histories)?;
                cmds.push(write.cmd);
            }
            self.issue_batch(&cmds, false, deadline)
                .await
                .map_err(|source| CheckpointError::Batch {
                    failed_count,
                    source,
                })?;
            done += batch.len();
        }
        Ok(())
    }

    /// Record one issued checkpoint EVAL for the health telemetry: decision
    /// counters live with the phase that issued it (see below); plain SETs
    /// carry no EVAL and are skipped.
    fn record_eval(
        summary: &mut CheckpointFlushSummary,
        kind: SeriesWriteKind,
        bytes: u64,
        batch_usec: u64,
        batch_len: usize,
    ) {
        if kind == SeriesWriteKind::Set {
            return;
        }
        summary.evals += 1;
        summary.eval_bytes += bytes;
        summary
            .eval_usecs
            .push(batch_usec / batch_len.max(1) as u64);
    }

    /// save_checkpoints_isolated: per-series fault isolation for the flush path.
    ///
    /// Each series is validated independently; the valid ones are still
    /// pipelined in batches of 250 under one shared deadline. A poisoned
    /// series (unregistered capacity, over-capacity or mismatched history,
    /// encode error) fails alone while healthy series persist, and a batch or
    /// timeout failure marks only that batch plus the unattempted remainder
    /// as failed. In [`FlushMode::Incremental`] each series first tries one
    /// latest-only EVAL and whatever the script declines is healed by one
    /// legacy full-send in the same call. Never returns `Err`: every outcome
    /// lands in the summary.
    pub async fn save_checkpoints_isolated(
        &mut self,
        candles: &[ClosedCandle],
        histories: &HashMap<Series, Vec<ClosedCandle>>,
        timeout: Option<Duration>,
        mode: FlushMode,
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
        let mut pending: Vec<PendingWrite> = Vec::with_capacity(candles.len());
        for candle in candles {
            let series = (candle.product_id.clone(), candle.timeframe.clone());
            match self.checkpoint_command(candle, histories.get(&series), mode) {
                Ok(write) => pending.push(PendingWrite {
                    series,
                    candle: candle.clone(),
                    write,
                }),
                Err(e) => summary.failed.push((series, e.to_string())),
            }
        }
        let direct: Vec<usize> = pending
            .iter()
            .enumerate()
            .filter(|(_, p)| p.write.kind != SeriesWriteKind::Incremental)
            .map(|(i, _)| i)
            .collect();
        let incremental: Vec<usize> = pending
            .iter()
            .enumerate()
            .filter(|(_, p)| p.write.kind == SeriesWriteKind::Incremental)
            .map(|(i, _)| i)
            .collect();
        let fail_all = |summary: &mut CheckpointFlushSummary, indices: &[usize], reason: &str| {
            for &j in indices {
                summary
                    .failed
                    .push((pending[j].series.clone(), reason.to_string()));
            }
        };
        // Phase 1: direct writes (legacy full-sends and plain SETs).
        for (i, batch) in direct.chunks(BATCH_SIZE).enumerate() {
            if deadline.is_some_and(|d| tokio::time::Instant::now() >= d) {
                fail_all(&mut summary, batch, "checkpoint flush deadline exceeded");
                for chunk in direct.chunks(BATCH_SIZE).skip(i + 1) {
                    fail_all(&mut summary, chunk, "checkpoint flush deadline exceeded");
                }
                fail_all(
                    &mut summary,
                    &incremental,
                    "checkpoint flush deadline exceeded",
                );
                return summary;
            }
            let cmds: Vec<redis::Cmd> = batch
                .iter()
                .map(|&j| pending[j].write.cmd.clone())
                .collect();
            match self.issue_batch(&cmds, false, deadline).await {
                Ok((_, usec)) => {
                    for &j in batch {
                        summary.written.push(pending[j].series.clone());
                        if pending[j].write.kind == SeriesWriteKind::Diverted {
                            summary.fallback += 1;
                        }
                        Self::record_eval(
                            &mut summary,
                            pending[j].write.kind,
                            pending[j].write.bytes,
                            usec,
                            batch.len(),
                        );
                    }
                }
                Err(source) => {
                    let (batch_reason, rest_reason) = match &source {
                        None => (
                            "checkpoint flush deadline exceeded".to_string(),
                            "checkpoint batch skipped after timeout",
                        ),
                        Some(e) => (
                            format!("checkpoint pipeline failed: {e}"),
                            "checkpoint batch skipped after earlier batch failure",
                        ),
                    };
                    fail_all(&mut summary, batch, &batch_reason);
                    for chunk in direct.chunks(BATCH_SIZE).skip(i + 1) {
                        fail_all(&mut summary, chunk, rest_reason);
                    }
                    fail_all(&mut summary, &incremental, rest_reason);
                    return summary;
                }
            }
        }
        // Phase 2: incremental writes, one latest-only EVAL per series.
        let mut declined: Vec<usize> = Vec::new();
        for (i, batch) in incremental.chunks(BATCH_SIZE).enumerate() {
            if deadline.is_some_and(|d| tokio::time::Instant::now() >= d) {
                fail_all(&mut summary, batch, "checkpoint flush deadline exceeded");
                for chunk in incremental.chunks(BATCH_SIZE).skip(i + 1) {
                    fail_all(&mut summary, chunk, "checkpoint flush deadline exceeded");
                }
                return summary;
            }
            let cmds: Vec<redis::Cmd> = batch
                .iter()
                .map(|&j| pending[j].write.cmd.clone())
                .collect();
            match self.issue_batch(&cmds, true, deadline).await {
                Ok((replies, usec)) => {
                    if replies.len() != batch.len() {
                        fail_all(
                            &mut summary,
                            batch,
                            "checkpoint pipeline failed: reply count mismatch",
                        );
                        for chunk in incremental.chunks(BATCH_SIZE).skip(i + 1) {
                            fail_all(
                                &mut summary,
                                chunk,
                                "checkpoint batch skipped after earlier batch failure",
                            );
                        }
                        return summary;
                    }
                    for (&j, reply) in batch.iter().zip(replies.iter()) {
                        Self::record_eval(
                            &mut summary,
                            pending[j].write.kind,
                            pending[j].write.bytes,
                            usec,
                            batch.len(),
                        );
                        if *reply == INCREMENTAL_FALLBACK {
                            declined.push(j);
                        } else {
                            summary.written.push(pending[j].series.clone());
                            summary.incremental += 1;
                        }
                    }
                }
                Err(source) => {
                    let (batch_reason, rest_reason) = match &source {
                        None => (
                            "checkpoint flush deadline exceeded".to_string(),
                            "checkpoint batch skipped after timeout",
                        ),
                        Some(e) => (
                            format!("checkpoint pipeline failed: {e}"),
                            "checkpoint batch skipped after earlier batch failure",
                        ),
                    };
                    fail_all(&mut summary, batch, &batch_reason);
                    for chunk in incremental.chunks(BATCH_SIZE).skip(i + 1) {
                        fail_all(&mut summary, chunk, rest_reason);
                    }
                    return summary;
                }
            }
        }
        // Phase 3: heal whatever the script declined, one legacy full-send
        // each. These ran the same validation moments ago, so a rebuild
        // failure surfaces per series instead of panicking.
        for (i, batch) in declined.chunks(BATCH_SIZE).enumerate() {
            if deadline.is_some_and(|d| tokio::time::Instant::now() >= d) {
                fail_all(&mut summary, batch, "checkpoint flush deadline exceeded");
                for chunk in declined.chunks(BATCH_SIZE).skip(i + 1) {
                    fail_all(&mut summary, chunk, "checkpoint flush deadline exceeded");
                }
                return summary;
            }
            let mut cmds = Vec::with_capacity(batch.len());
            let mut heals: Vec<(Series, SeriesWriteKind, u64)> = Vec::with_capacity(batch.len());
            for &j in batch {
                match self.fallback_command(&pending[j].candle, histories) {
                    Ok(write) => {
                        cmds.push(write.cmd.clone());
                        heals.push((pending[j].series.clone(), write.kind, write.bytes));
                    }
                    Err(e) => summary
                        .failed
                        .push((pending[j].series.clone(), e.to_string())),
                }
            }
            if cmds.is_empty() {
                continue;
            }
            match self.issue_batch(&cmds, false, deadline).await {
                Ok((_, usec)) => {
                    let healed = heals.len();
                    for (series, kind, bytes) in heals {
                        summary.written.push(series);
                        if kind != SeriesWriteKind::Set {
                            summary.fallback += 1;
                        }
                        Self::record_eval(&mut summary, kind, bytes, usec, healed);
                    }
                }
                Err(source) => {
                    let (batch_reason, rest_reason) = match &source {
                        None => (
                            "checkpoint flush deadline exceeded".to_string(),
                            "checkpoint batch skipped after timeout",
                        ),
                        Some(e) => (
                            format!("checkpoint pipeline failed: {e}"),
                            "checkpoint batch skipped after earlier batch failure",
                        ),
                    };
                    for (series, _, _) in &heals {
                        summary.failed.push((series.clone(), batch_reason.clone()));
                    }
                    for chunk in declined.chunks(BATCH_SIZE).skip(i + 1) {
                        fail_all(&mut summary, chunk, rest_reason);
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fnv_second_basis_is_documented() {
        assert_eq!(FNV_BASIS_2, FNV_BASIS_1 ^ 0x9E37_79B9);
    }

    /// Independent vectors (computed with a throwaway Python FNV-1a, also
    /// verified against the Lua twin through live EVAL incl. a NUL byte).
    #[test]
    fn history_hash_matches_independent_vectors() {
        assert_eq!(history_hash(&[]), "811c9dc51f2be47c");
        assert_eq!(
            history_hash(&["{\"v\":2,\"s\":1790006400}".to_string()]),
            "67b073fbcc8ebbb8"
        );
        assert_eq!(
            history_hash(&[
                "{\"v\":2,\"s\":1790006400}".to_string(),
                "{\"v\":2,\"s\":1790006460}".to_string()
            ]),
            "b58888ff1f257786"
        );
        assert_eq!(history_hash(&["a\x00b".to_string()]), "4bce86a9d5f369f2");
    }

    #[test]
    fn incremental_command_is_latest_only() {
        let args = IncrementalCommand {
            key: "ck".to_string(),
            history_key: "hk".to_string(),
            capacity: 1460,
            ttl: 86400,
            payload: "payload".to_string(),
            interval: 60,
            history_len: 1440,
            full_hash: "full".to_string(),
            prefix_hash: "prefix".to_string(),
        }
        .argv();
        assert_eq!(
            args,
            vec![
                "EVAL",
                SAVE_INCREMENTAL_LUA,
                "2",
                "ck",
                "hk",
                "1460",
                "86400",
                "payload",
                "60",
                "1440",
                "full",
                "prefix"
            ]
        );
    }

    #[test]
    fn full_command_carries_the_whole_window() {
        let history = vec!["h0".to_string(), "h1".to_string(), "h2".to_string()];
        let args = full_command_args(
            "ck".to_string(),
            "hk".to_string(),
            1460,
            86400,
            "payload".to_string(),
            history,
        );
        assert_eq!(args.len(), 8 + 3);
        assert_eq!(
            &args[..8],
            &[
                "EVAL",
                SAVE_HISTORY_LUA,
                "2",
                "ck",
                "hk",
                "1460",
                "86400",
                "payload"
            ]
        );
        assert_eq!(&args[8..], &["h0", "h1", "h2"]);
    }
}
