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

/// Per-flush ceiling on legacy full-window EVAL wire bytes (T-shadow-lua-hotpath):
/// the hot path hogged single-threaded valkey (~38% CPU at ~290 EVAL/s with
/// whole-window ARGV) because most steady-state writes miss the latest-only
/// fast path and nothing bounded how many full-window EVALs one flush may
/// issue. Latest-only EVALs are O(1) server-side and always flow; full-window
/// EVALs beyond this budget wait for the next flush (deferred, never failed:
/// the store retains the content and the caller re-dirties the series). 1 MiB
/// fits a healthy tick (~tens of KB of legit heals) with headroom while
/// capping a divert storm at ~1 MB/tick of EVAL traffic.
pub const DEFAULT_MAX_FULL_SEND_BYTES_PER_FLUSH: u64 = 1 << 20;

/// Forced full-send cadence (C-067 req 2): bounds divergence even if a side
/// key ever lies. Per-series jitter (hash of the series key mod the interval)
/// spreads heals so a restart does not synchronize ~1.6k series at once; the
/// per-call cap backstops bursts. Leftovers simply wait for the next flush.
pub const FORCED_HEAL_INTERVAL_SECS: u64 = 600;
pub const FORCED_HEAL_CAP_PER_CALL: usize = 100;

#[cfg(test)]
thread_local! {
    static CANDLE_ENCODE_CALLS: std::cell::Cell<usize> = const { std::cell::Cell::new(0) };
}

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

/// Latest-only EVAL argv: `EVAL script 2 key history_key shape prior_hash
/// len head_start second_start tail_start candle new_window_hash capacity
/// ttl` — 15 args (10 ARGV) for shapes 1-4; shape 5 appends two exact
/// projected-edge expectations (17 args / 12 ARGV). Every value is an
/// EXPECTATION the script verifies O(1) server-side; the
/// hashes are computed over the exact encoded strings sent on the wire (N1),
/// never re-serialized. Unused starts travel as "" (Lua tonumber -> nil ->
/// the shape gate declines).
struct IncrementalCommand {
    key: String,
    history_key: String,
    capacity: usize,
    ttl: i64,
    shape: u8,
    prior_hash: String,
    history_len: usize,
    head_start: Option<i64>,
    second_start: Option<i64>,
    tail_start: i64,
    /// One payload for shapes 1-4; shape 5 (catch-up) carries the missed
    /// closes plus the incoming, oldest first, behind a count.
    payloads: Vec<String>,
    new_hash: String,
    /// Exact retained head and second after a shape-5 append+trim. The old
    /// suffix token excludes an unbounded prefix, so these bytes attest rows
    /// that may be promoted into the retained window.
    shape5_edges: Option<(String, String)>,
}

impl IncrementalCommand {
    fn argv(self) -> Vec<String> {
        let opt = |v: Option<i64>| v.map(|s| s.to_string()).unwrap_or_default();
        let mut mid: Vec<String> = Vec::with_capacity(self.payloads.len() + 1);
        if self.shape == 5 {
            mid.push(self.payloads.len().to_string());
        }
        mid.extend(self.payloads);
        let mut argv = vec![
            "EVAL".to_string(),
            SAVE_INCREMENTAL_LUA.to_string(),
            "2".to_string(),
            self.key,
            self.history_key,
            self.shape.to_string(),
            self.prior_hash,
            self.history_len.to_string(),
            opt(self.head_start),
            opt(self.second_start),
            self.tail_start.to_string(),
        ];
        argv.extend(mid);
        argv.push(self.new_hash);
        argv.push(self.capacity.to_string());
        argv.push(self.ttl.to_string());
        if self.shape == 5 {
            let (head, second) = self.shape5_edges.unwrap_or_default();
            argv.push(head);
            argv.push(second);
        }
        argv
    }
}

/// Side-key suffix length: the token covers only the last K entries of the
/// window-minus-head (twin of Python `_TOKEN_SUFFIX_LEN`). The Lua only
/// string-compares the token, so Python's blake2b-8 and this FNV never need
/// to agree; what must agree is WHICH entries (a pure function of the
/// window, shared by prime/adopt/every shape).
pub const TOKEN_SUFFIX_LEN: usize = 16;

fn suffix_token(entries: &[String]) -> String {
    history_hash(&entries[entries.len().saturating_sub(TOKEN_SUFFIX_LEN)..])
}

/// Last-write attestation for one series (twin of Python FlushDescriptor,
/// minus the digest: Rust recomputes every prior from the caller window).
/// What the caller last stored or adopted from the store, as the caller saw
/// it; supplies the probes and the catch-up anchor.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct FlushDescriptor {
    pub hlen: usize,
    pub head: Option<i64>,
    pub second: Option<i64>,
    pub tail: i64,
    pub tail_raw: String,
}

fn raw_start(raw: &str) -> Option<i64> {
    let v: Value = serde_json::from_str(raw).ok()?;
    strict_int(v.get("s")?)
}

/// Adopt the ACTUAL stored list (restore prime / heal). Malformed or empty
/// stores yield None: the next flush legacy-sends instead of proving fiction.
fn descriptor_from_raws(raws: &[String]) -> Option<FlushDescriptor> {
    let tail_raw = raws.last()?;
    Some(FlushDescriptor {
        hlen: raws.len(),
        head: Some(raw_start(raws.first()?)?),
        second: match raws.get(1) {
            Some(r) => Some(raw_start(r)?),
            None => None,
        },
        tail: raw_start(tail_raw)?,
        tail_raw: tail_raw.clone(),
    })
}

/// Per-reason client-side divert counters (twin of Python
/// `_divert_reasons`). `tail_mismatch` and `no_desc` stay 0 here: the Rust
/// caller contract is latest-excluded (the latest can never mismatch the
/// window tail) and a series without a descriptor takes the stateless
/// pre-image path instead of diverting.
#[derive(Debug, Default, Clone, Copy, PartialEq, Eq)]
pub struct DivertReasons {
    pub no_history_key: u64,
    pub short_history: u64,
    pub tail_mismatch: u64,
    pub no_desc: u64,
    pub shape_none: u64,
    pub prior_none: u64,
}

struct DescPlan {
    shape: u8,
    prior: String,
    new_hash: String,
    payloads: Vec<String>,
    hlen: usize,
    head: Option<i64>,
    second: Option<i64>,
    tail: i64,
    cap: usize,
    next: FlushDescriptor,
    shape5_edges: Option<(String, String)>,
}

enum Plan {
    /// Stateless pre-image path (caller window == stored window).
    Legacy {
        shape: u8,
        cap: usize,
        tail_start: i64,
    },
    /// Descriptor-driven shape 4 (same-start amend) or 5 (catch-up).
    Desc(Box<DescPlan>),
    Divert,
}

impl Plan {
    fn capacity(&self) -> Option<usize> {
        match self {
            Plan::Legacy { cap, .. } => Some(*cap),
            Plan::Desc(p) => Some(p.cap),
            Plan::Divert => None,
        }
    }
}

/// Caller-side shape decision for one series. Shapes mirror
/// save_incremental.lua: 1 clean append (len < cap), 2 resend
/// (incoming bytes identical to the tail, list untouched), 3 append at
/// capacity (len == cap), 4 tail amendment (same start, different bytes).
/// Anything else (empty window, older-than-tail, gap, over-capacity,
/// degenerate 1-wide cap-3) diverts to the legacy full-send: same end
/// state, just more bytes. Whether an amendment matches the legacy
/// UNION-merge is pinned by the differential, not assumed here.
fn decide_shape(
    candle: &ClosedCandle,
    history: &[ClosedCandle],
    capacity: usize,
    tail_same_bytes: bool,
) -> Option<u8> {
    let tail = history.last()?;
    if candle.start == tail.start {
        return Some(if tail_same_bytes { 2 } else { 4 });
    }
    if candle.start < tail.start {
        return None;
    }
    // Absent candles between the tail and the incoming one (sparse series)
    // are fine: the Lua only needs the payload to sort after the stored tail.
    if history.len() < capacity {
        return Some(1);
    }
    if history.len() == capacity {
        if capacity < 2 {
            return None;
        }
        return Some(3);
    }
    None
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
    #[cfg(test)]
    CANDLE_ENCODE_CALLS.with(|count| count.set(count.get() + 1));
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
    decode_candle_native(product_id, timeframe, raw).map(|(candle, _)| candle)
}

/// checkpoint._decode_candle with T-cutover2 provenance: the decoded candle
/// plus its exchange-native flag (absent `e` == provisional, like Python).
/// The ClosedCandle shape is frozen by golden tests, so provenance travels
/// alongside, byte-identically.
pub fn decode_candle_native(
    product_id: &str,
    timeframe: &str,
    raw: &str,
) -> Result<(ClosedCandle, bool), CheckpointError> {
    decode_inner(product_id, timeframe, raw).map_err(|reason| CheckpointError::Corrupt {
        product_id: product_id.into(),
        timeframe: timeframe.into(),
        reason,
    })
}

/// checkpoint._encode_fields with T-cutover2 provenance: byte-identical to
/// Python, emitting the optional v2 `e` key only when native.
pub fn encode_candle_native(
    candle: &ClosedCandle,
    exchange_native: bool,
) -> Result<String, CheckpointError> {
    let mut encoded = encode_candle(candle)?;
    if exchange_native {
        encoded.pop();
        encoded.push_str(",\"e\":true}");
    }
    Ok(encoded)
}

fn decode_inner(
    product_id: &str,
    timeframe: &str,
    raw: &str,
) -> Result<(ClosedCandle, bool), String> {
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
    // T-cutover2 provenance: absent == provisional, exactly like Python.
    let mut exchange_native = false;
    if version == 2 {
        synthetic = field("x")?
            .as_bool()
            .ok_or("checkpoint synthetic flag must be boolean")?;
        let counts = [field("xn")?, field("xt")?].map(strict_int);
        match counts {
            [Some(c), Some(t)] if c >= 0 && t >= 0 => (synthetic_count, synthetic_total) = (c, t),
            _ => return Err("checkpoint synthetic counts must be non-negative integers".into()),
        }
        if let Some(e) = obj.get("e") {
            exchange_native = e
                .as_bool()
                .ok_or("checkpoint exchange-native flag must be boolean")?;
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
    Ok((candle, exchange_native))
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
    /// Series converted to a scheduled forced full-send under the jittered
    /// cadence (C-067 req 2); a subset of fallback's full-sends.
    pub forced_heals: usize,
    /// Series held for the next flush by the full-send byte budget: NOT
    /// failures (nothing was attempted, the store retains the content).
    /// The caller re-dirties them so they flush when budget allows.
    pub deferred: Vec<Series>,
    /// Every checkpoint EVAL issued (incremental + full; plain SETs excluded).
    pub evals: usize,
    /// Packed RESP wire bytes of those EVALs.
    pub eval_bytes: u64,
    /// Per-EVAL client-observed microseconds, batch-attributed (whole-batch
    /// usec / batch size); feeds the health p95 ring.
    pub eval_usecs: Vec<u64>,
    /// Same amortized samples as `eval_usecs`, split by write path for the
    /// linear-merge measure-first gate: incremental EVALs here, full +
    /// diverted + forced (the fallback path) in `fallback_eval_usecs`.
    /// Same caveat as `eval_usecs` (batch-attributed, not isolated EVALs).
    pub incremental_eval_usecs: Vec<u64>,
    /// Fallback-path counterpart of `incremental_eval_usecs`.
    pub fallback_eval_usecs: Vec<u64>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum SeriesWriteKind {
    Incremental,
    Full,
    /// Incremental mode, but the caller's window failed the client-side
    /// gates (unregistered capacity, empty history, or a latest that does
    /// not close the window): the legacy shape, counted as a fallback.
    Diverted,
    /// Incremental mode, converted to a scheduled forced full-send under
    /// the jittered cadence. Counted as a fallback AND a forced heal.
    Forced,
    Set,
}

struct SeriesWrite {
    cmd: redis::Cmd,
    kind: SeriesWriteKind,
    /// Packed RESP wire bytes of `cmd`: what crosses to Valkey.
    bytes: u64,
    /// Descriptor to adopt when the incremental EVAL is accepted.
    next_desc: Option<FlushDescriptor>,
}

fn packed_bytes(cmd: &redis::Cmd) -> u64 {
    cmd.get_packed_command().len() as u64
}

struct PendingWrite {
    series: Series,
    candle: ClosedCandle,
    write: SeriesWrite,
}

#[cfg(test)]
thread_local! {
    static HISTORY_VALIDATION_VISITS: std::cell::Cell<usize> = const { std::cell::Cell::new(0) };
    static HISTORY_ANCHOR_PROBES: std::cell::Cell<usize> = const { std::cell::Cell::new(0) };
}

#[inline(always)]
fn record_history_validation_visit() {
    #[cfg(test)]
    HISTORY_VALIDATION_VISITS.with(|count| count.set(count.get() + 1));
}

#[inline(always)]
fn record_history_anchor_probe() {
    #[cfg(test)]
    HISTORY_ANCHOR_PROBES.with(|count| count.set(count.get() + 1));
}

/// Strict pre-image validation used by public saves. Test-only counters record
/// visits in both passes so client-side scaling is testable without
/// wall-clock thresholds.
fn validate_history_for_checkpoint(
    series: &Series,
    history: &[ClosedCandle],
    capacity: Option<usize>,
    candle_start: i64,
    interval: i64,
) -> Result<(), CheckpointError> {
    if !history.is_empty() && capacity.is_none_or(|c| history.len() > c) {
        return Err(invalid("checkpoint history exceeds registered capacity"));
    }
    for h in history {
        record_history_validation_visit();
        if h.product_id != series.0 || h.timeframe != series.1 || h.start > candle_start {
            return Err(invalid(
                "checkpoint history does not match its latest candle",
            ));
        }
    }
    for h in history {
        record_history_validation_visit();
        if h.start < 0 || h.start % interval != 0 {
            return Err(invalid("checkpoint candle start is not timeframe-aligned"));
        }
    }
    Ok(())
}

/// CandleStore validates every inserted/replaced row and preserves strict
/// ordering. The trusted internal flush therefore needs only boundary checks;
/// public caller-supplied histories must use the strict full scan above.
fn validate_history_for_checkpoint_trusted(
    series: &Series,
    history: &[ClosedCandle],
    capacity: Option<usize>,
    candle_start: i64,
    interval: i64,
) -> Result<(), CheckpointError> {
    if !history.is_empty() && capacity.is_none_or(|c| history.len() > c) {
        return Err(invalid("checkpoint history exceeds registered capacity"));
    }
    for h in [history.first(), history.last()].into_iter().flatten() {
        record_history_validation_visit();
        if h.product_id != series.0 || h.timeframe != series.1 || h.start > candle_start {
            return Err(invalid(
                "checkpoint history does not match its latest candle",
            ));
        }
        if h.start < 0 || h.start % interval != 0 {
            return Err(invalid("checkpoint candle start is not timeframe-aligned"));
        }
    }
    Ok(())
}

fn find_history_anchor(history: &[ClosedCandle], start: i64, trusted: bool) -> Option<usize> {
    if trusted {
        history
            .binary_search_by_key(&start, |h| {
                record_history_anchor_probe();
                h.start
            })
            .ok()
    } else {
        let mut result = None;
        for (i, h) in history.iter().enumerate().rev() {
            record_history_anchor_probe();
            if h.start == start {
                result = Some(i);
                break;
            }
        }
        result
    }
}

pub struct CandleCheckpointStore<C> {
    conn: C,
    ttl_seconds: i64,
    ns: Namespace,
    capacities: HashMap<Series, usize>,
    forced_interval_secs: u64,
    forced_next: HashMap<Series, std::time::Instant>,
    forced_used_this_call: usize,
    descriptors: HashMap<Series, FlushDescriptor>,
    full_send_requested: std::collections::HashSet<Series>,
    divert_reasons: DivertReasons,
    max_full_send_bytes: u64,
    full_send_bytes_this_call: u64,
}

/// Deterministic forced-heal phase for one series: FNV-1a of
/// "product\\0timeframe" mod the interval. Spreads forced full-sends across
/// the cadence so a restart does not synchronize every series. Public so
/// tests can assert the spread without wall-clock tricks.
pub fn forced_heal_offset(product_id: &str, timeframe: &str, interval_secs: u64) -> u64 {
    let mut input = Vec::with_capacity(product_id.len() + timeframe.len() + 1);
    input.extend_from_slice(product_id.as_bytes());
    input.push(0);
    input.extend_from_slice(timeframe.as_bytes());
    (fnv1a32(FNV_BASIS_1, &input) as u64) % interval_secs.max(1)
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
            forced_interval_secs: FORCED_HEAL_INTERVAL_SECS,
            forced_next: HashMap::new(),
            forced_used_this_call: 0,
            descriptors: HashMap::new(),
            full_send_requested: std::collections::HashSet::new(),
            divert_reasons: DivertReasons::default(),
            max_full_send_bytes: DEFAULT_MAX_FULL_SEND_BYTES_PER_FLUSH,
            full_send_bytes_this_call: 0,
        })
    }

    /// Ceiling on legacy full-window EVAL wire bytes per flush call
    /// (T-shadow-lua-hotpath throttle). Latest-only EVALs always flow;
    /// full-window EVALs beyond the budget are deferred to the next flush.
    /// Rejects 0: a zero budget could never drain (the first-send liveness
    /// rule aside, configuration must state a real ceiling).
    pub fn set_max_full_send_bytes_per_flush(&mut self, bytes: u64) -> Result<(), CheckpointError> {
        if bytes == 0 {
            return Err(invalid("full-send byte budget must be positive"));
        }
        self.max_full_send_bytes = bytes;
        Ok(())
    }

    /// Spend `bytes` of this call's full-send budget. The first full-send of
    /// a call always proceeds (liveness: even a single oversized window
    /// drains instead of deferring forever); later ones only while the total
    /// stays within budget.
    fn full_send_allowed(&mut self, bytes: u64) -> bool {
        if self.full_send_bytes_this_call == 0 {
            self.full_send_bytes_this_call = bytes;
            return true;
        }
        if self.full_send_bytes_this_call.saturating_add(bytes) <= self.max_full_send_bytes {
            self.full_send_bytes_this_call = self.full_send_bytes_this_call.saturating_add(bytes);
            return true;
        }
        false
    }

    /// Test hook: shrink the forced-heal cadence (production uses
    /// FORCED_HEAL_INTERVAL_SECS). Rejects 0 to keep the jitter modulo total.
    pub fn set_forced_heal_interval_secs(&mut self, secs: u64) -> Result<(), CheckpointError> {
        if secs == 0 {
            return Err(invalid("forced heal interval must be positive"));
        }
        self.forced_interval_secs = secs;
        Ok(())
    }

    /// True when this series is due a forced full-send under the jittered
    /// cadence. First sighting only schedules (fresh deploys heal through
    /// side-key misses instead, so nothing thunders on boot).
    fn forced_due(&mut self, series: &Series) -> bool {
        use std::collections::hash_map::Entry;
        let now = std::time::Instant::now();
        match self.forced_next.entry(series.clone()) {
            Entry::Occupied(mut slot) => {
                if now < *slot.get() {
                    return false;
                }
                slot.insert(now + std::time::Duration::from_secs(self.forced_interval_secs));
                true
            }
            Entry::Vacant(slot) => {
                let offset = forced_heal_offset(&series.0, &series.1, self.forced_interval_secs);
                slot.insert(now + std::time::Duration::from_secs(offset));
                false
            }
        }
    }

    /// A full-send just covered this series (forced, diverted, or healed):
    /// restart its forced cadence from now.
    fn note_full_send(&mut self, series: &Series) {
        self.forced_next.insert(
            series.clone(),
            std::time::Instant::now() + std::time::Duration::from_secs(self.forced_interval_secs),
        );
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

    /// Cumulative per-reason client-side divert counters (health surface).
    pub fn divert_reasons(&self) -> DivertReasons {
        self.divert_reasons
    }

    /// Ask for one legacy full-send of this series on its next incremental
    /// flush. For in-memory edits the suffix token and probes cannot see
    /// (canonical corrections of older candles): without it they would only
    /// converge at the forced-heal cadence.
    pub fn request_full_send(&mut self, series: Series) {
        self.full_send_requested.insert(series);
    }

    /// Last-write descriptor for a series (test/observability hook).
    pub fn descriptor(&self, series: &Series) -> Option<&FlushDescriptor> {
        self.descriptors.get(series)
    }

    /// Caller-side plan for one series in incremental mode. Every divert
    /// lands in exactly one `divert_reasons` bucket. `history` is the
    /// latest-excluded pre-image; a descriptor ahead of nothing (the common
    /// lag-1 flow) takes the stateless path, which proves against the
    /// window itself.
    fn plan_incremental(
        &mut self,
        candle: &ClosedCandle,
        history: &[ClosedCandle],
        payload: &str,
        capacity: Option<usize>,
        trusted_history: bool,
    ) -> Plan {
        let Some(cap) = capacity else {
            self.divert_reasons.no_history_key += 1;
            return Plan::Divert;
        };
        let Some(tail) = history.last() else {
            self.divert_reasons.short_history += 1;
            return Plan::Divert;
        };
        let series = (candle.product_id.clone(), candle.timeframe.clone());
        if let Some(desc) = self.descriptors.get(&series).cloned()
            && let Some(plan) =
                self.descriptor_plan(&desc, candle, history, payload, cap, trusted_history)
        {
            return plan;
        }
        let tail_same = history
            .last()
            .and_then(|tail| encode_candle(tail).ok())
            .is_some_and(|encoded| encoded == payload);
        match decide_shape(candle, history, cap, tail_same) {
            Some(shape) => Plan::Legacy {
                shape,
                cap,
                tail_start: tail.start,
            },
            None => {
                self.divert_reasons.shape_none += 1;
                Plan::Divert
            }
        }
    }

    /// Descriptor-driven shapes (twin of Python's descriptor path): a
    /// same-start retry/amend (shape 4: the pre-image excludes the latest,
    /// the attested old tail bytes come from the descriptor) and a catch-up
    /// across several closes (shape 5). None = not applicable, the stateless
    /// path decides.
    #[allow(clippy::too_many_arguments)]
    fn descriptor_plan(
        &mut self,
        desc: &FlushDescriptor,
        candle: &ClosedCandle,
        history: &[ClosedCandle],
        payload: &str,
        cap: usize,
        trusted_history: bool,
    ) -> Option<Plan> {
        let pre_tail = history.last()?.start;
        let amend = desc.tail == candle.start && pre_tail < candle.start;
        let catchup = desc.tail < pre_tail;
        // Single-close step off the attested tail (shape 1 / 3): proven from
        // the descriptor so a pre-image already trimmed to capacity (one
        // short of the stored window) still goes incremental.
        let step = desc.tail < candle.start && pre_tail == desc.tail;
        if !amend && !catchup && !step {
            return None;
        }
        if desc.hlen < 1 || desc.hlen > cap {
            self.divert_reasons.shape_none += 1;
            return Some(Plan::Divert);
        }
        let hlen = desc.hlen;
        if step {
            let take = hlen - 1;
            let token_len = TOKEN_SUFFIX_LEN.min(take);
            let required = if hlen < cap {
                token_len
            } else {
                token_len.max(hlen.saturating_sub(2))
            };
            if history.len() < required {
                return None; // stateless path probes and declines
            }
            let (shape, prior, new_hash, next) = if hlen < cap {
                let old_full = history[history.len() - token_len..]
                    .iter()
                    .map(encode_candle)
                    .collect::<Result<Vec<_>, _>>()
                    .ok()?;
                let mut grown = old_full.clone();
                grown.push(payload.to_string());
                let next = FlushDescriptor {
                    hlen: hlen + 1,
                    head: desc.head,
                    second: if hlen >= 2 {
                        desc.second
                    } else {
                        Some(candle.start)
                    },
                    tail: candle.start,
                    tail_raw: payload.to_string(),
                };
                (1u8, suffix_token(&old_full), suffix_token(&grown), next)
            } else {
                // At capacity: needs the attested second (head eviction).
                desc.second?;
                let take_new = hlen - 2;
                let prior_full = history[history.len() - token_len..]
                    .iter()
                    .map(encode_candle)
                    .collect::<Result<Vec<_>, _>>()
                    .ok()?;
                let new_token_len = (TOKEN_SUFFIX_LEN - 1).min(take_new);
                let mut new_full = history[history.len() - new_token_len..]
                    .iter()
                    .map(encode_candle)
                    .collect::<Result<Vec<_>, _>>()
                    .ok()?;
                new_full.push(payload.to_string());
                let next = FlushDescriptor {
                    hlen,
                    head: desc.second,
                    second: if take_new > 0 {
                        Some(history[history.len() - take_new].start)
                    } else {
                        Some(candle.start)
                    },
                    tail: candle.start,
                    tail_raw: payload.to_string(),
                };
                (
                    3u8,
                    suffix_token(&prior_full),
                    suffix_token(&new_full),
                    next,
                )
            };
            return Some(Plan::Desc(Box::new(DescPlan {
                shape,
                prior,
                new_hash,
                payloads: vec![payload.to_string()],
                hlen,
                head: desc.head,
                second: if shape == 3 { desc.second } else { None },
                tail: desc.tail,
                cap,
                next,
                shape5_edges: None,
            })));
        }
        if amend {
            let take = hlen.saturating_sub(2);
            let section_len = (TOKEN_SUFFIX_LEN - 1).min(take);
            if hlen > 2 && history.len() < section_len {
                self.divert_reasons.prior_none += 1;
                return Some(Plan::Divert);
            }
            let section = history[history.len() - section_len..]
                .iter()
                .map(encode_candle)
                .collect::<Result<Vec<_>, _>>()
                .ok()?;
            let mut guess = section.clone();
            if hlen >= 2 {
                guess.push(desc.tail_raw.clone());
            }
            let prior = suffix_token(&guess);
            let new_hash = if hlen > 1 {
                let mut v = section;
                v.push(payload.to_string());
                suffix_token(&v[v.len().saturating_sub(hlen - 1)..])
            } else {
                suffix_token(&[])
            };
            return Some(Plan::Desc(Box::new(DescPlan {
                shape: 4,
                prior,
                new_hash,
                payloads: vec![payload.to_string()],
                hlen,
                head: desc.head,
                second: None,
                tail: desc.tail,
                cap,
                next: FlushDescriptor {
                    tail: candle.start,
                    tail_raw: payload.to_string(),
                    ..desc.clone()
                },
                shape5_edges: None,
            })));
        }
        // Catch-up across several closes. The Lua only needs the new payloads
        // to sort after the stored tail, so absent candles (sparse series,
        // quiet products) are not a divert reason: the missed run is whatever
        // the mirror holds after the attested tail. 2 <= lag <= cap - K.
        let n = history.len();
        let anchor = find_history_anchor(history, desc.tail, trusted_history);
        let Some(j) = anchor else {
            self.divert_reasons.prior_none += 1;
            return Some(Plan::Divert);
        };
        let lag = n - j; // mirror entries after the tail, plus the incoming
        if lag < 2 {
            return None;
        }
        // The pre-image must sort strictly below the incoming candle (the
        // latest-excluded contract); anything else is the stateless path's.
        let sorted_after = (trusted_history
            || history[j + 1..].windows(2).all(|w| w[0].start < w[1].start))
            && history[j + 1].start < candle.start
            && history[n - 1].start < candle.start;
        if !sorted_after {
            return None;
        }
        if lag > cap.saturating_sub(TOKEN_SUFFIX_LEN) {
            self.divert_reasons.shape_none += 1;
            return Some(Plan::Divert);
        }
        let token_len = TOKEN_SUFFIX_LEN.min(hlen - 1);
        let width = (hlen + lag).min(cap);
        let tail_len = TOKEN_SUFFIX_LEN.min(width - 1);
        // The mirror must hold the K entries ending at the old tail and the
        // K entries ending at the new tail (a short mirror cannot attest).
        if j + 1 < token_len || n + 1 < tail_len {
            self.divert_reasons.prior_none += 1;
            return Some(Plan::Divert);
        }
        let prior_entries = if token_len == 0 {
            Vec::new()
        } else {
            history[j + 1 - token_len..=j]
                .iter()
                .map(encode_candle)
                .collect::<Result<Vec<_>, _>>()
                .ok()?
        };
        let prior = suffix_token(&prior_entries);
        let mut payloads: Vec<String> = history[j + 1..]
            .iter()
            .map(encode_candle)
            .collect::<Result<Vec<_>, _>>()
            .ok()?;
        payloads.push(payload.to_string());
        let new_token_len = tail_len - 1;
        let mut window: Vec<String> = history[n - new_token_len..]
            .iter()
            .map(encode_candle)
            .collect::<Result<Vec<_>, _>>()
            .ok()?;
        window.push(payload.to_string());
        let new_hash = suffix_token(&window[window.len() - tail_len..]);
        let retained_pre_len = width.saturating_sub(1);
        let retained_start = n.checked_sub(retained_pre_len)?;
        // Public callers can supply an unordered retained prefix that is not
        // covered by the suffix token or projected-edge checks. CandleStore's
        // trusted history already guarantees ordering, so keep that path bounded.
        if !trusted_history
            && !history[retained_start..]
                .windows(2)
                .all(|pair| pair[0].start < pair[1].start)
        {
            self.divert_reasons.prior_none += 1;
            return Some(Plan::Divert);
        }
        let shape5_edges = (
            encode_candle(&history[retained_start]).ok()?,
            encode_candle(&history[retained_start + 1]).ok()?,
        );
        let next = if hlen + lag <= cap {
            // No eviction: head/second carry over from the attested window.
            FlushDescriptor {
                hlen: hlen + lag,
                head: desc.head,
                second: if hlen >= 2 {
                    desc.second
                } else {
                    Some(history[j + 1].start)
                },
                tail: candle.start,
                tail_raw: payload.to_string(),
            }
        } else {
            // Trimmed to capacity: the new head/second come from the mirror.
            if n + 1 < width {
                self.divert_reasons.prior_none += 1;
                return Some(Plan::Divert);
            }
            let head_index = n.saturating_sub(width - 1);
            FlushDescriptor {
                hlen: width,
                head: history
                    .get(head_index)
                    .map(|h| h.start)
                    .or(Some(candle.start)),
                second: history
                    .get(head_index + 1)
                    .map(|h| h.start)
                    .or(Some(candle.start)),
                tail: candle.start,
                tail_raw: payload.to_string(),
            }
        };
        Some(Plan::Desc(Box::new(DescPlan {
            shape: 5,
            prior,
            new_hash,
            payloads,
            hlen,
            head: desc.head,
            second: None,
            tail: desc.tail,
            cap,
            next,
            shape5_edges: Some(shape5_edges),
        })))
    }

    /// Adopt descriptors from stored lists after a heal/prime; an
    /// unparseable store drops the descriptor (next flush re-adopts).
    fn adopt_descriptor(&mut self, series: &Series, raws: &[String]) {
        match descriptor_from_raws(raws) {
            Some(d) => {
                self.descriptors.insert(series.clone(), d);
            }
            None => {
                self.descriptors.remove(series);
            }
        }
    }

    /// Build one series' write: validate and encode first (the caller
    /// decides what to do with a poisoned series). In [`FlushMode::Full`]
    /// this is exactly the legacy shape. In [`FlushMode::Incremental`] it is
    /// the latest-only EVAL whenever the caller's window already proves the
    /// merge is a tail replace or a clean append, else the legacy shape (the
    /// caller counts that divert as a fallback).
    ///
    /// Contract: `history` is the pre-image window and MUST NOT contain the
    /// incoming `candle` (latest-excluded). The shape decision compares the
    /// candle against the window tail, and every hash/start expectation
    /// describes the stored state the window is attesting.
    fn checkpoint_command(
        &mut self,
        candle: &ClosedCandle,
        history: Option<&[ClosedCandle]>,
        mode: FlushMode,
        trusted_history: bool,
    ) -> Result<SeriesWrite, CheckpointError> {
        let interval = seconds(&candle.timeframe)
            .ok_or_else(|| invalid("checkpoint timeframe is unsupported"))?;
        let payload = encode_candle(candle)?;
        let series = (candle.product_id.clone(), candle.timeframe.clone());
        let capacity = self.capacities.get(&series).copied();
        let history = history.unwrap_or(&[]);
        let validation = if trusted_history {
            validate_history_for_checkpoint_trusted(
                &series,
                history,
                capacity,
                candle.start,
                interval,
            )
        } else {
            validate_history_for_checkpoint(&series, history, capacity, candle.start, interval)
        };
        validation?;
        let key = self.checkpoint_key(&candle.product_id, &candle.timeframe)?;
        let ttl = self.ttl_seconds.max(interval * 2);
        // The latest must fit the caller's window exactly (shape decision):
        // otherwise the script could accept against a window the payload
        // does not belong to (a gapped local history would read as a clean
        // append of the wrong candle). Anything undecidable diverts to the
        // legacy shape. A due forced heal converts to a full-send here.
        let requested = mode == FlushMode::Incremental
            && capacity.is_some()
            && !history.is_empty()
            && self.full_send_requested.remove(&series);
        let plan = if requested {
            // Counted as a forced heal below (not a client divert).
            Plan::Legacy {
                shape: 0,
                cap: capacity.unwrap_or_default(),
                tail_start: 0,
            }
        } else if mode == FlushMode::Incremental {
            self.plan_incremental(candle, history, &payload, capacity, trusted_history)
        } else {
            Plan::Divert
        };
        if let Some(cap) = plan.capacity() {
            if requested
                || (self.forced_due(&series)
                    && self.forced_used_this_call < FORCED_HEAL_CAP_PER_CALL)
            {
                self.forced_used_this_call += 1;
                self.note_full_send(&series);
                let history_key = self.history_key(&candle.product_id, &candle.timeframe)?;
                let encoded_history = history
                    .iter()
                    .map(encode_candle)
                    .collect::<Result<Vec<_>, _>>()?;
                let cmd = eval_command(full_command_args(
                    key,
                    history_key,
                    cap,
                    ttl,
                    payload,
                    encoded_history,
                ));
                return Ok(SeriesWrite {
                    bytes: packed_bytes(&cmd),
                    cmd,
                    kind: SeriesWriteKind::Forced,
                    next_desc: None,
                });
            }
            let history_key = self.history_key(&candle.product_id, &candle.timeframe)?;
            let (command, next_desc) = match plan {
                Plan::Desc(p) => {
                    let p = *p;
                    (
                        IncrementalCommand {
                            key,
                            history_key,
                            capacity: cap,
                            ttl,
                            shape: p.shape,
                            prior_hash: p.prior,
                            history_len: p.hlen,
                            head_start: p.head,
                            second_start: p.second,
                            tail_start: p.tail,
                            payloads: p.payloads,
                            new_hash: p.new_hash,
                            shape5_edges: p.shape5_edges,
                        },
                        Some(p.next),
                    )
                }
                Plan::Legacy {
                    shape, tail_start, ..
                } => {
                    let hlen = history.len();
                    // The incremental script hashes only the bounded suffix
                    // after the retained head. Do not encode/copy the full
                    // pre-image on this normal path.
                    let prior_count = TOKEN_SUFFIX_LEN.min(hlen.saturating_sub(1));
                    let prior_start = hlen - prior_count;
                    let prior_entries = history[prior_start..]
                        .iter()
                        .map(encode_candle)
                        .collect::<Result<Vec<_>, _>>()?;
                    let prior_hash = suffix_token(&prior_entries);
                    let new_hash = match shape {
                        2 => prior_hash.clone(),
                        4 if hlen == 1 => suffix_token(&[]),
                        4 => {
                            let body_len = hlen - 2;
                            let body_count = (TOKEN_SUFFIX_LEN - 1).min(body_len);
                            let body_start = hlen - 1 - body_count;
                            let mut body = history[body_start..hlen - 1]
                                .iter()
                                .map(encode_candle)
                                .collect::<Result<Vec<_>, _>>()?;
                            body.push(payload.clone());
                            suffix_token(&body)
                        }
                        _ => {
                            // Shape 1 retains the old head; shape 3 also
                            // evicts it, so its old-row suffix starts after
                            // the new head (history[1]).
                            let prior_rows = match shape {
                                1 => hlen - 1,
                                3 => hlen - 2,
                                _ => unreachable!("only shapes 1 and 3 append here"),
                            };
                            let append_count = (TOKEN_SUFFIX_LEN - 1).min(prior_rows);
                            let append_start = hlen - append_count;
                            let mut appended = history[append_start..]
                                .iter()
                                .map(encode_candle)
                                .collect::<Result<Vec<_>, _>>()?;
                            appended.push(payload.clone());
                            suffix_token(&appended)
                        }
                    };
                    let next = match shape {
                        1 => Some(FlushDescriptor {
                            hlen: hlen + 1,
                            head: Some(history[0].start),
                            second: Some(history.get(1).map_or(candle.start, |c| c.start)),
                            tail: candle.start,
                            tail_raw: payload.clone(),
                        }),
                        3 => Some(FlushDescriptor {
                            hlen,
                            head: Some(history[1].start),
                            second: Some(history.get(2).map_or(candle.start, |c| c.start)),
                            tail: candle.start,
                            tail_raw: payload.clone(),
                        }),
                        2 => Some(FlushDescriptor {
                            hlen,
                            head: Some(history[0].start),
                            second: history.get(1).map(|c| c.start),
                            tail: history.last().expect("shape requires history").start,
                            tail_raw: payload.clone(),
                        }),
                        4 => Some(FlushDescriptor {
                            hlen,
                            head: Some(history[0].start),
                            second: history.get(1).map(|c| c.start),
                            tail: candle.start,
                            tail_raw: payload.clone(),
                        }),
                        _ => None,
                    };
                    (
                        IncrementalCommand {
                            key,
                            history_key,
                            capacity: cap,
                            ttl,
                            shape,
                            prior_hash,
                            history_len: hlen,
                            head_start: Some(history[0].start),
                            second_start: if shape == 3 {
                                Some(history[1].start)
                            } else {
                                None
                            },
                            tail_start,
                            payloads: vec![payload],
                            new_hash,
                            shape5_edges: None,
                        },
                        next,
                    )
                }
                Plan::Divert => unreachable!("capacity() is None for Divert"),
            };
            let cmd = eval_command(command.argv());
            return Ok(SeriesWrite {
                bytes: packed_bytes(&cmd),
                cmd,
                kind: SeriesWriteKind::Incremental,
                next_desc,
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
                let encoded_history = history
                    .iter()
                    .map(encode_candle)
                    .collect::<Result<Vec<_>, _>>()?;
                cmd = eval_command(full_command_args(
                    key,
                    history_key,
                    cap,
                    ttl,
                    payload,
                    encoded_history,
                ));
                if mode == FlushMode::Incremental {
                    self.note_full_send(&series);
                }
            }
        }
        Ok(SeriesWrite {
            bytes: packed_bytes(&cmd),
            cmd,
            kind,
            next_desc: None,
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
        &mut self,
        candle: &ClosedCandle,
        histories: &HashMap<Series, &[ClosedCandle]>,
        trusted_history: bool,
    ) -> Result<SeriesWrite, CheckpointError> {
        let series = (candle.product_id.clone(), candle.timeframe.clone());
        self.checkpoint_command(
            candle,
            histories.get(&series).copied(),
            FlushMode::Full,
            trusted_history,
        )
    }

    /// (history_key, ttl) for a series that just took a legacy full-send
    /// EVAL, for the post-pass side-key heal. None when the series cannot
    /// name a history key (unvalidated input that never got that far).
    fn eval_side_key(&self, series: &Series) -> Option<(String, i64)> {
        let interval = seconds(&series.1)?;
        let history_key = self.history_key(&series.0, &series.1).ok()?;
        Some((history_key, self.ttl_seconds.max(interval * 2)))
    }

    /// Side-key heal for full-send EVALs (correction 2): LRANGE each healed
    /// history, hash the ACTUAL stored raw strings with the identical
    /// length-framing, and SET the side key. The legacy UNION-merge can keep
    /// stored candles the caller no longer holds (trim, restart), so hashing
    /// the caller copy could make the side key lie; hashing what is stored
    /// cannot. Suffix convention (shared with the caller): the key attests
    /// the stored window MINUS its head, because the caller's provable
    /// overlap never covers an evicted head; the head's position is proven
    /// structurally instead. A failed SET is fail-safe, not fatal: the
    /// stale/missing side key just declines the next incremental (-1) and
    /// heals again (N3), so errors here are swallowed by design and retried
    /// by the protocol. Returns series successfully primed.
    async fn heal_side_keys(
        &mut self,
        healed: &[(Series, String, i64)],
        deadline: Option<tokio::time::Instant>,
    ) -> usize {
        if healed.is_empty() {
            return 0;
        }
        let mut reads = redis::pipe();
        for (_, history_key, _) in healed {
            reads.cmd("LRANGE").arg(history_key).arg(0).arg(-1);
        }
        let lists: Vec<Vec<String>> = match deadline {
            None => reads.query_async(&mut self.conn).await.unwrap_or_default(),
            Some(d) => {
                if tokio::time::Instant::now() >= d {
                    return 0;
                }
                tokio::time::timeout_at(d, reads.query_async::<Vec<Vec<String>>>(&mut self.conn))
                    .await
                    .ok()
                    .and_then(|r| r.ok())
                    .unwrap_or_default()
            }
        };
        let mut writes = redis::pipe();
        let mut primed = 0;
        let mut adopt: Vec<(&Series, &Vec<String>)> = Vec::new();
        for ((series, history_key, ttl), raw) in healed.iter().zip(lists.iter()) {
            adopt.push((series, raw));
            let suffix = raw.get(1..).unwrap_or_default();
            writes
                .cmd("SET")
                .arg(format!("{history_key}:h"))
                .arg(suffix_token(suffix))
                .arg("EX")
                .arg(*ttl);
            primed += 1;
        }
        if primed == 0 {
            return 0;
        }
        let ok: bool = match deadline {
            None => writes
                .query_async(&mut self.conn)
                .await
                .map(|_: ()| true)
                .unwrap_or(false),
            Some(d) => {
                if tokio::time::Instant::now() >= d {
                    return 0;
                }
                tokio::time::timeout_at(d, writes.query_async::<()>(&mut self.conn))
                    .await
                    .ok()
                    .and_then(|r| r.ok())
                    .is_some()
            }
        };
        if !ok {
            return 0;
        }
        for (series, raw) in adopt {
            self.adopt_descriptor(series, raw);
        }
        primed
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
        let borrowed: HashMap<Series, &[ClosedCandle]> = histories
            .iter()
            .map(|(series, history)| (series.clone(), history.as_slice()))
            .collect();
        self.forced_used_this_call = 0;
        // Every legacy full-send EVAL issued by this call, for the post-pass
        // side-key heal: (series, history_key, ttl). Plain SETs carry no
        // history list and need none.
        let mut full_sent: Vec<(Series, String, i64)> = Vec::new();
        let mut pending: Vec<PendingWrite> = Vec::with_capacity(candles.len());
        for candle in candles {
            let series = (candle.product_id.clone(), candle.timeframe.clone());
            let write = self.checkpoint_command(
                candle,
                histories.get(&series).map(Vec::as_slice),
                mode,
                false,
            )?;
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
        for &i in &direct {
            if pending[i].write.kind != SeriesWriteKind::Set {
                self.note_full_send(&pending[i].series);
                if let Some((history_key, ttl)) = self.eval_side_key(&pending[i].series) {
                    full_sent.push((pending[i].series.clone(), history_key, ttl));
                }
            }
        }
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
                } else if let Some(d) = pending[i].write.next_desc.clone() {
                    self.descriptors.insert(pending[i].series.clone(), d);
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
                let write = self.fallback_command(&pending[i].candle, &borrowed, false)?;
                cmds.push(write.cmd);
                if write.kind != SeriesWriteKind::Set {
                    self.note_full_send(&pending[i].series);
                    if let Some((history_key, ttl)) = self.eval_side_key(&pending[i].series) {
                        full_sent.push((pending[i].series.clone(), history_key, ttl));
                    }
                }
            }
            self.issue_batch(&cmds, false, deadline)
                .await
                .map_err(|source| CheckpointError::Batch {
                    failed_count,
                    source,
                })?;
            done += batch.len();
        }
        // Post-pass: every full-send EVAL above gets its side key healed from
        // the actual stored list (correction 2). Fail-safe on error (N3).
        self.heal_side_keys(&full_sent, deadline).await;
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
        let sample = batch_usec / batch_len.max(1) as u64;
        summary.eval_usecs.push(sample);
        // Labeled per-path copy of the same amortized sample (additive:
        // the unlabeled vector above is untouched).
        if kind == SeriesWriteKind::Incremental {
            summary.incremental_eval_usecs.push(sample);
        } else {
            summary.fallback_eval_usecs.push(sample);
        }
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
    ///
    /// Contract: each series' `histories` entry is its pre-image window
    /// (latest-excluded — see `checkpoint_command`). The service tick splits
    /// the unflushed latest out before calling.
    pub async fn save_checkpoints_isolated(
        &mut self,
        candles: &[ClosedCandle],
        histories: &HashMap<Series, Vec<ClosedCandle>>,
        timeout: Option<Duration>,
        mode: FlushMode,
    ) -> CheckpointFlushSummary {
        let borrowed: HashMap<Series, &[ClosedCandle]> = histories
            .iter()
            .map(|(series, history)| (series.clone(), history.as_slice()))
            .collect();
        self.save_checkpoints_isolated_inner(candles, &borrowed, timeout, mode, false)
            .await
    }

    /// Internal fast path. Call only with `CandleStore::history` slices:
    /// append validates strictly newer candles, replacement sorts and
    /// validates one series while rejecting duplicates, and history is
    /// private/read-only to callers. Public supplied histories always use
    /// the full strict validator.
    pub(crate) async fn save_checkpoints_isolated_trusted(
        &mut self,
        candles: &[ClosedCandle],
        histories: &HashMap<Series, &[ClosedCandle]>,
        timeout: Option<Duration>,
        mode: FlushMode,
    ) -> CheckpointFlushSummary {
        self.save_checkpoints_isolated_inner(candles, histories, timeout, mode, true)
            .await
    }

    async fn save_checkpoints_isolated_inner(
        &mut self,
        candles: &[ClosedCandle],
        histories: &HashMap<Series, &[ClosedCandle]>,
        timeout: Option<Duration>,
        mode: FlushMode,
        trusted_history: bool,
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
        self.forced_used_this_call = 0;
        self.full_send_bytes_this_call = 0;
        // Every legacy full-send EVAL issued by this call, for the post-pass
        // side-key heal: (series, history_key, ttl).
        let mut full_sent: Vec<(Series, String, i64)> = Vec::new();
        // Explicit full-send requests are consumed while planning; snapshot
        // so a budget-deferred series keeps its request for the next flush
        // instead of silently dropping a canonical correction.
        let requested_before = self.full_send_requested.clone();
        // Per-series validation: one command per valid series, poisoned
        // series recorded without touching the rest.
        let mut pending: Vec<PendingWrite> = Vec::with_capacity(candles.len());
        for candle in candles {
            let series = (candle.product_id.clone(), candle.timeframe.clone());
            match self.checkpoint_command(
                candle,
                histories.get(&series).copied(),
                mode,
                trusted_history,
            ) {
                Ok(write) => pending.push(PendingWrite {
                    series,
                    candle: candle.clone(),
                    write,
                }),
                Err(e) => summary.failed.push((series, e.to_string())),
            }
        }
        // Throttle (T-shadow-lua-hotpath): latest-only EVALs always flow;
        // full-window EVALs beyond the per-call byte budget wait for the
        // next flush. Plain SETs carry no EVAL and never consume budget.
        // Input order is kept (the service sorts), and the first full-send
        // always proceeds so one oversized window still drains.
        let mut direct: Vec<usize> = Vec::new();
        for (i, p) in pending.iter().enumerate() {
            if p.write.kind == SeriesWriteKind::Incremental {
                continue;
            }
            if p.write.kind != SeriesWriteKind::Set && !self.full_send_allowed(p.write.bytes) {
                if requested_before.contains(&p.series) {
                    self.full_send_requested.insert(p.series.clone());
                }
                summary.deferred.push(p.series.clone());
                continue;
            }
            direct.push(i);
        }
        for &i in &direct {
            let p = &pending[i];
            if p.write.kind != SeriesWriteKind::Incremental && p.write.kind != SeriesWriteKind::Set
            {
                self.note_full_send(&p.series);
                if let Some((history_key, ttl)) = self.eval_side_key(&p.series) {
                    full_sent.push((p.series.clone(), history_key, ttl));
                }
            }
        }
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
                        if pending[j].write.kind == SeriesWriteKind::Diverted
                            || pending[j].write.kind == SeriesWriteKind::Forced
                        {
                            summary.fallback += 1;
                        }
                        if pending[j].write.kind == SeriesWriteKind::Forced {
                            summary.forced_heals += 1;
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
                            if let Some(d) = pending[j].write.next_desc.clone() {
                                self.descriptors.insert(pending[j].series.clone(), d);
                            }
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
                match self.fallback_command(&pending[j].candle, histories, trusted_history) {
                    Ok(write) => {
                        // Heal full-sends share the throttle: a declined
                        // series that cannot heal now retries next tick
                        // (deferred, not failed). Plain SETs always flow.
                        if write.kind != SeriesWriteKind::Set
                            && !self.full_send_allowed(write.bytes)
                        {
                            summary.deferred.push(pending[j].series.clone());
                            continue;
                        }
                        cmds.push(write.cmd.clone());
                        heals.push((pending[j].series.clone(), write.kind, write.bytes));
                        if write.kind != SeriesWriteKind::Set {
                            self.note_full_send(&pending[j].series);
                            if let Some((history_key, ttl)) = self.eval_side_key(&pending[j].series)
                            {
                                full_sent.push((pending[j].series.clone(), history_key, ttl));
                            }
                        }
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
        // Post-pass: every full-send EVAL above gets its side key healed from
        // the actual stored list (correction 2). Fail-safe on error (N3):
        // the summary already credits the writes; a missed side key just
        // declines the next incremental and heals again.
        self.heal_side_keys(&full_sent, deadline).await;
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

    /// Raw stored history strings for one series (no decoding, no trimming).
    /// Used to hash exactly what is stored (N1); empty when nothing is there.
    async fn load_history_raw(
        &mut self,
        product_id: &str,
        timeframe: &str,
    ) -> Result<Vec<String>, CheckpointError> {
        let key = self.history_key(product_id, timeframe)?;
        Ok(redis::cmd("LRANGE")
            .arg(key)
            .arg(0)
            .arg(-1)
            .query_async(&mut self.conn)
            .await?)
    }

    /// Prime side keys after a restore (correction 3): hash the ACTUAL stored
    /// raw list per series and SET the side key — one cheap SET per series,
    /// no EVAL, no full-send. Suffix convention: the key attests the stored
    /// window minus its head (shared with the incremental caller). Missing
    /// lists are skipped (their first tick heals through the normal -1
    /// path); single-candle lists still prime (their suffix hash is the
    /// empty-window hash). Failures are fail-safe, not fatal: an unset side
    /// key just declines the next incremental and heals. Returns primed.
    pub async fn prime_side_keys(&mut self, series: &[(String, String)]) -> usize {
        let mut primed = 0;
        for (product_id, timeframe) in series {
            let ttl = match seconds(timeframe) {
                Some(interval) => self.ttl_seconds.max(interval * 2),
                None => continue,
            };
            let history_key = match self.history_key(product_id, timeframe) {
                Ok(key) => key,
                Err(_) => continue,
            };
            let raw = match self.load_history_raw(product_id, timeframe).await {
                Ok(raw) => raw,
                Err(_) => continue,
            };
            if raw.is_empty() {
                // An empty store attests nothing: drop any stale descriptor.
                self.descriptors
                    .remove(&(product_id.clone(), timeframe.clone()));
                continue;
            }
            let set: Result<(), redis::RedisError> = redis::cmd("SET")
                .arg(format!("{history_key}:h"))
                .arg(suffix_token(raw.get(1..).unwrap_or_default()))
                .arg("EX")
                .arg(ttl)
                .query_async(&mut self.conn)
                .await;
            if set.is_ok() {
                primed += 1;
                self.adopt_descriptor(&(product_id.clone(), timeframe.clone()), &raw);
            }
        }
        primed
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    struct NullConnection;

    impl ConnectionLike for NullConnection {
        fn req_packed_command<'a>(
            &'a mut self,
            _cmd: &'a redis::Cmd,
        ) -> futures_util::future::BoxFuture<'a, redis::RedisResult<redis::Value>> {
            Box::pin(async { Ok(redis::Value::Okay) })
        }

        fn req_packed_commands<'a>(
            &'a mut self,
            _pipeline: &'a redis::Pipeline,
            _offset: usize,
            _count: usize,
        ) -> futures_util::future::BoxFuture<'a, redis::RedisResult<Vec<redis::Value>>> {
            Box::pin(async { Ok(Vec::new()) })
        }

        fn get_db(&self) -> i64 {
            0
        }
    }

    fn planning_history(series: &Series, len: usize) -> Vec<ClosedCandle> {
        use rust_decimal::Decimal;
        (0..len)
            .map(|i| ClosedCandle {
                product_id: series.0.clone(),
                timeframe: series.1.clone(),
                start: i as i64 * 60,
                open: Decimal::ONE,
                high: Decimal::ONE,
                low: Decimal::ONE,
                close: Decimal::ONE,
                volume: Decimal::ONE,
                trade_count: 1,
                synthetic: false,
                synthetic_count: 0,
                synthetic_total: 0,
            })
            .collect()
    }

    #[test]
    fn current_incremental_validation_work_scales_with_retained_history() {
        let series = ("BTC-USD".to_string(), "ONE_MINUTE".to_string());
        let history = planning_history(&series, 16_384);
        HISTORY_VALIDATION_VISITS.with(|count| count.set(0));
        validate_history_for_checkpoint(&series, &history, Some(history.len()), i64::MAX, 60)
            .unwrap();
        let visits = HISTORY_VALIDATION_VISITS.with(std::cell::Cell::get);
        assert_eq!(visits, 2 * history.len());

        let mut malformed = history.clone();
        malformed[history.len() / 2].start += 1;
        assert!(
            validate_history_for_checkpoint(
                &series,
                &malformed,
                Some(malformed.len()),
                i64::MAX,
                60,
            )
            .is_err()
        );
    }

    #[test]
    fn trusted_incremental_work_is_bounded_and_anchor_search_is_logarithmic() {
        let series = ("BTC-USD".to_string(), "ONE_MINUTE".to_string());
        for len in [64, 1_024, 16_384] {
            let history = planning_history(&series, len);
            HISTORY_VALIDATION_VISITS.with(|count| count.set(0));
            validate_history_for_checkpoint(&series, &history, Some(history.len()), i64::MAX, 60)
                .unwrap();
            let strict_visits = HISTORY_VALIDATION_VISITS.with(std::cell::Cell::get);
            assert_eq!(strict_visits, 2 * len, "strict path at H={len}");

            HISTORY_VALIDATION_VISITS.with(|count| count.set(0));
            validate_history_for_checkpoint_trusted(
                &series,
                &history,
                Some(history.len()),
                i64::MAX,
                60,
            )
            .unwrap();
            let trusted_visits = HISTORY_VALIDATION_VISITS.with(std::cell::Cell::get);
            assert!(
                trusted_visits <= 2,
                "trusted validation at H={len}: {trusted_visits}"
            );

            HISTORY_ANCHOR_PROBES.with(|count| count.set(0));
            let target = len * 3 / 4;
            assert_eq!(
                find_history_anchor(&history, history[target].start, true),
                Some(target)
            );
            let probes = HISTORY_ANCHOR_PROBES.with(std::cell::Cell::get);
            assert!(
                probes <= usize::BITS as usize,
                "binary search at H={len}: {probes}"
            );
        }
    }

    #[test]
    fn trusted_and_public_checkpoint_commands_match_with_full_send_fallback() {
        let series = ("BTC-USD".to_string(), "ONE_MINUTE".to_string());
        let history = planning_history(&series, 32);
        let incoming = planning_history(&series, 33).pop().unwrap();
        let mut public_store =
            CandleCheckpointStore::new(NullConnection, 86_400, Namespace::python()).unwrap();
        let mut trusted_store =
            CandleCheckpointStore::new(NullConnection, 86_400, Namespace::python()).unwrap();
        let capacity = history.len() + 1;
        public_store
            .set_history_capacities(&[(series.clone(), capacity)])
            .unwrap();
        trusted_store
            .set_history_capacities(&[(series.clone(), capacity)])
            .unwrap();

        let public = public_store
            .checkpoint_command(
                &incoming,
                Some(history.as_slice()),
                FlushMode::Incremental,
                false,
            )
            .unwrap();
        let trusted = trusted_store
            .checkpoint_command(
                &incoming,
                Some(history.as_slice()),
                FlushMode::Incremental,
                true,
            )
            .unwrap();
        assert_eq!(
            public.cmd.get_packed_command(),
            trusted.cmd.get_packed_command()
        );
        assert_eq!(public.kind, trusted.kind);
        assert_eq!(public.next_desc, trusted.next_desc);

        let public_full = public_store
            .checkpoint_command(&incoming, Some(history.as_slice()), FlushMode::Full, false)
            .unwrap();
        let trusted_full = trusted_store
            .checkpoint_command(&incoming, Some(history.as_slice()), FlushMode::Full, true)
            .unwrap();
        assert_eq!(
            public_full.cmd.get_packed_command(),
            trusted_full.cmd.get_packed_command()
        );
    }

    #[test]
    fn incremental_shape_planning_encodes_bounded_rows_as_history_grows() {
        use rust_decimal::Decimal;

        let series = ("BTC-USD".to_string(), "ONE_MINUTE".to_string());
        for len in [64, 1_024, 16_384] {
            let history = planning_history(&series, len);
            for shape in [1u8, 3, 4] {
                let mut incoming = if shape == 4 {
                    history.last().unwrap().clone()
                } else {
                    planning_history(&series, len + 1).pop().unwrap()
                };
                if shape == 4 {
                    incoming.volume = Decimal::TWO;
                }
                let capacity = if shape == 3 { len } else { len + 1 };
                let mut trusted_store =
                    CandleCheckpointStore::new(NullConnection, 86_400, Namespace::python())
                        .unwrap();
                let mut public_store =
                    CandleCheckpointStore::new(NullConnection, 86_400, Namespace::python())
                        .unwrap();
                for store in [&mut trusted_store, &mut public_store] {
                    store
                        .set_history_capacities(&[(series.clone(), capacity)])
                        .unwrap();
                }

                CANDLE_ENCODE_CALLS.with(|count| count.set(0));
                HISTORY_VALIDATION_VISITS.with(|count| count.set(0));
                let trusted = trusted_store
                    .checkpoint_command(
                        &incoming,
                        Some(history.as_slice()),
                        FlushMode::Incremental,
                        true,
                    )
                    .unwrap();
                let trusted_encodes = CANDLE_ENCODE_CALLS.with(std::cell::Cell::get);
                let trusted_visits = HISTORY_VALIDATION_VISITS.with(std::cell::Cell::get);
                assert_eq!(
                    trusted.kind,
                    SeriesWriteKind::Incremental,
                    "shape {shape} H={len}"
                );
                assert!(
                    trusted_encodes <= 2 * TOKEN_SUFFIX_LEN + 1,
                    "shape {shape} encoded {trusted_encodes} candles at H={len}"
                );
                assert!(
                    trusted_visits <= 2,
                    "trusted validation at H={len}: {trusted_visits}"
                );

                CANDLE_ENCODE_CALLS.with(|count| count.set(0));
                HISTORY_VALIDATION_VISITS.with(|count| count.set(0));
                let public = public_store
                    .checkpoint_command(
                        &incoming,
                        Some(history.as_slice()),
                        FlushMode::Incremental,
                        false,
                    )
                    .unwrap();
                let public_encodes = CANDLE_ENCODE_CALLS.with(std::cell::Cell::get);
                let public_visits = HISTORY_VALIDATION_VISITS.with(std::cell::Cell::get);
                assert_eq!(public_visits, 2 * len, "public validation at H={len}");
                assert!(
                    public_encodes <= 2 * TOKEN_SUFFIX_LEN + 1,
                    "public incremental shape {shape} encoded {public_encodes} candles at H={len}"
                );
                assert_eq!(
                    trusted.cmd.get_packed_command(),
                    public.cmd.get_packed_command()
                );
                assert_eq!(trusted.next_desc, public.next_desc);
            }

            // Shape 5 catches up three closes. Its anchor is deliberately
            // near the tail, while projected edge metadata needs only the
            // two starts at the retained head.
            let incoming = planning_history(&series, len + 1).pop().unwrap();
            let mut trusted_store =
                CandleCheckpointStore::new(NullConnection, 86_400, Namespace::python()).unwrap();
            let mut public_store =
                CandleCheckpointStore::new(NullConnection, 86_400, Namespace::python()).unwrap();
            for store in [&mut trusted_store, &mut public_store] {
                store
                    .set_history_capacities(&[(series.clone(), len)])
                    .unwrap();
                store.descriptors.insert(
                    series.clone(),
                    FlushDescriptor {
                        hlen: len,
                        head: Some(history[0].start),
                        second: Some(history[1].start),
                        tail: history[len - 3].start,
                        tail_raw: encode_candle(&history[len - 3]).unwrap(),
                    },
                );
            }
            CANDLE_ENCODE_CALLS.with(|count| count.set(0));
            HISTORY_VALIDATION_VISITS.with(|count| count.set(0));
            HISTORY_ANCHOR_PROBES.with(|count| count.set(0));
            let trusted = trusted_store
                .checkpoint_command(
                    &incoming,
                    Some(history.as_slice()),
                    FlushMode::Incremental,
                    true,
                )
                .unwrap();
            let trusted_encodes = CANDLE_ENCODE_CALLS.with(std::cell::Cell::get);
            let trusted_visits = HISTORY_VALIDATION_VISITS.with(std::cell::Cell::get);
            let trusted_probes = HISTORY_ANCHOR_PROBES.with(std::cell::Cell::get);
            assert_eq!(trusted.kind, SeriesWriteKind::Incremental);
            assert!(trusted_encodes <= 2 * TOKEN_SUFFIX_LEN + 4);
            assert!(trusted_visits <= 2);
            assert!(
                trusted_probes <= len.ilog2() as usize + 1,
                "shape-5 probes at H={len}: {trusted_probes}"
            );

            CANDLE_ENCODE_CALLS.with(|count| count.set(0));
            HISTORY_VALIDATION_VISITS.with(|count| count.set(0));
            let public = public_store
                .checkpoint_command(
                    &incoming,
                    Some(history.as_slice()),
                    FlushMode::Incremental,
                    false,
                )
                .unwrap();
            assert_eq!(
                HISTORY_VALIDATION_VISITS.with(std::cell::Cell::get),
                2 * len
            );
            assert_eq!(
                trusted.cmd.get_packed_command(),
                public.cmd.get_packed_command()
            );
            assert_eq!(trusted.next_desc, public.next_desc);
        }
    }

    fn assert_stateless_shape_three_hashes_only_rows_retained_after_eviction(capacity: usize) {
        let series = ("BTC-USD".to_string(), "ONE_MINUTE".to_string());
        let history = planning_history(&series, capacity);
        let incoming = planning_history(&series, capacity + 1).pop().unwrap();
        let mut store =
            CandleCheckpointStore::new(NullConnection, 86_400, Namespace::python()).unwrap();
        store
            .set_history_capacities(&[(series.clone(), capacity)])
            .unwrap();

        // No descriptor: exercise the stateless shape-3 planner that
        // computes hashes directly from a full but small retained window.
        let actual = store
            .checkpoint_command(
                &incoming,
                Some(history.as_slice()),
                FlushMode::Incremental,
                true,
            )
            .unwrap();
        assert_eq!(actual.kind, SeriesWriteKind::Incremental);

        let prior_entries = history[1..]
            .iter()
            .map(encode_candle)
            .collect::<Result<Vec<_>, _>>()
            .unwrap();
        // Shape 3 evicts history[0], then the new stored window has
        // history[1..] plus the incoming candle. Its side hash excludes
        // that new head (history[1]), including at capacities 2 and 3.
        let mut retained_suffix = history[2..]
            .iter()
            .map(encode_candle)
            .collect::<Result<Vec<_>, _>>()
            .unwrap();
        let payload = encode_candle(&incoming).unwrap();
        retained_suffix.push(payload.clone());
        let expected = IncrementalCommand {
            key: store.checkpoint_key(&series.0, &series.1).unwrap(),
            history_key: store.history_key(&series.0, &series.1).unwrap(),
            capacity,
            ttl: 86_400,
            shape: 3,
            prior_hash: suffix_token(&prior_entries),
            history_len: capacity,
            head_start: Some(history[0].start),
            second_start: Some(history[1].start),
            tail_start: history.last().unwrap().start,
            payloads: vec![payload],
            new_hash: suffix_token(&retained_suffix),
            shape5_edges: None,
        };
        let expected = eval_command(expected.argv());
        assert_eq!(
            actual.cmd.get_packed_command(),
            expected.get_packed_command(),
            "wrong shape-3 suffix digest for capacity {capacity}"
        );
    }

    #[test]
    fn stateless_shape_three_capacity_two_hashes_only_retained_suffix() {
        assert_stateless_shape_three_hashes_only_rows_retained_after_eviction(2);
    }

    #[test]
    fn stateless_shape_three_capacity_three_hashes_only_retained_suffix() {
        assert_stateless_shape_three_hashes_only_rows_retained_after_eviction(3);
    }

    #[test]
    fn fnv_second_basis_is_documented() {
        assert_eq!(FNV_BASIS_2, FNV_BASIS_1 ^ 0x9E37_79B9);
    }

    /// T-cutover2 provenance bytes: Python==Rust on the optional v2 `e` key.
    /// The encoded literal was produced by Python `_encode_fields`.
    #[test]
    fn exchange_native_codec_matches_python_bytes() {
        use rust_decimal::Decimal;

        let candle = ClosedCandle {
            product_id: "BTC-USD".into(),
            timeframe: "FIVE_MINUTE".into(),
            start: 1767268800,
            open: Decimal::from(99),
            high: Decimal::from(101),
            low: Decimal::from(98),
            close: Decimal::from(100),
            volume: Decimal::from(2),
            trade_count: 1,
            synthetic: false,
            synthetic_count: 0,
            synthetic_total: 0,
        };
        // Flag off: byte-identical to before (no `e` key).
        assert_eq!(
            encode_candle_native(&candle, false).unwrap(),
            "{\"v\":2,\"s\":1767268800,\"o\":\"99\",\"h\":\"101\",\"l\":\"98\",\
             \"c\":\"100\",\"q\":\"2\",\"n\":1,\"x\":false,\"xn\":0,\"xt\":0}"
        );
        // Flag on: the optional `e` key, exactly as Python emits it.
        let native_bytes = "{\"v\":2,\"s\":1767268800,\"o\":\"99\",\"h\":\"101\",\"l\":\"98\",\
            \"c\":\"100\",\"q\":\"2\",\"n\":1,\"x\":false,\"xn\":0,\"xt\":0,\"e\":true}";
        assert_eq!(encode_candle_native(&candle, true).unwrap(), native_bytes);
        // Decode round-trips provenance alongside; absent `e` is provisional.
        let (back, native) = decode_candle_native("BTC-USD", "FIVE_MINUTE", native_bytes).unwrap();
        assert_eq!(back, candle);
        assert!(native);
        let (legacy, provisional) = decode_candle_native(
            "BTC-USD",
            "FIVE_MINUTE",
            "{\"v\":2,\"s\":1767268800,\"o\":\"99\",\"h\":\"101\",\"l\":\"98\",\
             \"c\":\"100\",\"q\":\"2\",\"n\":1,\"x\":false,\"xn\":0,\"xt\":0}",
        )
        .unwrap();
        assert_eq!(legacy, candle);
        assert!(!provisional);
        // A non-boolean `e` fails closed, like Python.
        assert!(
            decode_candle_native(
                "BTC-USD",
                "FIVE_MINUTE",
                "{\"v\":2,\"s\":1767268800,\"o\":\"99\",\"h\":\"101\",\"l\":\"98\",\
                 \"c\":\"100\",\"q\":\"2\",\"n\":1,\"x\":false,\"xn\":0,\"xt\":0,\"e\":1}"
            )
            .is_err()
        );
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
            shape: 3,
            prior_hash: "prior".to_string(),
            history_len: 1460,
            head_start: Some(1790006400),
            second_start: Some(1790006460),
            tail_start: 1790093760,
            payloads: vec!["payload".to_string()],
            new_hash: "new".to_string(),
            shape5_edges: None,
        }
        .argv();
        // Shapes 1-4 use 15 elements, 10 ARGV after the two KEYS: shape,
        // prior_hash, len, head, second, tail, candle, new hash, capacity,
        // ttl. Unused starts travel as "" so the Lua gate declines instead
        // of matching.
        assert_eq!(
            args,
            vec![
                "EVAL",
                SAVE_INCREMENTAL_LUA,
                "2",
                "ck",
                "hk",
                "3",
                "prior",
                "1460",
                "1790006400",
                "1790006460",
                "1790093760",
                "payload",
                "new",
                "1460",
                "86400"
            ]
        );
        let resend = IncrementalCommand {
            key: "ck".to_string(),
            history_key: "hk".to_string(),
            capacity: 1460,
            ttl: 86400,
            shape: 2,
            prior_hash: "prior".to_string(),
            history_len: 900,
            head_start: Some(1790006400),
            second_start: None,
            tail_start: 1790060400,
            payloads: vec!["payload".to_string()],
            new_hash: "prior".to_string(),
            shape5_edges: None,
        }
        .argv();
        assert_eq!(resend[8], "1790006400");
        assert_eq!(resend[9], "");
        assert_eq!(resend.len(), 15);
    }

    #[test]
    fn shape_five_argv_is_count_then_payloads() {
        let argv = IncrementalCommand {
            key: "ck".to_string(),
            history_key: "hk".to_string(),
            capacity: 1460,
            ttl: 86400,
            shape: 5,
            prior_hash: "prior".to_string(),
            history_len: 900,
            head_start: Some(10),
            second_start: None,
            tail_start: 20,
            payloads: vec!["a".into(), "b".into(), "c".into()],
            new_hash: "new".to_string(),
            shape5_edges: Some(("expected-head".into(), "expected-second".into())),
        }
        .argv();
        // EVAL script 2 ck hk | shape prior len head second tail | count
        // payloads... | new cap ttl | expected projected head, second.
        assert_eq!(
            argv[5..],
            [
                "5",
                "prior",
                "900",
                "10",
                "",
                "20",
                "3",
                "a",
                "b",
                "c",
                "new",
                "1460",
                "86400",
                "expected-head",
                "expected-second"
            ]
        );
    }

    #[test]
    fn suffix_token_covers_only_the_last_k_entries() {
        let entries: Vec<String> = (0..40).map(|i| format!("e{i}")).collect();
        let tail = &entries[40 - TOKEN_SUFFIX_LEN..];
        assert_eq!(suffix_token(&entries), history_hash(tail));
        // Older entries are probe-invisible by design.
        let mut changed = entries.clone();
        changed[0] = "other".to_string();
        assert_eq!(suffix_token(&changed), suffix_token(&entries));
        // Short windows hash whole.
        assert_eq!(suffix_token(&entries[..3]), history_hash(&entries[..3]));
        assert_eq!(suffix_token(&[]), history_hash(&[]));
    }

    /// Guard (T-shadow-lua-hotpath): the per-flush full-send budget defaults
    /// to a safe ceiling. Raising it re-opens the valkey hog, so a bump must
    /// update this bound deliberately, never by accident. Compile-time: a
    /// violating default breaks the build, not prod Redis.
    const _DEFAULT_BUDGET_IS_SAFE: () = {
        assert!(DEFAULT_MAX_FULL_SEND_BYTES_PER_FLUSH <= 1 << 20);
        assert!(DEFAULT_MAX_FULL_SEND_BYTES_PER_FLUSH >= 1 << 16);
    };

    #[test]
    fn default_full_send_budget_is_one_mib() {
        // The range bound above is compile-time (const-evaluated whether or
        // not it is referenced); this pins the exact default so any change
        // is a deliberate test edit.
        assert_eq!(DEFAULT_MAX_FULL_SEND_BYTES_PER_FLUSH, 1 << 20);
    }

    #[test]
    fn forced_heal_offsets_spread_across_the_interval() {
        let mut seen = std::collections::HashSet::new();
        let mut total = 0u64;
        for i in 0..500 {
            let offset = forced_heal_offset(&format!("P{i}-USD"), "ONE_MINUTE", 600);
            assert!(offset < 600);
            seen.insert(offset);
            total += offset;
        }
        // Deterministic spread, not a pile-up: ~340 of 500 sequential
        // series land on distinct phases (measured), averaging near the
        // interval middle. Bounds sit ~5 sigma out from the measured shape.
        assert!(seen.len() > 280, "offsets collapse: {}", seen.len());
        let mean = total as f64 / 500.0;
        assert!((250.0..=350.0).contains(&mean), "mean {mean}");
        assert_eq!(
            forced_heal_offset("A-USD", "ONE_MINUTE", 600),
            forced_heal_offset("A-USD", "ONE_MINUTE", 600)
        );
    }

    #[test]
    fn decide_shape_gates_everything_unprovable() {
        let at = |start: i64| ClosedCandle {
            product_id: "BTC-USD".to_string(),
            timeframe: "ONE_MINUTE".to_string(),
            start,
            open: rust_decimal::Decimal::ZERO,
            high: rust_decimal::Decimal::ZERO,
            low: rust_decimal::Decimal::ZERO,
            close: rust_decimal::Decimal::ZERO,
            volume: rust_decimal::Decimal::ZERO,
            trade_count: 0,
            synthetic: false,
            synthetic_count: 0,
            synthetic_total: 0,
        };
        let hist = |starts: &[i64]| starts.iter().map(|&s| at(s)).collect::<Vec<_>>();
        assert!(decide_shape(&at(60), &[], 1460, false).is_none());
        let h3: Vec<ClosedCandle> = hist(&[0, 60, 120]);
        assert_eq!(decide_shape(&at(180), &h3, 1460, false), Some(1));
        assert_eq!(decide_shape(&at(120), &h3, 1460, true), Some(2));
        assert_eq!(decide_shape(&at(120), &h3, 1460, false), Some(4));
        assert_eq!(decide_shape(&at(60), &h3, 1460, false), None);
        assert_eq!(decide_shape(&at(240), &h3, 1460, false), Some(1)); // sparse gap
        let full: Vec<ClosedCandle> = hist(&[0, 60]);
        assert_eq!(decide_shape(&at(120), &full, 2, false), Some(3));
        assert_eq!(decide_shape(&at(120), &full, 1, false), None);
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

    #[test]
    fn record_eval_labels_per_path_vectors() {
        // Labeled per-path timers (T-checkpoint-instrumentation): the legacy
        // unlabeled vector is untouched, and each amortized sample also lands
        // in exactly one kind-labeled vector (Set: neither).
        let mut summary = CheckpointFlushSummary::default();
        CandleCheckpointStore::<NullConnection>::record_eval(
            &mut summary,
            SeriesWriteKind::Incremental,
            10,
            100,
            2,
        );
        CandleCheckpointStore::<NullConnection>::record_eval(
            &mut summary,
            SeriesWriteKind::Diverted,
            10,
            100,
            2,
        );
        CandleCheckpointStore::<NullConnection>::record_eval(
            &mut summary,
            SeriesWriteKind::Forced,
            10,
            60,
            2,
        );
        CandleCheckpointStore::<NullConnection>::record_eval(
            &mut summary,
            SeriesWriteKind::Full,
            10,
            60,
            2,
        );
        CandleCheckpointStore::<NullConnection>::record_eval(
            &mut summary,
            SeriesWriteKind::Set,
            10,
            999,
            1,
        );
        assert_eq!(summary.eval_usecs, vec![50, 50, 30, 30]);
        assert_eq!(summary.incremental_eval_usecs, vec![50]);
        assert_eq!(summary.fallback_eval_usecs, vec![50, 30, 30]);
    }

    #[test]
    fn side_key_suffix_cannot_collide_with_a_series_key() {
        use crate::stream::timeframes::TIMEFRAMES;
        // The side key is `{history_key}:h`. It can never name a real
        // series: ':' is rejected in product ids, and no supported
        // timeframe ends in ":h" (so stripping the suffix never parses as a
        // valid product/timeframe pair either).
        assert!(!is_valid_product_id("BTC-USD:h"));
        assert!(!is_valid_product_id(":h"));
        assert!(!is_valid_product_id("BTC:h-USD"));
        assert!(is_valid_product_id("BTC-USD"));
        for (timeframe, _) in TIMEFRAMES {
            assert!(
                !timeframe.ends_with(":h"),
                "timeframe {timeframe} collides with the side-key suffix"
            );
            assert!(seconds(&format!("{timeframe}:h")).is_none());
        }
    }
}
