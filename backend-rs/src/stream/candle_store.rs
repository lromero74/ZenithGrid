//! Port of market_stream/candle_store.py: bounded, strictly ascending closed
//! candle histories per (product, timeframe), with forced-gap bookkeeping that
//! repair must prove away before a series is healthy again.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};

use chrono::{DateTime, Utc};

use super::models::{ClosedCandle, contiguous_candle_suffix};
use super::timeframes::seconds;

/// Unchanged repaired content must be seen this many times to settle a
/// change-required gap.
pub const UNCHANGED_CONTENT_CONFIRMATIONS_REQUIRED: u32 = 3;

pub type Series = (String, String);

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum StreamState {
    Warming,
    Healthy,
    Stale,
    Gap,
    Unsupported,
}

impl StreamState {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Warming => "warming",
            Self::Healthy => "healthy",
            Self::Stale => "stale",
            Self::Gap => "gap",
            Self::Unsupported => "unsupported",
        }
    }
}

#[derive(Debug, thiserror::Error, PartialEq, Eq)]
pub enum StoreError {
    /// A closed candle would overwrite or reorder published history.
    #[error("{0}")]
    Conflict(String),
    #[error("{0}")]
    Invalid(String),
}

fn invalid<T>(msg: &str) -> Result<T, StoreError> {
    Err(StoreError::Invalid(msg.into()))
}

fn series(c: &ClosedCandle) -> Series {
    (c.product_id.clone(), c.timeframe.clone())
}

/// Forced gap: None = unbounded (whole series), Some = exact buckets needing proof.
type ForcedGap = Option<BTreeSet<i64>>;

#[derive(Debug, Clone)]
pub struct CandleStore {
    pub safety_margin: i64,
    pub max_history_candles: i64,
    requirements: HashMap<Series, i64>,
    retention: HashMap<Series, i64>,
    history: HashMap<Series, Vec<ClosedCandle>>,
    forced_gaps: HashMap<Series, ForcedGap>,
    change_required: HashMap<Series, BTreeMap<i64, ClosedCandle>>,
    confirmations: HashMap<Series, BTreeMap<i64, u32>>,
    parity_quarantines: HashSet<Series>,
    updated_at: HashMap<Series, DateTime<Utc>>,
    /// Start of each history's newest contiguous run (absent = recompute).
    contiguous_from: HashMap<Series, i64>,
}

fn validate_candle(c: &ClosedCandle) -> Result<i64, StoreError> {
    let Some(interval) = seconds(&c.timeframe) else {
        return invalid(&format!("unsupported candle timeframe: {}", c.timeframe));
    };
    if c.start < 0 || c.start % interval != 0 {
        return invalid(&format!(
            "candle start must be non-negative and aligned to {}",
            c.timeframe
        ));
    }
    Ok(interval)
}

fn validate_repair_window(timeframe: &str, window: (i64, i64)) -> Result<(i64, i64), StoreError> {
    let interval = seconds(timeframe).unwrap_or(1);
    let (lo, hi) = window;
    if lo < 0 || lo >= hi || lo % interval != 0 || hi % interval != 0 {
        return invalid("replacement repair window is invalid");
    }
    Ok(window)
}

fn start_index(history: &[ClosedCandle], start: i64) -> usize {
    history.partition_point(|c| c.start < start)
}

impl CandleStore {
    pub fn new(safety_margin: i64, max_history_candles: i64) -> Result<Self, StoreError> {
        if safety_margin < 0 {
            return invalid("safety_margin cannot be negative");
        }
        if max_history_candles <= safety_margin {
            return invalid("max_history_candles must exceed safety_margin");
        }
        Ok(Self {
            safety_margin,
            max_history_candles,
            requirements: HashMap::new(),
            retention: HashMap::new(),
            history: HashMap::new(),
            forced_gaps: HashMap::new(),
            change_required: HashMap::new(),
            confirmations: HashMap::new(),
            parity_quarantines: HashSet::new(),
            updated_at: HashMap::new(),
            contiguous_from: HashMap::new(),
        })
    }

    fn check_series(product_id: &str, timeframe: &str, msg: &str) -> Result<(), StoreError> {
        if product_id.is_empty() || seconds(timeframe).is_none() {
            return invalid(msg);
        }
        Ok(())
    }

    pub fn set_requirement(
        &mut self,
        product_id: &str,
        timeframe: &str,
        lookback: i64,
    ) -> Result<(), StoreError> {
        if seconds(timeframe).is_none() {
            return invalid(&format!("unsupported candle timeframe: {timeframe}"));
        }
        if product_id.is_empty() || lookback <= 0 {
            return invalid("product_id and positive lookback are required");
        }
        let key = (product_id.to_string(), timeframe.to_string());
        if lookback.max(self.retention.get(&key).copied().unwrap_or(0)) + self.safety_margin
            > self.max_history_candles
        {
            return invalid("lookback exceeds maximum candle history");
        }
        self.requirements.insert(key.clone(), lookback);
        self.trim(&key);
        Ok(())
    }

    pub fn set_retention(
        &mut self,
        product_id: &str,
        timeframe: &str,
        count: i64,
    ) -> Result<(), StoreError> {
        if seconds(timeframe).is_none() {
            return invalid(&format!("unsupported candle timeframe: {timeframe}"));
        }
        if product_id.is_empty() || count <= 0 {
            return invalid("product_id and positive retention candle_count are required");
        }
        let key = (product_id.to_string(), timeframe.to_string());
        if count.max(self.requirements.get(&key).copied().unwrap_or(0)) + self.safety_margin
            > self.max_history_candles
        {
            return invalid("retention exceeds maximum candle history");
        }
        self.retention.insert(key.clone(), count);
        self.trim(&key);
        Ok(())
    }

    pub fn replace_configuration(
        &mut self,
        requirements: HashMap<Series, i64>,
        retention: HashMap<Series, i64>,
    ) -> Result<(), StoreError> {
        let keys: HashSet<Series> = requirements
            .keys()
            .chain(retention.keys())
            .cloned()
            .collect();
        for key in &keys {
            Self::check_series(
                &key.0,
                &key.1,
                "candle configuration requires a product and supported timeframe",
            )?;
            let r = requirements.get(key).copied().unwrap_or(0);
            let t = retention.get(key).copied().unwrap_or(0);
            if r < 0 || t < 0 || r.max(t) <= 0 {
                return invalid("candle configuration values must be positive");
            }
            if r.max(t) + self.safety_margin > self.max_history_candles {
                return invalid("candle configuration exceeds maximum history");
            }
        }
        let stale: Vec<Series> = self
            .requirements
            .keys()
            .chain(self.retention.keys())
            .chain(self.history.keys())
            .filter(|k| !keys.contains(*k))
            .cloned()
            .collect();
        self.requirements = requirements;
        self.retention = retention;
        for key in stale {
            self.history.remove(&key);
            self.contiguous_from.remove(&key);
            self.forced_gaps.remove(&key);
            self.change_required.remove(&key);
            self.confirmations.remove(&key);
            self.parity_quarantines.remove(&key);
            self.updated_at.remove(&key);
        }
        for key in &keys {
            self.trim(key);
        }
        Ok(())
    }

    /// Ok(false) for an identical re-append; Conflict for anything else at or
    /// before the newest start.
    pub fn append(
        &mut self,
        candle: ClosedCandle,
        recorded_at: DateTime<Utc>,
    ) -> Result<bool, StoreError> {
        let interval = validate_candle(&candle)?;
        let key = series(&candle);
        let history = self.history.entry(key.clone()).or_default();
        if let Some(last) = history.last()
            && candle.start <= last.start
        {
            if history.get(start_index(history, candle.start)) == Some(&candle) {
                return Ok(false);
            }
            return Err(StoreError::Conflict(format!(
                "closed candle conflicts with published {} {} history",
                candle.product_id, candle.timeframe
            )));
        }
        if history
            .last()
            .is_none_or(|last| candle.start - last.start != interval)
        {
            self.contiguous_from.insert(key.clone(), candle.start);
        }
        history.push(candle);
        self.updated_at.insert(key.clone(), recorded_at);
        self.trim(&key);
        Ok(true)
    }

    /// replace_history: wholesale replacement of one series; the repair proof
    /// arguments decide which forced-gap buckets the new content settles.
    pub fn replace_history(
        &mut self,
        candles: &[ClosedCandle],
        recorded_at: DateTime<Utc>,
        repaired_starts: Option<&BTreeSet<i64>>,
        repaired_window: Option<(i64, i64)>,
        authoritative_empty_starts: Option<&BTreeSet<i64>>,
    ) -> Result<(), StoreError> {
        if candles.is_empty() {
            return invalid("replacement candle history cannot be empty");
        }
        let mut ordered: Vec<&ClosedCandle> = candles.iter().collect();
        ordered.sort_by_key(|c| c.start);
        let key = series(ordered[0]);
        for c in &ordered {
            validate_candle(c)?;
            if series(c) != key {
                return invalid("replacement candles must belong to one product/timeframe");
            }
        }
        let repaired_window = repaired_window
            .map(|w| validate_repair_window(&key.1, w))
            .transpose()?;
        let mut incoming: BTreeMap<i64, ClosedCandle> = BTreeMap::new();
        for c in &ordered {
            if incoming.insert(c.start, (*c).clone()).is_some() {
                return Err(StoreError::Conflict(
                    "replacement candle history contains duplicate starts".into(),
                ));
            }
        }
        let all_starts: BTreeSet<i64> = incoming.keys().copied().collect();
        let authoritative_starts = repaired_starts.unwrap_or(&all_starts);
        let empty_starts = authoritative_empty_starts.cloned().unwrap_or_default();
        if !empty_starts.is_subset(authoritative_starts)
            || empty_starts
                .iter()
                .any(|s| incoming.get(s).is_none_or(|c| !c.synthetic))
        {
            return invalid("authoritative empty starts must identify repaired synthetic candles");
        }
        // Validation is complete; only now may the repair window prove buckets.
        if let Some(window) = repaired_window {
            self.record_repair_window(&key.0, &key.1, window)?;
        }
        let authoritative_nonsynthetic: BTreeMap<i64, ClosedCandle> = incoming
            .iter()
            .filter(|(s, c)| authoritative_starts.contains(s) && !c.synthetic)
            .map(|(s, c)| (*s, c.clone()))
            .collect();
        let change_required = self.change_required.get(&key).cloned().unwrap_or_default();
        for (start, baseline) in &change_required {
            if let Some(candidate) = incoming.get(start)
                && candidate.synthetic
                && (!empty_starts.contains(start) || !baseline.synthetic)
            {
                incoming.insert(*start, baseline.clone());
            }
        }
        let required_starts = self.forced_gaps.get(&key).cloned();
        let differs = |a: &ClosedCandle, b: &ClosedCandle| {
            a.open != b.open
                || a.high != b.high
                || a.low != b.low
                || a.close != b.close
                || a.volume != b.volume
        };
        let changed: BTreeSet<i64> = change_required
            .iter()
            .filter(|(s, baseline)| {
                authoritative_nonsynthetic
                    .get(s)
                    .is_some_and(|c| differs(c, baseline))
            })
            .map(|(s, _)| *s)
            .collect();
        let confirmations = self.confirmations.entry(key.clone()).or_default();
        for start in authoritative_nonsynthetic.keys() {
            if change_required.contains_key(start) && !changed.contains(start) {
                *confirmations.entry(*start).or_insert(0) += 1;
            }
        }
        let settled = confirmations
            .iter()
            .filter(|(_, n)| **n >= UNCHANGED_CONTENT_CONFIRMATIONS_REQUIRED)
            .map(|(s, _)| *s);
        let empty_proven = empty_starts
            .iter()
            .filter(|s| change_required.get(s).is_some_and(|c| c.synthetic))
            .copied();
        let mut proven: BTreeSet<i64> = authoritative_starts
            .iter()
            .filter(|s| !change_required.contains_key(s))
            .copied()
            .chain(changed.iter().copied())
            .chain(settled)
            .chain(empty_proven)
            .collect();
        if let (Some((lo, hi)), Some(Some(required))) = (repaired_window, &required_starts) {
            proven.extend(
                required
                    .iter()
                    .filter(|s| !change_required.contains_key(s) && lo <= **s && **s < hi),
            );
        }
        self.history
            .insert(key.clone(), incoming.into_values().collect());
        self.contiguous_from.remove(&key);
        self.updated_at.insert(key.clone(), recorded_at);
        self.trim(&key);
        self.record_proven_starts(&key, &proven);
        Ok(())
    }

    pub fn record_repair_window(
        &mut self,
        product_id: &str,
        timeframe: &str,
        window: (i64, i64),
    ) -> Result<(), StoreError> {
        Self::check_series(
            product_id,
            timeframe,
            "repair window requires a product and supported timeframe",
        )?;
        let (lo, hi) = validate_repair_window(timeframe, window)?;
        let key = (product_id.to_string(), timeframe.to_string());
        let Some(Some(required)) = self.forced_gaps.get(&key) else {
            return Ok(());
        };
        let change_required = self.change_required.get(&key);
        let proven: BTreeSet<i64> = required
            .iter()
            .filter(|s| change_required.is_none_or(|c| !c.contains_key(s)) && lo <= **s && **s < hi)
            .copied()
            .collect();
        self.record_proven_starts(&key, &proven);
        Ok(())
    }

    fn record_proven_starts(&mut self, key: &Series, proven: &BTreeSet<i64>) {
        let Some(required) = self.forced_gaps.get(key) else {
            return;
        };
        let unresolved: BTreeSet<i64> = match required {
            None => BTreeSet::new(),
            Some(r) => r.difference(proven).copied().collect(),
        };
        if unresolved.is_empty() {
            self.forced_gaps.remove(key);
            self.change_required.remove(key);
            self.confirmations.remove(key);
            return;
        }
        if let Some(c) = self.change_required.get_mut(key) {
            c.retain(|s, _| unresolved.contains(s));
        }
        if let Some(c) = self.confirmations.get_mut(key) {
            c.retain(|s, _| unresolved.contains(s));
        }
        self.forced_gaps.insert(key.clone(), Some(unresolved));
    }

    fn bounded_gap(&self, product_id: &str, timeframe: &str) -> Option<&BTreeSet<i64>> {
        self.forced_gaps
            .get(&(product_id.to_string(), timeframe.to_string()))
            .and_then(Option::as_ref)
            .filter(|s| !s.is_empty())
    }

    /// The oldest exact bucket needing proof, if the gap is bounded.
    pub fn gap_bucket_start(&self, product_id: &str, timeframe: &str) -> Option<i64> {
        self.bounded_gap(product_id, timeframe)
            .and_then(|s| s.first().copied())
    }

    pub fn gap_bucket_starts(&self, product_id: &str, timeframe: &str) -> Option<BTreeSet<i64>> {
        self.bounded_gap(product_id, timeframe).cloned()
    }

    /// The full bounded gap span, including the latest required bucket.
    pub fn gap_bucket_window(&self, product_id: &str, timeframe: &str) -> Option<(i64, i64)> {
        let s = self.bounded_gap(product_id, timeframe)?;
        Some((*s.first()?, *s.last()? + seconds(timeframe)?))
    }

    pub fn mark_gap(
        &mut self,
        product_id: &str,
        timeframe: &str,
        bucket_start: Option<i64>,
        require_change: bool,
    ) -> Result<(), StoreError> {
        Self::check_series(
            product_id,
            timeframe,
            "gap marker requires a product and supported timeframe",
        )?;
        let interval = seconds(timeframe).unwrap();
        if bucket_start.is_some_and(|b| b < 0 || b % interval != 0) {
            return invalid("gap bucket start must be non-negative and timeframe-aligned");
        }
        if require_change && bucket_start.is_none() {
            return invalid("content-change repair requires a bucket start");
        }
        let key = (product_id.to_string(), timeframe.to_string());
        if matches!(self.forced_gaps.get(&key), Some(None)) {
            return Ok(());
        }
        let Some(bucket) = bucket_start else {
            self.forced_gaps.insert(key.clone(), None);
            self.change_required.remove(&key);
            return Ok(());
        };
        self.forced_gaps
            .entry(key.clone())
            .or_insert_with(|| Some(BTreeSet::new()))
            .get_or_insert_with(BTreeSet::new)
            .insert(bucket);
        if require_change
            && let Some(baseline) = self
                .history
                .get(&key)
                .and_then(|h| h.get(start_index(h, bucket)).filter(|c| c.start == bucket))
                .cloned()
        {
            self.change_required
                .entry(key)
                .or_default()
                .entry(bucket)
                .or_insert(baseline);
        }
        Ok(())
    }

    pub fn set_parity_quarantine(
        &mut self,
        product_id: &str,
        timeframe: &str,
        on: bool,
    ) -> Result<(), StoreError> {
        Self::check_series(
            product_id,
            timeframe,
            "parity quarantine requires a product and supported timeframe",
        )?;
        let key = (product_id.to_string(), timeframe.to_string());
        if on {
            self.parity_quarantines.insert(key);
        } else {
            self.parity_quarantines.remove(&key);
        }
        Ok(())
    }

    fn slice(&self, product_id: &str, timeframe: &str) -> &[ClosedCandle] {
        self.history
            .get(&(product_id.to_string(), timeframe.to_string()))
            .map(Vec::as_slice)
            .unwrap_or(&[])
    }

    /// (oldest, newest) candle of a history, or None when empty.
    pub fn bounds(
        &self,
        product_id: &str,
        timeframe: &str,
    ) -> Option<(&ClosedCandle, &ClosedCandle)> {
        let h = self.slice(product_id, timeframe);
        Some((h.first()?, h.last()?))
    }

    pub fn candle_at(
        &self,
        product_id: &str,
        timeframe: &str,
        start: i64,
    ) -> Option<&ClosedCandle> {
        let h = self.slice(product_id, timeframe);
        h.get(start_index(h, start)).filter(|c| c.start == start)
    }

    /// Candles with start in [start, end), oldest first.
    pub fn window(
        &self,
        product_id: &str,
        timeframe: &str,
        start: i64,
        end: i64,
    ) -> &[ClosedCandle] {
        let h = self.slice(product_id, timeframe);
        let lo = start_index(h, start);
        let hi = lo + start_index(&h[lo..], end);
        &h[lo..hi]
    }

    /// Newest candle whose start is strictly before `start`.
    pub fn last_before(
        &self,
        product_id: &str,
        timeframe: &str,
        start: i64,
    ) -> Option<&ClosedCandle> {
        let h = self.slice(product_id, timeframe);
        start_index(h, start).checked_sub(1).map(|i| &h[i])
    }

    pub fn contiguous_count(
        &mut self,
        product_id: &str,
        timeframe: &str,
        limit: Option<i64>,
    ) -> i64 {
        let key = (product_id.to_string(), timeframe.to_string());
        let Some(history) = self.history.get(&key).filter(|h| !h.is_empty()) else {
            return 0;
        };
        let start = *self
            .contiguous_from
            .entry(key)
            .or_insert_with(|| contiguous_candle_suffix(history)[0].start);
        let count = (history.len() - start_index(history, start)) as i64;
        limit.map_or(count, |l| count.min(l).max(0))
    }

    pub fn history(&self, product_id: &str, timeframe: &str) -> &[ClosedCandle] {
        self.slice(product_id, timeframe)
    }

    pub fn health(
        &mut self,
        product_id: &str,
        timeframe: &str,
        stale: Option<(DateTime<Utc>, f64)>,
        include_parity_quarantine: bool,
    ) -> StreamState {
        if seconds(timeframe).is_none() {
            return StreamState::Unsupported;
        }
        let key = (product_id.to_string(), timeframe.to_string());
        if self.forced_gaps.contains_key(&key)
            || (include_parity_quarantine && self.parity_quarantines.contains(&key))
        {
            return StreamState::Gap;
        }
        let required = self.requirements.get(&key).copied().unwrap_or(1);
        if self.contiguous_count(product_id, timeframe, Some(required)) < required {
            return StreamState::Warming;
        }
        if let Some((now, after)) = stale
            && self
                .updated_at
                .get(&key)
                .is_some_and(|t| (now - *t).as_seconds_f64() > after)
        {
            return StreamState::Stale;
        }
        StreamState::Healthy
    }

    /// Public bound on stored candles for a series (requirement/retention + margin).
    pub fn capacity(&self, product_id: &str, timeframe: &str) -> i64 {
        self.capacity_of(&(product_id.to_string(), timeframe.to_string()))
    }

    fn capacity_of(&self, key: &Series) -> i64 {
        self.requirements
            .get(key)
            .copied()
            .unwrap_or(1)
            .max(self.retention.get(key).copied().unwrap_or(0))
            + self.safety_margin
    }

    fn trim(&mut self, key: &Series) {
        let capacity = self.capacity_of(key) as usize;
        if let Some(h) = self.history.get_mut(key)
            && h.len() > capacity
        {
            h.drain(..h.len() - capacity);
        }
        self.forget_forced_gaps_before_retained_history(key);
    }

    fn forget_forced_gaps_before_retained_history(&mut self, key: &Series) {
        let Some(Some(required)) = self.forced_gaps.get(key) else {
            return;
        };
        let Some(oldest) = self
            .history
            .get(key)
            .and_then(|h| h.first())
            .map(|c| c.start)
        else {
            return;
        };
        let Some(change) = self.change_required.get(key) else {
            return;
        };
        let stale: BTreeSet<i64> = required
            .iter()
            .filter(|s| **s < oldest && change.contains_key(s))
            .copied()
            .collect();
        if stale.is_empty() {
            return;
        }
        let remaining: BTreeSet<i64> = required.difference(&stale).copied().collect();
        let keep = |m: &mut BTreeMap<i64, _>| m.retain(|s, _| remaining.contains(s));
        if let Some(c) = self.change_required.get_mut(key) {
            keep(c);
            if c.is_empty() {
                self.change_required.remove(key);
            }
        }
        if let Some(c) = self.confirmations.get_mut(key) {
            c.retain(|s, _| remaining.contains(s));
            if c.is_empty() {
                self.confirmations.remove(key);
            }
        }
        if remaining.is_empty() {
            self.forced_gaps.remove(key);
        } else {
            self.forced_gaps.insert(key.clone(), Some(remaining));
        }
    }
}
