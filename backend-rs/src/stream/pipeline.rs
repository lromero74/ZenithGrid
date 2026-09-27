//! Port of the live path of market_stream/pipeline.StreamCandlePipeline:
//! requirement configuration (rollup targets + retention), alias transports,
//! source close watermarks, trade ingestion with late-trade repair marks,
//! provisional previews, bucket quarantine, and the rollup cascade.
//!
//! REST backfill application, canonical finalization (with the REST proof
//! that canonical rollups may only combine verified minutes) and the repair
//! queries the supervisor drives. Checkpoint persistence is the caller's
//! (see checkpoint.rs).

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};

use chrono::{DateTime, Utc};

use super::candle_builder::{ONE_MINUTE_SECONDS, OneMinuteCandleBuilder};
use super::candle_store::{CandleStore, Series, StoreError, StreamState};
use super::close_finalizer::CANONICAL_CLOSE_PUBLICATION_GRACE_SECONDS;
use super::models::{ClosedCandle, TradeEvent, contiguous_candle_suffix, is_valid_product_id, ts};
use super::rollups::rollup_closed_candles;
use super::timeframes::{SYNTHETIC, seconds};
use crate::pyfmt::py_floordiv;

pub const MAX_STREAM_CANDLE_SERIES: usize = 5_000;
pub const MAX_SETTLED_RESTART_GAP_BUCKETS: usize = 50_000;

type Bucket = (String, i64);
type SourceKey = (i64, i64);

#[derive(Debug, thiserror::Error, PartialEq, Eq)]
pub enum PipelineError {
    /// The candle store refused a write (a publication conflict or bad candle).
    #[error(transparent)]
    Store(#[from] StoreError),
    #[error("{0}")]
    Invalid(String),
}

impl From<String> for PipelineError {
    fn from(msg: String) -> Self {
        Self::Invalid(msg)
    }
}

impl From<&str> for PipelineError {
    fn from(msg: &str) -> Self {
        Self::Invalid(msg.into())
    }
}

/// Requirements in the caller's order: publication order within one call
/// follows it (Python dict insertion order).
pub type Requirements = Vec<(Series, i64)>;

fn rollup_source(target: &str) -> &'static str {
    SYNTHETIC
        .iter()
        .find(|(t, _, _)| *t == target)
        .map(|(_, base, _)| *base)
        .unwrap_or("ONE_MINUTE")
}

/// int(dt.timestamp() // 60) * 60
fn floor_minute(dt: &DateTime<Utc>) -> i64 {
    py_floordiv(ts(dt), ONE_MINUTE_SECONDS as f64) as i64 * ONE_MINUTE_SECONDS
}

pub struct StreamCandlePipeline {
    pub builder: OneMinuteCandleBuilder,
    pub store: CandleStore,
    pub quarantined_trade_count: u64,
    pub repair_event_count: u64,
    pub restore_failures: u64,
    quarantined_buckets: HashSet<Bucket>,
    restart_quarantined_buckets: HashSet<Bucket>,
    reconnect_inherited_gap_buckets: HashMap<Series, BTreeSet<i64>>,
    reconnect_live_gap_buckets: HashMap<Series, BTreeSet<i64>>,
    reconnect_quarantined_buckets: HashSet<Bucket>,
    restart_gap_buckets: HashMap<Series, BTreeSet<i64>>,
    settled_restart_gap_buckets: HashSet<(String, String, i64)>,
    restart_gap_capacity_exhausted: bool,
    parity_invalidations: BTreeSet<(String, String, i64)>,
    restart_observed_at: HashMap<String, f64>,
    required_timeframes: HashMap<String, BTreeSet<String>>,
    requirements: HashMap<Series, i64>,
    /// product -> [(source timeframe, targets)] in configuration order.
    rollup_targets: HashMap<String, Vec<(String, BTreeSet<String>)>>,
    requirements_configured: bool,
    close_source_watermarks: BTreeMap<SourceKey, Option<DateTime<Utc>>>,
    product_close_watermarks: HashMap<String, Option<DateTime<Utc>>>,
    product_close_shards: HashMap<String, i64>,
    last_published_rollup_start: HashMap<Series, i64>,
    provisional_closes: BTreeMap<(String, String, i64), ClosedCandle>,
    /// REST proof per series: start -> the retained candle REST verified.
    authoritative_candles: HashMap<Series, BTreeMap<i64, ClosedCandle>>,
    /// logical -> transport, in configuration order.
    product_transports: Vec<(String, String)>,
}

impl StreamCandlePipeline {
    pub fn new(allowed_lateness_seconds: f64, close_settle_delay_seconds: f64) -> Self {
        Self {
            builder: OneMinuteCandleBuilder::with_settle_delay(
                allowed_lateness_seconds,
                close_settle_delay_seconds,
            ),
            store: CandleStore::new(20, 50_000).expect("valid default store bounds"),
            quarantined_trade_count: 0,
            repair_event_count: 0,
            restore_failures: 0,
            quarantined_buckets: HashSet::new(),
            restart_quarantined_buckets: HashSet::new(),
            reconnect_inherited_gap_buckets: HashMap::new(),
            reconnect_live_gap_buckets: HashMap::new(),
            reconnect_quarantined_buckets: HashSet::new(),
            restart_gap_buckets: HashMap::new(),
            settled_restart_gap_buckets: HashSet::new(),
            restart_gap_capacity_exhausted: false,
            parity_invalidations: BTreeSet::new(),
            restart_observed_at: HashMap::new(),
            required_timeframes: HashMap::new(),
            requirements: HashMap::new(),
            rollup_targets: HashMap::new(),
            requirements_configured: false,
            close_source_watermarks: BTreeMap::new(),
            product_close_watermarks: HashMap::new(),
            product_close_shards: HashMap::new(),
            last_published_rollup_start: HashMap::new(),
            provisional_closes: BTreeMap::new(),
            authoritative_candles: HashMap::new(),
            product_transports: Vec::new(),
        }
    }

    pub fn requirements(&self) -> &HashMap<Series, i64> {
        &self.requirements
    }

    /// configure_requirements: every target pulls its rollup source chain in
    /// (health requirement >= 1, retention >= one window). Returns the
    /// effective requirements (lookbacks raised to retention).
    pub fn configure_requirements(
        &mut self,
        requirements: &Requirements,
    ) -> Result<HashMap<Series, i64>, PipelineError> {
        let mut health: Vec<(Series, i64)> = requirements.clone();
        let mut health_keys: HashSet<Series> = health.iter().map(|(k, _)| k.clone()).collect();
        let mut retention: HashMap<Series, i64> = HashMap::new();
        let mut targets: HashMap<String, Vec<(String, BTreeSet<String>)>> = HashMap::new();
        for ((product_id, timeframe), lookback) in requirements {
            if seconds(timeframe).is_none() {
                return Err(format!("unsupported candle timeframe: {timeframe}").into());
            }
            if product_id.is_empty() || *lookback <= 0 {
                return Err("candle requirements need a product and positive lookback".into());
            }
            let mut pending = vec![timeframe.clone()];
            let mut visited = HashSet::new();
            while let Some(target) = pending.pop() {
                if target == "ONE_MINUTE" || !visited.insert(target.clone()) {
                    continue;
                }
                let source = rollup_source(&target);
                let factor = seconds(&target).unwrap() / seconds(source).unwrap();
                let source_key = (product_id.clone(), source.to_string());
                if health_keys.insert(source_key.clone()) {
                    health.push((source_key.clone(), 1));
                }
                let r = retention.entry(source_key).or_insert(0);
                *r = (*r).max(factor);
                let sources = targets.entry(product_id.clone()).or_default();
                match sources.iter_mut().find(|(s, _)| s == source) {
                    Some((_, t)) => {
                        t.insert(target.clone());
                    }
                    None => sources.push((source.to_string(), BTreeSet::from([target.clone()]))),
                }
                pending.push(source.to_string());
            }
        }
        if health.len() > MAX_STREAM_CANDLE_SERIES {
            return Err("stream candle series capacity exceeded".into());
        }
        let previous: HashSet<String> = self.required_timeframes.keys().cloned().collect();
        let health_map: HashMap<Series, i64> = health.iter().cloned().collect();
        self.store
            .replace_configuration(health_map, retention.clone())?;
        self.required_timeframes.clear();
        for ((p, t), _) in &health {
            self.required_timeframes
                .entry(p.clone())
                .or_default()
                .insert(t.clone());
        }
        self.requirements = requirements.iter().cloned().collect();
        for (key, count) in &retention {
            let r = self.requirements.entry(key.clone()).or_insert(1);
            *r = (*r).max(*count);
        }
        let reqs = &self.requirements;
        self.authoritative_candles
            .retain(|k, _| reqs.contains_key(k));
        let proven: Vec<Series> = self.authoritative_candles.keys().cloned().collect();
        for key in proven {
            self.remember_authoritative_history(&key, &[]);
        }
        self.rollup_targets = targets;
        self.requirements_configured = true;
        let removed: HashSet<String> = previous
            .into_iter()
            .filter(|p| !self.required_timeframes.contains_key(p))
            .collect();
        self.builder.remove_products(&removed);
        let keep_bucket = |b: &Bucket| !removed.contains(&b.0);
        self.quarantined_buckets.retain(keep_bucket);
        self.restart_quarantined_buckets.retain(keep_bucket);
        self.reconnect_quarantined_buckets.retain(keep_bucket);
        let reqs = &self.requirements;
        self.restart_gap_buckets.retain(|k, _| reqs.contains_key(k));
        self.reconnect_inherited_gap_buckets
            .retain(|k, _| reqs.contains_key(k));
        self.reconnect_live_gap_buckets
            .retain(|k, _| reqs.contains_key(k));
        self.settled_restart_gap_buckets
            .retain(|(p, t, _)| reqs.contains_key(&(p.clone(), t.clone())));
        self.last_published_rollup_start
            .retain(|k, _| reqs.contains_key(k));
        for p in &removed {
            self.product_close_watermarks.remove(p);
            self.product_close_shards.remove(p);
            self.restart_observed_at.remove(p);
        }
        self.seed_alias_history_from_transports()?;
        Ok(self.requirements.clone())
    }

    /// Pin logical products to their Coinbase transport identity.
    pub fn configure_product_transports(
        &mut self,
        mapping: &[(String, String)],
    ) -> Result<(), PipelineError> {
        if mapping
            .iter()
            .any(|(l, t)| !is_valid_product_id(l) || !is_valid_product_id(t))
        {
            return Err("product transport mapping contains an invalid product".into());
        }
        let map: HashMap<&String, &String> = mapping.iter().map(|(l, t)| (l, t)).collect();
        if map.values().any(|t| map.get(t).is_some_and(|tt| tt != t)) {
            return Err("product transport mapping targets must be final".into());
        }
        // dict(mapping): the last value per key wins, first position kept.
        let mut normalized: Vec<(String, String)> = Vec::new();
        for (l, t) in mapping {
            match normalized.iter_mut().find(|(k, _)| k == l) {
                Some(entry) => entry.1 = t.clone(),
                None => normalized.push((l.clone(), t.clone())),
            }
        }
        self.product_transports = normalized;
        self.seed_alias_history_from_transports()
    }

    /// An alias with less history than its transport starts from a copy of it.
    fn seed_alias_history_from_transports(&mut self) -> Result<(), PipelineError> {
        let now = Utc::now();
        for (logical, transport) in self.product_transports.clone() {
            if logical == transport {
                continue;
            }
            let timeframes: Vec<String> = self
                .required_timeframes
                .get(&logical)
                .map(|s| s.iter().cloned().collect())
                .unwrap_or_default();
            for timeframe in timeframes {
                let transport_history = self.store.history(&transport, &timeframe);
                if transport_history.is_empty()
                    || self.store.history(&logical, &timeframe).len() >= transport_history.len()
                {
                    continue;
                }
                let copied: Vec<ClosedCandle> = transport_history
                    .iter()
                    .map(|c| ClosedCandle {
                        product_id: logical.clone(),
                        ..c.clone()
                    })
                    .collect();
                self.store.replace_history(&copied, now, None, None, None)?;
            }
        }
        Ok(())
    }

    pub fn set_close_source_active(
        &mut self,
        source_key: SourceKey,
        active: bool,
    ) -> Result<(), PipelineError> {
        if source_key.0 < 0 || source_key.1 < 0 {
            return Err(
                "close source key must contain non-negative shard and source integers".into(),
            );
        }
        if active {
            if !self.close_source_watermarks.contains_key(&source_key) {
                for (product, shard) in &self.product_close_shards {
                    if *shard == source_key.0 {
                        self.product_close_watermarks.insert(product.clone(), None);
                    }
                }
            }
            self.close_source_watermarks
                .entry(source_key)
                .or_insert(None);
        } else {
            self.close_source_watermarks.remove(&source_key);
        }
        Ok(())
    }

    /// Each SLA-timely close preview once, without finalizing its raw bucket.
    pub fn drain_provisional_closes(&mut self) -> Vec<ClosedCandle> {
        std::mem::take(&mut self.provisional_closes)
            .into_values()
            .collect()
    }

    /// Repaired-candle parity candidates that must not be compared provisionally.
    pub fn drain_parity_invalidations(&mut self) -> Vec<(String, String, i64)> {
        std::mem::take(&mut self.parity_invalidations)
            .into_iter()
            .collect()
    }

    /// process_trades: ingest one source message's trades, close ready
    /// minutes under the shard's source watermark, and cascade rollups.
    #[allow(clippy::too_many_arguments)]
    pub fn process_trades(
        &mut self,
        trades: &[TradeEvent],
        received_at: DateTime<Utc>,
        source_published_at: Option<DateTime<Utc>>,
        source_key: Option<SourceKey>,
        product_ids: &[String],
        sweep_rollups: bool,
    ) -> Result<Vec<ClosedCandle>, PipelineError> {
        if source_key.is_some() && source_published_at.is_none() {
            return Err("source_key requires source_published_at".into());
        }
        let permitted: HashSet<String> = product_ids.iter().cloned().collect();
        let mut filtered = Vec::with_capacity(trades.len());
        for trade in trades {
            if !permitted.contains(&trade.product_id) {
                return Err("stream trade does not belong to the calling shard".into());
            }
            if !trade.snapshot {
                filtered.push(trade);
            }
        }
        if let Some(key) = source_key
            && !self.close_source_watermarks.contains_key(&key)
        {
            return Err("close source is not active".into());
        }
        let required: HashSet<String> = if self.requirements_configured {
            self.required_timeframes.keys().cloned().collect()
        } else {
            permitted.clone()
        };
        let close_products: HashSet<String> = permitted.intersection(&required).cloned().collect();
        for trade in filtered {
            if !required.contains(&trade.product_id) {
                continue;
            }
            if let Some(observed) = self.restart_observed_at.get(&trade.product_id)
                && ts(&trade.event_time) < *observed
            {
                continue;
            }
            if self
                .quarantined_buckets
                .contains(&(trade.product_id.clone(), floor_minute(&trade.event_time)))
            {
                self.quarantined_trade_count += 1;
                continue;
            }
            self.builder
                .ingest_trade(trade.clone(), &received_at, source_published_at.as_ref());
        }
        let events = self.builder.drain_repair_events();
        self.repair_event_count += events.len() as u64;
        let received_epoch = ts(&received_at);
        for event in events.iter().filter(|e| e.reason == "late_after_close") {
            let timeframes: Vec<String> = self
                .required_timeframes
                .get(&event.product_id)
                .map(|s| s.iter().cloned().collect())
                .unwrap_or_else(|| vec!["ONE_MINUTE".into()]);
            for timeframe in timeframes {
                let interval = seconds(&timeframe).unwrap();
                let affected = event.bucket_start.div_euclid(interval) * interval;
                let deadline = (affected + interval) as f64 + self.builder.allowed_lateness_seconds;
                if received_epoch < deadline {
                    continue;
                }
                self.store
                    .mark_gap(&event.product_id, &timeframe, Some(affected), true)?;
                self.parity_invalidations.insert((
                    event.product_id.clone(),
                    timeframe.clone(),
                    affected,
                ));
                if let Some(observed) = self.restart_observed_at.get(&event.product_id)
                    && ts(&event.event_time) < *observed
                {
                    self.record_restart_gap_bucket((event.product_id.clone(), timeframe), affected);
                }
            }
        }
        let mut close_observed_at = match source_published_at {
            Some(p) => Some(received_at.min(p)),
            None => Some(received_at),
        };
        if let Some(key) = source_key {
            let observed = close_observed_at.unwrap();
            let slot = self.close_source_watermarks.get_mut(&key).unwrap();
            *slot = Some(slot.map_or(observed, |w| w.max(observed)));
            let shard: Vec<Option<DateTime<Utc>>> = self
                .close_source_watermarks
                .iter()
                .filter(|((s, _), _)| *s == key.0)
                .map(|(_, w)| *w)
                .collect();
            close_observed_at = if !shard.is_empty() && shard.iter().all(Option::is_some) {
                shard.into_iter().flatten().min()
            } else {
                None
            };
            for product in &close_products {
                self.product_close_shards.insert(product.clone(), key.0);
                self.product_close_watermarks
                    .insert(product.clone(), close_observed_at);
            }
        }
        let closed = match close_observed_at {
            Some(at) => {
                for candle in self.builder.preview_ready(&at, Some(&close_products)) {
                    self.provisional_closes
                        .entry((
                            candle.product_id.clone(),
                            candle.timeframe.clone(),
                            candle.start,
                        ))
                        .or_insert(candle);
                }
                self.builder.close_ready(&at, Some(&close_products))
            }
            None => Vec::new(),
        };
        let mut reconciled = Vec::with_capacity(closed.len());
        for candle in closed {
            let existing = self
                .store
                .history(&candle.product_id, &candle.timeframe)
                .iter()
                .rev()
                .find(|c| c.start == candle.start)
                .cloned();
            let authoritative = match existing {
                Some(e) if e.synthetic => {
                    let history: Vec<ClosedCandle> = self
                        .store
                        .history(&candle.product_id, &candle.timeframe)
                        .iter()
                        .map(|c| {
                            if c.start == candle.start {
                                candle.clone()
                            } else {
                                c.clone()
                            }
                        })
                        .collect();
                    self.store.replace_history(
                        &history,
                        received_at,
                        Some(&BTreeSet::new()),
                        None,
                        None,
                    )?;
                    candle
                }
                Some(e) => e,
                None => candle,
            };
            self.store.append(authoritative.clone(), received_at)?;
            reconciled.push(authoritative);
        }
        let sweep: &[String] = if sweep_rollups && close_observed_at.is_some() {
            product_ids
        } else {
            &[]
        };
        let rollups =
            self.rollup_ready_candles(&reconciled, received_at, close_observed_at, sweep, false)?;
        self.expire_quarantined_buckets(&permitted, &received_at)?;
        reconciled.extend(rollups);
        Ok(reconciled)
    }

    fn rollup_ready_candles(
        &mut self,
        one_minute: &[ClosedCandle],
        recorded_at: DateTime<Utc>,
        close_observed_at: Option<DateTime<Utc>>,
        product_ids: &[String],
        canonical: bool,
    ) -> Result<Vec<ClosedCandle>, PipelineError> {
        let close_epoch = ts(&close_observed_at.unwrap_or(recorded_at));
        let mut published = Vec::new();
        let mut pending: std::collections::VecDeque<ClosedCandle> =
            one_minute.iter().cloned().collect();
        let mut pending_keys: HashSet<(String, String, i64)> = pending
            .iter()
            .map(|c| (c.product_id.clone(), c.timeframe.clone(), c.start))
            .collect();
        for product_id in product_ids {
            let sources: Vec<String> = self
                .rollup_targets
                .get(product_id)
                .map(|v| v.iter().map(|(s, _)| s.clone()).collect())
                .unwrap_or_default();
            for source in sources {
                if let Some((_, latest)) = self.store.bounds(product_id, &source) {
                    let key = (
                        latest.product_id.clone(),
                        latest.timeframe.clone(),
                        latest.start,
                    );
                    if pending_keys.insert(key) {
                        pending.push_back(latest.clone());
                    }
                }
            }
        }
        // Python evaluates (clock - lateness) - settle; keep the same float steps.
        let horizon = close_epoch
            - self.builder.allowed_lateness_seconds
            - self.builder.close_settle_delay_seconds;
        let mut refreshed: HashSet<(String, String, i64)> = HashSet::new();
        while let Some(source_candle) = pending.pop_front() {
            let product_id = source_candle.product_id.clone();
            let source_tf = source_candle.timeframe.clone();
            if self.store.health(&product_id, &source_tf, None, true) == StreamState::Gap {
                continue;
            }
            let mut targets: Vec<String> = self
                .rollup_targets
                .get(&product_id)
                .and_then(|v| v.iter().find(|(s, _)| *s == source_tf))
                .map(|(_, t)| t.iter().cloned().collect())
                .unwrap_or_default();
            targets.sort_by_key(|t| seconds(t).unwrap());
            for timeframe in targets {
                let interval = seconds(&timeframe).unwrap();
                let current_end = py_floordiv(horizon, interval as f64) as i64 * interval;
                let current_start = current_end - interval;
                if current_start < 0 {
                    continue;
                }
                let Some((source_first, _)) = self.store.bounds(&product_id, &source_tf) else {
                    continue;
                };
                let aligned = source_first.start.div_euclid(interval) * interval;
                let first_window = if aligned == source_first.start {
                    aligned
                } else {
                    aligned + interval
                };
                let key = (product_id.clone(), timeframe.clone());
                let required = self.requirements.get(&key).copied().unwrap_or(1);
                let earliest_needed = current_start - (required - 1) * interval;
                let target_last = self
                    .store
                    .bounds(&product_id, &timeframe)
                    .map_or(0, |(_, l)| l.start);
                let mut target_start = first_window.max(earliest_needed).max(target_last).max(
                    self.last_published_rollup_start
                        .get(&key)
                        .copied()
                        .unwrap_or(-interval)
                        + interval,
                );
                if canonical {
                    target_start = first_window
                        .max(earliest_needed)
                        .max(source_candle.start.div_euclid(interval) * interval);
                }
                while target_start <= current_start {
                    let target_end = target_start + interval;
                    let refresh_key = (product_id.clone(), timeframe.clone(), target_start);
                    if canonical && refreshed.contains(&refresh_key) {
                        target_start += interval;
                        continue;
                    }
                    let existing = self
                        .store
                        .candle_at(&product_id, &timeframe, target_start)
                        .cloned();
                    if canonical
                        && existing.is_none()
                        && self
                            .store
                            .bounds(&product_id, &timeframe)
                            .is_some_and(|(_, last)| target_start < last.start)
                    {
                        // Older missing buckets belong to backfill.
                        target_start += interval;
                        continue;
                    }
                    if let Some(e) = existing.as_ref().filter(|e| !e.synthetic && !canonical) {
                        self.last_published_rollup_start
                            .insert(key.clone(), target_start);
                        published.push(e.clone());
                        pending.push_back(e.clone());
                        target_start += interval;
                        continue;
                    }
                    let history = self
                        .store
                        .window(&product_id, &source_tf, target_start, target_end)
                        .to_vec();
                    if canonical
                        && !self.canonical_window_proven(
                            &source_tf,
                            target_start,
                            interval,
                            &history,
                        )
                    {
                        // Canonical rollups may combine verified empty minutes,
                        // but must not invent an unverified missing minute.
                        target_start += interval;
                        continue;
                    }
                    let prior_close = self
                        .store
                        .last_before(&product_id, &source_tf, target_start)
                        .map(|c| c.close);
                    if history.first().is_some_and(|h| h.start > target_start)
                        && prior_close.is_none()
                    {
                        target_start += interval;
                        continue;
                    }
                    let rolled = rollup_closed_candles(
                        &history,
                        &timeframe,
                        Some(target_start),
                        Some(target_end),
                        prior_close,
                        None,
                        None,
                    )?;
                    let Some(mut candidate) =
                        rolled.last().cloned().filter(|c| c.start == target_start)
                    else {
                        target_start += interval;
                        continue;
                    };
                    let stored = match existing {
                        Some(e) if canonical || (e.synthetic && !candidate.synthetic) => {
                            let replacement: Vec<ClosedCandle> = self
                                .store
                                .history(&product_id, &timeframe)
                                .iter()
                                .map(|c| {
                                    if c.start == candidate.start {
                                        candidate.clone()
                                    } else {
                                        c.clone()
                                    }
                                })
                                .collect();
                            self.store.replace_history(
                                &replacement,
                                recorded_at,
                                Some(&BTreeSet::new()),
                                None,
                                None,
                            )?;
                            true
                        }
                        Some(e) => {
                            candidate = e;
                            true
                        }
                        None => self.store.append(candidate.clone(), recorded_at)?,
                    };
                    if stored {
                        let last = self
                            .last_published_rollup_start
                            .entry(key.clone())
                            .or_insert(-interval);
                        *last = (*last).max(candidate.start);
                        if canonical {
                            self.remember_authoritative_history(
                                &key,
                                std::slice::from_ref(&candidate),
                            );
                            refreshed.insert(refresh_key);
                        }
                        published.push(candidate.clone());
                        pending.push_back(candidate);
                    }
                    target_start += interval;
                }
            }
        }
        Ok(published)
    }

    /// Source-confirmed close boundaries for subscribed minute series only.
    pub fn get_close_watermarks(&self) -> HashMap<String, Option<DateTime<Utc>>> {
        self.requirements
            .keys()
            .filter(|(_, tf)| tf == "ONE_MINUTE")
            .map(|(p, _)| {
                (
                    p.clone(),
                    self.product_close_watermarks.get(p).copied().flatten(),
                )
            })
            .collect()
    }

    /// Restored/latest one-minute closes, for seeding restart-safe quiet windows.
    pub fn latest_one_minute_closes(&self, products: &[String]) -> Vec<ClosedCandle> {
        let unique: BTreeSet<&String> = products.iter().collect();
        unique
            .into_iter()
            .filter_map(|p| self.store.history(p, "ONE_MINUTE").last().cloned())
            .collect()
    }

    /// A canonical rollup window is proven only when every source bucket is
    /// present, contiguous and bound to REST proof.
    fn canonical_window_proven(
        &self,
        source_tf: &str,
        target_start: i64,
        interval: i64,
        history: &[ClosedCandle],
    ) -> bool {
        let Some(first) = history.first() else {
            return false;
        };
        let proof = history.first().and_then(|c| {
            self.authoritative_candles
                .get(&(c.product_id.clone(), source_tf.to_string()))
        });
        history.len() as i64 == interval / seconds(source_tf).unwrap()
            && first.start == target_start
            && contiguous_candle_suffix(history).len() == history.len()
            && history
                .iter()
                .all(|c| proof.and_then(|p| p.get(&c.start)) == Some(c))
    }

    /// Bind REST proof to retained immutable values, never only timestamps.
    fn remember_authoritative_history(&mut self, key: &Series, references: &[ClosedCandle]) {
        let retained: HashMap<i64, &ClosedCandle> = self
            .store
            .history(&key.0, &key.1)
            .iter()
            .map(|c| (c.start, c))
            .collect();
        let mut proof: BTreeMap<i64, ClosedCandle> = self
            .authoritative_candles
            .get(key)
            .map(|p| {
                p.iter()
                    .filter(|(start, c)| retained.get(start).is_some_and(|r| *r == *c))
                    .map(|(start, c)| (*start, c.clone()))
                    .collect()
            })
            .unwrap_or_default();
        for reference in references {
            match retained.get(&reference.start) {
                Some(stored)
                    if stored.product_id == reference.product_id
                        && stored.timeframe == reference.timeframe
                        && stored.open == reference.open
                        && stored.high == reference.high
                        && stored.low == reference.low
                        && stored.close == reference.close
                        && stored.volume == reference.volume =>
                {
                    proof.insert(reference.start, (*stored).clone());
                }
                _ => {
                    proof.remove(&reference.start);
                }
            }
        }
        self.authoritative_candles.insert(key.clone(), proof);
    }

    /// Apply completed REST repairs. Candles past each series' repair fence
    /// (its stored tail when the fetch began) stay as streamed; the
    /// returned map is what is still degraded afterwards.
    pub fn apply_backfill(
        &mut self,
        completed: &BTreeMap<Series, Vec<ClosedCandle>>,
        recorded_at: DateTime<Utc>,
        repair_fences: &BTreeMap<Series, Option<i64>>,
        repair_windows: &BTreeMap<Series, (i64, i64)>,
        authoritative_empty_starts: &BTreeMap<Series, BTreeSet<i64>>,
    ) -> Result<BTreeMap<Series, i64>, PipelineError> {
        for (key, candles) in completed {
            if !self.requirements.contains_key(key) {
                continue;
            }
            let existing = self.store.history(&key.0, &key.1).to_vec();
            let repaired: BTreeMap<i64, &ClosedCandle> =
                candles.iter().map(|c| (c.start, c)).collect();
            let mut merged: BTreeMap<i64, ClosedCandle> =
                existing.iter().map(|c| (c.start, c.clone())).collect();
            merged.extend(candles.iter().map(|c| (c.start, c.clone())));
            let fence = repair_fences.get(key).copied().flatten();
            let mut kept_live = BTreeSet::new();
            for candle in &existing {
                if fence.is_none_or(|f| candle.start > f) {
                    merged.insert(candle.start, candle.clone());
                    if repaired.get(&candle.start).is_some_and(|r| *r != candle) {
                        kept_live.insert(candle.start);
                    }
                }
            }
            let history: Vec<ClosedCandle> = merged.into_values().collect();
            let repaired_starts: BTreeSet<i64> = repaired.keys().copied().collect();
            // A close that landed during the fetch outranks REST; REST's empty
            // proof covers only the buckets the repair wrote (v3.57.1).
            let empties: BTreeSet<i64> = authoritative_empty_starts
                .get(key)
                .map(|e| e.difference(&kept_live).copied().collect())
                .unwrap_or_default();
            self.store.replace_history(
                &history,
                recorded_at,
                Some(&repaired_starts),
                repair_windows.get(key).copied(),
                Some(&empties),
            )?;
            self.remember_authoritative_history(key, candles);
            let unresolved = self
                .store
                .gap_bucket_starts(&key.0, &key.1)
                .unwrap_or_default();
            for attributed in [
                &mut self.reconnect_inherited_gap_buckets,
                &mut self.reconnect_live_gap_buckets,
            ] {
                let remaining: BTreeSet<i64> = attributed
                    .get(key)
                    .map(|b| b.intersection(&unresolved).copied().collect())
                    .unwrap_or_default();
                if remaining.is_empty() {
                    attributed.remove(key);
                } else {
                    attributed.insert(key.clone(), remaining);
                }
            }
            if key.1 == "ONE_MINUTE" {
                let watermark_known = !self.close_source_watermarks.is_empty()
                    || self.product_close_watermarks.contains_key(&key.0);
                let close_watermark = self.product_close_watermarks.get(&key.0).copied().flatten();
                let close_safe = history.iter().rev().find(|c| {
                    !watermark_known
                        || close_watermark
                            .is_some_and(|w| self.builder.final_close_deadline(c.start) <= ts(&w))
                });
                if let Some(candle) = close_safe {
                    self.builder.restore_closed(candle)?;
                }
            }
        }
        for (key, window) in repair_windows {
            if completed.contains_key(key) || !self.requirements.contains_key(key) {
                continue;
            }
            self.store.record_repair_window(&key.0, &key.1, *window)?;
        }
        let touched: BTreeSet<Series> = completed
            .keys()
            .chain(repair_windows.keys())
            .cloned()
            .collect();
        self.settle_repaired_restart_gaps(&touched);
        Ok(self.get_repair_requirements(Some(recorded_at)))
    }

    /// Apply canonical one-minute candles and republish their canonical rollups.
    pub fn apply_canonical_backfill(
        &mut self,
        completed: &BTreeMap<Series, Vec<ClosedCandle>>,
        recorded_at: DateTime<Utc>,
    ) -> Result<Vec<ClosedCandle>, PipelineError> {
        if completed.keys().any(|(_, tf)| tf != "ONE_MINUTE") {
            return Err("canonical backfill must contain only one-minute candles".into());
        }
        let fences: BTreeMap<Series, Option<i64>> = completed
            .iter()
            .filter_map(|(k, cs)| {
                cs.iter()
                    .map(|c| c.start)
                    .max()
                    .map(|m| (k.clone(), Some(m)))
            })
            .collect();
        let empties: BTreeMap<Series, BTreeSet<i64>> = completed
            .iter()
            .map(|(k, cs)| {
                (
                    k.clone(),
                    cs.iter().filter(|c| c.synthetic).map(|c| c.start).collect(),
                )
            })
            .collect();
        self.apply_backfill(completed, recorded_at, &fences, &BTreeMap::new(), &empties)?;
        let mut canonical: Vec<ClosedCandle> = completed.values().flatten().cloned().collect();
        if canonical.is_empty() {
            return Ok(canonical);
        }
        let rollups =
            self.rollup_ready_candles(&canonical, recorded_at, Some(recorded_at), &[], true)?;
        canonical.extend(rollups);
        Ok(canonical)
    }

    fn settle_repaired_restart_gaps(&mut self, keys: &BTreeSet<Series>) {
        for key in keys {
            let Some(attributed) = self.restart_gap_buckets.get(key).filter(|a| !a.is_empty())
            else {
                continue;
            };
            let unresolved = self
                .store
                .gap_bucket_starts(&key.0, &key.1)
                .unwrap_or_default();
            let new_settled: Vec<(String, String, i64)> = attributed
                .difference(&unresolved)
                .map(|b| (key.0.clone(), key.1.clone(), *b))
                .filter(|b| !self.settled_restart_gap_buckets.contains(b))
                .collect();
            let remaining: BTreeSet<i64> = attributed.intersection(&unresolved).copied().collect();
            if self.settled_restart_gap_buckets.len() + new_settled.len()
                > MAX_SETTLED_RESTART_GAP_BUCKETS
            {
                // Treat all gaps as live until the next process generation.
                self.restart_gap_capacity_exhausted = true;
                self.restart_gap_buckets.clear();
                self.settled_restart_gap_buckets.clear();
                return;
            }
            self.settled_restart_gap_buckets.extend(new_settled);
            if remaining.is_empty() {
                self.restart_gap_buckets.remove(key);
            } else {
                self.restart_gap_buckets.insert(key.clone(), remaining);
            }
        }
    }

    pub fn get_repair_fences<'a>(
        &self,
        keys: impl IntoIterator<Item = &'a Series>,
    ) -> BTreeMap<Series, Option<i64>> {
        keys.into_iter()
            .map(|k| {
                (
                    k.clone(),
                    self.store.history(&k.0, &k.1).last().map(|c| c.start),
                )
            })
            .collect()
    }

    fn repair_gap_buckets(&self, key: &Series) -> Option<BTreeSet<i64>> {
        let gaps = self
            .store
            .gap_bucket_starts(&key.0, &key.1)
            .filter(|g| !g.is_empty())?;
        let own: BTreeSet<i64> = match self.reconnect_inherited_gap_buckets.get(key) {
            Some(inherited) => gaps.difference(inherited).copied().collect(),
            None => gaps.clone(),
        };
        Some(if own.is_empty() { gaps } else { own })
    }

    pub fn get_repair_gap_anchors<'a>(
        &self,
        keys: impl IntoIterator<Item = &'a Series>,
    ) -> BTreeMap<Series, i64> {
        keys.into_iter()
            .filter_map(|k| Some((k.clone(), *self.repair_gap_buckets(k)?.first()?)))
            .collect()
    }

    pub fn get_repair_gap_windows<'a>(
        &mut self,
        keys: impl IntoIterator<Item = &'a Series>,
        now: Option<DateTime<Utc>>,
    ) -> BTreeMap<Series, (i64, i64)> {
        let keys: Vec<&Series> = keys.into_iter().collect();
        let mut windows = BTreeMap::new();
        for key in &keys {
            if let Some(buckets) = self.repair_gap_buckets(key) {
                let interval = seconds(&key.1).unwrap();
                windows.insert(
                    (*key).clone(),
                    (
                        *buckets.first().unwrap(),
                        *buckets.last().unwrap() + interval,
                    ),
                );
            }
        }
        for key in keys {
            if !windows.contains_key(key)
                && let Some(window) = self.mature_missing_candle_window(key, now)
            {
                windows.insert(key.clone(), window);
            }
        }
        windows
    }

    /// Repair a complete target history's overdue tail within verified close bounds.
    fn mature_missing_candle_window(
        &self,
        key: &Series,
        now: Option<DateTime<Utc>>,
    ) -> Option<(i64, i64)> {
        let now = now?;
        if key.1 == "ONE_MINUTE" {
            return None;
        }
        let watermark = self
            .product_close_watermarks
            .get(&key.0)
            .copied()
            .flatten()?;
        let lookback = self.requirements.get(key).copied().unwrap_or(1);
        let full = self.store.history(&key.0, &key.1);
        let tail = &full[full.len().saturating_sub(lookback.max(0) as usize)..];
        let history = contiguous_candle_suffix(tail);
        if (history.len() as i64) < lookback {
            return None;
        }
        let interval = seconds(&key.1).unwrap();
        let mature_clock = (ts(&now)
            - CANONICAL_CLOSE_PUBLICATION_GRACE_SECONDS as f64
            - self.builder.allowed_lateness_seconds)
            .min(ts(&watermark));
        let mature_end = py_floordiv(mature_clock, interval as f64) as i64 * interval;
        let missing_start = history.last()?.start + interval;
        (missing_start < mature_end).then_some((missing_start, mature_end))
    }

    /// Contiguous local seeds for exact one-minute restart repairs only.
    pub fn get_restart_repair_prior_candles<'a>(
        &mut self,
        keys: impl IntoIterator<Item = &'a Series>,
    ) -> BTreeMap<Series, ClosedCandle> {
        let restart_gaps = self.get_gap_requirements(true);
        let mut priors = BTreeMap::new();
        for key in keys {
            if key.1 != "ONE_MINUTE" || !restart_gaps.contains_key(key) {
                continue;
            }
            let Some((gap_start, _)) = self.store.gap_bucket_window(&key.0, &key.1) else {
                continue;
            };
            if let Some(prior) = self
                .store
                .history(&key.0, &key.1)
                .iter()
                .rev()
                .find(|c| c.start + ONE_MINUTE_SECONDS == gap_start && !c.synthetic)
            {
                priors.insert(key.clone(), prior.clone());
            }
        }
        priors
    }

    /// Series that are warming, gapped, or missing a mature tail.
    pub fn get_repair_requirements(&mut self, now: Option<DateTime<Utc>>) -> BTreeMap<Series, i64> {
        let mut pending = BTreeMap::new();
        let requirements: Vec<(Series, i64)> = self
            .requirements
            .iter()
            .map(|(k, v)| (k.clone(), *v))
            .collect();
        for (key, lookback) in requirements {
            // Python also passes a stale threshold, but STALE is not a
            // degraded state here, so the verdict never depends on it.
            let degraded = self.store.contiguous_count(&key.0, &key.1, Some(lookback)) < lookback
                || self.mature_missing_candle_window(&key, now).is_some()
                || matches!(
                    self.store.health(&key.0, &key.1, None, false),
                    StreamState::Warming | StreamState::Gap
                );
            if degraded {
                pending.insert(key, lookback);
            }
        }
        pending
    }

    pub fn get_gap_requirements(&mut self, restart_only: bool) -> BTreeMap<Series, i64> {
        if restart_only {
            if self.restart_gap_capacity_exhausted {
                return BTreeMap::new();
            }
            return self
                .restart_gap_buckets
                .iter()
                .filter(|(key, restart)| {
                    self.store
                        .gap_bucket_starts(&key.0, &key.1)
                        .is_some_and(|gaps| gaps.is_subset(restart))
                })
                .map(|(key, _)| {
                    (
                        key.clone(),
                        self.requirements.get(key).copied().unwrap_or(1),
                    )
                })
                .collect();
        }
        let requirements: Vec<(Series, i64)> = self
            .requirements
            .iter()
            .map(|(k, v)| (k.clone(), *v))
            .collect();
        requirements
            .into_iter()
            .filter(|(key, _)| self.store.health(&key.0, &key.1, None, false) == StreamState::Gap)
            .collect()
    }

    pub fn get_warming_requirements(&mut self) -> BTreeMap<Series, i64> {
        let requirements: Vec<(Series, i64)> = self
            .requirements
            .iter()
            .map(|(k, v)| (k.clone(), *v))
            .collect();
        requirements
            .into_iter()
            .filter(|(key, lookback)| {
                self.store.health(&key.0, &key.1, None, false) != StreamState::Gap
                    && self.store.contiguous_count(&key.0, &key.1, Some(*lookback)) < *lookback
            })
            .collect()
    }

    pub fn mark_products_gap(
        &mut self,
        products: &HashSet<String>,
    ) -> Result<usize, PipelineError> {
        let keys: Vec<Series> = self
            .requirements
            .keys()
            .filter(|(p, _)| products.contains(p))
            .cloned()
            .collect();
        for (p, tf) in &keys {
            self.store.mark_gap(p, tf, None, false)?;
        }
        Ok(keys.len())
    }

    pub fn apply_parity_quarantine(
        &mut self,
        transitions: &[(String, String, bool)],
    ) -> Result<(), PipelineError> {
        for (p, tf, on) in transitions {
            if self.requirements.contains_key(&(p.clone(), tf.clone())) {
                self.store.set_parity_quarantine(p, tf, *on)?;
            }
        }
        Ok(())
    }

    /// The series restore() loads for `products`, in load order.
    pub fn restore_keys(&self, products: &[String]) -> Vec<Series> {
        products
            .iter()
            .flat_map(|p| {
                let timeframes: Vec<String> = self
                    .required_timeframes
                    .get(p)
                    .map(|s| s.iter().cloned().collect())
                    .unwrap_or_else(|| vec!["ONE_MINUTE".into()]);
                timeframes.into_iter().map(move |t| (p.clone(), t))
            })
            .collect()
    }

    /// restore: after a restart, the current minute is quarantined and each
    /// series reloads its persisted history (the checkpoint stays
    /// authoritative at its own start; history fills the earlier lookback).
    /// `loaded` maps restore_keys() to (checkpoint, history); absent = nothing
    /// persisted. A series whose reload conflicts is counted and skipped.
    pub fn restore(
        &mut self,
        products: &[String],
        started_at: DateTime<Utc>,
        loaded: &HashMap<Series, (Option<ClosedCandle>, Vec<ClosedCandle>)>,
    ) -> Result<usize, PipelineError> {
        self.begin_observation(products, started_at, true, false)?;
        let mut restored = 0;
        for key in self.restore_keys(products) {
            let Some((checkpoint, history)) = loaded.get(&key) else {
                continue;
            };
            let Some(newest) = checkpoint.as_ref().or(history.last()).cloned() else {
                continue;
            };
            let interval = seconds(&key.1).unwrap();
            let at =
                |start: i64| DateTime::from_timestamp(start + interval, 0).unwrap_or(started_at);
            let mut result = Ok(true);
            for stored in history {
                if checkpoint.as_ref().is_some_and(|c| stored.start >= c.start) {
                    continue;
                }
                result = self.store.append(stored.clone(), at(stored.start));
                if result.is_err() {
                    break;
                }
            }
            if result.is_ok()
                && let Some(c) = checkpoint
            {
                result = self.store.append(c.clone(), at(c.start));
            }
            if result.is_err() {
                self.restore_failures += 1;
                continue;
            }
            if key.1 == "ONE_MINUTE" {
                self.builder.restore_closed(&newest)?;
            }
            restored += 1;
        }
        self.seed_alias_history_from_transports()?;
        Ok(restored)
    }

    /// Quarantine the open buckets of `products` (a lost or restarted source)
    /// so their incomplete minutes become gaps instead of short candles.
    pub fn quarantine_products(
        &mut self,
        products: &[String],
        observed_at: DateTime<Utc>,
        reconnect_recovery: bool,
    ) -> Result<usize, PipelineError> {
        let wanted: HashSet<&String> = products.iter().collect();
        let mut inherited: Vec<(Series, BTreeSet<i64>)> = Vec::new();
        if reconnect_recovery {
            for key in self.requirements.keys() {
                if !wanted.contains(&key.0) {
                    continue;
                }
                let live = self.reconnect_live_gap_buckets.get(key);
                let gaps: BTreeSet<i64> = self
                    .store
                    .gap_bucket_starts(&key.0, &key.1)
                    .unwrap_or_default()
                    .into_iter()
                    .filter(|s| live.is_none_or(|l| !l.contains(s)))
                    .collect();
                inherited.push((key.clone(), gaps));
            }
        }
        self.begin_observation(products, observed_at, false, false)?;
        for (key, starts) in inherited {
            if !starts.is_empty() {
                self.reconnect_inherited_gap_buckets
                    .entry(key)
                    .or_default()
                    .extend(starts);
            }
        }
        if reconnect_recovery {
            let bucket = floor_minute(&observed_at);
            self.reconnect_quarantined_buckets
                .extend(products.iter().map(|p| (p.clone(), bucket)));
        }
        let dropped = self
            .builder
            .quarantine_open(&products.iter().cloned().collect());
        let n = dropped.len();
        self.quarantined_buckets.extend(dropped);
        Ok(n)
    }

    /// Quarantine exact buckets and discard only matching open raw candles.
    pub fn quarantine_buckets(
        &mut self,
        buckets: &[Bucket],
        restart: bool,
    ) -> Result<usize, PipelineError> {
        if buckets
            .iter()
            .any(|(p, s)| p.is_empty() || *s < 0 || s % ONE_MINUTE_SECONDS != 0)
        {
            return Err("quarantined bucket must have a product and minute-aligned start".into());
        }
        self.quarantined_buckets.extend(buckets.iter().cloned());
        if restart {
            self.restart_quarantined_buckets
                .extend(buckets.iter().cloned());
        }
        Ok(self
            .builder
            .quarantine_buckets(buckets.iter().cloned())
            .len())
    }

    /// begin_observation: the current minute of `products` is incomplete.
    pub fn begin_observation(
        &mut self,
        products: &[String],
        observed_at: DateTime<Utc>,
        restart: bool,
        planned_restart: bool,
    ) -> Result<(), PipelineError> {
        if restart && planned_restart {
            return Err("stream observation cannot reset and extend restart state together".into());
        }
        let bucket = floor_minute(&observed_at);
        let buckets: Vec<Bucket> = products.iter().map(|p| (p.clone(), bucket)).collect();
        self.quarantined_buckets.extend(buckets.iter().cloned());
        if restart {
            self.restart_quarantined_buckets.clear();
            self.restart_gap_buckets.clear();
            self.settled_restart_gap_buckets.clear();
            self.restart_gap_capacity_exhausted = false;
            self.restart_observed_at.clear();
            self.restart_quarantined_buckets.extend(buckets);
            let at = ts(&observed_at);
            self.restart_observed_at
                .extend(products.iter().map(|p| (p.clone(), at)));
        } else if planned_restart {
            let mut planned = Vec::new();
            for p in products {
                if let Some(since) = self.restart_observed_at.get(p) {
                    let first =
                        py_floordiv(*since, ONE_MINUTE_SECONDS as f64) as i64 * ONE_MINUTE_SECONDS;
                    let mut b = first;
                    while b < bucket + ONE_MINUTE_SECONDS {
                        planned.push((p.clone(), b));
                        b += ONE_MINUTE_SECONDS;
                    }
                }
            }
            self.quarantined_buckets.extend(planned.iter().cloned());
            self.restart_quarantined_buckets.extend(planned);
        }
        Ok(())
    }

    fn expire_quarantined_buckets(
        &mut self,
        permitted: &HashSet<String>,
        now: &DateTime<Utc>,
    ) -> Result<(), PipelineError> {
        let now_epoch = ts(now);
        let mut expired: Vec<Bucket> = self
            .quarantined_buckets
            .iter()
            .filter(|(p, s)| {
                permitted.contains(p) && self.builder.final_close_deadline(*s) <= now_epoch
            })
            .cloned()
            .collect();
        expired.sort();
        for (product, start) in &expired {
            let restart_bucket = self
                .restart_quarantined_buckets
                .contains(&(product.clone(), *start));
            let reconnect_bucket = self
                .reconnect_quarantined_buckets
                .contains(&(product.clone(), *start));
            let timeframes: Vec<String> = self
                .required_timeframes
                .get(product)
                .map(|s| s.iter().cloned().collect())
                .unwrap_or_else(|| vec!["ONE_MINUTE".into()]);
            for timeframe in timeframes {
                let interval = seconds(&timeframe).unwrap();
                if timeframe == "ONE_MINUTE" || (start + ONE_MINUTE_SECONDS) % interval == 0 {
                    let affected = start.div_euclid(interval) * interval;
                    self.store
                        .mark_gap(product, &timeframe, Some(affected), false)?;
                    let key = (product.clone(), timeframe);
                    if reconnect_bucket {
                        self.reconnect_live_gap_buckets
                            .entry(key.clone())
                            .or_default()
                            .insert(affected);
                    }
                    if restart_bucket {
                        self.record_restart_gap_bucket(key, affected);
                    }
                }
            }
        }
        let builder = &self.builder;
        self.quarantined_buckets.retain(|(p, s)| {
            !permitted.contains(p) || builder.final_close_deadline(*s) > now_epoch
        });
        let live = &self.quarantined_buckets;
        self.restart_quarantined_buckets
            .retain(|b| live.contains(b));
        self.reconnect_quarantined_buckets
            .retain(|b| live.contains(b));
        Ok(())
    }

    fn record_restart_gap_bucket(&mut self, key: Series, bucket_start: i64) {
        if self.restart_gap_capacity_exhausted {
            return;
        }
        if !self
            .settled_restart_gap_buckets
            .contains(&(key.0.clone(), key.1.clone(), bucket_start))
        {
            self.restart_gap_buckets
                .entry(key)
                .or_default()
                .insert(bucket_start);
        }
    }

    /// Gap buckets attributed to the current restart (readiness input).
    pub fn restart_gap_buckets(&self, key: &Series) -> BTreeSet<i64> {
        self.restart_gap_buckets
            .get(key)
            .cloned()
            .unwrap_or_default()
    }

    /// Gaps a reconnecting source inherited vs. gaps it opened while live.
    pub fn reconnect_gap_buckets(&self, key: &Series) -> (BTreeSet<i64>, BTreeSet<i64>) {
        (
            self.reconnect_inherited_gap_buckets
                .get(key)
                .cloned()
                .unwrap_or_default(),
            self.reconnect_live_gap_buckets
                .get(key)
                .cloned()
                .unwrap_or_default(),
        )
    }

    /// (quarantined, restart-quarantined, reconnect-quarantined) buckets, sorted.
    pub fn quarantine_state(&self) -> [Vec<Bucket>; 3] {
        let sorted = |s: &HashSet<Bucket>| {
            let mut v: Vec<Bucket> = s.iter().cloned().collect();
            v.sort();
            v
        };
        [
            sorted(&self.quarantined_buckets),
            sorted(&self.restart_quarantined_buckets),
            sorted(&self.reconnect_quarantined_buckets),
        ]
    }

    pub fn health(&mut self, product_id: &str, timeframe: &str) -> StreamState {
        self.store.health(product_id, timeframe, None, true)
    }
}
