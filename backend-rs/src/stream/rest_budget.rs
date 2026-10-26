//! Port of market_stream/rest_budget.StreamRestRequestBudget: one shared,
//! low-rate budget for the stream's background public REST calls (repair,
//! canonical finalization, parity, trade replay): a global per-minute cap,
//! per-owner sub-budgets, minimum spacing, and 429 feedback (cooldown, 80%
//! throttle, stepwise recovery).
//!
//! `try_reserve` is one pass of Python's reserve loop (grant, or the wait
//! before re-checking); `reserve` loops it on a monotonic clock.

use std::collections::VecDeque;
use std::sync::Arc;

use serde_json::{Value, json};
use tokio::sync::Mutex;

use super::repair_coordination::{RebalanceInputs, rebalance_rest_budget};
use crate::pyfmt::{py_floordiv, py_round};

pub const STREAM_REPLAY_REQUESTS_PER_MINUTE: i64 = 3;
pub const STREAM_PARITY_DIAGNOSTIC_REQUESTS_PER_MINUTE: i64 = 1;
pub const STREAM_HISTORY_REPAIR_REQUESTS_PER_MINUTE: i64 = 1;
pub const STREAM_LIVE_GAP_REPAIR_REQUESTS_PER_MINUTE: i64 = 12;
pub const STREAM_RECOVERY_EXERCISE_REPAIR_REQUESTS_PER_MINUTE: i64 = 12;
/// Bounded work-conserving allowance for live-gap repairs: one extra request
/// per waiting live gap beyond the unconditional base, at most this many.
/// (Mirrors repair_coordination.STREAM_LIVE_GAP_REPAIR_WORKCONSERVING_EXTRA_MAX.)
pub const STREAM_LIVE_GAP_REPAIR_WORKCONSERVING_EXTRA_MAX: i64 = 12;
/// Floor canonical never drops below while the allowance borrows: even the
/// conservative profile (whose warmup reserve is 0) keeps finalization alive.
/// (Mirrors repair_coordination.STREAM_LIVE_GAP_REPAIR_CANONICAL_RESERVE_MINIMUM.)
pub const STREAM_LIVE_GAP_REPAIR_CANONICAL_RESERVE_MINIMUM: i64 = 1;
pub const STREAM_RESTART_RECOVERY_CANONICAL_REQUESTS_PER_MINUTE: i64 = 1;
pub const STREAM_RESTART_RECOVERY_CANONICAL_FLOOR_REQUESTS_PER_MINUTE: i64 = 120;

/// Budget owners, in Python's dict order.
pub const OWNERS: [&str; 4] = ["repair", "canonical", "parity", "replay"];

fn owner_index(owner: &str) -> Result<usize, String> {
    OWNERS.iter().position(|o| *o == owner).ok_or_else(|| {
        "stream REST request owner must be repair, canonical, parity, or replay".into()
    })
}

#[derive(Debug, Clone, Default)]
pub struct BudgetConfig {
    pub max_requests_per_minute: i64,
    pub min_requests_per_minute: Option<i64>,
    pub min_interval_seconds: f64,
    pub rate_limit_cooldown_seconds: f64,
    pub recovery_interval_seconds: f64,
    pub repair_requests_per_minute: Option<i64>,
    pub canonical_requests_per_minute: i64,
    pub parity_requests_per_minute: Option<i64>,
    pub replay_requests_per_minute: i64,
}

impl BudgetConfig {
    /// Python's constructor defaults.
    pub fn new(max_requests_per_minute: i64) -> Self {
        Self {
            max_requests_per_minute,
            min_interval_seconds: 1.0,
            rate_limit_cooldown_seconds: 60.0,
            recovery_interval_seconds: 600.0,
            ..Default::default()
        }
    }
}

/// The stream's owner split of one per-minute REST capacity
/// (lifecycle.start_market_stream): replay, parity and repair take their
/// small fixed shares and canonical finalization gets the rest.
pub fn stream_budget_config(capacity: i64) -> Result<BudgetConfig, String> {
    if capacity < 4 {
        return Err("stream REST capacity must be at least 4 requests per minute".into());
    }
    let replay = STREAM_REPLAY_REQUESTS_PER_MINUTE.min(capacity - 1);
    let available = capacity - replay;
    let parity = STREAM_PARITY_DIAGNOSTIC_REQUESTS_PER_MINUTE.min(available - 1);
    let repair = STREAM_HISTORY_REPAIR_REQUESTS_PER_MINUTE.min(available - parity - 1);
    let mut config = BudgetConfig::new(capacity);
    config.min_interval_seconds = 60.0 / capacity as f64;
    config.repair_requests_per_minute = Some(repair);
    config.canonical_requests_per_minute = available - parity - repair;
    config.parity_requests_per_minute = Some(parity);
    config.replay_requests_per_minute = replay;
    Ok(config)
}

#[derive(Debug)]
pub struct StreamRestRequestBudget {
    pub max_requests_per_minute: i64,
    pub min_requests_per_minute: i64,
    pub min_interval_seconds: f64,
    pub rate_limit_cooldown_seconds: f64,
    pub recovery_interval_seconds: f64,
    owner_limits: [i64; 4],
    last_request_at: Option<f64>,
    total_requests: u64,
    requests_by_owner: [u64; 4],
    request_times: VecDeque<f64>,
    request_times_by_owner: [VecDeque<f64>; 4],
    rate_limit_events: u64,
    last_rate_limit_at: Option<f64>,
    throttled_limit: i64,
}

impl StreamRestRequestBudget {
    pub fn new(c: &BudgetConfig) -> Result<Self, String> {
        let cap = c.max_requests_per_minute;
        let minimum = c.min_requests_per_minute.unwrap_or(5.min(cap));
        if cap <= 0
            || minimum <= 0
            || minimum > cap
            || c.min_interval_seconds <= 0.0
            || c.rate_limit_cooldown_seconds <= 0.0
            || c.recovery_interval_seconds <= 0.0
        {
            return Err("stream REST budget and minimum interval must be positive".into());
        }
        if c.replay_requests_per_minute < 0 || c.replay_requests_per_minute >= cap {
            return Err(
                "stream replay sub-budget must leave capacity for another stream owner".into(),
            );
        }
        let remaining = cap - c.replay_requests_per_minute;
        let repair = c
            .repair_requests_per_minute
            .unwrap_or(((remaining + 1) / 2).max(1));
        let parity = c
            .parity_requests_per_minute
            .unwrap_or((remaining / 2).max(1));
        if repair < 0
            || c.canonical_requests_per_minute < 0
            || parity < 0
            || repair + c.canonical_requests_per_minute + parity + c.replay_requests_per_minute
                > cap
        {
            return Err(
                "stream REST sub-budgets must be non-negative and fit the shared cap".into(),
            );
        }
        Ok(Self {
            max_requests_per_minute: cap,
            min_requests_per_minute: minimum,
            min_interval_seconds: c.min_interval_seconds,
            rate_limit_cooldown_seconds: c.rate_limit_cooldown_seconds,
            recovery_interval_seconds: c.recovery_interval_seconds,
            owner_limits: [
                repair,
                c.canonical_requests_per_minute,
                parity,
                c.replay_requests_per_minute,
            ],
            last_request_at: None,
            total_requests: 0,
            requests_by_owner: [0; 4],
            request_times: VecDeque::new(),
            request_times_by_owner: Default::default(),
            rate_limit_events: 0,
            last_rate_limit_at: None,
            throttled_limit: cap,
        })
    }

    /// Global feedback after Coinbase rejects one coordinated request.
    pub fn record_rate_limit(&mut self, now: f64) {
        let current = self.effective_limit(now);
        self.throttled_limit = self
            .min_requests_per_minute
            .max((current as f64 * 0.8) as i64);
        self.last_rate_limit_at = Some(now);
        self.rate_limit_events += 1;
    }

    /// The cap after 429 throttling and stepwise recovery.
    pub fn effective_limit(&self, now: f64) -> i64 {
        let Some(last) = self.last_rate_limit_at else {
            return self.max_requests_per_minute;
        };
        let recovered = py_floordiv((now - last).max(0.0), self.recovery_interval_seconds) as i64;
        self.max_requests_per_minute
            .min(self.throttled_limit + recovered)
    }

    /// Reallocate the fixed global cap without permitting extra requests.
    pub fn set_owner_limits(
        &mut self,
        repair: i64,
        canonical: i64,
        parity: i64,
        replay: i64,
    ) -> Result<(), String> {
        let limits = [repair, canonical, parity, replay];
        let total: i64 = limits.iter().sum();
        if limits.iter().any(|l| *l < 0) || total <= 0 || total > self.max_requests_per_minute {
            return Err(
                "stream REST owner limits must be non-negative and fit the shared cap".into(),
            );
        }
        self.owner_limits = limits;
        Ok(())
    }

    pub fn owner_limit(&self, owner: &str) -> Result<i64, String> {
        Ok(self.owner_limits[owner_index(owner)?])
    }

    /// One pass of the reserve loop: Ok when granted (and recorded), else the
    /// seconds to wait before checking again.
    pub fn try_reserve(&mut self, owner: &str, now: f64) -> Result<Result<(), f64>, String> {
        let i = owner_index(owner)?;
        let effective = self.effective_limit(now);
        let cutoff = now - 60.0;
        while self.request_times.front().is_some_and(|t| *t <= cutoff) {
            self.request_times.pop_front();
        }
        for times in &mut self.request_times_by_owner {
            while times.front().is_some_and(|t| *t <= cutoff) {
                times.pop_front();
            }
        }
        let mut waits = Vec::new();
        if let Some(last) = self.last_rate_limit_at
            && now < last + self.rate_limit_cooldown_seconds
        {
            waits.push(last + self.rate_limit_cooldown_seconds - now);
        }
        if self.request_times.len() as i64 >= effective {
            waits.push(self.request_times[0] + 60.0 - now);
        }
        let owner_limit = self.owner_limits[i];
        let owner_times = &self.request_times_by_owner[i];
        if owner_limit == 0 {
            waits.push(1.0);
        } else if owner_times.len() as i64 >= owner_limit {
            waits.push(owner_times[0] + 60.0 - now);
        }
        if !waits.is_empty() {
            // Recheck dynamic owner allocations promptly without busy-waiting.
            let longest = waits.into_iter().fold(f64::MIN, f64::max);
            return Ok(Err(longest.min(1.0)));
        }
        let wait = self.last_request_at.map_or(0.0, |last| {
            (self.min_interval_seconds - (now - last)).max(0.0)
        });
        if wait != 0.0 {
            return Ok(Err(wait));
        }
        self.request_times.push_back(now);
        self.request_times_by_owner[i].push_back(now);
        self.last_request_at = Some(now);
        self.total_requests += 1;
        self.requests_by_owner[i] += 1;
        Ok(Ok(()))
    }

    /// Raw trailing-window request count, unpruned like Python's snapshot field
    /// (pruning happens on reserve, not on read).
    pub fn window_request_count(&self) -> i64 {
        self.request_times.len() as i64
    }

    /// Seconds until the 429 cooldown lifts (same rounding as `snapshot`).
    pub fn cooldown_remaining_seconds(&self, now: f64) -> f64 {
        self.last_rate_limit_at.map_or(0.0, |last| {
            py_round((last + self.rate_limit_cooldown_seconds - now).max(0.0), 3)
        })
    }

    pub fn snapshot(&self, now: f64) -> Value {
        let cooldown = self.cooldown_remaining_seconds(now);
        let by = |values: &[i64; 4]| -> serde_json::Map<String, Value> {
            OWNERS
                .iter()
                .zip(values)
                .map(|(o, v)| (o.to_string(), json!(v)))
                .collect()
        };
        let requests = self.requests_by_owner.map(|v| v as i64);
        json!({
            "max_requests_per_minute": self.max_requests_per_minute,
            "effective_max_requests_per_minute": self.effective_limit(now),
            "min_interval_seconds": self.min_interval_seconds,
            "window_requests": self.request_times.len(),
            "owner_limits": by(&self.owner_limits),
            "total_requests": self.total_requests,
            "requests_by_owner": by(&requests),
            "rate_limit_events": self.rate_limit_events,
            "cooldown_remaining_seconds": cooldown,
        })
    }
}

/// The budget shared by the stream's REST owners on a monotonic clock.
#[derive(Clone)]
pub struct SharedBudget {
    inner: Arc<Mutex<StreamRestRequestBudget>>,
    origin: tokio::time::Instant,
}

impl SharedBudget {
    pub fn new(budget: StreamRestRequestBudget) -> Self {
        Self {
            inner: Arc::new(Mutex::new(budget)),
            origin: tokio::time::Instant::now(),
        }
    }

    fn now(&self) -> f64 {
        self.origin.elapsed().as_secs_f64()
    }

    /// reserve_request: wait until `owner` may make one request.
    pub async fn reserve(&self, owner: &str) -> Result<(), String> {
        loop {
            let wait = {
                let mut b = self.inner.lock().await;
                match b.try_reserve(owner, self.now())? {
                    Ok(()) => return Ok(()),
                    Err(wait) => wait,
                }
            };
            tokio::time::sleep(std::time::Duration::from_secs_f64(wait)).await;
        }
    }

    pub async fn record_rate_limit(&self) {
        let now = self.now();
        self.inner.lock().await.record_rate_limit(now);
    }

    /// Recompute and apply owner limits under the lock
    /// (repair_coordination.rebalance_rest_budget), using this budget's own
    /// clock (429 recovery is measured on it).
    pub async fn rebalance(&self, inputs: &RebalanceInputs<'_>) -> Result<(), String> {
        let now = self.now();
        let mut budget = self.inner.lock().await;
        rebalance_rest_budget(&mut budget, now, inputs)
    }

    pub async fn snapshot(&self) -> Value {
        let now = self.now();
        self.inner.lock().await.snapshot(now)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn stream_budget_config_matches_lifecycle_split() {
        // lifecycle.py with the default 48/minute: replay 3, parity 1, repair 1, canonical 43.
        let c = stream_budget_config(48).unwrap();
        assert_eq!(
            (
                c.replay_requests_per_minute,
                c.parity_requests_per_minute,
                c.repair_requests_per_minute
            ),
            (3, Some(1), Some(1))
        );
        assert_eq!(c.canonical_requests_per_minute, 43);
        assert!((c.min_interval_seconds - 1.25).abs() < 1e-12);
        StreamRestRequestBudget::new(&c).unwrap();
        // The config floor (ge=4): parity and repair drop out, canonical keeps one.
        let c = stream_budget_config(4).unwrap();
        assert_eq!(
            (
                c.replay_requests_per_minute,
                c.parity_requests_per_minute,
                c.repair_requests_per_minute
            ),
            (3, Some(0), Some(0))
        );
        assert_eq!(c.canonical_requests_per_minute, 1);
        assert!(stream_budget_config(3).is_err());
    }

    #[test]
    fn an_owner_with_no_allocation_rechecks_every_second() {
        // Python appends a 1.0s wait for a zero-limit owner and re-checks,
        // so a later set_owner_limits can admit it without busy-waiting.
        let mut cfg = BudgetConfig::new(10);
        cfg.repair_requests_per_minute = Some(5);
        cfg.parity_requests_per_minute = Some(5);
        let mut b = StreamRestRequestBudget::new(&cfg).unwrap();
        assert_eq!(b.try_reserve("canonical", 0.0).unwrap(), Err(1.0));
        b.set_owner_limits(4, 2, 4, 0).unwrap();
        assert_eq!(b.try_reserve("canonical", 1.0).unwrap(), Ok(()));
        assert!(b.try_reserve("nobody", 1.0).is_err());
    }
}
