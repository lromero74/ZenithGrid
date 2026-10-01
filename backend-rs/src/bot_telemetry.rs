//! Bot telemetry reads shared with the trader process.
//!
//! Port of `app/services/bot_scan_telemetry.py` (Redis key scheme + payload
//! validation), the evaluation-engine resolution in
//! `app/market_stream/ownership.py`, and the
//! `StreamBotTelemetryStore.read_bot_stream_telemetry` validation in
//! `app/market_stream/bot_telemetry.py`.
//!
//! Everything here is best-effort like Python: any Redis/parse failure yields
//! `None` (which the endpoint renders as JSON `null`). Only the success
//! shape must match exactly.

use std::collections::HashSet;
use std::time::Duration;

use serde_json::{Map, Value};

// ---------------------------------------------------------------------------
// Scan telemetry (bot_scan_telemetry.py)
// ---------------------------------------------------------------------------

/// `_telemetry_key`: `None` account = legacy bot key. `None` return = the
/// `ValueError` Python raises for non-positive ids (the caller swallows it
/// into a `None` read).
pub fn scan_telemetry_key(account_id: Option<i64>, bot_id: i64) -> Option<String> {
    if bot_id <= 0 {
        return None;
    }
    match account_id {
        None => Some(format!("zenith:bot-scan-telemetry:legacy-bot:{bot_id}")),
        Some(aid) => {
            if aid <= 0 {
                return None;
            }
            Some(format!(
                "zenith:bot-scan-telemetry:account:{aid}:bot:{bot_id}"
            ))
        }
    }
}

fn json_int(value: &Value) -> Option<i64> {
    match value {
        // `is_i64`/`is_u64` reject `1.0`, exactly like `isinstance(x, int)`.
        Value::Number(n) if n.is_i64() => n.as_i64(),
        Value::Number(n) if n.is_u64() => n.as_u64().and_then(|u| i64::try_from(u).ok()),
        _ => None,
    }
}

/// `_valid_telemetry_payload`: JSON has no bool/int ambiguity, so `is_i64`
/// also rejects `1.0` exactly like Python's `isinstance(x, int)`.
pub fn valid_scan_payload(payload: &Value, account_id: Option<i64>, bot_id: i64) -> bool {
    let obj = match payload {
        Value::Object(m) => m,
        _ => return false,
    };
    const COUNT_FIELDS: [&str; 8] = [
        "configured_pairs",
        "eligible_pairs",
        "selected_pairs",
        "completed_pairs",
        "timed_out_pairs",
        "error_pairs",
        "not_completed_pairs",
        "deferred_pairs",
    ];
    const ALLOWED: [&str; 13] = [
        "configured_pairs",
        "eligible_pairs",
        "selected_pairs",
        "completed_pairs",
        "timed_out_pairs",
        "error_pairs",
        "not_completed_pairs",
        "deferred_pairs",
        "account_id",
        "bot_id",
        "started_at",
        "finished_at",
        "unsupported_reason",
    ];
    let allowed: HashSet<&str> = ALLOWED.into_iter().collect();
    if obj.keys().any(|k| !allowed.contains(k.as_str())) {
        return false;
    }
    match account_id {
        None => {
            if !matches!(obj.get("account_id"), None | Some(Value::Null)) {
                return false;
            }
        }
        Some(aid) => {
            if obj.get("account_id").and_then(json_int) != Some(aid) {
                return false;
            }
        }
    }
    if obj.get("bot_id").and_then(json_int) != Some(bot_id) {
        return false;
    }
    for field in COUNT_FIELDS {
        if let Some(v) = obj.get(field)
            && json_int(v).is_none_or(|n| n < 0)
        {
            return false;
        }
    }
    for field in ["started_at", "finished_at", "unsupported_reason"] {
        if let Some(v) = obj.get(field)
            && !v.is_null()
            && !v.is_string()
        {
            return false;
        }
    }
    true
}

/// Best-effort Redis `GET` (mirrors the swallow-and-`None` read helpers).
/// Returns the raw string value, or `None` on any failure / missing key /
/// non-UTF8 value. Callers parse and validate (a `None` parse is another
/// `None`, exactly like Python's `json.loads` failure).
pub async fn redis_get(redis_url: &str, key: &str) -> Option<String> {
    let get = async {
        let client = redis::Client::open(redis_url).ok()?;
        let mut con = client.get_multiplexed_async_connection().await.ok()?;
        let raw: Option<String> = redis::cmd("GET")
            .arg(key)
            .query_async(&mut con)
            .await
            .ok()?;
        raw
    };
    tokio::time::timeout(Duration::from_secs(5), get)
        .await
        .ok()?
}

// ---------------------------------------------------------------------------
// Evaluation engine (market_stream/ownership.py)
// ---------------------------------------------------------------------------

/// `EvaluationEngine` values used by the scan-telemetry response.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum EvalEngine {
    Rest,
    StreamShadow,
    Stream,
}

/// Parsed `stream_canary_routes` (`"account:bot:user,..."`). The `Err` case
/// is Python's `ValueError`, which surfaces as the endpoint's 500.
pub fn parse_canary_routes(raw: &str) -> Result<Vec<(i64, i64, i64)>, String> {
    let mut out = Vec::new();
    if raw.trim().is_empty() {
        return Ok(out);
    }
    for value in raw.split(',') {
        let parts: Vec<&str> = value.trim().split(':').collect();
        if parts.len() != 3 {
            return Err(
                "stream_canary_routes must use account_id:bot_id:category_user_id".to_string(),
            );
        }
        let mut route = (0i64, 0i64, 0i64);
        for (i, part) in parts.iter().enumerate() {
            let n: i64 = part.trim().parse().map_err(|_| {
                "stream_canary_routes must contain only positive integers".to_string()
            })?;
            if n <= 0 {
                return Err("stream_canary_routes must contain only positive integers".to_string());
            }
            match i {
                0 => route.0 = n,
                1 => route.1 = n,
                _ => route.2 = n,
            }
        }
        out.push(route);
    }
    Ok(out)
}

/// A flattened indicator condition (`flatten_conditions` element).
fn condition_indicator(cond: &Value) -> Result<String, String> {
    let obj = cond
        .as_object()
        .ok_or_else(|| "condition must be an object".to_string())?;
    // `(condition.get("type") or condition.get("indicator") or "")`: first
    // *truthy* value wins; a truthy non-string crashes Python (500 here).
    for key in ["type", "indicator"] {
        if let Some(v) = obj.get(key) {
            if !crate::pyfmt::py_truthy(v) {
                continue;
            }
            return v
                .as_str()
                .map(|s| s.to_lowercase())
                .ok_or_else(|| "condition type must be a string".to_string());
        }
    }
    Ok(String::new())
}

/// `flatten_conditions`: grouped (`{groups: [{conditions}]}`) or flat.
/// Falsy expressions yield no conditions, exactly like Python.
fn flatten_conditions(expr: &Value) -> Result<Vec<&Value>, String> {
    fn falsy(v: &Value) -> bool {
        match v {
            Value::Null => true,
            Value::Bool(b) => !b,
            Value::Number(n) => n.as_f64().is_some_and(|f| f == 0.0),
            Value::String(s) => s.is_empty(),
            Value::Array(a) => a.is_empty(),
            Value::Object(m) => m.is_empty(),
        }
    }
    if falsy(expr) {
        return Ok(Vec::new());
    }
    if let Some(obj) = expr.as_object()
        && obj.contains_key("groups")
    {
        let groups = obj
            .get("groups")
            .and_then(Value::as_array)
            .ok_or_else(|| "condition groups must be a list".to_string())?;
        let mut out = Vec::new();
        for group in groups {
            let conditions = group
                .as_object()
                .and_then(|g| g.get("conditions"))
                .and_then(Value::as_array)
                .ok_or_else(|| "condition group needs a conditions list".to_string())?;
            out.extend(conditions.iter());
        }
        return Ok(out);
    }
    if let Some(items) = expr.as_array() {
        return Ok(items.iter().collect());
    }
    Ok(Vec::new())
}

/// `stream_supports_new_entries`: only `conditional_dca` / `indicator_based`
/// without external (AI / fear-greed) indicators are stream-safe.
pub fn stream_supports_new_entries(
    strategy_type: Option<&str>,
    config: Option<&Map<String, Value>>,
) -> Result<bool, String> {
    match strategy_type {
        Some("conditional_dca") | Some("indicator_based") => {}
        _ => return Ok(false),
    }
    let empty = Map::new();
    let cfg = config.unwrap_or(&empty);
    let get = |key: &str| cfg.get(key).unwrap_or(&Value::Null);
    let mut base = flatten_conditions(get("base_order_conditions"))?;
    base.extend(flatten_conditions(get("safety_order_conditions"))?);
    let mut take_profit = flatten_conditions(get("take_profit_conditions"))?;
    // `config.get("enable_bidirectional") and not
    // config.get("auto_mirror_conditions", True)`: the default applies only
    // when the key is *missing* — a stored falsy value disables mirroring.
    let mirror_truthy = match cfg.get("auto_mirror_conditions") {
        None => true,
        Some(v) => crate::pyfmt::py_truthy(v),
    };
    if crate::pyfmt::py_truthy(get("enable_bidirectional")) && !mirror_truthy {
        base.extend(flatten_conditions(get("short_base_order_conditions"))?);
        take_profit.extend(flatten_conditions(get("short_take_profit_conditions"))?);
    }
    // Only the `ai_buy or ai_sell or fear_greed` disjunction escapes
    // (`stream_new_entry_unsupported_reason`); buy/sell sides need no
    // separate tracking.
    let mut external = false;
    for cond in base.iter().chain(take_profit.iter()) {
        match condition_indicator(cond)?.as_str() {
            "ai_opinion" | "ai_confidence" | "ai_reasoning" | "ai_buy" | "ai_sell"
            | "fear_greed" => {
                external = true;
            }
            _ => {}
        }
    }
    Ok(!external)
}

/// `get_bot_evaluation_engine` inputs, already resolved from settings/DB/row.
pub struct EngineInputs<'a> {
    pub enabled: bool,
    pub shadow_mode: bool,
    pub shadow_evaluation_enabled: bool,
    pub execution_enabled: bool,
    pub canary_routes: &'a [(i64, i64, i64)],
    pub account_eligible: bool,
    pub bot_market_type: Option<&'a str>,
    pub bot_exchange_type: &'a str,
    pub strategy_type: Option<&'a str>,
    pub strategy_config: Option<&'a Map<String, Value>>,
    pub account_id: i64,
    pub bot_id: i64,
    pub category_user_id: i64,
}

/// `get_bot_evaluation_engine`, verbatim.
pub fn evaluation_engine(inputs: &EngineInputs<'_>) -> Result<EvalEngine, String> {
    if !inputs.account_eligible
        || !matches!(inputs.bot_market_type, None | Some("spot"))
        || inputs.bot_exchange_type != "cex"
    {
        return Ok(EvalEngine::Rest);
    }
    let preference = inputs
        .strategy_config
        .and_then(|c| c.get("streaming_enabled"));
    let enrolled = match preference {
        Some(Value::Bool(true)) => inputs.account_eligible,
        None => inputs.canary_routes.contains(&(
            inputs.account_id,
            inputs.bot_id,
            inputs.category_user_id,
        )),
        _ => false,
    };
    if inputs.enabled && inputs.shadow_mode && inputs.shadow_evaluation_enabled {
        return Ok(EvalEngine::StreamShadow);
    }
    if inputs.enabled
        && !inputs.shadow_mode
        && inputs.execution_enabled
        && enrolled
        && inputs.strategy_type.is_some()
        && stream_supports_new_entries(inputs.strategy_type, inputs.strategy_config)?
    {
        return Ok(EvalEngine::Stream);
    }
    Ok(EvalEngine::Rest)
}

// ---------------------------------------------------------------------------
// Stream bot telemetry read validation (bot_telemetry.py)
// ---------------------------------------------------------------------------

pub const MAX_TELEMETRY_BYTES: usize = 32_768;
const ALLOWED_DEGRADED_REASONS: [&str; 9] = [
    "warming",
    "disconnected",
    "stale_timeframe",
    "gap_repair",
    "product_offline",
    "category_excluded",
    "capacity_gated",
    "evaluation_failed",
    "policy_suppressed",
];

fn positive_int(value: &Value) -> Option<i64> {
    json_int(value).filter(|n| *n > 0)
}

fn non_negative_int(value: &Value) -> Option<i64> {
    json_int(value).filter(|n| *n >= 0)
}

fn finite_non_negative_num(value: &Value) -> Option<f64> {
    match value {
        Value::Number(n) => {
            if n.is_i64() || n.is_u64() {
                let f = n.as_f64().expect("int as f64");
                (f >= 0.0).then_some(f)
            } else {
                n.as_f64().filter(|f| f.is_finite() && *f >= 0.0)
            }
        }
        _ => None,
    }
}

/// `_validate_timestamp`: ISO-8601 string with an explicit offset.
/// `datetime.fromisoformat` also accepts a space separator, so retry with the
/// first space replaced by `T` (remaining exotic ISO forms are a documented
/// residual).
fn valid_timestamp(value: &Value) -> bool {
    let s = match value {
        Value::String(s) => s,
        _ => return false,
    };
    if chrono::DateTime::parse_from_rfc3339(s).is_ok() {
        return true;
    }
    if let Some(pos) = s.find(' ') {
        let mut fixed = s.clone();
        fixed.replace_range(pos..pos + 1, "T");
        if chrono::DateTime::parse_from_rfc3339(&fixed).is_ok() {
            return true;
        }
    }
    false
}

fn valid_percentage(value: &Value) -> bool {
    if value.is_null() {
        return true;
    }
    finite_non_negative_num(value).is_some_and(|f| f <= 100.0)
}

fn valid_latencies(obj: &Map<String, Value>) -> bool {
    let p95 = obj.get("evaluation_latency_ms_p95").unwrap_or(&Value::Null);
    let max = obj.get("evaluation_latency_ms_max").unwrap_or(&Value::Null);
    if p95.is_null() != max.is_null() {
        return false;
    }
    if p95.is_null() {
        return true;
    }
    match (finite_non_negative_num(p95), finite_non_negative_num(max)) {
        (Some(a), Some(b)) => a <= b,
        _ => false,
    }
}

fn valid_reasons(value: &Value) -> bool {
    let obj = match value {
        Value::Object(m) => m,
        _ => return false,
    };
    let allowed: HashSet<&str> = ALLOWED_DEGRADED_REASONS.into_iter().collect();
    obj.iter()
        .all(|(k, v)| allowed.contains(k.as_str()) && non_negative_int(v).is_some())
}

fn exact_keys(obj: &Map<String, Value>, keys: &[&str]) -> bool {
    if obj.len() != keys.len() {
        return false;
    }
    keys.iter().all(|k| obj.contains_key(*k))
}

fn valid_latest(obj: &Map<String, Value>) -> bool {
    const FIELDS: [&str; 11] = [
        "candle_close",
        "eligible_pairs",
        "captured_pairs",
        "evaluated_pairs",
        "suppressed_pairs",
        "failed_pairs",
        "pending_pairs",
        "coverage_pct",
        "evaluation_latency_ms_p95",
        "evaluation_latency_ms_max",
        "degraded_reasons",
    ];
    if !exact_keys(obj, &FIELDS) {
        return false;
    }
    if !obj.get("candle_close").is_some_and(valid_timestamp) {
        return false;
    }
    let mut ints = [0i64; 6];
    for (i, field) in [
        "eligible_pairs",
        "captured_pairs",
        "evaluated_pairs",
        "suppressed_pairs",
        "failed_pairs",
        "pending_pairs",
    ]
    .iter()
    .enumerate()
    {
        match obj.get(*field).and_then(non_negative_int) {
            Some(n) => ints[i] = n,
            None => return false,
        }
    }
    let [eligible, captured, evaluated, suppressed, failed, pending] = ints;
    // i128: Python ints are unbounded; debug builds must not wrap either.
    let completed = evaluated as i128 + suppressed as i128 + failed as i128;
    if completed + pending as i128 != eligible as i128 || captured > eligible {
        return false;
    }
    if !obj.get("coverage_pct").is_some_and(valid_percentage) {
        return false;
    }
    if !valid_latencies(obj) {
        return false;
    }
    valid_reasons(obj.get("degraded_reasons").unwrap_or(&Value::Null))
}

fn valid_rolling(obj: &Map<String, Value>) -> bool {
    const FIELDS: [&str; 10] = [
        "passes",
        "eligible_pair_events",
        "completed_pair_events",
        "evaluated_pair_events",
        "suppressed_pair_events",
        "failed_pair_events",
        "coverage_pct",
        "evaluation_latency_ms_p95",
        "evaluation_latency_ms_max",
        "degraded_reasons",
    ];
    if !exact_keys(obj, &FIELDS) {
        return false;
    }
    let mut ints = [0i64; 6];
    for (i, field) in [
        "passes",
        "eligible_pair_events",
        "completed_pair_events",
        "evaluated_pair_events",
        "suppressed_pair_events",
        "failed_pair_events",
    ]
    .iter()
    .enumerate()
    {
        match obj.get(*field).and_then(non_negative_int) {
            Some(n) => ints[i] = n,
            None => return false,
        }
    }
    let [passes, eligible, completed, evaluated, suppressed, failed] = ints;
    if !(1..=60).contains(&passes) {
        return false;
    }
    if evaluated as i128 + suppressed as i128 + failed as i128 != completed as i128
        || completed > eligible
    {
        return false;
    }
    if !obj.get("coverage_pct").is_some_and(valid_percentage) {
        return false;
    }
    if !valid_latencies(obj) {
        return false;
    }
    valid_reasons(obj.get("degraded_reasons").unwrap_or(&Value::Null))
}

/// `read_bot_stream_telemetry` validation: exact scope match required.
/// `raw_len` is the Redis value's byte size (`MAX_TELEMETRY_BYTES` bound).
pub fn valid_stream_payload(
    payload: &Value,
    raw_len: usize,
    account_id: i64,
    bot_id: i64,
    category_user_id: i64,
) -> bool {
    if raw_len > MAX_TELEMETRY_BYTES {
        return false;
    }
    let obj = match payload {
        Value::Object(m) => m,
        _ => return false,
    };
    const FIELDS: [&str; 6] = [
        "account_id",
        "bot_id",
        "category_user_id",
        "latest",
        "rolling",
        "updated_at",
    ];
    if !exact_keys(obj, &FIELDS) {
        return false;
    }
    for (field, want) in [
        ("account_id", account_id),
        ("bot_id", bot_id),
        ("category_user_id", category_user_id),
    ] {
        if obj.get(field).and_then(positive_int) != Some(want) {
            return false;
        }
    }
    if !obj.get("updated_at").is_some_and(valid_timestamp) {
        return false;
    }
    let latest_ok = obj
        .get("latest")
        .and_then(Value::as_object)
        .is_some_and(valid_latest);
    let rolling_ok = obj
        .get("rolling")
        .and_then(Value::as_object)
        .is_some_and(valid_rolling);
    latest_ok && rolling_ok
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn scan_payload() -> Value {
        json!({
            "account_id": 2, "bot_id": 13,
            "configured_pairs": 2, "eligible_pairs": 2, "selected_pairs": 1,
            "completed_pairs": 1, "timed_out_pairs": 0, "error_pairs": 0,
            "not_completed_pairs": 0, "deferred_pairs": 0,
            "started_at": "2026-09-20T10:00:00+00:00", "finished_at": null,
        })
    }

    #[test]
    fn scan_key_shapes() {
        assert_eq!(
            scan_telemetry_key(Some(2), 13).as_deref(),
            Some("zenith:bot-scan-telemetry:account:2:bot:13")
        );
        assert_eq!(
            scan_telemetry_key(None, 13).as_deref(),
            Some("zenith:bot-scan-telemetry:legacy-bot:13")
        );
        assert_eq!(scan_telemetry_key(Some(2), 0), None);
        assert_eq!(scan_telemetry_key(Some(0), 13), None);
        assert_eq!(scan_telemetry_key(None, -4), None);
    }

    #[test]
    fn scan_payload_validation() {
        assert!(valid_scan_payload(&scan_payload(), Some(2), 13));
        // Legacy bots must not carry an account id.
        assert!(!valid_scan_payload(&scan_payload(), None, 13));
        assert!(valid_scan_payload(&json!({"bot_id": 13}), None, 13));
        // Extra keys, wrong scope, non-int / negative / bool counts fail.
        let mut extra = scan_payload();
        extra["zzz"] = json!(1);
        assert!(!valid_scan_payload(&extra, Some(2), 13));
        assert!(!valid_scan_payload(&scan_payload(), Some(3), 13));
        assert!(!valid_scan_payload(&scan_payload(), Some(2), 14));
        for bad in [json!(1.0), json!(-1), json!(true), json!("2")] {
            let mut p = scan_payload();
            p["eligible_pairs"] = bad;
            assert!(!valid_scan_payload(&p, Some(2), 13));
        }
        // Non-string timestamps fail; null is fine.
        let mut p = scan_payload();
        p["started_at"] = json!(42);
        assert!(!valid_scan_payload(&p, Some(2), 13));
        assert!(!valid_scan_payload(&json!([1, 2]), Some(2), 13));
    }

    #[test]
    fn canary_routes_parse() {
        assert_eq!(parse_canary_routes("").unwrap(), vec![]);
        assert_eq!(parse_canary_routes("  ").unwrap(), vec![]);
        assert_eq!(parse_canary_routes("2:13:1").unwrap(), vec![(2, 13, 1)]);
        assert!(parse_canary_routes("2:13").is_err());
        assert!(parse_canary_routes("2:0:1").is_err());
        assert!(parse_canary_routes("a:b:c").is_err());
    }

    fn engine_inputs<'a>(
        canary: &'a [(i64, i64, i64)],
        config: Option<&'a Map<String, Value>>,
    ) -> EngineInputs<'a> {
        EngineInputs {
            enabled: false,
            shadow_mode: true,
            shadow_evaluation_enabled: false,
            execution_enabled: false,
            canary_routes: canary,
            account_eligible: true,
            bot_market_type: Some("spot"),
            bot_exchange_type: "cex",
            strategy_type: Some("indicator_based"),
            strategy_config: config,
            account_id: 2,
            bot_id: 13,
            category_user_id: 1,
        }
    }

    #[test]
    fn engine_defaults_to_rest() {
        let inputs = engine_inputs(&[], None);
        assert_eq!(evaluation_engine(&inputs).unwrap(), EvalEngine::Rest);
        // A fully enabled live-stream config reaches STREAM ...
        let enabled_cfg = Map::from_iter([("streaming_enabled".to_string(), json!(true))]);
        let mut no = engine_inputs(&[], Some(&enabled_cfg));
        no.enabled = true;
        no.shadow_mode = false;
        no.execution_enabled = true;
        assert_eq!(evaluation_engine(&no).unwrap(), EvalEngine::Stream);
        no.account_eligible = false;
        assert_eq!(evaluation_engine(&no).unwrap(), EvalEngine::Rest);
    }

    #[test]
    fn engine_shadow_and_stream_paths() {
        // Full shadow mode wins over everything below it.
        let mut shadow = engine_inputs(&[], None);
        shadow.enabled = true;
        shadow.shadow_evaluation_enabled = true;
        assert_eq!(
            evaluation_engine(&shadow).unwrap(),
            EvalEngine::StreamShadow
        );
        // Unsupported strategies can never go live on the stream.
        let cfg = Map::from_iter([("streaming_enabled".to_string(), json!(true))]);
        let mut grid = engine_inputs(&[], Some(&cfg));
        grid.enabled = true;
        grid.shadow_mode = false;
        grid.execution_enabled = true;
        grid.strategy_type = Some("grid");
        assert_eq!(evaluation_engine(&grid).unwrap(), EvalEngine::Rest);
        // External (AI) indicators keep the bot on REST too.
        let ai_cfg = Map::from_iter([
            ("streaming_enabled".to_string(), json!(true)),
            (
                "base_order_conditions".to_string(),
                json!([{"type": "ai_opinion"}]),
            ),
        ]);
        let mut ai = engine_inputs(&[], Some(&ai_cfg));
        ai.enabled = true;
        ai.shadow_mode = false;
        ai.execution_enabled = true;
        assert_eq!(evaluation_engine(&ai).unwrap(), EvalEngine::Rest);
    }

    #[test]
    fn condition_truthiness_matches_python_or() {
        // Falsy non-null types fall through to `indicator`, like `or`.
        let cfg = Map::from_iter([(
            "base_order_conditions".to_string(),
            json!([{"type": 0, "indicator": "fear_greed"}]),
        )]);
        assert!(!stream_supports_new_entries(Some("indicator_based"), Some(&cfg)).unwrap());
        let cfg = Map::from_iter([(
            "base_order_conditions".to_string(),
            json!([{"type": "", "indicator": "rsi"}]),
        )]);
        assert!(stream_supports_new_entries(Some("indicator_based"), Some(&cfg)).unwrap());
    }

    fn stream_payload() -> Value {
        json!({
            "account_id": 2, "bot_id": 13, "category_user_id": 1,
            "updated_at": "2026-09-20T10:05:00+00:00",
            "latest": {
                "candle_close": "2026-09-20T10:00:00+00:00",
                "eligible_pairs": 2, "captured_pairs": 2, "evaluated_pairs": 1,
                "suppressed_pairs": 1, "failed_pairs": 0, "pending_pairs": 0,
                "coverage_pct": 100.0, "evaluation_latency_ms_p95": 12.5,
                "evaluation_latency_ms_max": 40, "degraded_reasons": {"warming": 1},
            },
            "rolling": {
                "passes": 3, "eligible_pair_events": 6, "completed_pair_events": 6,
                "evaluated_pair_events": 4, "suppressed_pair_events": 2,
                "failed_pair_events": 0, "coverage_pct": null,
                "evaluation_latency_ms_p95": null, "evaluation_latency_ms_max": null,
                "degraded_reasons": {},
            },
        })
    }

    #[test]
    fn stream_payload_validation() {
        let p = stream_payload();
        let raw = serde_json::to_string(&p).unwrap();
        assert!(valid_stream_payload(&p, raw.len(), 2, 13, 1));
        assert!(!valid_stream_payload(&p, raw.len(), 2, 13, 2));
        assert!(!valid_stream_payload(&p, MAX_TELEMETRY_BYTES + 1, 2, 13, 1));
        let mut tampered = p.clone();
        tampered["latest"]["pending_pairs"] = json!(1);
        assert!(!valid_stream_payload(&tampered, raw.len(), 2, 13, 1));
        let mut tampered = p.clone();
        tampered["rolling"]["passes"] = json!(0);
        assert!(!valid_stream_payload(&tampered, raw.len(), 2, 13, 1));
        let mut tampered = p.clone();
        tampered["latest"]["coverage_pct"] = json!(100.5);
        assert!(!valid_stream_payload(&tampered, raw.len(), 2, 13, 1));
        let mut tampered = p.clone();
        tampered["updated_at"] = json!("2026-09-20 10:05:00");
        assert!(!valid_stream_payload(&tampered, raw.len(), 2, 13, 1));
        // Space-separated datetimes are accepted like `fromisoformat`.
        let mut spaced = p.clone();
        spaced["updated_at"] = json!("2026-09-20 10:05:00+00:00");
        assert!(valid_stream_payload(&spaced, raw.len(), 2, 13, 1));
    }
}
