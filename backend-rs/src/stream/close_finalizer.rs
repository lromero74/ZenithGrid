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
use super::models::{ClosedCandle, is_valid_product_id, ts};
use super::timeframes::seconds;
use crate::pyfmt::py_floordiv;

pub const CANONICAL_CLOSE_PUBLICATION_GRACE_SECONDS: i64 = 120;
pub const CANONICAL_CLOSE_LOOKBACK: i64 = 2;
pub const CANONICAL_CLOSE_CONFIRMATION_LOOKBACK: i64 = 1;
/// Publish between small request batches instead of holding a minute's allocation.
pub const CANONICAL_CLOSE_REQUESTS_PER_PASS: i64 = 24;
const NO_CANDLES: &str = "REST backfill returned no candles";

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
        let mut ends: Vec<i64> = by_end.keys().copied().collect();
        ends.sort_by_key(|end| {
            let has_empty_retry = by_end[end].iter().any(|p| p.authoritative_empty_reference);
            (!has_empty_retry, std::cmp::Reverse(*end))
        });

        let (mut finalized, mut comparisons) = (Vec::new(), Vec::new());
        let (mut deferred, mut skipped) = (Vec::new(), Vec::new());
        'ends: for end in ends {
            if available <= 0 {
                break;
            }
            let (priority, fresh): (Vec<Pending>, Vec<Pending>) = by_end[&end]
                .iter()
                .cloned()
                .partition(|p| p.authoritative_empty_reference);
            for candidates in [priority, fresh] {
                if candidates.is_empty() || available <= 0 {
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
                let limit = available.min(self.backfill.max_requests_per_run);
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
