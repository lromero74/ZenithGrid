//! Port of market_stream/gap_repair.BoundedCandleBackfill (the path the
//! stream uses: `backfill_requirements`): coordinator-bounded public REST
//! candle backfill with paged request planning, tiered fair selection that
//! persists across runs, learned coarse seeds for a prior close, prior-candle
//! continuity, and coverage proofs for repaired windows.

mod native_history;

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet, VecDeque};
use std::sync::Arc;

use futures_util::future::BoxFuture;
use rust_decimal::Decimal;
use serde_json::Value;
use tokio::sync::Semaphore;

use super::candle_store::Series;
use super::models::{ClosedCandle, is_valid_product_id};
use super::pydecimal::parse_py_decimal;
use super::rollups::rollup_closed_candles;
use super::timeframes::{SYNTHETIC, seconds};

/// utils/candle_utils.MAX_COINBASE_CANDLES_PER_REQUEST
pub const MAX_CANDLES_PER_REQUEST: i64 = 300;
pub const MAX_LEARNED_COARSE_SEEDS: usize = 5_000;
const NO_CANDLES: &str = "REST backfill returned no candles";

/// (transport product, start, end, timeframe): one Coinbase candles page.
pub type Window = (String, i64, i64, String);

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum FetchError {
    /// HTTP 429: the coordinator must slow down.
    RateLimited,
    Failed(String),
}

impl std::fmt::Display for FetchError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::RateLimited => f.write_str("public candles request was rate limited"),
            Self::Failed(e) => f.write_str(e),
        }
    }
}

pub type Fetcher =
    Arc<dyn Fn(Window) -> BoxFuture<'static, Result<Vec<Value>, FetchError>> + Send + Sync>;
/// Awaited before every physical request (the shared REST budget).
pub type Permit = Arc<dyn Fn(Owner) -> BoxFuture<'static, Result<(), String>> + Send + Sync>;

/// Complete cooldown feedback while the request still holds its concurrency slot.
pub type RateLimitObserver = Arc<dyn Fn() -> BoxFuture<'static, ()> + Send + Sync>;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Owner {
    Repair,
    Canonical,
    Parity,
}

impl Owner {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Repair => "repair",
            Self::Canonical => "canonical",
            Self::Parity => "parity",
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Plan {
    pub product_id: String,
    pub transport_product_id: String,
    pub timeframe: String,
    pub lookback: i64,
    pub source_timeframe: String,
    pub source_start: i64,
    pub source_end: i64,
    pub fetch_start: i64,
    pub aggregation_factor: i64,
    pub request_count: i64,
    pub seed_request_window: Option<Window>,
}

impl Plan {
    fn key(&self) -> Series {
        (self.product_id.clone(), self.timeframe.clone())
    }
}

#[derive(Debug, Clone, Default, PartialEq)]
pub struct RequirementBackfillResult {
    pub completed: BTreeMap<Series, Vec<ClosedCandle>>,
    pub deferred: Vec<Series>,
    pub errors: BTreeMap<Series, String>,
    pub request_count: usize,
    pub coverage_windows: BTreeMap<Series, (i64, i64)>,
    pub authoritative_empty_starts: BTreeMap<Series, BTreeSet<i64>>,
    pub quiet_windows: BTreeMap<Series, (i64, i64)>,
}

/// Why one plan produced no candles.
enum PlanError {
    Coverage(String, (i64, i64)),
    Other(String),
}

impl PlanError {
    fn message(&self) -> &str {
        match self {
            Self::Coverage(m, _) | Self::Other(m) => m,
        }
    }
}

/// Insertion-ordered, bounded (oldest evicted first) like the Python dicts.
#[derive(Debug)]
struct Bounded<K, V> {
    order: VecDeque<K>,
    map: HashMap<K, V>,
}

impl<K, V> Default for Bounded<K, V> {
    fn default() -> Self {
        Self {
            order: VecDeque::new(),
            map: HashMap::new(),
        }
    }
}

impl<K: std::hash::Hash + Eq + Clone, V> Bounded<K, V> {
    fn contains(&self, k: &K) -> bool {
        self.map.contains_key(k)
    }
    fn get(&self, k: &K) -> Option<&V> {
        self.map.get(k)
    }
    fn insert_new(&mut self, k: K, v: V) {
        if self.map.contains_key(&k) {
            return;
        }
        if self.map.len() >= MAX_LEARNED_COARSE_SEEDS
            && let Some(oldest) = self.order.pop_front()
        {
            self.map.remove(&oldest);
        }
        self.order.push_back(k.clone());
        self.map.insert(k, v);
    }
}

pub struct BoundedCandleBackfill {
    fetcher: Fetcher,
    permit: Option<Permit>,
    rate_limit_observer: Option<RateLimitObserver>,
    pub max_requests_per_run: i64,
    pub max_requests_per_batch: Option<i64>,
    pub owner: Owner,
    semaphore: Arc<Semaphore>,
    /// Tier cursors: priority, secondary priority, regular.
    cursors: [usize; 3],
    deferred_tier_batches: [u32; 3],
    next_keys: [Option<Series>; 3],
    coarse_seed_required: Bounded<Series, ()>,
    coarse_seed_cache: Bounded<Window, ClosedCandle>,
    product_transports: HashMap<String, String>,
}

fn floor_to(value: i64, interval: i64) -> i64 {
    value.div_euclid(interval) * interval
}

impl BoundedCandleBackfill {
    pub fn new(
        fetcher: Fetcher,
        max_concurrency: usize,
        max_requests_per_run: i64,
        max_requests_per_batch: Option<i64>,
        owner: Owner,
    ) -> Result<Self, String> {
        if max_concurrency == 0 || max_requests_per_run <= 0 {
            return Err("backfill concurrency and request budget must be positive".into());
        }
        if max_requests_per_batch.is_some_and(|b| b <= 0) {
            return Err("backfill soft batch limit must be a positive integer".into());
        }
        Ok(Self {
            fetcher,
            permit: None,
            rate_limit_observer: None,
            max_requests_per_run,
            max_requests_per_batch,
            owner,
            semaphore: Arc::new(Semaphore::new(max_concurrency)),
            cursors: [0; 3],
            deferred_tier_batches: [0; 3],
            next_keys: [None, None, None],
            coarse_seed_required: Bounded::default(),
            coarse_seed_cache: Bounded::default(),
            product_transports: HashMap::new(),
        })
    }

    pub fn with_permit(mut self, permit: Permit) -> Self {
        self.permit = Some(permit);
        self
    }

    pub fn with_rate_limit_observer(mut self, observer: RateLimitObserver) -> Self {
        self.rate_limit_observer = Some(observer);
        self
    }

    /// Replace logical-to-final Coinbase REST transport mappings.
    pub fn configure_product_transports(
        &mut self,
        mapping: &[(String, String)],
    ) -> Result<(), String> {
        if mapping
            .iter()
            .any(|(l, t)| !is_valid_product_id(l) || !is_valid_product_id(t))
        {
            return Err("product transport mapping contains an invalid product".into());
        }
        let map: HashMap<String, String> = mapping.iter().cloned().collect();
        if map.values().any(|t| map.get(t).is_some_and(|tt| tt != t)) {
            return Err("product transport mapping targets must be final".into());
        }
        self.product_transports = map;
        Ok(())
    }

    /// _plan_source: which pages prove `lookback` target candles ending at
    /// `end` (or the anchored gap), including an optional coarse seed page.
    pub fn plan_source(
        &self,
        product_id: &str,
        timeframe: &str,
        lookback: i64,
        end: i64,
        gap_anchor: Option<i64>,
        gap_window: Option<(i64, i64)>,
    ) -> Result<Plan, String> {
        let Some(target_interval) =
            seconds(timeframe).filter(|_| !product_id.is_empty() && lookback > 0 && end > 0)
        else {
            return Err(
                "backfill plan requires a product, supported timeframe, lookback, and end".into(),
            );
        };
        let transport = self
            .product_transports
            .get(product_id)
            .cloned()
            .unwrap_or_else(|| product_id.to_string());
        let (mut source_timeframe, mut factor) = SYNTHETIC
            .iter()
            .find(|(t, _, _)| *t == timeframe)
            .map(|(_, base, f)| (base.to_string(), *f))
            .unwrap_or_else(|| (timeframe.to_string(), 1));
        let mut source_interval = seconds(&source_timeframe).unwrap();
        let mut aligned_end = floor_to(end, target_interval);
        let mut anchored = false;
        let mut gap_anchor = gap_anchor;
        let mut gap_window_end = None;
        if let Some((lo, hi)) = gap_window {
            if lo < 0 || lo >= hi || lo % target_interval != 0 || hi % target_interval != 0 {
                return Err(
                    "backfill gap window must contain aligned target-timeframe boundaries".into(),
                );
            }
            gap_anchor = Some(lo);
            gap_window_end = Some(hi);
        }
        if let Some(anchor) = gap_anchor {
            if anchor < 0 || anchor % target_interval != 0 {
                return Err(
                    "backfill gap anchor must be a non-negative target-timeframe boundary".into(),
                );
            }
            if anchor + target_interval <= aligned_end {
                aligned_end = gap_window_end
                    .unwrap_or(anchor + target_interval)
                    .min(aligned_end);
                anchored = true;
            }
        }
        if aligned_end <= 0 {
            return Err("backfill end does not contain a closed target timeframe".into());
        }
        let minute = 60;
        if anchored && target_interval <= MAX_CANDLES_PER_REQUEST * minute {
            source_timeframe = "ONE_MINUTE".into();
            factor = target_interval / minute;
            source_interval = minute;
        }
        let mut source_count = if anchored {
            (aligned_end - gap_anchor.unwrap()).div_euclid(source_interval)
        } else {
            lookback * factor
        };
        if anchored && source_count > MAX_CANDLES_PER_REQUEST {
            // Keep proof anchored at the oldest gap but consume whole target
            // candles per page so a growing gap cannot outrun repair.
            let target_count = (MAX_CANDLES_PER_REQUEST / factor).max(1);
            source_count = target_count * factor;
            aligned_end = gap_anchor.unwrap() + target_count * target_interval;
        }
        let needs_seed = self.owner == Owner::Repair && !anchored && source_count > 1;
        let planned = source_count + i64::from(needs_seed);
        let request_count =
            (planned + MAX_CANDLES_PER_REQUEST - 1).div_euclid(MAX_CANDLES_PER_REQUEST);
        let fetch_count = if anchored {
            MAX_CANDLES_PER_REQUEST
        } else if needs_seed {
            request_count * MAX_CANDLES_PER_REQUEST
        } else {
            source_count
        };
        let source_start = aligned_end - source_count * source_interval;
        let mut fetch_start = (aligned_end - fetch_count * source_interval).max(0);
        let mut seed = None;
        let key = (product_id.to_string(), timeframe.to_string());
        if self.coarse_seed_required.contains(&key)
            && fetch_start > 0
            && !(self.owner == Owner::Canonical && source_count == 1)
        {
            let seed_timeframe = if source_interval < 3600 {
                "ONE_HOUR"
            } else {
                "ONE_DAY"
            };
            let seed_interval = seconds(seed_timeframe).unwrap();
            let mut seed_end =
                (fetch_start + seed_interval - 1).div_euclid(seed_interval) * seed_interval;
            if seed_end > source_start {
                seed_end = floor_to(fetch_start, seed_interval);
            }
            if seed_end > 0 {
                fetch_start = seed_end;
                seed = Some((
                    transport.clone(),
                    (seed_end - MAX_CANDLES_PER_REQUEST * seed_interval).max(0),
                    seed_end,
                    seed_timeframe.to_string(),
                ));
            }
        }
        let page_span = MAX_CANDLES_PER_REQUEST * source_interval;
        let request_count = (aligned_end - fetch_start + page_span - 1).div_euclid(page_span)
            + i64::from(seed.is_some());
        Ok(Plan {
            product_id: product_id.to_string(),
            transport_product_id: transport,
            timeframe: timeframe.to_string(),
            lookback,
            source_timeframe,
            source_start,
            source_end: aligned_end,
            fetch_start,
            aggregation_factor: factor,
            request_count,
            seed_request_window: seed,
        })
    }

    /// Source pages, then the seed page unless its prior is already cached.
    fn request_windows(&self, plan: &Plan) -> Vec<Window> {
        let interval = seconds(&plan.source_timeframe).unwrap();
        let span = MAX_CANDLES_PER_REQUEST * interval;
        let mut windows: Vec<Window> = (plan.fetch_start..plan.source_end)
            .step_by(span as usize)
            .map(|start| {
                (
                    plan.transport_product_id.clone(),
                    start,
                    (start + span).min(plan.source_end),
                    plan.source_timeframe.clone(),
                )
            })
            .collect();
        if let Some(seed) = &plan.seed_request_window
            && !self.coarse_seed_cache.contains(seed)
        {
            windows.push(seed.clone());
        }
        windows
    }

    /// _select_plan_group: rotate from `cursor`, admit what fits the remaining
    /// request and soft batch limits; returns (admitted, postponed, rejected,
    /// used, next cursor).
    #[allow(clippy::type_complexity)]
    fn select_group<'a>(
        &self,
        plans: &[&'a Plan],
        cursor: usize,
        request_limit: i64,
        selected_pages: &mut HashSet<Window>,
        batch_limit: Option<i64>,
    ) -> (
        Vec<&'a Plan>,
        Vec<Series>,
        BTreeMap<Series, String>,
        i64,
        usize,
    ) {
        if plans.is_empty() {
            return (Vec::new(), Vec::new(), BTreeMap::new(), 0, cursor);
        }
        let n = plans.len();
        let start = cursor % n;
        let (mut selected, mut deferred, mut errors) = (Vec::new(), Vec::new(), BTreeMap::new());
        let mut remaining = request_limit;
        let (mut last_selected, mut first_deferred) = (None, None);
        for offset in 0..n {
            let plan = plans[(start + offset) % n];
            let pages: HashSet<Window> = self.request_windows(plan).into_iter().collect();
            let incremental = pages.difference(selected_pages).count() as i64;
            if pages.len() as i64 > self.max_requests_per_run {
                errors.insert(
                    plan.key(),
                    "series requires more requests than the per-run backfill budget".into(),
                );
            } else if incremental <= remaining
                && (batch_limit.is_none()
                    || selected_pages.is_empty()
                    || incremental == 0
                    || selected_pages.len() as i64 + incremental <= batch_limit.unwrap())
            {
                selected.push(plan);
                selected_pages.extend(pages);
                remaining -= incremental;
                last_selected = Some(offset);
            } else {
                deferred.push(plan.key());
                first_deferred.get_or_insert(offset);
            }
        }
        let advance = first_deferred.or(last_selected.map(|o| o + 1)).unwrap_or(1);
        (
            selected,
            deferred,
            errors,
            request_limit - remaining,
            (start + advance) % n,
        )
    }

    /// _select_backfill_plans: priority, secondary, regular tiers share one
    /// request budget; a tier postponed for four constrained batches is promoted.
    #[allow(clippy::type_complexity)]
    fn select_plans<'a>(
        &mut self,
        plans: &'a [Plan],
        priority: &HashSet<Series>,
        secondary: &HashSet<Series>,
        request_limit: i64,
        batch_limit: Option<i64>,
    ) -> (Vec<&'a Plan>, Vec<Series>, BTreeMap<Series, String>) {
        let secondary: HashSet<&Series> = secondary
            .iter()
            .filter(|k| !priority.contains(*k))
            .collect();
        let tier_of = |p: &Plan| {
            let k = p.key();
            if priority.contains(&k) {
                0
            } else if secondary.contains(&k) {
                1
            } else {
                2
            }
        };
        let groups: [Vec<&Plan>; 3] =
            std::array::from_fn(|t| plans.iter().filter(|p| tier_of(p) == t).collect());
        let mut order = [0usize, 1, 2];
        order.sort_by_key(|&t| {
            let b = self.deferred_tier_batches[t];
            (if b >= 4 { -(b as i64) } else { 0 }, t)
        });
        let mut selected_pages = HashSet::new();
        let (mut selected, mut deferred, mut errors) = (Vec::new(), Vec::new(), BTreeMap::new());
        let mut remaining = request_limit;
        for tier in order {
            let earlier_used = !selected_pages.is_empty();
            let group = &groups[tier];
            let mut cursor = self.cursors[tier];
            if let Some(next) = &self.next_keys[tier]
                && !group.is_empty()
            {
                // Keep the waiting series' identity, not its former index.
                cursor = group.iter().position(|p| p.key() >= *next).unwrap_or(0);
            }
            let (admitted, postponed, rejected, used, cursor) =
                self.select_group(group, cursor, remaining, &mut selected_pages, batch_limit);
            self.cursors[tier] = cursor;
            if !group.is_empty() {
                self.next_keys[tier] = Some(group[cursor].key());
            }
            self.deferred_tier_batches[tier] = if !postponed.is_empty() && earlier_used {
                self.deferred_tier_batches[tier] + 1
            } else {
                0
            };
            selected.extend(admitted);
            deferred.extend(postponed);
            errors.extend(rejected);
            remaining -= used;
        }
        (selected, deferred, errors)
    }

    async fn fetch_window(&self, window: Window) -> Result<Vec<Value>, FetchError> {
        let _slot = self.semaphore.acquire().await.expect("semaphore open");
        if let Some(permit) = &self.permit {
            permit(self.owner).await.map_err(|error| {
                FetchError::Failed(format!("stream REST permit refused: {error}"))
            })?;
        }
        let result = (self.fetcher)(window).await;
        if result == Err(FetchError::RateLimited)
            && let Some(observer) = &self.rate_limit_observer
        {
            observer().await;
        }
        result
    }

    /// backfill_requirements: select what fits this run's budget, fetch each
    /// distinct page once, and roll each plan's source up to its target.
    #[allow(clippy::too_many_arguments)]
    pub async fn backfill_requirements(
        &mut self,
        requirements: &BTreeMap<Series, i64>,
        end: i64,
        gap_anchors: &HashMap<Series, i64>,
        gap_windows: &HashMap<Series, (i64, i64)>,
        prior_candles: &HashMap<Series, ClosedCandle>,
        priority: &HashSet<Series>,
        secondary: &HashSet<Series>,
        request_limit: Option<i64>,
        batch_request_limit: Option<i64>,
    ) -> Result<RequirementBackfillResult, String> {
        let limit = request_limit.unwrap_or(self.max_requests_per_run);
        if !(1..=self.max_requests_per_run).contains(&limit) {
            return Err(
                "temporary request limit must be between 1 and the per-run backfill budget".into(),
            );
        }
        if batch_request_limit.is_some_and(|b| b <= 0) {
            return Err("temporary soft batch limit must be a positive integer".into());
        }
        let batch_limit = [self.max_requests_per_batch, batch_request_limit]
            .into_iter()
            .flatten()
            .min();
        let plans: Vec<Plan> = requirements
            .iter()
            .map(|(key, lookback)| {
                self.plan_source(
                    &key.0,
                    &key.1,
                    *lookback,
                    end,
                    gap_anchors.get(key).copied(),
                    gap_windows.get(key).copied(),
                )
            })
            .collect::<Result<_, _>>()?;
        if plans.is_empty() {
            return Ok(RequirementBackfillResult::default());
        }
        let (selected, deferred, mut errors) =
            self.select_plans(&plans, priority, secondary, limit, batch_limit);
        // Every selected plan's windows are fixed before any page lands
        // (Python creates all page tasks before awaiting any).
        let plan_windows: Vec<Vec<Window>> =
            selected.iter().map(|p| self.request_windows(p)).collect();
        let cached_seeds: Vec<Option<ClosedCandle>> = selected
            .iter()
            .map(|p| {
                p.seed_request_window
                    .as_ref()
                    .and_then(|w| self.coarse_seed_cache.get(w).cloned())
            })
            .collect();
        let mut unique: Vec<Window> = Vec::new();
        let mut seen = HashSet::new();
        for w in plan_windows.iter().flatten() {
            if seen.insert(w.clone()) {
                unique.push(w.clone());
            }
        }
        let fetched =
            futures_util::future::join_all(unique.iter().cloned().map(|w| self.fetch_window(w)))
                .await;
        let pages: HashMap<Window, Result<Vec<Value>, FetchError>> =
            unique.iter().cloned().zip(fetched).collect();

        let mut result = RequirementBackfillResult {
            request_count: pages.len(),
            deferred,
            ..Default::default()
        };
        for ((plan, windows), cached_seed) in selected.iter().zip(&plan_windows).zip(cached_seeds) {
            let key = plan.key();
            match self.source_history(plan, windows, &pages, prior_candles.get(&key), cached_seed) {
                Ok(candles) if candles.is_empty() => {
                    let window = (plan.source_start, plan.source_end);
                    errors.insert(
                        key.clone(),
                        format!("{NO_CANDLES} for {} {}", plan.product_id, plan.timeframe),
                    );
                    result.coverage_windows.insert(key.clone(), window);
                    result.quiet_windows.insert(key.clone(), window);
                    self.coarse_seed_required.insert_new(key, ());
                }
                Ok(candles) => {
                    result
                        .coverage_windows
                        .insert(key.clone(), (plan.source_start, plan.source_end));
                    let empty: BTreeSet<i64> = candles
                        .iter()
                        .filter(|c| c.synthetic)
                        .map(|c| c.start)
                        .collect();
                    if !empty.is_empty() {
                        result.authoritative_empty_starts.insert(key.clone(), empty);
                    }
                    result.completed.insert(key, candles);
                }
                Err(e) => {
                    if e.message().contains("prior close") {
                        self.coarse_seed_required.insert_new(key.clone(), ());
                    }
                    if let PlanError::Coverage(_, window) = &e {
                        result.coverage_windows.insert(key.clone(), *window);
                    }
                    errors.insert(key, e.message().to_string());
                }
            }
        }
        result.errors = errors;
        Ok(result)
    }

    /// _fetch_source_history for one plan over already-fetched pages.
    fn source_history(
        &mut self,
        plan: &Plan,
        windows: &[Window],
        pages: &HashMap<Window, Result<Vec<Value>, FetchError>>,
        prior_candle: Option<&ClosedCandle>,
        cached_seed: Option<ClosedCandle>,
    ) -> Result<Vec<ClosedCandle>, PlanError> {
        let other = |m: String| PlanError::Other(m);
        let interval = seconds(&plan.source_timeframe).unwrap();
        let mut converted: Vec<Vec<ClosedCandle>> = Vec::with_capacity(windows.len());
        for w in windows {
            let rows = pages[w].as_ref().map_err(|e| other(e.to_string()))?;
            let page = rows
                .iter()
                .map(|r| convert_rest_candle(&plan.product_id, r, &w.3))
                .collect::<Result<Vec<_>, _>>()
                .map_err(|e| {
                    other(format!(
                        "invalid REST candle response for {}: {e}",
                        plan.product_id
                    ))
                })?;
            converted.push(page);
        }
        if windows
            .iter()
            .zip(&converted)
            .any(|(w, page)| page.iter().any(|c| c.start < w.1 || c.start > w.2))
        {
            return Err(other(format!(
                "REST candle response for {} is outside the requested window",
                plan.product_id
            )));
        }
        let mut source: Vec<ClosedCandle> = windows
            .iter()
            .zip(&converted)
            .filter(|(w, _)| Some(*w) != plan.seed_request_window.as_ref())
            .flat_map(|(w, page)| page.iter().filter(move |c| c.start < w.2).cloned())
            .collect();
        source.sort_by_key(|c| c.start);
        let starts: HashSet<i64> = source.iter().map(|c| c.start).collect();
        if starts.len() != source.len() || source.iter().any(|c| c.start % interval != 0) {
            return Err(other(format!(
                "REST candle response for {} has duplicate or misaligned starts",
                plan.product_id
            )));
        }
        let mut prior = source
            .iter()
            .rev()
            .find(|c| c.start < plan.source_start)
            .cloned();
        if prior.is_none()
            && let Some(local) = prior_candle
        {
            if local.product_id != plan.product_id
                || local.timeframe != plan.source_timeframe
                || local.start + interval != plan.source_start
                || (local.synthetic && self.owner != Owner::Canonical)
            {
                return Err(other(
                    "local prior candle does not immediately precede the repair window".into(),
                ));
            }
            prior = Some(local.clone());
        }
        if prior.is_none()
            && let Some(seed_window) = &plan.seed_request_window
        {
            prior = cached_seed;
            if prior.is_none() {
                let index = windows
                    .iter()
                    .position(|w| w == seed_window)
                    .expect("uncached seed window is requested");
                let mut seed_page = converted[index].clone();
                let seed_interval = seconds(&seed_window.3).unwrap();
                let seed_end = seed_window.2;
                let seed_starts: Vec<i64> = seed_page
                    .iter()
                    .map(|c| c.start)
                    .filter(|s| *s < seed_end)
                    .collect();
                let unique: HashSet<&i64> = seed_starts.iter().collect();
                if unique.len() != seed_starts.len()
                    || seed_starts.iter().any(|s| s % seed_interval != 0)
                {
                    return Err(other(format!(
                        "REST candle response for {} has duplicate or misaligned seed starts",
                        plan.product_id
                    )));
                }
                seed_page.sort_by_key(|c| c.start);
                prior = seed_page
                    .into_iter()
                    .rev()
                    .find(|c| c.start + seed_interval <= seed_end);
                if let Some(p) = &prior {
                    self.coarse_seed_cache
                        .insert_new(seed_window.clone(), p.clone());
                }
            }
        }
        source.retain(|c| c.start >= plan.source_start);
        rollup_closed_candles(
            &source,
            &plan.timeframe,
            Some(plan.source_start),
            Some(plan.source_end),
            prior.map(|p| p.close),
            Some(&plan.product_id),
            Some(&plan.source_timeframe),
        )
        .map_err(|e| PlanError::Coverage(e, (plan.source_start, plan.source_end)))
    }
}

/// _convert_rest_candle: a Coinbase candles row as a ClosedCandle (n=0).
pub fn convert_rest_candle(
    product_id: &str,
    row: &Value,
    timeframe: &str,
) -> Result<ClosedCandle, String> {
    let field = |k: &str| row.get(k).ok_or_else(|| format!("'{k}'"));
    // int(candle["start"]): an int, or a string holding one.
    let start = match field("start")? {
        Value::Number(n) if !n.is_f64() => n.as_i64().ok_or("start out of range")?,
        Value::Number(n) => n.as_f64().map(f64::trunc).ok_or("start out of range")? as i64,
        Value::String(s) => s.trim().parse::<i64>().map_err(|e| e.to_string())?,
        other => return Err(format!("invalid start {other}")),
    };
    // Decimal(value): strings and integers. Coinbase sends strings; a JSON
    // float would become its binary expansion in Python, so it fails closed.
    let dec = |k: &str| -> Result<Decimal, String> {
        match field(k)? {
            v @ Value::String(_) => parse_py_decimal(v),
            Value::Number(n) if !n.is_f64() => parse_py_decimal(&Value::String(n.to_string())),
            other => Err(format!(
                "conversion from {other} to Decimal is not supported"
            )),
        }
    };
    let candle = ClosedCandle {
        product_id: product_id.to_string(),
        timeframe: timeframe.to_string(),
        start,
        open: dec("open")?,
        high: dec("high")?,
        low: dec("low")?,
        close: dec("close")?,
        volume: dec("volume")?,
        trade_count: 0,
        synthetic: false,
        synthetic_count: 0,
        synthetic_total: 0,
    };
    candle.validate()?;
    Ok(candle)
}

#[cfg(test)]
mod permit_tests {
    use std::sync::Arc;
    use std::sync::atomic::{AtomicUsize, Ordering};

    use super::{BoundedCandleBackfill, FetchError, Fetcher, Owner, Permit};

    #[tokio::test]
    async fn shared_permit_error_stops_before_the_physical_fetcher() {
        let fetches = Arc::new(AtomicUsize::new(0));
        let fetch_count = Arc::clone(&fetches);
        let fetcher: Fetcher = Arc::new(move |_| {
            let fetch_count = Arc::clone(&fetch_count);
            Box::pin(async move {
                fetch_count.fetch_add(1, Ordering::SeqCst);
                Ok(Vec::new())
            })
        });
        let permit: Permit =
            Arc::new(|_| Box::pin(async { Err("Redis coordinator unavailable".to_string()) }));
        let backfill = BoundedCandleBackfill::new(fetcher, 1, 1, None, Owner::Repair)
            .unwrap()
            .with_permit(permit);

        let result = backfill
            .fetch_window(("BTC-USD".into(), 0, 60, "ONE_MINUTE".into()))
            .await;

        assert_eq!(
            result,
            Err(FetchError::Failed(
                "stream REST permit refused: Redis coordinator unavailable".into()
            ))
        );
        assert_eq!(fetches.load(Ordering::SeqCst), 0);
    }

    #[tokio::test]
    async fn feedback_finishes_before_page_returns() {
        for outcome in [
            Ok(vec![]),
            Err(FetchError::Failed("offline".into())),
            Err(FetchError::RateLimited),
        ] {
            let events = Arc::new(AtomicUsize::new(0));
            let counter = events.clone();
            let reply = outcome.clone();
            let fetcher: Fetcher = Arc::new(move |_| Box::pin(std::future::ready(reply.clone())));
            let backfill = BoundedCandleBackfill::new(fetcher, 1, 1, None, Owner::Repair)
                .unwrap()
                .with_rate_limit_observer(Arc::new(move || {
                    let counter = counter.clone();
                    Box::pin(async move {
                        tokio::task::yield_now().await;
                        counter.fetch_add(1, Ordering::SeqCst);
                    })
                }));
            let result = backfill
                .fetch_window(("BTC-USD".into(), 0, 60, "ONE_MINUTE".into()))
                .await;
            assert_eq!(result, outcome);
            assert_eq!(
                events.load(Ordering::SeqCst),
                usize::from(result == Err(FetchError::RateLimited))
            );
        }
    }
}
