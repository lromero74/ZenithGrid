//! Port of app/performance_metrics.py: bounded, privacy-safe request and
//! browser startup timing aggregation.
//!
//! Each backend reports its OWN process state (its own timing rings), so the
//! summary endpoint can never be byte-equal across backends; parity asserts
//! shape/keys, never values (see parity/test_system.py "Performance trio").
//!
//! Fidelity notes (checked against the Python source):
//! - Same 500-sample cap per key, same `p50/p95/max` summary shape with
//!   `count`. Percentile index matches (`ceil(p*n)-1`, 1-decimal rounding);
//!   Rust rounds half away from zero while Python uses banker's rounding,
//!   so a value ending exactly in x.x5 can differ by 0.1 — irrelevant for
//!   shape parity, noted here so nobody "fixes" it.
//! - Same client-side sanitizer: route must start with `/` and be at most
//!   80 chars (else `/unknown`); metric names must start with
//!   `zenith:bootstrap-to-` and be at most 120 chars; durations must be
//!   within `0..=120_000` ms. Out-of-contract samples are dropped, the call
//!   still answers 204 — exactly like Python.

use std::collections::{HashMap, VecDeque};

use serde_json::{Map, Value, json};

const MAX_SAMPLES: usize = 500;
const CLIENT_PREFIX: &str = "zenith:bootstrap-to-";
const MAX_ROUTE_LEN: usize = 80;
const MAX_METRIC_LEN: usize = 120;
const MAX_DURATION_MS: f64 = 120_000.0;
/// B2 (C-042): bound on distinct client-ring keys. The client ring key set
/// is caller-influenced (route x metric name), so without a cap a client
/// could grow it without limit. New keys past the cap are dropped; existing
/// keys keep recording.
const MAX_CLIENT_KEYS: usize = 2000;

#[derive(Default)]
struct Rings {
    inner: HashMap<String, VecDeque<f64>>,
}

impl Rings {
    fn push(&mut self, key: String, value: f64) {
        let ring = self
            .inner
            .entry(key)
            .or_insert_with(|| VecDeque::with_capacity(MAX_SAMPLES));
        if ring.len() == MAX_SAMPLES {
            ring.pop_front();
        }
        ring.push_back(value);
    }

    /// Push that refuses NEW keys once `cap` distinct keys exist (drop-new).
    /// Existing keys keep recording. Returns true when the sample was kept.
    fn push_capped(&mut self, key: String, value: f64, cap: usize) -> bool {
        if !self.inner.contains_key(&key) && self.inner.len() >= cap {
            return false;
        }
        let ring = self
            .inner
            .entry(key)
            .or_insert_with(|| VecDeque::with_capacity(MAX_SAMPLES));
        if ring.len() == MAX_SAMPLES {
            ring.pop_front();
        }
        ring.push_back(value);
        true
    }

    fn summarize(&self) -> Map<String, Value> {
        let mut out = Map::new();
        let mut keys: Vec<&String> = self.inner.keys().collect();
        keys.sort();
        for key in keys {
            let values: Vec<f64> = self.inner[key].iter().copied().collect();
            if values.is_empty() {
                continue;
            }
            out.insert(
                key.clone(),
                json!({
                    "count": values.len(),
                    "p50_ms": percentile(&values, 0.50),
                    "p95_ms": percentile(&values, 0.95),
                    "max_ms": round1(values.iter().copied().fold(f64::NEG_INFINITY, f64::max)),
                }),
            );
        }
        out
    }
}

/// Log the client-ring cap exactly once per process (drop-new after that is
/// silent; the snapshot key count carries the truth).
fn warn_client_cap_once() {
    static WARNED: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);
    if !WARNED.swap(true, std::sync::atomic::Ordering::Relaxed) {
        tracing::warn!("client timing ring at cap ({MAX_CLIENT_KEYS} keys); dropping new keys");
    }
}

fn round1(value: f64) -> f64 {
    (value * 10.0).round() / 10.0
}

fn percentile(values: &[f64], percentile: f64) -> f64 {
    if values.is_empty() {
        return 0.0;
    }
    let mut ordered = values.to_vec();
    ordered.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
    let index = ((percentile * ordered.len() as f64).ceil() as usize).saturating_sub(1);
    round1(ordered[index.min(ordered.len() - 1)])
}

/// In-process timing rings shared by the middleware hook and the endpoints.
#[derive(Default)]
pub struct PerformanceState {
    server: std::sync::Mutex<Rings>,
    client: std::sync::Mutex<Rings>,
}

/// Process-global rings, mirroring performance_metrics.py's module-level
/// `_server_samples` / `_client_samples`. The middleware hook and the
/// summary endpoint both use this; per-process values are never compared
/// across backends (parity asserts shape only).
pub fn shared() -> &'static PerformanceState {
    static SHARED: std::sync::LazyLock<PerformanceState> =
        std::sync::LazyLock::new(PerformanceState::default);
    &SHARED
}

impl PerformanceState {
    pub fn record_server(&self, method: &str, route: &str, duration_ms: f64) {
        let key = format!("{} {}", method.to_uppercase(), route);
        if let Ok(mut rings) = self.server.lock() {
            rings.push(key, duration_ms);
        }
    }

    /// Returns true when at least one sample was kept (mirrors Python: the
    /// endpoint always answers 204 regardless).
    pub fn record_client(&self, route: &str, timings: &Map<String, Value>) -> bool {
        let safe_route = if route.starts_with('/') && route.len() <= MAX_ROUTE_LEN {
            route.to_string()
        } else {
            "/unknown".to_string()
        };
        let mut kept = false;
        if let Ok(mut rings) = self.client.lock() {
            for (name, duration) in timings {
                if !name.starts_with(CLIENT_PREFIX) || name.len() > MAX_METRIC_LEN {
                    continue;
                }
                let Some(duration) = duration.as_f64() else {
                    continue;
                };
                if !(0.0..=MAX_DURATION_MS).contains(&duration) {
                    continue;
                }
                if rings.push_capped(format!("{safe_route} {name}"), duration, MAX_CLIENT_KEYS) {
                    kept = true;
                } else {
                    warn_client_cap_once();
                }
            }
        }
        kept
    }

    pub fn snapshot(&self) -> Value {
        let server = self
            .server
            .lock()
            .map(|r| r.summarize())
            .unwrap_or_default();
        let client = self
            .client
            .lock()
            .map(|r| r.summarize())
            .unwrap_or_default();
        json!({ "server": Value::Object(server), "client": Value::Object(client) })
    }

    #[cfg(test)]
    pub fn clear(&self) {
        if let Ok(mut rings) = self.server.lock() {
            rings.inner.clear();
        }
        if let Ok(mut rings) = self.client.lock() {
            rings.inner.clear();
        }
    }
}

/// Port of app/server_resources.py: deterministic resource allocation from
/// the database's `max_connections` and the process role.
///
/// The computation is a pure function of its inputs, so both backends agree
/// exactly in any environment where they share the database and role (as in
/// the parity harness). Constants mirror the Python knobs verbatim.
#[derive(Clone, Debug)]
pub struct ResourcePlan {
    pub pg_max_connections: i64,
    pub usable: i64,
    pub monitor_slots: i64,
    pub api_slots: i64,
    pub read_slots: i64,
    pub bot_concurrency_max: i64,
    pub pair_concurrency_max: i64,
}

impl ResourcePlan {
    pub fn compute(pg_max_connections: i64, role: &str) -> Self {
        let usable = (pg_max_connections - 4).max(10);
        let role = role.to_lowercase();
        let (monitor, api, read) = match role.as_str() {
            "web" => (
                0,
                ((usable as f64 * 0.18).floor() as i64).max(8),
                ((usable as f64 * 0.08).floor() as i64).max(4),
            ),
            "trader" => (
                ((usable as f64 * 0.20).floor() as i64).max(12),
                0,
                ((usable as f64 * 0.04).floor() as i64).max(2),
            ),
            _ => {
                let monitor = ((usable as f64 * 0.60).floor() as i64).max(3);
                let read = ((usable as f64 * 0.12).floor() as i64).max(3);
                let api = (usable - monitor - read).max(3);
                (monitor, api, read)
            }
        };
        let (pair_concurrency_max, bot_concurrency_max) = if monitor == 0 {
            (0, 0)
        } else {
            let pair = ((monitor as f64).sqrt().floor() as i64 - 1).max(1);
            let bot = (monitor / (1 + pair)).max(1);
            if role == "trader" {
                (pair.min(2), bot.min(2))
            } else {
                (pair, bot)
            }
        };
        Self {
            pg_max_connections,
            usable,
            monitor_slots: monitor,
            api_slots: api,
            read_slots: read,
            bot_concurrency_max,
            pair_concurrency_max,
        }
    }

    pub fn as_json(&self) -> Value {
        json!({
            "pg_max_connections": self.pg_max_connections,
            "usable": self.usable,
            "monitor_slots": self.monitor_slots,
            "api_slots": self.api_slots,
            "read_slots": self.read_slots,
            "bot_concurrency_max": self.bot_concurrency_max,
            "pair_concurrency_max": self.pair_concurrency_max,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn percentile_index_matches_python_ceil_rule() {
        // Python: ordered[ceil(p*n)-1] on 1..=10 -> p50 = 5.0, p95 = 10.0.
        let values: Vec<f64> = (1..=10).map(|v| v as f64).collect();
        assert_eq!(percentile(&values, 0.50), 5.0);
        assert_eq!(percentile(&values, 0.95), 10.0);
        assert_eq!(percentile(&[], 0.50), 0.0);
    }

    #[test]
    fn ring_caps_at_500_samples() {
        let state = PerformanceState::default();
        for _ in 0..600 {
            state.record_server("GET", "/api/x", 1.0);
        }
        let snapshot = state.snapshot();
        assert_eq!(snapshot["server"]["GET /api/x"]["count"], 500);
    }

    #[test]
    fn resource_plan_matches_python_vectors() {
        // Vectors produced by app/server_resources.py ResourcePlan with a
        // stubbed max_connections (see agent notes): (usable, monitor, api,
        // read, bot_max, pair_max).
        let plan = ResourcePlan::compute(100, "combined");
        assert_eq!(
            (
                plan.usable,
                plan.monitor_slots,
                plan.api_slots,
                plan.read_slots,
                plan.bot_concurrency_max,
                plan.pair_concurrency_max
            ),
            (96, 57, 28, 11, 8, 6)
        );
        let plan = ResourcePlan::compute(100, "web");
        assert_eq!(
            (
                plan.monitor_slots,
                plan.api_slots,
                plan.read_slots,
                plan.bot_concurrency_max,
                plan.pair_concurrency_max
            ),
            (0, 17, 7, 0, 0)
        );
        let plan = ResourcePlan::compute(100, "trader");
        assert_eq!(
            (
                plan.monitor_slots,
                plan.api_slots,
                plan.read_slots,
                plan.bot_concurrency_max,
                plan.pair_concurrency_max
            ),
            (19, 0, 3, 2, 2)
        );
        let plan = ResourcePlan::compute(20, "combined");
        assert_eq!(
            (
                plan.usable,
                plan.monitor_slots,
                plan.api_slots,
                plan.read_slots,
                plan.bot_concurrency_max,
                plan.pair_concurrency_max
            ),
            (16, 9, 4, 3, 3, 2)
        );
    }

    #[test]
    fn client_ring_caps_distinct_keys() {
        // B2 (C-042): the client ring key set must stay bounded no matter
        // how many distinct (route, metric) pairs an authenticated user
        // submits. New keys past the cap are dropped; existing keys keep
        // recording and the endpoint still answers 204.
        let state = PerformanceState::default();
        for i in 0..5000 {
            let mut timings = Map::new();
            timings.insert(format!("zenith:bootstrap-to-{i:05}"), json!(12.5));
            state.record_client(&format!("/route-{i:05}"), &timings);
        }
        let client = state.snapshot()["client"].as_object().unwrap().clone();
        assert!(client.len() <= 2000, "client keys: {}", client.len());
        // An existing key keeps recording after the cap is hit.
        let mut timings = Map::new();
        timings.insert("zenith:bootstrap-to-00000".into(), json!(12.5));
        assert!(state.record_client("/route-00000", &timings));
        assert_eq!(
            state.snapshot()["client"]["/route-00000 zenith:bootstrap-to-00000"]["count"],
            2
        );
    }

    #[test]
    fn client_sanitizer_mirrors_python_rules() {
        let state = PerformanceState::default();
        let mut timings = Map::new();
        timings.insert("zenith:bootstrap-to-paint".into(), json!(12.5));
        timings.insert("wrong-prefix".into(), json!(1.0));
        timings.insert("zenith:bootstrap-to-neg".into(), json!(-1.0));
        timings.insert("zenith:bootstrap-to-huge".into(), json!(120_001.0));
        timings.insert("zenith:bootstrap-to-str".into(), json!("fast"));
        state.record_client("/bots", &timings);
        state.record_client("no-slash", &timings);
        let snapshot = state.snapshot();
        let client = snapshot["client"].as_object().unwrap();
        assert_eq!(client.len(), 2);
        assert!(client.contains_key("/bots zenith:bootstrap-to-paint"));
        assert!(client.contains_key("/unknown zenith:bootstrap-to-paint"));
    }
}
