//! Wires bounded candle repair into the Rust shadow stream: turns the
//! pipeline's degraded-series answers into one repair job per tick
//! (market_stream/repair_coordination.py's `_repair_candles`), and applies a
//! completed job's result back into the pipeline and the repair scheduling
//! state (backoff, quiet keys, unhealed-live-gap counts, telemetry).
//!
//! The pure scheduling/backoff math itself (rebalance, due-selection,
//! backoff, telemetry) lives in the golden-pinned `repair_coordination.rs`
//! and is deliberately not duplicated here — this module only supplies the
//! pipeline- and IO-adjacent glue around it.
//!
//! The shadow has no acceptance tracker, so `restart_recovery_pending` and
//! `recovery_exercise_pending` are always false: the Python branches they
//! gate (restart-recovery canonical floor, recovery-exercise repair rate)
//! are unreachable in this port.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet, VecDeque};

use chrono::{DateTime, Utc};
use serde_json::{Value, json};

use super::backfill::RequirementBackfillResult;
use super::candle_store::Series;
use super::models::ClosedCandle;
use super::pipeline::{PipelineError, StreamCandlePipeline};
use super::repair_coordination::{
    LiveRepairTelemetry, RepairOutcome, select_due_repairs, stuck_live_gaps, update_repair_backoff,
    update_unhealed_live_gaps,
};

/// config.StreamRestProfile / STREAM_REST_PROFILES.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct RestProfile {
    pub warmup_boost_enabled: bool,
    pub warmup_canonical_reserve_per_minute: i64,
    pub repair_max_requests_per_batch: i64,
    pub repair_max_concurrency: usize,
}

pub const CONSERVATIVE_PROFILE: RestProfile = RestProfile {
    warmup_boost_enabled: false,
    warmup_canonical_reserve_per_minute: 0,
    repair_max_requests_per_batch: 8,
    repair_max_concurrency: 2,
};

pub const STANDARD_PROFILE: RestProfile = RestProfile {
    warmup_boost_enabled: true,
    warmup_canonical_reserve_per_minute: 12,
    repair_max_requests_per_batch: 32,
    repair_max_concurrency: 8,
};

/// resolve_stream_rest_profile: unknown names stay conservative.
pub fn resolve_rest_profile(name: &str) -> RestProfile {
    match name {
        "standard" => STANDARD_PROFILE,
        _ => CONSERVATIVE_PROFILE,
    }
}

/// Persistent scheduling/backoff state for the repair loop, owned by the
/// stream actor across reshards and restarts within one process lifetime.
#[derive(Default)]
pub struct RepairState {
    pub failures: HashMap<Series, u32>,
    pub not_before: HashMap<Series, f64>,
    pub quiet_keys: BTreeSet<Series>,
    pub live_gap_unhealed: BTreeMap<Series, u32>,
    pub telemetry: LiveRepairTelemetry,
    pub jobs: u64,
    pub series_completed: u64,
    pub series_errors: u64,
    pub series_deferred: u64,
    pub recent_errors: VecDeque<String>,
}

impl RepairState {
    pub fn push_error(&mut self, message: String) {
        self.recent_errors.push_back(message);
        while self.recent_errors.len() > 5 {
            self.recent_errors.pop_front();
        }
    }

    /// Drop backoff/quiet-key bookkeeping for series no longer required
    /// (supervisor.reconcile_subscriptions prunes the equivalent Python
    /// state on a requirement-cohort change).
    pub fn retain_series(&mut self, keep: &HashSet<Series>) {
        self.failures.retain(|k, _| keep.contains(k));
        self.not_before.retain(|k, _| keep.contains(k));
        self.quiet_keys.retain(|k| keep.contains(k));
    }

    pub fn snapshot(&self) -> Value {
        json!({
            "jobs": self.jobs,
            "series_completed": self.series_completed,
            "series_errors": self.series_errors,
            "series_deferred": self.series_deferred,
            "recent_errors": self.recent_errors.iter().cloned().collect::<Vec<_>>(),
            "telemetry": self.telemetry.snapshot(),
        })
    }
}

/// What the repair loop reads from the pipeline each tick, already
/// extracted so the planning step below needs no pipeline access and can be
/// unit-tested without network or a live pipeline.
pub struct RepairTickInputs {
    pub pending_full: BTreeMap<Series, i64>,
    pub gaps: BTreeSet<Series>,
    pub restart_gaps_all: BTreeSet<Series>,
}

/// What one repair tick decided to attempt, before the pipeline supplies
/// fences/windows/priors and the result becomes a `RepairJob`.
pub struct RepairPlan {
    pub pending: BTreeMap<Series, i64>,
    pub restart_gap_keys: BTreeSet<Series>,
    pub live_gap_keys: BTreeSet<Series>,
    pub gap_keys: BTreeSet<Series>,
    pub requested: BTreeSet<Series>,
    pub stuck: BTreeSet<Series>,
}

/// _repair_candles' selection prelude: gap/restart-gap/live-gap splits,
/// `stuck` live gaps, and `select_due_repairs`. Pure; no pipeline access.
pub fn plan_repair_tick(inputs: &RepairTickInputs, state: &RepairState, now_ts: f64) -> RepairPlan {
    let gap_keys: BTreeSet<Series> = inputs
        .gaps
        .iter()
        .filter(|k| inputs.pending_full.contains_key(*k))
        .cloned()
        .collect();
    let restart_gap_keys_pre: BTreeSet<Series> = inputs
        .restart_gaps_all
        .intersection(&gap_keys)
        .cloned()
        .collect();
    let live_gap_keys: BTreeSet<Series> = gap_keys
        .difference(&restart_gap_keys_pre)
        .cloned()
        .collect();
    let requested: BTreeSet<Series> = inputs.pending_full.keys().cloned().collect();
    let stuck = stuck_live_gaps(&state.live_gap_unhealed);
    let quiet_or_stuck: BTreeSet<Series> = state.quiet_keys.union(&stuck).cloned().collect();
    let pending = select_due_repairs(
        &inputs.pending_full,
        &live_gap_keys,
        &quiet_or_stuck,
        &state.not_before,
        now_ts,
    );
    let restart_gap_keys: BTreeSet<Series> = restart_gap_keys_pre
        .into_iter()
        .filter(|k| pending.contains_key(k))
        .collect();
    RepairPlan {
        pending,
        restart_gap_keys,
        live_gap_keys,
        gap_keys,
        requested,
        stuck,
    }
}

/// One planned repair batch and the bookkeeping context needed to apply its
/// result (backoff, quiet-key tracking, telemetry).
#[derive(Debug, Clone)]
pub struct RepairJob {
    pub requirements: BTreeMap<Series, i64>,
    pub end: i64,
    pub gap_windows: BTreeMap<Series, (i64, i64)>,
    pub prior_candles: HashMap<Series, ClosedCandle>,
    pub priority: HashSet<Series>,
    pub secondary: HashSet<Series>,
    pub batch_request_limit: Option<i64>,
    pub checked_at: DateTime<Utc>,
    pub requested: BTreeSet<Series>,
    pub live_gap_keys: BTreeSet<Series>,
    pub gap_keys: BTreeSet<Series>,
    pub repair_fences: BTreeMap<Series, Option<i64>>,
    pub stuck: BTreeSet<Series>,
    /// True for the one-shot `supervisor.start` gap repair, which skips the
    /// periodic loop's quiet-key/live-gap/telemetry bookkeeping (Python's
    /// `start()` does not perform it either — see `apply_startup_repair_result`).
    pub is_startup: bool,
}

/// supervisor.start's startup gap repair: every currently gapped series,
/// full priority, no rate-limit-owner batching (Python passes neither
/// `batch_request_limit` nor `prior_candles` for this one-shot call). `None`
/// when nothing is gapped yet.
pub fn build_startup_repair_job(
    pipeline: &mut StreamCandlePipeline,
    checked_at: DateTime<Utc>,
    repair_end: i64,
) -> Option<RepairJob> {
    let startup_gaps = pipeline.get_gap_requirements(false);
    if startup_gaps.is_empty() {
        return None;
    }
    let repair_fences = pipeline.get_repair_fences(startup_gaps.keys());
    let gap_windows = pipeline.get_repair_gap_windows(startup_gaps.keys(), Some(checked_at));
    let priority: HashSet<Series> = gap_windows.keys().cloned().collect();
    Some(RepairJob {
        requirements: startup_gaps,
        end: repair_end,
        gap_windows,
        prior_candles: HashMap::new(),
        priority,
        secondary: HashSet::new(),
        batch_request_limit: None,
        checked_at,
        requested: BTreeSet::new(),
        live_gap_keys: BTreeSet::new(),
        gap_keys: BTreeSet::new(),
        repair_fences,
        stuck: BTreeSet::new(),
        is_startup: true,
    })
}

/// supervisor.start's post-apply bookkeeping: apply the backfill and back
/// off failures, but skip the periodic loop's quiet-key/live-gap/telemetry
/// tracking, which Python's `start()` does not perform for this call either.
pub fn apply_startup_repair_result(
    pipeline: &mut StreamCandlePipeline,
    state: &mut RepairState,
    job: &RepairJob,
    result: &RequirementBackfillResult,
    repair_interval_seconds: i64,
) -> Result<(), PipelineError> {
    let recorded_at = DateTime::from_timestamp(job.end, 0).unwrap_or(job.checked_at);
    pipeline.apply_backfill(
        &result.completed,
        recorded_at,
        &job.repair_fences,
        &result.coverage_windows,
        &result.authoritative_empty_starts,
    )?;
    let attempted: BTreeSet<Series> = result
        .completed
        .keys()
        .chain(result.errors.keys())
        .cloned()
        .collect();
    let degraded = pipeline.get_repair_requirements(Some(job.checked_at));
    update_repair_backoff(
        &attempted,
        &degraded,
        &mut state.failures,
        &mut state.not_before,
        repair_interval_seconds,
        super::models::ts(&job.checked_at),
        &BTreeSet::new(),
        &BTreeSet::new(),
    );
    Ok(())
}

/// Fill in the pipeline-derived parts of a plan (fences, gap windows, restart
/// priors) and build the job to send to the repair task. `None` when there
/// is nothing due, mirroring `_repair_candles`'s `if pending and
/// batch_request_limit != 0`.
pub fn build_repair_job(
    pipeline: &mut StreamCandlePipeline,
    plan: RepairPlan,
    checked_at: DateTime<Utc>,
    repair_end: i64,
    batch_request_limit: Option<i64>,
) -> Option<RepairJob> {
    if plan.pending.is_empty() || batch_request_limit == Some(0) {
        return None;
    }
    let repair_fences = pipeline.get_repair_fences(plan.pending.keys());
    let gap_windows = pipeline.get_repair_gap_windows(plan.pending.keys(), Some(checked_at));
    let prior_candles: HashMap<Series, ClosedCandle> = pipeline
        .get_restart_repair_prior_candles(plan.restart_gap_keys.iter())
        .into_iter()
        .collect();
    Some(RepairJob {
        requirements: plan.pending,
        end: repair_end,
        gap_windows,
        prior_candles,
        priority: plan.live_gap_keys.iter().cloned().collect(),
        secondary: plan.restart_gap_keys.iter().cloned().collect(),
        batch_request_limit,
        checked_at,
        requested: plan.requested,
        live_gap_keys: plan.live_gap_keys,
        gap_keys: plan.gap_keys,
        repair_fences,
        stuck: plan.stuck,
        is_startup: false,
    })
}

/// _repair_candles' success path: apply the backfill, update quiet keys,
/// backoff, unhealed-gap counts and telemetry. Returns whether the next
/// tick should run sooner (`result.completed and result.deferred`).
pub fn apply_repair_result(
    pipeline: &mut StreamCandlePipeline,
    state: &mut RepairState,
    job: &RepairJob,
    result: &RequirementBackfillResult,
    repair_interval_seconds: i64,
) -> Result<bool, PipelineError> {
    let completed: BTreeSet<Series> = result.completed.keys().cloned().collect();
    let errors: BTreeSet<Series> = result.errors.keys().cloned().collect();
    let deferred: BTreeSet<Series> = result.deferred.iter().cloned().collect();
    let progress_pending = !result.completed.is_empty() && !result.deferred.is_empty();
    let recorded_at = DateTime::from_timestamp(job.end, 0).unwrap_or(job.checked_at);
    let degraded_after_apply = pipeline.apply_backfill(
        &result.completed,
        recorded_at,
        &job.repair_fences,
        &result.coverage_windows,
        &result.authoritative_empty_starts,
    )?;
    let degraded_keys: BTreeSet<Series> = degraded_after_apply.keys().cloned().collect();

    let quiet_completed: BTreeSet<Series> = result.quiet_windows.keys().cloned().collect();
    state.quiet_keys = state
        .quiet_keys
        .union(&quiet_completed)
        .cloned()
        .collect::<BTreeSet<_>>()
        .difference(&completed)
        .cloned()
        .collect::<BTreeSet<_>>()
        .intersection(&job.requested)
        .cloned()
        .collect();

    let live_for_backoff: BTreeSet<Series> = job
        .live_gap_keys
        .union(&job.gap_keys.intersection(&completed).cloned().collect())
        .cloned()
        .collect();
    let quiet_for_backoff: BTreeSet<Series> = quiet_completed.union(&job.stuck).cloned().collect();
    let attempted: BTreeSet<Series> = completed.union(&errors).cloned().collect();
    update_repair_backoff(
        &attempted,
        &degraded_after_apply,
        &mut state.failures,
        &mut state.not_before,
        repair_interval_seconds,
        super::models::ts(&job.checked_at),
        &live_for_backoff,
        &quiet_for_backoff,
    );
    update_unhealed_live_gaps(
        &mut state.live_gap_unhealed,
        &job.live_gap_keys,
        &completed,
        &degraded_keys,
    );
    state.telemetry.record_result(&RepairOutcome {
        live_gap_keys: &job.live_gap_keys,
        gap_windows: &job.gap_windows,
        completed: &completed,
        deferred: &deferred,
        errors: &errors,
        degraded: &degraded_keys,
        checked_at: job.checked_at,
    });
    state.jobs += 1;
    state.series_completed += result.completed.len() as u64;
    state.series_errors += result.errors.len() as u64;
    state.series_deferred += result.deferred.len() as u64;
    for (key, message) in &result.errors {
        state.push_error(format!("{}/{}: {message}", key.0, key.1));
    }
    Ok(progress_pending)
}

/// _repair_candles' `except Exception` path: the batch never returned (a
/// config or transport error), so every requested series backs off as still
/// degraded and the live-gap telemetry records an iteration failure.
pub fn apply_repair_failure(
    state: &mut RepairState,
    job: &RepairJob,
    repair_interval_seconds: i64,
    error: &str,
) {
    let attempted: BTreeSet<Series> = job.requirements.keys().cloned().collect();
    let all_degraded: BTreeMap<Series, i64> = job.requirements.clone();
    update_repair_backoff(
        &attempted,
        &all_degraded,
        &mut state.failures,
        &mut state.not_before,
        repair_interval_seconds,
        super::models::ts(&job.checked_at),
        &job.live_gap_keys,
        &BTreeSet::new(),
    );
    state.telemetry.record_iteration_failure(
        &job.live_gap_keys,
        &job.live_gap_keys,
        &job.gap_windows,
        job.checked_at,
    );
    state.jobs += 1;
    state.push_error(error.to_string());
}

#[cfg(test)]
mod tests {
    use super::*;

    fn s(p: &str, t: &str) -> Series {
        (p.into(), t.into())
    }

    #[test]
    fn plan_repair_tick_splits_live_and_restart_gaps_and_applies_backoff() {
        let live_key = s("BTC-USD", "ONE_MINUTE");
        let restart_key = s("ETH-USD", "ONE_MINUTE");
        let backoff_key = s("SOL-USD", "FIVE_MINUTE");
        let inputs = RepairTickInputs {
            pending_full: [
                (live_key.clone(), 10),
                (restart_key.clone(), 10),
                (backoff_key.clone(), 3),
            ]
            .into_iter()
            .collect(),
            gaps: [live_key.clone(), restart_key.clone()]
                .into_iter()
                .collect(),
            restart_gaps_all: [restart_key.clone()].into_iter().collect(),
        };
        let mut state = RepairState::default();
        // backoff_key is not due yet.
        state.not_before.insert(backoff_key.clone(), 1_000.0);
        let plan = plan_repair_tick(&inputs, &state, 0.0);
        assert_eq!(plan.live_gap_keys, [live_key.clone()].into_iter().collect());
        assert_eq!(
            plan.restart_gap_keys,
            [restart_key.clone()].into_iter().collect()
        );
        assert_eq!(
            plan.gap_keys,
            [live_key.clone(), restart_key.clone()]
                .into_iter()
                .collect()
        );
        assert!(plan.pending.contains_key(&live_key));
        assert!(plan.pending.contains_key(&restart_key));
        assert!(
            !plan.pending.contains_key(&backoff_key),
            "not-yet-due series is excluded"
        );
        assert_eq!(
            plan.requested.len(),
            3,
            "requested tracks pending before selection"
        );
    }

    #[test]
    fn plan_repair_tick_picks_up_a_fresh_reconnect_gap_on_the_next_tick() {
        // T-repair-reconnect-gap: the one-shot startup job is built before
        // sockets connect, so a reconnect gap always misses it. It must not
        // wait out anything else either: the next periodic tick selects it as
        // a live gap (backoff bypass unless quiet, dedicated repair budget) —
        // proved here against the exact post-startup state.
        let startup_key = s("BTC-USD", "ONE_MINUTE");
        let reconnect_key = s("ETH-USD", "ONE_MINUTE");
        let quiet_key = s("SOL-USD", "ONE_MINUTE");
        // The startup apply path attempted startup_key, found it still
        // degraded, and backed it off knowing no live/quiet keys yet.
        let mut state = RepairState::default();
        let attempted: BTreeSet<Series> = [startup_key.clone()].into_iter().collect();
        let degraded: BTreeMap<Series, i64> = [(startup_key.clone(), 10)].into_iter().collect();
        update_repair_backoff(
            &attempted,
            &degraded,
            &mut state.failures,
            &mut state.not_before,
            60,
            0.0,
            &BTreeSet::new(),
            &BTreeSet::new(),
        );
        // Meanwhile a reconnect opened a gap on reconnect_key (Gap health,
        // not a restart gap, never attempted). A stale not_before must not
        // stop a non-quiet live gap; only quiet_key waits.
        state.not_before.insert(reconnect_key.clone(), 1_000.0);
        state.not_before.insert(quiet_key.clone(), 1_000.0);
        state.quiet_keys.insert(quiet_key.clone());
        let inputs = RepairTickInputs {
            pending_full: [
                (startup_key.clone(), 10),
                (reconnect_key.clone(), 10),
                (quiet_key.clone(), 10),
            ]
            .into_iter()
            .collect(),
            gaps: [
                startup_key.clone(),
                reconnect_key.clone(),
                quiet_key.clone(),
            ]
            .into_iter()
            .collect(),
            restart_gaps_all: BTreeSet::new(),
        };
        let plan = plan_repair_tick(&inputs, &state, 0.0);
        assert!(
            plan.live_gap_keys.contains(&reconnect_key),
            "a reconnect gap is a live gap (drives the dedicated repair allocation)"
        );
        assert!(
            plan.pending.contains_key(&reconnect_key),
            "a fresh reconnect gap is due on the very next tick despite backoff state"
        );
        assert!(
            plan.pending.contains_key(&startup_key),
            "live non-quiet gaps retry at full cadence"
        );
        assert!(
            !plan.pending.contains_key(&quiet_key),
            "only quiet series wait out backoff"
        );
    }

    #[test]
    fn plan_repair_tick_treats_a_stuck_live_gap_like_a_quiet_series() {
        let key = s("BTC-USD", "ONE_MINUTE");
        let inputs = RepairTickInputs {
            pending_full: [(key.clone(), 10)].into_iter().collect(),
            gaps: [key.clone()].into_iter().collect(),
            restart_gaps_all: BTreeSet::new(),
        };
        let mut state = RepairState::default();
        state.live_gap_unhealed.insert(key.clone(), 3);
        state.not_before.insert(key.clone(), 1_000.0);
        let plan = plan_repair_tick(&inputs, &state, 0.0);
        assert!(plan.stuck.contains(&key));
        assert!(
            plan.pending.is_empty(),
            "a stuck live gap waits out backoff"
        );
    }

    fn pipeline_with(requirements: &[(Series, i64)]) -> StreamCandlePipeline {
        let mut pipeline = StreamCandlePipeline::new(1.5, 3.5);
        pipeline
            .configure_requirements(&requirements.to_vec())
            .unwrap();
        pipeline
    }

    #[test]
    fn build_repair_job_is_none_when_nothing_is_due_or_budget_is_zero() {
        let mut pipeline = pipeline_with(&[(s("BTC-USD", "ONE_MINUTE"), 5)]);
        let now = Utc::now();
        let empty_plan = RepairPlan {
            pending: BTreeMap::new(),
            restart_gap_keys: BTreeSet::new(),
            live_gap_keys: BTreeSet::new(),
            gap_keys: BTreeSet::new(),
            requested: BTreeSet::new(),
            stuck: BTreeSet::new(),
        };
        assert!(build_repair_job(&mut pipeline, empty_plan, now, 0, Some(5)).is_none());
        let plan = RepairPlan {
            pending: [(s("BTC-USD", "ONE_MINUTE"), 5)].into_iter().collect(),
            restart_gap_keys: BTreeSet::new(),
            live_gap_keys: BTreeSet::new(),
            gap_keys: BTreeSet::new(),
            requested: BTreeSet::new(),
            stuck: BTreeSet::new(),
        };
        assert!(
            build_repair_job(&mut pipeline, plan, now, 0, Some(0)).is_none(),
            "a zero repair budget defers the whole tick"
        );
    }

    #[test]
    fn build_repair_job_carries_fences_and_gap_windows_for_pending_series() {
        let key = s("BTC-USD", "ONE_MINUTE");
        let mut pipeline = pipeline_with(&[(key.clone(), 5)]);
        let now = Utc::now();
        let plan = RepairPlan {
            pending: [(key.clone(), 5)].into_iter().collect(),
            restart_gap_keys: BTreeSet::new(),
            live_gap_keys: [key.clone()].into_iter().collect(),
            gap_keys: [key.clone()].into_iter().collect(),
            requested: [key.clone()].into_iter().collect(),
            stuck: BTreeSet::new(),
        };
        let job = build_repair_job(&mut pipeline, plan, now, 120, Some(8)).unwrap();
        assert!(job.repair_fences.contains_key(&key));
        assert_eq!(job.priority, [key].into_iter().collect());
        assert_eq!(job.batch_request_limit, Some(8));
        assert_eq!(job.end, 120);
    }

    fn job_for(key: Series, checked_at: DateTime<Utc>) -> RepairJob {
        RepairJob {
            requirements: [(key.clone(), 5)].into_iter().collect(),
            end: 120,
            gap_windows: BTreeMap::new(),
            prior_candles: HashMap::new(),
            priority: [key.clone()].into_iter().collect(),
            secondary: HashSet::new(),
            batch_request_limit: Some(8),
            checked_at,
            requested: [key.clone()].into_iter().collect(),
            live_gap_keys: [key.clone()].into_iter().collect(),
            gap_keys: [key.clone()].into_iter().collect(),
            repair_fences: [(key, None)].into_iter().collect(),
            stuck: BTreeSet::new(),
            is_startup: false,
        }
    }

    #[test]
    fn apply_repair_result_clears_backoff_once_fully_healed() {
        let key = s("BTC-USD", "ONE_MINUTE");
        let mut pipeline = pipeline_with(&[(key.clone(), 3)]);
        let now = Utc::now();
        let job = job_for(key.clone(), now);
        state_setup_backoff(&mut pipeline);
        let mut state = RepairState::default();
        state.failures.insert(key.clone(), 2);
        state.not_before.insert(key.clone(), 999.0);
        let candles = candles_for(&key, 3, now);
        let result = RequirementBackfillResult {
            completed: [(key.clone(), candles)].into_iter().collect(),
            ..Default::default()
        };
        let progress_pending =
            apply_repair_result(&mut pipeline, &mut state, &job, &result, 60).unwrap();
        assert!(!progress_pending);
        assert!(
            !state.failures.contains_key(&key),
            "backoff clears once healed"
        );
        assert!(!state.not_before.contains_key(&key));
        assert_eq!(state.jobs, 1);
        assert_eq!(state.series_completed, 1);
    }

    #[test]
    fn apply_repair_failure_backs_off_every_requested_series() {
        let key = s("BTC-USD", "ONE_MINUTE");
        let now = Utc::now();
        let job = job_for(key.clone(), now);
        let mut state = RepairState::default();
        apply_repair_failure(&mut state, &job, 60, "network error");
        assert_eq!(
            state.not_before[&key],
            super::super::models::ts(&now) + 60.0
        );
        assert_eq!(state.jobs, 1);
        assert_eq!(state.recent_errors.len(), 1);
    }

    fn state_setup_backoff(_pipeline: &mut StreamCandlePipeline) {}

    fn candles_for(key: &Series, count: i64, now: DateTime<Utc>) -> Vec<ClosedCandle> {
        let interval = super::super::timeframes::seconds(&key.1).unwrap();
        let end = (super::super::models::ts(&now) as i64).div_euclid(interval) * interval;
        (0..count)
            .map(|i| ClosedCandle {
                product_id: key.0.clone(),
                timeframe: key.1.clone(),
                start: end - (count - i) * interval,
                open: rust_decimal::Decimal::ONE,
                high: rust_decimal::Decimal::ONE,
                low: rust_decimal::Decimal::ONE,
                close: rust_decimal::Decimal::ONE,
                volume: rust_decimal::Decimal::ZERO,
                trade_count: 0,
                synthetic: false,
                synthetic_count: 0,
                synthetic_total: 0,
            })
            .collect()
    }
}
