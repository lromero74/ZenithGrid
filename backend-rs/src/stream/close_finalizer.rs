//! Port of market_stream/close_finalizer.CanonicalCloseFinalizer: every live
//! one-minute close (and every quiet minute after a verified close) is
//! replaced by Coinbase's REST candle once published, under a per-minute
//! request cap. Python's stream histories are these canonical candles; the
//! live aggregate is only provisional.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet, VecDeque};

use chrono::{DateTime, TimeDelta, Utc};
use rust_decimal::Decimal;

use super::backfill::{BoundedCandleBackfill, MAX_CANDLES_PER_REQUEST};
use super::candle_store::Series;
use super::models::{ClosedCandle, is_native_timeframe, is_valid_product_id, ts};
use super::timeframes::seconds;
use crate::pyfmt::py_floordiv;

pub const CANONICAL_CLOSE_PUBLICATION_GRACE_SECONDS: i64 = 120;
pub const CANONICAL_CLOSE_LOOKBACK: i64 = 2;
pub const CANONICAL_CLOSE_CONFIRMATION_LOOKBACK: i64 = 1;
/// Publish between small request batches instead of holding a minute's allocation.
pub const CANONICAL_CLOSE_REQUESTS_PER_PASS: i64 = 24;
/// T-cutover2 native-canonical (Python NATIVE_CANONICAL_SLOW_SETTLE_SECONDS):
/// slow natives settle slower (>=1h waits longer for REST publication).
pub const NATIVE_CANONICAL_SLOW_SETTLE_SECONDS: i64 = 180;
/// T-cutover2 (Python NATIVE_CANONICAL_JITTER_SPREAD_SECONDS): ready_at spread
/// so hourly closes do not burst at once.
pub const NATIVE_CANONICAL_JITTER_SPREAD_SECONDS: i64 = 300;
const NO_CANDLES: &str = "REST backfill returned no candles";

/// zlib.crc32 (IEEE) of a short key, matching Python's jitter hash exactly.
fn crc32_ieee(key: &str) -> i64 {
    let mut crc: u32 = 0xFFFF_FFFF;
    for byte in key.bytes() {
        crc ^= u32::from(byte);
        for _ in 0..8 {
            let mask = (crc & 1).wrapping_neg();
            crc = (crc >> 1) ^ (0xEDB8_8320 & mask);
        }
    }
    i64::from(crc ^ 0xFFFF_FFFF)
}

/// Python `_canonical_pass_budgets`: one shared sizing helper so the
/// half-share quota cannot drift between the cap and the reservation.
fn canonical_pass_budgets(available: i64, native_ends_pending: bool) -> (i64, i64) {
    let native_budget = available / 2;
    if native_ends_pending {
        (available - native_budget, native_budget)
    } else {
        (available, native_budget)
    }
}

pub type CloseKey = (String, String, i64);

#[derive(Debug, Clone, PartialEq, Default)]
pub struct CanonicalCloseFinalization {
    pub finalized: Vec<ClosedCandle>,
    /// (raw live close, canonical reference)
    pub comparisons: Vec<(ClosedCandle, ClosedCandle)>,
    pub deferred: Vec<CloseKey>,
    pub skipped: Vec<CloseKey>,
}

#[derive(Debug, Clone)]
struct Pending {
    candle: ClosedCandle,
    ready_at: DateTime<Utc>,
    reference_attempts: u32,
    authoritative_empty_reference: bool,
    exact_reference_required: bool,
    reference_only: bool,
}

impl Pending {
    fn new(candle: ClosedCandle, ready_at: DateTime<Utc>) -> Self {
        Self {
            candle,
            ready_at,
            reference_attempts: 0,
            authoritative_empty_reference: false,
            exact_reference_required: false,
            reference_only: false,
        }
    }
}

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct FinalizerTelemetry {
    pub pending: usize,
    pub ready: usize,
    pub attempted: u64,
    pub finalized: u64,
    pub deferred: u64,
    pub capacity_deferred: u64,
    pub rest_errors: u64,
    pub exact_candle_missing: u64,
    pub requests: u64,
}

pub struct CanonicalCloseFinalizer {
    pub backfill: BoundedCandleBackfill,
    pub settle_delay_seconds: f64,
    pub retry_delay_seconds: f64,
    pub max_requests_per_minute: i64,
    pub max_reference_attempts: u32,
    native_canonical_enabled: bool,
    /// Series whose current prior close is exchange-native (Python's
    /// prior-candle `_exchange_native` flag; the struct shape is frozen by
    /// golden tests, so provenance travels alongside, byte-identically).
    native_prior_series: HashSet<Series>,
    pending: BTreeMap<CloseKey, Pending>,
    canonical_priors: HashMap<Series, ClosedCandle>,
    window_minute: Option<i64>,
    window_requests: i64,
    counters: FinalizerTelemetry,
    /// Rust-only diagnostics: the latest REST error messages (bounded).
    recent_errors: VecDeque<String>,
}

const RECENT_ERRORS: usize = 5;

fn delta(seconds: f64) -> TimeDelta {
    TimeDelta::microseconds((seconds * 1e6).round() as i64)
}

fn order_key(c: &ClosedCandle) -> (i64, String, i64) {
    (
        c.start,
        c.product_id.clone(),
        seconds(&c.timeframe).unwrap_or(0),
    )
}

impl CanonicalCloseFinalizer {
    pub fn new(
        backfill: BoundedCandleBackfill,
        settle_delay_seconds: f64,
        retry_delay_seconds: f64,
        max_requests_per_minute: i64,
        max_reference_attempts: u32,
    ) -> Result<Self, String> {
        if settle_delay_seconds < 0.0
            || retry_delay_seconds <= 0.0
            || max_requests_per_minute <= 0
            || max_reference_attempts == 0
        {
            return Err("canonical close delays must be positive".into());
        }
        Ok(Self {
            backfill,
            settle_delay_seconds,
            retry_delay_seconds,
            max_requests_per_minute,
            max_reference_attempts,
            native_canonical_enabled: false,
            native_prior_series: HashSet::new(),
            pending: BTreeMap::new(),
            canonical_priors: HashMap::new(),
            window_minute: None,
            window_requests: 0,
            counters: FinalizerTelemetry::default(),
            recent_errors: VecDeque::new(),
        })
    }

    pub fn pending_series(&self) -> BTreeSet<Series> {
        self.pending
            .keys()
            .map(|(p, t, _)| (p.clone(), t.clone()))
            .collect()
    }

    pub fn ready_at(&self) -> Option<DateTime<Utc>> {
        self.pending.values().map(|p| p.ready_at).min()
    }

    /// Canonical-close queue and outcome counters for stream health.
    pub fn telemetry(&self, now: DateTime<Utc>) -> FinalizerTelemetry {
        FinalizerTelemetry {
            pending: self.pending.len(),
            ready: self.pending.values().filter(|p| p.ready_at <= now).count(),
            ..self.counters.clone()
        }
    }

    /// The latest REST error messages, oldest first (diagnostics only).
    pub fn recent_errors(&self) -> Vec<String> {
        self.recent_errors.iter().cloned().collect()
    }

    /// Restore verified prior closes so quiet windows can resume after restart.
    pub fn seed_canonical_priors(&mut self, candles: &[ClosedCandle]) -> usize {
        let mut restored = 0;
        for c in candles.iter().filter(|c| c.timeframe == "ONE_MINUTE") {
            let key = (c.product_id.clone(), c.timeframe.clone());
            if self
                .canonical_priors
                .get(&key)
                .is_none_or(|p| c.start >= p.start)
            {
                self.canonical_priors.insert(key, c.clone());
                restored += 1;
            }
        }
        restored
    }

    pub fn queue_canonical_closes(
        &mut self,
        candles: &[ClosedCandle],
        queued_at: DateTime<Utc>,
    ) -> Result<(), String> {
        let ready_at = queued_at + delta(self.settle_delay_seconds);
        for c in candles {
            if seconds(&c.timeframe).is_none() {
                return Err("canonical close timeframe is invalid".into());
            }
            if c.timeframe != "ONE_MINUTE" {
                continue;
            }
            let key = (c.product_id.clone(), c.timeframe.clone(), c.start);
            if self.pending.get(&key).is_none_or(|p| p.reference_only) {
                self.pending.insert(key, Pending::new(c.clone(), ready_at));
            }
        }
        Ok(())
    }

    /// T-cutover2 seq1038: enable the dormant native-canonical path. Off by
    /// default; nothing is enabled by constructing the finalizer.
    pub fn set_native_canonical_enabled(&mut self, enabled: bool) {
        self.native_canonical_enabled = enabled;
    }

    #[cfg(test)]
    pub(crate) fn native_canonical_enabled(&self) -> bool {
        self.native_canonical_enabled
    }

    /// Restore verified native slow closes so attested-empty checks resume
    /// after restart (Python seed_canonical_priors' native branch). Only
    /// exchange-native closes are restored; anything else is skipped.
    pub fn seed_native_priors(&mut self, candles: &[(ClosedCandle, bool)]) -> usize {
        let mut restored = 0;
        for (c, _) in candles.iter().filter(|(c, native)| {
            *native
                && self.native_canonical_enabled
                && c.timeframe != "ONE_MINUTE"
                && is_native_timeframe(&c.timeframe)
        }) {
            let key = (c.product_id.clone(), c.timeframe.clone());
            if self
                .canonical_priors
                .get(&key)
                .is_none_or(|p| c.start >= p.start)
            {
                self.canonical_priors.insert(key.clone(), c.clone());
                self.native_prior_series.insert(key);
                restored += 1;
            }
        }
        restored
    }

    /// Queue the last closed window of each native slow series for REST fetch
    /// (Python queue_native_closes). The snapshot carries provenance alongside
    /// each candle as (candle, exchange_native); None when the window was
    /// never built.
    pub fn queue_native_closes(
        &mut self,
        closes: &HashMap<Series, Option<(ClosedCandle, bool)>>,
        now: DateTime<Utc>,
    ) -> Result<(), String> {
        for ((product_id, timeframe), slot) in closes {
            let Some(interval) = seconds(timeframe) else {
                return Err("canonical close timeframe is invalid".into());
            };
            if timeframe == "ONE_MINUTE" || !is_native_timeframe(timeframe) {
                continue;
            }
            let window_start = py_floordiv(ts(&now), interval as f64) as i64 * interval - interval;
            if window_start < 0 {
                continue;
            }
            let key = (product_id.clone(), timeframe.clone(), window_start);
            if self.pending.contains_key(&key) {
                continue;
            }
            let matched = |candle: &ClosedCandle| {
                candle.product_id == *product_id
                    && candle.timeframe == *timeframe
                    && candle.start == window_start
            };
            if slot
                .as_ref()
                .is_some_and(|(candle, native)| matched(candle) && *native)
            {
                continue;
            }
            let (candle, reference_only) = match slot {
                Some((candle, _)) if matched(candle) => (candle.clone(), false),
                // The candidate identifies a window, not a market observation.
                _ => (
                    ClosedCandle {
                        product_id: product_id.clone(),
                        timeframe: timeframe.clone(),
                        start: window_start,
                        open: Decimal::ONE,
                        high: Decimal::ONE,
                        low: Decimal::ONE,
                        close: Decimal::ONE,
                        volume: Decimal::ZERO,
                        trade_count: 0,
                        synthetic: true,
                        synthetic_count: 0,
                        synthetic_total: 0,
                    },
                    true,
                ),
            };
            let settle = if interval >= 3600 {
                NATIVE_CANONICAL_SLOW_SETTLE_SECONDS
            } else {
                CANONICAL_CLOSE_PUBLICATION_GRACE_SECONDS
            };
            let jitter = crc32_ieee(&format!("{product_id}:{timeframe}"))
                % NATIVE_CANONICAL_JITTER_SPREAD_SECONDS;
            let ready_at = DateTime::from_timestamp(window_start + interval + settle + jitter, 0)
                .ok_or("native close ready time out of range")?;
            self.pending.insert(
                key,
                Pending {
                    reference_only,
                    ..Pending::new(candle, ready_at)
                },
            );
        }
        Ok(())
    }

    /// Flat exchange-attested candle for a quiet native window (Python
    /// _attested_empty_native_close). Only the prior NATIVE close may attest
    /// emptiness, never a rolled candle.
    fn attested_empty_native_close(
        &self,
        product_id: &str,
        timeframe: &str,
        start: i64,
    ) -> Option<ClosedCandle> {
        let key = (product_id.to_string(), timeframe.to_string());
        let prior = self.canonical_priors.get(&key)?;
        let interval = seconds(timeframe)?;
        if !self.native_prior_series.contains(&key) || prior.start != start - interval {
            return None;
        }
        Some(ClosedCandle {
            product_id: key.0,
            timeframe: key.1,
            start,
            open: prior.close,
            high: prior.close,
            low: prior.close,
            close: prior.close,
            volume: Decimal::ZERO,
            trade_count: 0,
            synthetic: true,
            synthetic_count: 0,
            synthetic_total: 0,
        })
    }

    /// Queue bounded REST-only verification of quiet minutes; placeholder
    /// prices are never published (only REST plus a verified prior may).
    pub fn queue_quiet_closes(
        &mut self,
        products: &[String],
        queued_at: DateTime<Utc>,
        close_watermarks: &HashMap<String, Option<DateTime<Utc>>>,
    ) -> Result<(), String> {
        if products.iter().any(|p| !is_valid_product_id(p)) {
            return Err("quiet close products are invalid".into());
        }
        let wanted: HashSet<&String> = products.iter().collect();
        let start = (py_floordiv(ts(&queued_at) - self.settle_delay_seconds, 60.0) as i64 - 1) * 60;
        self.canonical_priors.retain(|k, _| wanted.contains(&k.0));
        self.pending
            .retain(|k, p| wanted.contains(&k.0) && (!p.reference_only || k.2 >= start));
        if start < 0 {
            return Ok(());
        }
        let sorted: BTreeSet<&String> = wanted.into_iter().collect();
        for product in sorted {
            let Some(Some(watermark)) = close_watermarks.get(product) else {
                continue;
            };
            if ts(watermark) < (start + 60) as f64 {
                continue;
            }
            let Some(prior) = self
                .canonical_priors
                .get(&(product.clone(), "ONE_MINUTE".into()))
            else {
                continue; // no verified price to carry forward
            };
            if prior.start >= start {
                continue;
            }
            let one = Decimal::ONE;
            let marker = ClosedCandle {
                product_id: product.clone(),
                timeframe: "ONE_MINUTE".into(),
                start,
                open: one,
                high: one,
                low: one,
                close: one,
                volume: Decimal::ZERO,
                trade_count: 0,
                synthetic: true,
                synthetic_count: 0,
                synthetic_total: 0,
            };
            self.pending
                .entry((product.clone(), "ONE_MINUTE".into(), start))
                .or_insert_with(|| Pending {
                    reference_only: true,
                    ..Pending::new(marker, queued_at)
                });
        }
        Ok(())
    }

    /// Combine ready minutes of each series into bounded reference windows.
    fn ready_close_batches(&self, now: DateTime<Utc>) -> BTreeMap<i64, Vec<Pending>> {
        let mut by_series: BTreeMap<Series, Vec<Pending>> = BTreeMap::new();
        let mut by_end: BTreeMap<i64, Vec<Pending>> = BTreeMap::new();
        for p in self.pending.values().filter(|p| p.ready_at <= now) {
            let interval = seconds(&p.candle.timeframe).unwrap();
            if p.authoritative_empty_reference || p.exact_reference_required {
                // Exact empty-reference retries stay separate so an older quiet
                // minute cannot invalidate a newer populated window.
                by_end
                    .entry(p.candle.start + interval)
                    .or_default()
                    .push(p.clone());
            } else {
                by_series
                    .entry((p.candle.product_id.clone(), p.candle.timeframe.clone()))
                    .or_default()
                    .push(p.clone());
            }
        }
        for mut candidates in by_series.into_values() {
            candidates.sort_by_key(|p| std::cmp::Reverse(p.candle.start));
            let mut end: Option<i64> = None;
            for p in candidates {
                let interval = seconds(&p.candle.timeframe).unwrap();
                if end.is_none_or(|e| e - p.candle.start > MAX_CANDLES_PER_REQUEST * interval) {
                    end = Some(p.candle.start + interval);
                }
                by_end.entry(end.unwrap()).or_default().push(p);
            }
        }
        by_end
    }

    pub async fn finalize_ready_candles(
        &mut self,
        now: DateTime<Utc>,
        request_limit: Option<i64>,
    ) -> Result<CanonicalCloseFinalization, String> {
        if request_limit.is_some_and(|l| l < 0) {
            return Err("canonical close request limit must be a non-negative integer".into());
        }
        let minute = py_floordiv(ts(&now), 60.0) as i64;
        if self.window_minute != Some(minute) {
            self.window_minute = Some(minute);
            self.window_requests = 0;
        }
        let mut available = CANONICAL_CLOSE_REQUESTS_PER_PASS
            .min((self.max_requests_per_minute - self.window_requests).max(0));
        if let Some(limit) = request_limit {
            available = available.min(limit);
        }
        let by_end = self.ready_close_batches(now);
        let native_enabled = self.native_canonical_enabled;
        let mut ends: Vec<i64> = by_end.keys().copied().collect();
        ends.sort_by_key(|end| {
            let batch = &by_end[end];
            // 1m ends first so slow natives can never starve them; within
            // native-only ends, slowest timeframe first (Python _ordered_close_ends).
            let native_only =
                native_enabled && batch.iter().all(|p| p.candle.timeframe != "ONE_MINUTE");
            let slowest = batch
                .iter()
                .filter_map(|p| seconds(&p.candle.timeframe))
                .max()
                .unwrap_or(0);
            let has_empty_retry = batch.iter().any(|p| p.authoritative_empty_reference);
            (
                native_only,
                !has_empty_retry,
                std::cmp::Reverse(if native_only { slowest } else { 0 }),
                std::cmp::Reverse(*end),
            )
        });

        let native_ends_pending = native_enabled
            && by_end
                .values()
                .any(|batch| batch.iter().all(|p| p.candle.timeframe != "ONE_MINUTE"));
        let (one_minute_cap, native_budget) =
            canonical_pass_budgets(available, native_ends_pending);
        let (mut native_spent, mut one_minute_spent) = (0i64, 0i64);

        let (mut finalized, mut comparisons) = (Vec::new(), Vec::new());
        let (mut deferred, mut skipped) = (Vec::new(), Vec::new());
        'ends: for end in ends {
            if available <= 0 {
                break;
            }
            let batch_native = native_enabled
                && by_end[&end]
                    .iter()
                    .all(|p| p.candle.timeframe != "ONE_MINUTE");
            if batch_native && native_spent >= native_budget {
                continue;
            }
            if !batch_native && one_minute_spent >= one_minute_cap {
                continue;
            }
            let spent_before = self.counters.requests;
            let (priority, fresh): (Vec<Pending>, Vec<Pending>) = by_end[&end]
                .iter()
                .cloned()
                .partition(|p| p.authoritative_empty_reference);
            for candidates in [priority, fresh] {
                if candidates.is_empty() || available <= 0 {
                    continue;
                }
                if !batch_native && one_minute_spent >= one_minute_cap {
                    continue;
                }
                let mut requirements: BTreeMap<Series, i64> = BTreeMap::new();
                for c in &candidates {
                    let key = (c.candle.product_id.clone(), c.candle.timeframe.clone());
                    let span =
                        (end - c.candle.start).div_euclid(seconds(&c.candle.timeframe).unwrap());
                    let r = requirements
                        .entry(key)
                        .or_insert(CANONICAL_CLOSE_CONFIRMATION_LOOKBACK);
                    *r = (*r).max(span);
                }
                let mut prior_candles: HashMap<Series, ClosedCandle> = HashMap::new();
                let keys: Vec<Series> = requirements.keys().cloned().collect();
                for key in keys {
                    if native_enabled && key.1 != "ONE_MINUTE" {
                        // Native continuity is window-anchored, not 1m-anchored.
                        continue;
                    }
                    let prior = self.canonical_priors.get(&key);
                    let continuity = prior.map_or(0, |p| (end - p.start - 60).div_euclid(60));
                    if 0 < continuity && continuity <= MAX_CANDLES_PER_REQUEST {
                        let count = requirements[&key].max(continuity);
                        requirements.insert(key.clone(), count);
                        let prior = prior.unwrap();
                        if end - count * 60 == prior.start + 60 {
                            prior_candles.insert(key.clone(), prior.clone());
                        }
                    }
                    if !prior_candles.contains_key(&key)
                        && candidates
                            .iter()
                            .any(|c| c.reference_only && c.candle.product_id == key.0)
                    {
                        let r = requirements.get_mut(&key).unwrap();
                        *r = (*r).max(CANONICAL_CLOSE_LOOKBACK);
                    }
                }
                let limit = if batch_native {
                    available.min(self.backfill.max_requests_per_run)
                } else {
                    available
                        .min(self.backfill.max_requests_per_run)
                        .min(one_minute_cap - one_minute_spent)
                };
                // Series with an unconfirmed quiet minute have no candle yet and
                // block evaluation; minutes the stream already built only need
                // confirmation. Under REST capacity limits fill the holes first.
                let hole_keys: HashSet<Series> = candidates
                    .iter()
                    .filter(|c| c.reference_only)
                    .map(|c| (c.candle.product_id.clone(), c.candle.timeframe.clone()))
                    .collect();
                let result = self
                    .backfill
                    .backfill_requirements(
                        &requirements,
                        end,
                        &HashMap::new(),
                        &HashMap::new(),
                        &prior_candles,
                        &hole_keys,
                        &HashSet::new(),
                        Some(limit),
                        None,
                    )
                    .await?;
                let used = result.request_count as i64;
                self.window_requests += used;
                self.counters.requests += used as u64;
                available = (available - used).max(0);
                if !batch_native {
                    one_minute_spent += used;
                }
                let capacity_deferred: HashSet<&Series> = result.deferred.iter().collect();
                // Keep validated intermediate minutes too: quiet minutes have no
                // raw close but downstream history needs their fills.
                for (key, references) in &result.completed {
                    if !requirements.contains_key(key) {
                        continue;
                    }
                    finalized.extend(references.iter().cloned());
                    if let Some(newest) = references.iter().max_by_key(|c| c.start)
                        && self
                            .canonical_priors
                            .get(key)
                            .is_none_or(|p| newest.start >= p.start)
                    {
                        self.canonical_priors.insert(key.clone(), newest.clone());
                        // REST references are provisional, never native.
                        self.native_prior_series.remove(key);
                    }
                }
                for original in candidates {
                    self.counters.attempted += 1;
                    let mut candidate = original;
                    let key = (
                        candidate.candle.product_id.clone(),
                        candidate.candle.timeframe.clone(),
                    );
                    let pending_key = (key.0.clone(), key.1.clone(), candidate.candle.start);
                    if candidate.reference_only
                        && let Some(current) = self.pending.get(&pending_key)
                        && !current.reference_only
                    {
                        if current.ready_at > now {
                            continue;
                        }
                        candidate = current.clone();
                    }
                    let raw = candidate.candle.clone();
                    let reference = result
                        .completed
                        .get(&key)
                        .and_then(|refs| refs.iter().find(|c| c.start == raw.start));
                    if let Some(reference) = reference {
                        self.counters.finalized += 1;
                        if !candidate.reference_only {
                            comparisons.push((raw, reference.clone()));
                        }
                        self.pending.remove(&pending_key);
                        continue;
                    }
                    let error = result.errors.get(&key);
                    let empty = error.is_some_and(|e| e.starts_with(NO_CANDLES));
                    // Quiet native window attested by the prior NATIVE close.
                    if empty
                        && native_enabled
                        && key.1 != "ONE_MINUTE"
                        && is_native_timeframe(&key.1)
                        && let Some(attested) =
                            self.attested_empty_native_close(&key.0, &key.1, raw.start)
                    {
                        self.counters.finalized += 1;
                        finalized.push(attested.clone());
                        if self
                            .canonical_priors
                            .get(&key)
                            .is_none_or(|p| attested.start >= p.start)
                        {
                            self.canonical_priors.insert(key.clone(), attested);
                            self.native_prior_series.insert(key.clone());
                        }
                        self.pending.remove(&pending_key);
                        continue;
                    }
                    let attempts = candidate.reference_attempts + u32::from(empty);
                    if empty && attempts >= self.max_reference_attempts {
                        skipped.push(pending_key.clone());
                        self.pending.remove(&pending_key);
                        continue;
                    }
                    deferred.push(pending_key.clone());
                    self.counters.deferred += 1;
                    if capacity_deferred.contains(&key) {
                        self.counters.capacity_deferred += 1;
                    } else if let Some(error) = error {
                        self.counters.rest_errors += 1;
                        if self.recent_errors.len() == RECENT_ERRORS {
                            self.recent_errors.pop_front();
                        }
                        self.recent_errors
                            .push_back(format!("{}/{}: {error}", key.0, key.1));
                    } else {
                        self.counters.exact_candle_missing += 1;
                    }
                    self.pending.insert(
                        pending_key,
                        Pending {
                            candle: raw,
                            ready_at: now + delta(self.retry_delay_seconds),
                            reference_attempts: attempts,
                            authoritative_empty_reference: candidate.authoritative_empty_reference
                                || empty,
                            exact_reference_required: candidate.exact_reference_required
                                || error.is_some_and(|e| e.contains("prior close")),
                            reference_only: candidate.reference_only,
                        },
                    );
                }
                if used == 0 {
                    break 'ends;
                }
            }
            if batch_native {
                native_spent += (self.counters.requests - spent_before) as i64;
            }
        }
        // Later references for the same candle replace earlier ones.
        let unique: BTreeMap<(i64, String, i64), ClosedCandle> =
            finalized.into_iter().map(|c| (order_key(&c), c)).collect();
        comparisons.sort_by_key(|(raw, _)| order_key(raw));
        deferred.sort();
        skipped.sort();
        Ok(CanonicalCloseFinalization {
            finalized: unique.into_values().collect(),
            comparisons,
            deferred,
            skipped,
        })
    }
}

#[cfg(test)]
mod native_canonical_parity_tests {
    //! Python==Rust parity for the native-canonical mirror (T-native-mirror).
    //! Every literal below was produced by executing the authoritative Python
    //! (backend/app/market_stream/close_finalizer.py); the Python side pins
    //! the same literals in
    //! backend/tests/market_stream/test_native_canonical_parity.py.

    use std::collections::HashMap;
    use std::sync::{Arc, Mutex};

    use chrono::{DateTime, TimeZone, Utc};
    use serde_json::json;

    use super::*;
    use crate::stream::backfill::{Fetcher, Owner, Window};

    fn candle(product: &str, timeframe: &str, start: i64, close: &str) -> ClosedCandle {
        let price: Decimal = close.parse().unwrap();
        ClosedCandle {
            product_id: product.into(),
            timeframe: timeframe.into(),
            start,
            open: price,
            high: price,
            low: price,
            close: price,
            volume: Decimal::ONE,
            trade_count: 1,
            synthetic: false,
            synthetic_count: 0,
            synthetic_total: 0,
        }
    }

    /// Stub REST: every requested window comes back fully covered, except
    /// windows of the quiet series, which come back empty (a quiet window).
    fn stub_fetcher(
        quiet_product: &str,
        quiet_timeframe: &str,
    ) -> (Fetcher, Arc<Mutex<Vec<Window>>>) {
        let requested: Arc<Mutex<Vec<Window>>> = Arc::default();
        let (qp, qt) = (quiet_product.to_string(), quiet_timeframe.to_string());
        let q = requested.clone();
        let fetcher: Fetcher = Arc::new(move |window: Window| {
            let (product, start, end, timeframe) = window.clone();
            let (qp, qt) = (qp.clone(), qt.clone());
            q.lock().unwrap().push(window);
            Box::pin(async move {
                if product == qp && timeframe == qt {
                    return Ok(vec![]);
                }
                let interval = super::super::timeframes::seconds(&timeframe).unwrap();
                let mut rows = Vec::new();
                let mut s = start;
                while s < end {
                    rows.push(json!({"start": s, "open": "100", "high": "100",
                        "low": "100", "close": "100", "volume": "1"}));
                    s += interval;
                }
                Ok(rows)
            })
        });
        (fetcher, requested)
    }

    fn finalizer_with_stub(
        quiet_product: &str,
        quiet_timeframe: &str,
    ) -> (CanonicalCloseFinalizer, Arc<Mutex<Vec<Window>>>) {
        let (fetcher, requested) = stub_fetcher(quiet_product, quiet_timeframe);
        let backfill = BoundedCandleBackfill::new(fetcher, 1, 100, None, Owner::Canonical).unwrap();
        let mut finalizer = CanonicalCloseFinalizer::new(backfill, 120.0, 5.0, 48, 3).unwrap();
        finalizer.set_native_canonical_enabled(true);
        (finalizer, requested)
    }

    #[test]
    fn pass_budgets_match_python() {
        // Python _canonical_pass_budgets vectors.
        assert_eq!(canonical_pass_budgets(24, true), (12, 12));
        assert_eq!(canonical_pass_budgets(24, false), (24, 12));
        assert_eq!(canonical_pass_budgets(1, true), (1, 0));
    }

    #[test]
    fn native_queue_math_matches_python() {
        // Python queue_native_closes vectors at now=2026-10-04T12:00:00Z.
        let now = Utc.with_ymd_and_hms(2026, 10, 4, 12, 0, 0).unwrap();
        let mut finalizer = finalizer_with_stub("", "").0;
        let mut closes = HashMap::new();
        closes.insert(("BTC-USD".to_string(), "FIVE_MINUTE".to_string()), None);
        closes.insert(("ETH-USD".to_string(), "ONE_HOUR".to_string()), None);
        finalizer.queue_native_closes(&closes, now).unwrap();
        let btc = ("BTC-USD".to_string(), "FIVE_MINUTE".to_string(), 1791114900);
        let eth = ("ETH-USD".to_string(), "ONE_HOUR".to_string(), 1791111600);
        assert!(finalizer.pending.contains_key(&btc));
        assert!(finalizer.pending.contains_key(&eth));
        assert_eq!(
            finalizer.pending[&btc].ready_at,
            DateTime::from_timestamp(1791115618, 0).unwrap()
        );
        assert_eq!(
            finalizer.pending[&eth].ready_at,
            DateTime::from_timestamp(1791115637, 0).unwrap()
        );
        assert!(finalizer.pending[&btc].reference_only);
    }

    #[test]
    fn already_native_windows_are_not_requeued() {
        let now = Utc.with_ymd_and_hms(2026, 10, 4, 12, 0, 0).unwrap();
        let mut finalizer = finalizer_with_stub("", "").0;
        let mut closes = HashMap::new();
        closes.insert(
            ("BTC-USD".to_string(), "FIVE_MINUTE".to_string()),
            Some((candle("BTC-USD", "FIVE_MINUTE", 1791114900, "100"), true)),
        );
        finalizer.queue_native_closes(&closes, now).unwrap();
        assert!(finalizer.pending.is_empty());
    }

    #[tokio::test]
    async fn one_minute_ends_first_and_slowest_native_first() {
        // Python _ordered_close_ends vector [1000, 3600, 1200]: the 1m end
        // first, then the slower native end before the faster one. Staggered
        // queue times give distinct ends: 1m@12:00, 5m@11:55, 1h@11:00.
        let (mut finalizer, requested) = finalizer_with_stub("", "");
        finalizer
            .queue_canonical_closes(
                &[candle("P-USD", "ONE_MINUTE", 1791115140, "100")],
                Utc.with_ymd_and_hms(2026, 10, 3, 12, 0, 0).unwrap(),
            )
            .unwrap();
        let mut closes_5m = HashMap::new();
        closes_5m.insert(("P-USD".to_string(), "FIVE_MINUTE".to_string()), None);
        finalizer
            .queue_native_closes(
                &closes_5m,
                Utc.with_ymd_and_hms(2026, 10, 4, 11, 57, 0).unwrap(),
            )
            .unwrap();
        let mut closes_1h = HashMap::new();
        closes_1h.insert(("P-USD".to_string(), "ONE_HOUR".to_string()), None);
        finalizer
            .queue_native_closes(
                &closes_1h,
                Utc.with_ymd_and_hms(2026, 10, 4, 11, 30, 0).unwrap(),
            )
            .unwrap();
        let late = DateTime::from_timestamp(1791120000, 0).unwrap();
        finalizer.finalize_ready_candles(late, None).await.unwrap();
        let ends: Vec<i64> = requested.lock().unwrap().iter().map(|w| w.2).collect();
        assert_eq!(ends, vec![1791115200, 1791111600, 1791114900]);
    }

    #[tokio::test]
    async fn natives_share_the_first_pass_under_a_large_1m_backlog() {
        let (mut finalizer, _) = finalizer_with_stub("", "");
        let queued_at = Utc.with_ymd_and_hms(2026, 10, 2, 12, 0, 0).unwrap();
        let base = 1789996800i64;
        let mut ones = Vec::new();
        for p in 0..20 {
            for i in 0..400 {
                ones.push(candle(
                    &format!("P{p:02}-USD"),
                    "ONE_MINUTE",
                    base - 60 * i,
                    "100",
                ));
            }
        }
        finalizer.queue_canonical_closes(&ones, queued_at).unwrap();
        let now = Utc.with_ymd_and_hms(2026, 10, 4, 12, 0, 0).unwrap();
        let mut closes = HashMap::new();
        for p in 0..20 {
            closes.insert((format!("P{p:02}-USD"), "FIVE_MINUTE".to_string()), None);
        }
        finalizer.queue_native_closes(&closes, now).unwrap();
        let late = DateTime::from_timestamp(1791115800, 0).unwrap();
        let first = finalizer.finalize_ready_candles(late, None).await.unwrap();
        // The reservation leaves half of the very first pass for natives.
        assert!(first.finalized.iter().any(|c| c.timeframe != "ONE_MINUTE"));
        assert!(first.finalized.iter().any(|c| c.timeframe == "ONE_MINUTE"));
        let mut pass = 1;
        while !finalizer.pending.is_empty() && pass < 10 {
            let at = DateTime::from_timestamp(1791115800 + pass as i64 * 61, 0).unwrap();
            finalizer.finalize_ready_candles(at, None).await.unwrap();
            pass += 1;
        }
        assert!(finalizer.pending.is_empty());
    }

    #[tokio::test]
    async fn quiet_native_window_is_attested_by_the_prior_native_close() {
        // Python vector: prior 5m close 101 at 1791114600 attests the quiet
        // 1791114900 window as a flat synthetic native candle.
        let (mut finalizer, _) = finalizer_with_stub("BTC-USD", "FIVE_MINUTE");
        assert_eq!(
            finalizer
                .seed_native_priors(&[(candle("BTC-USD", "FIVE_MINUTE", 1791114600, "101"), true)]),
            1
        );
        let now = Utc.with_ymd_and_hms(2026, 10, 4, 12, 0, 0).unwrap();
        let mut closes = HashMap::new();
        closes.insert(("BTC-USD".to_string(), "FIVE_MINUTE".to_string()), None);
        finalizer.queue_native_closes(&closes, now).unwrap();
        let late = DateTime::from_timestamp(1791118800, 0).unwrap();
        let result = finalizer.finalize_ready_candles(late, None).await.unwrap();
        assert!(result.deferred.is_empty());
        assert_eq!(result.finalized.len(), 1);
        let got = &result.finalized[0];
        let flat: Decimal = "101".parse().unwrap();
        assert_eq!(got.product_id, "BTC-USD");
        assert_eq!(got.timeframe, "FIVE_MINUTE");
        assert_eq!(got.start, 1791114900);
        assert_eq!(
            (got.open, got.high, got.low, got.close),
            (flat, flat, flat, flat)
        );
        assert_eq!(got.volume, Decimal::ZERO);
        assert_eq!(got.trade_count, 0);
        assert!(got.synthetic);
    }
}
