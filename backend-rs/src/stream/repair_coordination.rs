//! Port of market_stream/repair_coordination: how the stream spends its
//! shared REST budget between history repair and canonical finalization,
//! which repairs are due, retry backoff, and live-gap telemetry.
//!
//! The pipeline answers (gap, restart-gap and repair requirements) are
//! passed in, so the logic stays pure and golden-pinned.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};

use chrono::{DateTime, Utc};
use serde_json::{Value, json};

use super::candle_store::Series;
use super::rest_budget::{
    STREAM_HISTORY_REPAIR_REQUESTS_PER_MINUTE, STREAM_LIVE_GAP_REPAIR_CANONICAL_RESERVE_MINIMUM,
    STREAM_LIVE_GAP_REPAIR_REQUESTS_PER_MINUTE, STREAM_LIVE_GAP_REPAIR_WORKCONSERVING_EXTRA_MAX,
    STREAM_PARITY_DIAGNOSTIC_REQUESTS_PER_MINUTE,
    STREAM_RECOVERY_EXERCISE_REPAIR_REQUESTS_PER_MINUTE, STREAM_REPLAY_REQUESTS_PER_MINUTE,
    STREAM_RESTART_RECOVERY_CANONICAL_FLOOR_REQUESTS_PER_MINUTE,
    STREAM_RESTART_RECOVERY_CANONICAL_REQUESTS_PER_MINUTE, StreamRestRequestBudget,
};
use crate::pytime::isoformat_utc;

/// Consecutive live-gap repairs that complete without healing, after which
/// the gap backs off like a quiet series and stops holding live-repair
/// capacity (REST can complete without ever proving a bucket).
pub const LIVE_GAP_STUCK_ATTEMPTS: u32 = 3;

/// Count consecutive completed-but-still-degraded repairs per live gap.
pub fn update_unhealed_live_gaps(
    unhealed: &mut BTreeMap<Series, u32>,
    live_gap_keys: &BTreeSet<Series>,
    completed: &BTreeSet<Series>,
    degraded: &BTreeSet<Series>,
) {
    unhealed.retain(|k, _| live_gap_keys.contains(k));
    for key in live_gap_keys.intersection(completed) {
        if degraded.contains(key) {
            *unhealed.entry(key.clone()).or_insert(0) += 1;
        } else {
            unhealed.remove(key);
        }
    }
}

pub fn stuck_live_gaps(unhealed: &BTreeMap<Series, u32>) -> BTreeSet<Series> {
    unhealed
        .iter()
        .filter(|(_, c)| **c >= LIVE_GAP_STUCK_ATTEMPTS)
        .map(|(k, _)| k.clone())
        .collect()
}

/// What rebalance_rest_budget reads besides the budget itself.
#[derive(Debug, Clone)]
pub struct RebalanceInputs<'a> {
    pub gaps: &'a BTreeSet<Series>,
    pub restart_gaps: &'a BTreeSet<Series>,
    /// Live gaps repairs could not heal: they wait out backoff instead.
    pub stuck_live_gap_keys: &'a BTreeSet<Series>,
    pub pending: &'a BTreeMap<Series, i64>,
    pub not_before: &'a HashMap<Series, f64>,
    pub checked_at: f64,
    pub restart_recovery_pending: bool,
    pub recovery_exercise_pending: bool,
    pub canonical_product_count: i64,
    pub warmup_boost_enabled: bool,
    pub warmup_canonical_reserve_per_minute: i64,
}

/// Extra live-gap repair requests fundable from unused global capacity.
///
/// Work-conserving mirror of Python's `live_gap_repair_workconserving_extra`:
/// one extra request per waiting live gap beyond the unconditional base,
/// bounded by the extra max, the trailing-60s global headroom, and whatever
/// remains after the explicit canonical reserve — always under the existing
/// global cap (repair + canonical + replay still sums to at most the
/// effective maximum). Any 429/pacer feedback (a throttled effective limit or
/// a nonzero cooldown) or a saturated window fails closed to zero, leaving
/// the base split byte-identical. (Python additionally fails closed on
/// unreadable snapshot values; here those inputs are typed, so that case is
/// unrepresentable.)
#[allow(clippy::too_many_arguments)]
pub fn live_gap_repair_workconserving_extra(
    base_repair: i64,
    live_gap_count: i64,
    effective: i64,
    max_requests_per_minute: i64,
    window_requests: i64,
    cooldown_remaining_seconds: f64,
    canonical_reserve: i64,
    available: i64,
) -> i64 {
    if base_repair < 0 || live_gap_count <= base_repair {
        return 0;
    }
    if max_requests_per_minute <= 0 {
        return 0;
    }
    let effective = if effective <= 0 {
        max_requests_per_minute
    } else {
        effective
    };
    if effective < max_requests_per_minute {
        return 0;
    }
    if window_requests < 0 {
        return 0;
    }
    if cooldown_remaining_seconds > 0.0 {
        return 0;
    }
    let headroom = effective - window_requests;
    if headroom <= 0 {
        return 0;
    }
    let reserve = canonical_reserve
        .max(0)
        .max(STREAM_LIVE_GAP_REPAIR_CANONICAL_RESERVE_MINIMUM);
    let room = available - base_repair - reserve;
    if room <= 0 {
        return 0;
    }
    let demand = live_gap_count - base_repair;
    STREAM_LIVE_GAP_REPAIR_WORKCONSERVING_EXTRA_MAX
        .min(demand)
        .min(headroom)
        .min(room)
        .max(0)
}

/// Reallocate the budget's owner limits for the current repair situation.
/// `budget_now` is the budget's own clock (429 recovery is measured on it).
pub fn rebalance_rest_budget(
    budget: &mut StreamRestRequestBudget,
    budget_now: f64,
    i: &RebalanceInputs,
) -> Result<(), String> {
    let live_gaps: BTreeSet<&Series> = i
        .gaps
        .iter()
        .filter(|k| !i.restart_gaps.contains(*k) && !i.stuck_live_gap_keys.contains(*k))
        .collect();
    let due = |key: &Series| i.not_before.get(key).copied().unwrap_or(0.0) <= i.checked_at;
    let live_repair_pending = i.pending.keys().any(|k| live_gaps.contains(k));
    let restart_repair_pending = i
        .pending
        .keys()
        .any(|k| i.restart_gaps.contains(k) && due(k));
    let background_repair_pending = i.pending.keys().any(|k| !i.gaps.contains(k) && due(k));
    let effective = budget.effective_limit(budget_now);
    let maximum = if effective > 0 {
        effective
    } else {
        budget.max_requests_per_minute
    };
    let replay = STREAM_REPLAY_REQUESTS_PER_MINUTE.min(maximum - 1);
    let available = maximum - replay;
    let live_gap_count = i.pending.keys().filter(|k| live_gaps.contains(k)).count() as i64;
    // Bounded work-conserving allowance: spare global capacity serves waiting
    // live gaps above the unconditional base, under the cap/pacer/429
    // feedback with an explicit canonical reserve.
    let workconserving_extra = |base: i64| {
        live_gap_repair_workconserving_extra(
            base,
            live_gap_count,
            budget.effective_limit(budget_now),
            budget.max_requests_per_minute,
            budget.window_request_count(),
            budget.cooldown_remaining_seconds(budget_now),
            i.warmup_canonical_reserve_per_minute,
            available,
        )
    };
    if i.recovery_exercise_pending && live_repair_pending {
        let base = STREAM_RECOVERY_EXERCISE_REPAIR_REQUESTS_PER_MINUTE.min(available - 1);
        let repair = base + workconserving_extra(base);
        budget.set_owner_limits(repair, available - repair, 0, replay)
    } else if live_repair_pending {
        let base = STREAM_LIVE_GAP_REPAIR_REQUESTS_PER_MINUTE.min(available - 1);
        let repair = base + workconserving_extra(base);
        budget.set_owner_limits(repair, available - repair, 0, replay)
    } else if i.restart_recovery_pending && restart_repair_pending {
        let canonical = STREAM_RESTART_RECOVERY_CANONICAL_REQUESTS_PER_MINUTE
            .max(available.div_euclid(2))
            .min(STREAM_RESTART_RECOVERY_CANONICAL_FLOOR_REQUESTS_PER_MINUTE)
            .min((available - 1).max(0));
        budget.set_owner_limits(available - canonical, canonical, 0, replay)
    } else if restart_repair_pending || background_repair_pending {
        let mut repair = STREAM_HISTORY_REPAIR_REQUESTS_PER_MINUTE.min(available - 1);
        let mut remaining = available - repair;
        let parity = STREAM_PARITY_DIAGNOSTIC_REQUESTS_PER_MINUTE.min((remaining - 1).max(0));
        if background_repair_pending && i.canonical_product_count > 0 {
            if i.warmup_boost_enabled {
                // Spend spare capacity on warming histories, but keep one
                // current-candle request per physical product: canonical closes
                // are the only proof of quiet minutes. The boost releases itself
                // as the due set drains.
                let background_due = i
                    .pending
                    .keys()
                    .filter(|k| !i.gaps.contains(*k) && due(k))
                    .count() as i64;
                let reserve = i
                    .warmup_canonical_reserve_per_minute
                    .max(i.canonical_product_count)
                    .max(0);
                let boost = background_due.min((available - parity - reserve).max(0));
                repair = repair.max(boost);
            } else {
                // One current-candle request per physical product first.
                repair = repair.max(available - parity - i.canonical_product_count);
            }
            remaining = available - repair;
        }
        budget.set_owner_limits(repair, remaining - parity, parity, replay)
    } else {
        let parity = STREAM_PARITY_DIAGNOSTIC_REQUESTS_PER_MINUTE.min((available - 1).max(0));
        budget.set_owner_limits(0, available - parity, parity, replay)
    }
}

/// The repairs owed an attempt now. Live gaps bypass backoff unless the
/// series already proved itself quiet.
pub fn select_due_repairs(
    pending: &BTreeMap<Series, i64>,
    live_gap_keys: &BTreeSet<Series>,
    quiet_keys: &BTreeSet<Series>,
    not_before: &HashMap<Series, f64>,
    now_timestamp: f64,
) -> BTreeMap<Series, i64> {
    pending
        .iter()
        .filter(|(k, _)| {
            (live_gap_keys.contains(*k) && !quiet_keys.contains(*k))
                || not_before.get(*k).copied().unwrap_or(0.0) <= now_timestamp
        })
        .map(|(k, v)| (k.clone(), *v))
        .collect()
}

/// Reset backoff for repaired series; back off the rest (live, non-quiet
/// gaps retry at full cadence; others double up to an hour).
#[allow(clippy::too_many_arguments)]
pub fn update_repair_backoff(
    attempted: &BTreeSet<Series>,
    degraded: &BTreeMap<Series, i64>,
    failures: &mut HashMap<Series, u32>,
    not_before: &mut HashMap<Series, f64>,
    interval_seconds: i64,
    checked_at: f64,
    live_gap_keys: &BTreeSet<Series>,
    quiet_keys: &BTreeSet<Series>,
) {
    for key in attempted {
        if !degraded.contains_key(key) {
            failures.remove(key);
            not_before.remove(key);
            continue;
        }
        let count = failures.get(key).copied().unwrap_or(0) + 1;
        failures.insert(key.clone(), count);
        let delay = if live_gap_keys.contains(key) && !quiet_keys.contains(key) {
            interval_seconds
        } else {
            (interval_seconds * (1i64 << (count - 1).min(6))).min(3600)
        };
        not_before.insert(key.clone(), checked_at + delay as f64);
    }
}

#[derive(Debug, Clone, PartialEq)]
struct ActiveGap {
    attempts: u64,
    last_outcome: &'static str,
    last_attempt_at: DateTime<Utc>,
    gap_window: Option<(i64, i64)>,
}

/// LiveRepairTelemetry: bounded accounting that never affects scheduling.
#[derive(Debug, Default)]
pub struct LiveRepairTelemetry {
    counters: BTreeMap<&'static str, u64>,
    active: BTreeMap<Series, ActiveGap>,
}

const COUNTERS: [&str; 8] = [
    "live_gap_attempts",
    "live_gap_completed",
    "live_gap_repaired",
    "live_gap_still_degraded",
    "live_gap_errors",
    "live_gap_deferred",
    "iteration_failures",
    "telemetry_failures",
];

/// Outcome sets of one repair pass.
pub struct RepairOutcome<'a> {
    pub live_gap_keys: &'a BTreeSet<Series>,
    pub gap_windows: &'a BTreeMap<Series, (i64, i64)>,
    pub completed: &'a BTreeSet<Series>,
    pub deferred: &'a BTreeSet<Series>,
    pub errors: &'a BTreeSet<Series>,
    pub degraded: &'a BTreeSet<Series>,
    pub checked_at: DateTime<Utc>,
}

impl LiveRepairTelemetry {
    pub fn new() -> Self {
        Self {
            counters: COUNTERS.iter().map(|c| (*c, 0)).collect(),
            active: BTreeMap::new(),
        }
    }

    fn add(&mut self, name: &'static str, n: usize) {
        *self.counters.entry(name).or_insert(0) += n as u64;
    }

    pub fn retain(&mut self, live_gap_keys: &BTreeSet<Series>) {
        self.active.retain(|k, _| live_gap_keys.contains(k));
    }

    pub fn record_result(&mut self, o: &RepairOutcome) {
        let live = o.live_gap_keys;
        let attempted: HashSet<&Series> = live
            .iter()
            .filter(|k| o.completed.contains(*k) || o.errors.contains(*k))
            .collect();
        let completed_live: BTreeSet<&Series> = live.intersection(o.completed).collect();
        let repaired: Vec<&Series> = completed_live
            .iter()
            .filter(|k| !o.degraded.contains(**k))
            .copied()
            .collect();
        let still = completed_live
            .iter()
            .filter(|k| o.degraded.contains(**k))
            .count();
        self.add("live_gap_attempts", attempted.len());
        self.add("live_gap_completed", completed_live.len());
        self.add("live_gap_repaired", repaired.len());
        self.add("live_gap_still_degraded", still);
        self.add("live_gap_errors", live.intersection(o.errors).count());
        self.add("live_gap_deferred", live.intersection(o.deferred).count());
        for key in live.intersection(o.degraded) {
            let outcome = if o.completed.contains(key) {
                "completed_degraded"
            } else if o.errors.contains(key) {
                "error"
            } else {
                "deferred"
            };
            let previous = self.active.get(key).map_or(0, |a| a.attempts);
            self.active.insert(
                key.clone(),
                ActiveGap {
                    attempts: previous + u64::from(attempted.contains(key)),
                    last_outcome: outcome,
                    last_attempt_at: o.checked_at,
                    gap_window: o.gap_windows.get(key).copied(),
                },
            );
        }
        for key in repaired {
            self.active.remove(key);
        }
    }

    pub fn record_iteration_failure(
        &mut self,
        live_gap_keys: &BTreeSet<Series>,
        attempted_live_keys: &BTreeSet<Series>,
        gap_windows: &BTreeMap<Series, (i64, i64)>,
        checked_at: DateTime<Utc>,
    ) {
        self.add("iteration_failures", 1);
        self.add("live_gap_attempts", attempted_live_keys.len());
        self.add("live_gap_errors", attempted_live_keys.len());
        for key in live_gap_keys {
            let previous = self.active.get(key).map_or(0, |a| a.attempts);
            self.active.insert(
                key.clone(),
                ActiveGap {
                    attempts: previous + u64::from(attempted_live_keys.contains(key)),
                    last_outcome: "iteration_failed",
                    last_attempt_at: checked_at,
                    gap_window: gap_windows.get(key).copied(),
                },
            );
        }
    }

    /// The health snapshot: counters plus the first 100 active live gaps.
    pub fn snapshot(&self) -> Value {
        let mut doc = serde_json::Map::new();
        for name in COUNTERS {
            doc.insert(
                name.into(),
                json!(self.counters.get(name).copied().unwrap_or(0)),
            );
        }
        doc.insert("active_live_gap_count".into(), json!(self.active.len()));
        let sampled: serde_json::Map<String, Value> = self
            .active
            .iter()
            .take(100)
            .map(|((p, t), a)| {
                (
                    format!("{p}|{t}"),
                    json!({
                        "attempts": a.attempts,
                        "last_outcome": a.last_outcome,
                        "last_attempt_at": isoformat_utc(&a.last_attempt_at),
                        "gap_window": a.gap_window.map(|(s, e)| json!([s, e])),
                    }),
                )
            })
            .collect();
        doc.insert("active_live_gaps".into(), Value::Object(sampled));
        Value::Object(doc)
    }
}
