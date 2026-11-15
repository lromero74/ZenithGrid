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

use redis::aio::MultiplexedConnection;
use serde_json::{Value, json};
use tokio::sync::Mutex;
use uuid::Uuid;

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
const SHARED_REST_RESERVE_SCRIPT: &str = r#"
local time = redis.call('TIME')
local now = tonumber(time[1]) * 1000 + math.floor(tonumber(time[2]) / 1000)
local requested_cap = tonumber(ARGV[1])
local cap = tonumber(redis.call('GET', KEYS[4])) or requested_cap
cap = math.min(cap, requested_cap)
redis.call('SET', KEYS[4], cap, 'PX', 120000)
local requested_spacing = tonumber(ARGV[2])
local spacing = tonumber(redis.call('GET', KEYS[5])) or requested_spacing
spacing = math.max(spacing, requested_spacing)
redis.call('SET', KEYS[5], spacing, 'PX', 120000)
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now - 60000)
local count = redis.call('ZCARD', KEYS[1])
local last = tonumber(redis.call('GET', KEYS[2])) or 0
local cooldown_until = tonumber(redis.call('GET', KEYS[3])) or 0
local wait_ms = math.max(0, cooldown_until - now, last + spacing - now)
if count >= cap then
    local oldest = redis.call('ZRANGE', KEYS[1], 0, 0, 'WITHSCORES')
    wait_ms = math.max(wait_ms, tonumber(oldest[2]) + 60000 - now)
end
if wait_ms > 0 then return math.max(1, math.ceil(wait_ms)) end
redis.call('ZADD', KEYS[1], now, ARGV[3])
redis.call('SET', KEYS[2], now, 'PX', 120000)
redis.call('PEXPIRE', KEYS[1], 120000)
return 0
"#;

const SHARED_REST_RATE_LIMIT_SCRIPT: &str = r#"
local time = redis.call('TIME')
local now = tonumber(time[1]) * 1000 + math.floor(tonumber(time[2]) / 1000)
local requested_until = now + tonumber(ARGV[1])
local current_until = tonumber(redis.call('GET', KEYS[1])) or 0
local until_ms = math.max(current_until, requested_until)
redis.call('SET', KEYS[1], until_ms, 'PX', until_ms - now + 60000)
return until_ms
"#;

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
    pub recovery_step: Option<i64>,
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
            recovery_interval_seconds: 60.0,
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
    pub recovery_step: i64,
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
        let step = c.recovery_step.unwrap_or((cap / 30).max(1));
        if step <= 0 {
            return Err("stream REST recovery step must be a positive integer".into());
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
            recovery_step: step,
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
            .min(self.throttled_limit + recovered * self.recovery_step)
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
    shared_redis: Option<SharedRedisRestRequestCoordinator>,
}

impl SharedBudget {
    pub fn new(budget: StreamRestRequestBudget) -> Self {
        Self {
            inner: Arc::new(Mutex::new(budget)),
            origin: tokio::time::Instant::now(),
            shared_redis: None,
        }
    }

    /// Add a fail-closed Redis gate after this process's owner budget grants a request.
    pub fn with_shared_redis(
        budget: StreamRestRequestBudget,
        redis: MultiplexedConnection,
        max_requests_per_minute: i64,
        min_interval_seconds: f64,
        key_prefix: &str,
    ) -> Result<Self, String> {
        if max_requests_per_minute <= 0
            || !min_interval_seconds.is_finite()
            || min_interval_seconds <= 0.0
        {
            return Err("shared stream REST limits must be positive".into());
        }
        Ok(Self {
            inner: Arc::new(Mutex::new(budget)),
            origin: tokio::time::Instant::now(),
            shared_redis: Some(SharedRedisRestRequestCoordinator::new(
                redis,
                max_requests_per_minute,
                min_interval_seconds,
                60.0,
                key_prefix,
            )),
        })
    }

    fn now(&self) -> f64 {
        self.origin.elapsed().as_secs_f64()
    }

    /// reserve_request: wait until `owner` may make one request.
    pub async fn reserve(&self, owner: &str) -> Result<(), String> {
        loop {
            let wait = {
                let mut b = self.inner.lock().await;
                b.try_reserve(owner, self.now())?.err()
            };
            if let Some(wait) = wait {
                tokio::time::sleep(std::time::Duration::from_secs_f64(wait)).await;
                continue;
            }
            if let Some(shared) = &self.shared_redis {
                shared.reserve().await?;
            }
            return Ok(());
        }
    }

    pub async fn record_rate_limit(&self) {
        let now = self.now();
        self.inner.lock().await.record_rate_limit(now);
        if let Some(shared) = &self.shared_redis
            && let Err(error) = shared.record_rate_limit().await
        {
            tracing::warn!("shared stream REST cooldown update failed: {error}");
        }
    }

    /// Reserve a global-only slot for a public REST call outside owner-budgeted candle lanes.
    pub async fn reserve_shared_rest_request(&self) -> Result<(), String> {
        match &self.shared_redis {
            Some(shared) => shared.reserve().await,
            None => Err("shared Redis REST coordinator is disabled".into()),
        }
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

#[derive(Clone)]
struct SharedRedisRestRequestCoordinator {
    redis: Arc<Mutex<MultiplexedConnection>>,
    keys: [String; 5],
    max_requests_per_minute: i64,
    min_interval_ms: i64,
    rate_limit_cooldown_ms: i64,
}

impl SharedRedisRestRequestCoordinator {
    fn new(
        redis: MultiplexedConnection,
        max_requests_per_minute: i64,
        min_interval_seconds: f64,
        rate_limit_cooldown_seconds: f64,
        key_prefix: &str,
    ) -> Self {
        Self {
            redis: Arc::new(Mutex::new(redis)),
            keys: [
                format!("{key_prefix}:requests"),
                format!("{key_prefix}:last-request-ms"),
                format!("{key_prefix}:cooldown-until-ms"),
                format!("{key_prefix}:max-requests-per-minute"),
                format!("{key_prefix}:min-interval-ms"),
            ],
            max_requests_per_minute,
            min_interval_ms: (min_interval_seconds * 1000.0).ceil().max(1.0) as i64,
            rate_limit_cooldown_ms: (rate_limit_cooldown_seconds * 1000.0).ceil().max(1.0) as i64,
        }
    }

    async fn reserve(&self) -> Result<(), String> {
        loop {
            let member = format!("{}:{}", std::process::id(), Uuid::new_v4());
            let mut redis = self.redis.lock().await;
            let mut command = redis::cmd("EVAL");
            command.arg(SHARED_REST_RESERVE_SCRIPT).arg(self.keys.len());
            for key in &self.keys {
                command.arg(key);
            }
            command
                .arg(self.max_requests_per_minute)
                .arg(self.min_interval_ms)
                .arg(member);
            let wait_ms: i64 = command
                .query_async(&mut *redis)
                .await
                .map_err(|error| format!("shared Redis REST coordinator unavailable: {error}"))?;
            drop(redis);
            if wait_ms <= 0 {
                return Ok(());
            }
            tokio::time::sleep(std::time::Duration::from_millis(wait_ms as u64)).await;
        }
    }

    async fn record_rate_limit(&self) -> Result<(), String> {
        let mut redis = self.redis.lock().await;
        redis::cmd("EVAL")
            .arg(SHARED_REST_RATE_LIMIT_SCRIPT)
            .arg(1)
            .arg(&self.keys[2])
            .arg(self.rate_limit_cooldown_ms)
            .query_async::<i64>(&mut *redis)
            .await
            .map(|_| ())
            .map_err(|error| format!("shared Redis REST cooldown unavailable: {error}"))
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

    fn budget(cap: i64) -> StreamRestRequestBudget {
        StreamRestRequestBudget::new(&BudgetConfig::new(cap)).unwrap()
    }

    #[test]
    fn default_recovery_step_is_cap_over_30_with_floor_one() {
        assert_eq!(budget(300).recovery_step, 10);
        assert_eq!(budget(59).recovery_step, 1);
        assert_eq!(budget(60).recovery_step, 2);
        assert_eq!(budget(300).recovery_interval_seconds, 60.0);
    }

    #[test]
    fn rate_limit_at_cap_300_heals_additively_and_never_exceeds_cap() {
        let mut b = budget(300);
        b.record_rate_limit(1000.0);
        assert_eq!(b.effective_limit(1000.0), 240);
        assert_eq!(b.effective_limit(1000.0 + 120.0), 260);
        assert_eq!(b.effective_limit(1000.0 + 360.0), 300);
        assert_eq!(b.effective_limit(1000.0 + 100_000.0), 300);
    }

    #[test]
    fn explicit_recovery_step_is_used_and_invalid_rejected() {
        let mut cfg = BudgetConfig::new(300);
        cfg.recovery_step = Some(3);
        let mut b = StreamRestRequestBudget::new(&cfg).unwrap();
        b.record_rate_limit(0.0);
        assert_eq!(b.effective_limit(120.0), 246);
        for bad in [0, -1] {
            cfg.recovery_step = Some(bad);
            assert!(
                StreamRestRequestBudget::new(&cfg)
                    .unwrap_err()
                    .contains("recovery step must be a positive integer")
            );
        }
    }
}
