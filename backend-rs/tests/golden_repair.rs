//! Golden parity for stream repair coordination
//! (parity/stream/gen_repair_golden.py): REST owner rebalancing, due-repair
//! selection, retry backoff and live-gap telemetry. Python is authoritative.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};

use chrono::{DateTime, Utc};
use serde_json::{Value, json};
use zenith::stream::candle_store::Series;
use zenith::stream::repair_coordination::{
    LiveRepairTelemetry, RebalanceInputs, RepairOutcome, rebalance_rest_budget, select_due_repairs,
    stuck_live_gaps, update_repair_backoff, update_unhealed_live_gaps,
};
use zenith::stream::rest_budget::{BudgetConfig, StreamRestRequestBudget};

fn golden() -> Value {
    let path = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../parity/stream/repair_golden.json.gz"
    );
    let file = std::fs::File::open(path).expect("golden fixture");
    serde_json::from_reader(std::io::BufReader::new(flate2::read::GzDecoder::new(file))).unwrap()
}

fn series(v: &Value) -> Series {
    (
        v[0].as_str().unwrap().to_string(),
        v[1].as_str().unwrap().to_string(),
    )
}

fn series_set(v: &Value) -> BTreeSet<Series> {
    v.as_array().unwrap().iter().map(series).collect()
}

fn series_map_i64(v: &Value) -> BTreeMap<Series, i64> {
    v.as_array()
        .unwrap()
        .iter()
        .map(|t| {
            (
                (
                    t[0].as_str().unwrap().to_string(),
                    t[1].as_str().unwrap().to_string(),
                ),
                t[2].as_i64().unwrap(),
            )
        })
        .collect()
}

fn series_map_u32(v: &Value) -> HashMap<Series, u32> {
    v.as_array()
        .unwrap()
        .iter()
        .map(|t| {
            (
                (
                    t[0].as_str().unwrap().to_string(),
                    t[1].as_str().unwrap().to_string(),
                ),
                t[2].as_u64().unwrap() as u32,
            )
        })
        .collect()
}

fn series_map_f64(v: &Value) -> HashMap<Series, f64> {
    v.as_array()
        .unwrap()
        .iter()
        .map(|t| {
            (
                (
                    t[0].as_str().unwrap().to_string(),
                    t[1].as_str().unwrap().to_string(),
                ),
                t[2].as_f64().unwrap(),
            )
        })
        .collect()
}

fn as_pairs_i64(m: &BTreeMap<Series, i64>) -> Value {
    json!(
        m.iter()
            .map(|((p, t), v)| json!([p, t, v]))
            .collect::<Vec<_>>()
    )
}

fn as_pairs_f64_sorted(m: &HashMap<Series, f64>) -> Value {
    let mut rows: Vec<Value> = m.iter().map(|((p, t), v)| json!([p, t, v])).collect();
    rows.sort_by_key(ToString::to_string);
    json!(rows)
}

fn as_pairs_u32_sorted(m: &HashMap<Series, u32>) -> Value {
    let mut rows: Vec<Value> = m.iter().map(|((p, t), v)| json!([p, t, v])).collect();
    rows.sort_by_key(ToString::to_string);
    json!(rows)
}

fn key_list_sorted(s: &BTreeSet<Series>) -> Value {
    json!(s.iter().map(|(p, t)| json!([p, t])).collect::<Vec<_>>())
}

fn parse_epoch(s: &str) -> f64 {
    let dt = DateTime::parse_from_rfc3339(s).unwrap();
    dt.timestamp() as f64 + dt.timestamp_subsec_nanos() as f64 / 1e9
}

fn parse_utc(s: &str) -> DateTime<Utc> {
    DateTime::parse_from_rfc3339(s).unwrap().with_timezone(&Utc)
}

/// Reconstruct the fixture's fake-clock budget and replay its 429s.
fn rebuild_budget(case: &Value) -> (StreamRestRequestBudget, f64) {
    let cap = case["cap"].as_i64().unwrap();
    let mut cfg = BudgetConfig::new(cap);
    cfg.min_interval_seconds = 60.0 / cap as f64;
    cfg.recovery_interval_seconds = 30.0;
    let mut budget = StreamRestRequestBudget::new(&cfg).unwrap();
    let mut t = case["clock_start"].as_f64().unwrap();
    for rl in case["rate_limits"].as_array().unwrap() {
        let (at, advance) = (rl[0].as_f64().unwrap(), rl[1].as_f64().unwrap());
        assert_eq!(t, at, "rate-limit clock desync");
        budget.record_rate_limit(t);
        t += advance;
    }
    let budget_now = case["budget_now"].as_f64().unwrap();
    assert_eq!(t, budget_now, "reconstructed clock != budget_now");
    (budget, budget_now)
}

#[test]
fn rebalance_matches_python_golden() {
    let cases = golden();
    let cases: Vec<&Value> = cases
        .as_array()
        .unwrap()
        .iter()
        .filter(|c| c["kind"] == "rebalance")
        .collect();

    let mut allocations: HashSet<String> = HashSet::new();
    let mut errors = 0;
    for (ci, case) in cases.iter().enumerate() {
        let ctx = format!("rebalance case {ci}");
        let (mut budget, budget_now) = rebuild_budget(case);

        let before = budget.snapshot(budget_now);
        assert_eq!(
            before["effective_max_requests_per_minute"],
            case["budget_before"]["effective_max_requests_per_minute"],
            "{ctx}: effective_max_requests_per_minute"
        );
        assert_eq!(
            before["rate_limit_events"], case["budget_before"]["rate_limit_events"],
            "{ctx}: rate_limit_events"
        );
        assert_eq!(before, case["budget_before"], "{ctx}: budget_before");

        let gaps = series_set(&case["gaps"]);
        let restart_gaps = series_set(&case["restart_gaps"]);
        let stuck_live_gap_keys = series_set(&case["stuck_live_gap_keys"]);
        let pending = series_map_i64(&case["pending"]);
        let not_before = series_map_f64(&case["not_before"]);
        let checked_at = parse_epoch(case["at"].as_str().unwrap());

        let inputs = RebalanceInputs {
            gaps: &gaps,
            restart_gaps: &restart_gaps,
            stuck_live_gap_keys: &stuck_live_gap_keys,
            pending: &pending,
            not_before: &not_before,
            checked_at,
            restart_recovery_pending: case["restart_recovery_pending"].as_bool().unwrap(),
            recovery_exercise_pending: case["recovery_exercise_pending"].as_bool().unwrap(),
            canonical_product_count: case["canonical_product_count"].as_i64().unwrap(),
            warmup_boost_enabled: case["warmup_boost_enabled"].as_bool().unwrap(),
            warmup_canonical_reserve_per_minute: case["warmup_canonical_reserve_per_minute"]
                .as_i64()
                .unwrap(),
        };

        let result = rebalance_rest_budget(&mut budget, budget_now, &inputs);
        if let Some(_expected_error) = case.get("error") {
            assert!(result.is_err(), "{ctx}: expected error, got Ok");
            errors += 1;
        } else {
            assert!(result.is_ok(), "{ctx}: {:?}", result.err());
            let after = budget.snapshot(budget_now);
            assert_eq!(
                after["owner_limits"], case["owner_limits"],
                "{ctx}: owner_limits"
            );
            allocations.insert(after["owner_limits"].to_string());
        }
    }

    assert!(
        cases.len() >= 1000,
        "fixture shrank: {} rebalance cases",
        cases.len()
    );
    assert!(
        allocations.len() >= 5,
        "fixture shrank: only {} distinct owner-limit allocations",
        allocations.len()
    );
    assert!(errors < cases.len(), "every rebalance case errored");
}

#[test]
fn select_due_repairs_matches_python_golden() {
    let cases = golden();
    let cases: Vec<&Value> = cases
        .as_array()
        .unwrap()
        .iter()
        .filter(|c| c["kind"] == "select")
        .collect();
    assert!(
        cases.len() >= 300,
        "fixture shrank: {} select cases",
        cases.len()
    );

    for (ci, case) in cases.iter().enumerate() {
        let ctx = format!("select case {ci}");
        let pending = series_map_i64(&case["pending"]);
        let live = series_set(&case["live"]);
        let quiet = series_set(&case["quiet"]);
        let not_before = series_map_f64(&case["not_before"]);
        let now = case["now"].as_f64().unwrap();
        let due = select_due_repairs(&pending, &live, &quiet, &not_before, now);
        assert_eq!(as_pairs_i64(&due), case["due"], "{ctx}: due");
    }
}

#[test]
fn update_repair_backoff_matches_python_golden() {
    let cases = golden();
    let cases: Vec<&Value> = cases
        .as_array()
        .unwrap()
        .iter()
        .filter(|c| c["kind"] == "backoff")
        .collect();
    assert!(
        cases.len() >= 300,
        "fixture shrank: {} backoff cases",
        cases.len()
    );

    for (ci, case) in cases.iter().enumerate() {
        let ctx = format!("backoff case {ci}");
        let mut failures = series_map_u32(&case["initial"]["failures"]);
        let mut not_before = series_map_f64(&case["initial"]["not_before"]);
        for (oi, op) in case["ops"].as_array().unwrap().iter().enumerate() {
            let ctx = format!("{ctx} op {oi}");
            let attempted = series_set(&op["attempted"]);
            // Python's `degraded` here is a dict, but the fixture serializes
            // it with `key_list`, which iterates a dict as just its keys —
            // so this is a plain set (values are always the placeholder 1).
            let degraded: BTreeMap<Series, i64> = series_set(&op["degraded"])
                .into_iter()
                .map(|k| (k, 1))
                .collect();
            let live = if op["live"].is_null() {
                BTreeSet::new()
            } else {
                series_set(&op["live"])
            };
            let quiet = if op["quiet"].is_null() {
                BTreeSet::new()
            } else {
                series_set(&op["quiet"])
            };
            let checked_at = parse_epoch(op["checked_at"].as_str().unwrap());
            let interval = op["interval"].as_i64().unwrap();
            update_repair_backoff(
                &attempted,
                &degraded,
                &mut failures,
                &mut not_before,
                interval,
                checked_at,
                &live,
                &quiet,
            );
            assert_eq!(
                as_pairs_u32_sorted(&failures),
                op["failures"],
                "{ctx}: failures"
            );
            assert_eq!(
                as_pairs_f64_sorted(&not_before),
                op["not_before"],
                "{ctx}: not_before"
            );
        }
    }
}

#[test]
fn unhealed_live_gaps_matches_python_golden() {
    let cases = golden();
    let cases: Vec<&Value> = cases
        .as_array()
        .unwrap()
        .iter()
        .filter(|c| c["kind"] == "unhealed")
        .collect();
    assert!(
        cases.len() >= 200,
        "fixture shrank: {} unhealed cases",
        cases.len()
    );

    for (ci, case) in cases.iter().enumerate() {
        let ctx = format!("unhealed case {ci}");
        let mut unhealed: BTreeMap<Series, u32> = BTreeMap::new();
        for (oi, op) in case["ops"].as_array().unwrap().iter().enumerate() {
            let ctx = format!("{ctx} op {oi}");
            let live = series_set(&op["live"]);
            let completed = series_set(&op["completed"]);
            let degraded = series_set(&op["degraded"]);
            update_unhealed_live_gaps(&mut unhealed, &live, &completed, &degraded);
            let unhealed_pairs: BTreeMap<Series, i64> = unhealed
                .iter()
                .map(|(k, v)| (k.clone(), *v as i64))
                .collect();
            assert_eq!(
                as_pairs_i64(&unhealed_pairs),
                op["unhealed"],
                "{ctx}: unhealed"
            );
            let stuck = stuck_live_gaps(&unhealed);
            assert_eq!(key_list_sorted(&stuck), op["stuck"], "{ctx}: stuck");
        }
    }
}

/// Targeted work-conserving allowance vectors (T-rest-budget-workconserving):
/// same vectors as Python's TestWorkconservingRepairAllowance, replayed
/// against the Rust port. Fails on the unported code (live-gap repairs
/// hard-capped at 12) and passes once the allowance is ported.
#[test]
fn workconserving_allowance_matches_python_vectors() {
    let cases = golden();
    let cases: Vec<&Value> = cases
        .as_array()
        .unwrap()
        .iter()
        .filter(|c| c["kind"] == "rebalance_workconserving")
        .collect();
    assert_eq!(cases.len(), 6, "workconserving fixture shrank");

    // Hardcoded Python-test expectations per tag: repair/canonical splits the
    // fixture must also carry (guard against fixture and port drifting together).
    let expected = |tag: &str| match tag {
        "twenty" => (20, 277),
        "hundred" => (24, 273),
        "tight" => (15, 12),
        "throttled" => (12, 225),
        "single" | "single_boost" => (12, 285),
        other => panic!("unknown workconserving tag {other}"),
    };

    for case in cases {
        let tag = case["tag"].as_str().unwrap();
        let ctx = format!("workconserving case {tag}");
        let (mut budget, budget_now) = rebuild_budget(case);

        let before = budget.snapshot(budget_now);
        assert_eq!(before, case["budget_before"], "{ctx}: budget_before");

        let gaps = series_set(&case["gaps"]);
        let restart_gaps = series_set(&case["restart_gaps"]);
        let stuck_live_gap_keys = series_set(&case["stuck_live_gap_keys"]);
        let pending = series_map_i64(&case["pending"]);
        let not_before = series_map_f64(&case["not_before"]);
        let checked_at = parse_epoch(case["at"].as_str().unwrap());

        let inputs = RebalanceInputs {
            gaps: &gaps,
            restart_gaps: &restart_gaps,
            stuck_live_gap_keys: &stuck_live_gap_keys,
            pending: &pending,
            not_before: &not_before,
            checked_at,
            restart_recovery_pending: case["restart_recovery_pending"].as_bool().unwrap(),
            recovery_exercise_pending: case["recovery_exercise_pending"].as_bool().unwrap(),
            canonical_product_count: case["canonical_product_count"].as_i64().unwrap(),
            warmup_boost_enabled: case["warmup_boost_enabled"].as_bool().unwrap(),
            warmup_canonical_reserve_per_minute: case["warmup_canonical_reserve_per_minute"]
                .as_i64()
                .unwrap(),
        };

        let result = rebalance_rest_budget(&mut budget, budget_now, &inputs);
        assert!(result.is_ok(), "{ctx}: {:?}", result.err());
        let after = budget.snapshot(budget_now);
        assert_eq!(
            after["owner_limits"], case["owner_limits"],
            "{ctx}: owner_limits"
        );
        let (repair, canonical) = expected(tag);
        assert_eq!(
            (
                after["owner_limits"]["repair"].as_i64().unwrap(),
                after["owner_limits"]["canonical"].as_i64().unwrap()
            ),
            (repair, canonical),
            "{ctx}: hardcoded Python-test split"
        );
        assert_eq!(after["owner_limits"]["parity"], json!(0), "{ctx}: parity");
        assert_eq!(after["owner_limits"]["replay"], json!(3), "{ctx}: replay");
    }
}

#[test]
fn telemetry_matches_python_golden() {
    let cases = golden();
    let cases: Vec<&Value> = cases
        .as_array()
        .unwrap()
        .iter()
        .filter(|c| c["kind"] == "telemetry")
        .collect();
    assert!(
        cases.len() >= 100,
        "fixture shrank: {} telemetry cases",
        cases.len()
    );

    for (ci, case) in cases.iter().enumerate() {
        let ctx = format!("telemetry case {ci}");
        let mut telemetry = LiveRepairTelemetry::new();
        for (oi, op) in case["ops"].as_array().unwrap().iter().enumerate() {
            let ctx = format!("{ctx} op {oi}");
            let checked_at = parse_utc(op["checked_at"].as_str().unwrap());
            let gap_windows: BTreeMap<Series, (i64, i64)> = op["windows"]
                .as_array()
                .unwrap()
                .iter()
                .map(|w| {
                    (
                        (
                            w[0].as_str().unwrap().to_string(),
                            w[1].as_str().unwrap().to_string(),
                        ),
                        (w[2].as_i64().unwrap(), w[3].as_i64().unwrap()),
                    )
                })
                .collect();
            match op["op"].as_str().unwrap() {
                "retain" => {
                    let live = series_set(&op["live"]);
                    telemetry.retain(&live);
                }
                "failure" => {
                    let live = series_set(&op["live"]);
                    let attempted = series_set(&op["attempted"]);
                    telemetry.record_iteration_failure(&live, &attempted, &gap_windows, checked_at);
                }
                "result" => {
                    let live = series_set(&op["live"]);
                    let completed = series_set(&op["completed"]);
                    let deferred = series_set(&op["deferred"]);
                    let errors = series_set(&op["errors"]);
                    let degraded = series_set(&op["degraded"]);
                    let outcome = RepairOutcome {
                        live_gap_keys: &live,
                        gap_windows: &gap_windows,
                        completed: &completed,
                        deferred: &deferred,
                        errors: &errors,
                        degraded: &degraded,
                        checked_at,
                    };
                    telemetry.record_result(&outcome);
                }
                other => panic!("unknown op {other}"),
            }
            assert_eq!(telemetry.snapshot(), op["snapshot"], "{ctx}: snapshot");
        }
    }
}
