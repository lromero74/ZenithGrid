//! Port of `POST /api/bots/so-condition-preview`
//! (`bot_validation_router.get_so_condition_preview` +
//! `bot_validation_service.build_so_condition_preview`).
//!
//! Pure compute: the frontend posts a draft `strategy_config` and renders the
//! per-order inheritance preview verbatim. No DB, no exchange, no auth, no
//! in-process state — the smallest possible port, proven entirely by
//! request/response parity.
//!
//! Mirroring notes (checked against the Python source):
//! - `int(v or default)` follows CPython: falsy values (null, false, 0,
//!   `""`, `[]`, `{}`) fall back before conversion; floats truncate toward
//!   zero; digit strings parse (surrounding whitespace and single
//!   between-digit underscores allowed, like `int()`); `True` is 1. Anything
//!   else is the named-config 400, never a 500.
//! - Override entries key on strict JSON integers only (floats, strings and
//!   bools are skipped, like `isinstance(number, int)` minus `bool`); order
//!   numbers outside `1..=ceiling` and duplicates after the first are
//!   ignored.
//! - `list(v.get(name, []))`: a missing key is `[]`, a string becomes its
//!   chars, a list keeps dict items — wait, this route has no such lists;
//!   fills interpolate `cond.get(key, '?')` with Python `str()` semantics
//!   (`None` -> `"None"`, `True` -> `"True"`, numbers via repr).
//! - Timeframes are sorted unique (byte order matches Python codepoint order
//!   for the ASCII timeframe names in use).
//! - The 400 body is FastAPI's `{"detail": msg}` shape via `ApiError`.
//! - A missing/non-object `strategy_config` is a 422 here; FastAPI's 422 body
//!   carries pydantic's error list, so that malformed-envelope case is a
//!   documented framework divergence and is not parity-covered (same policy
//!   as the seasonality check-bot envelope).

use axum::Json;
use axum::Router;
use axum::extract::State;
use axum::http::StatusCode;
use axum::routing::post;
use serde_json::{Map, Value, json};

use crate::AppState;
use crate::error::{ApiError, ApiResult};

pub fn router() -> Router<AppState> {
    Router::new().route("/api/bots/so-condition-preview", post(so_condition_preview))
}

const SO_PREVIEW_MAX_COUNT: i64 = 100;
const SO_PREVIEW_INVALID_CONFIG: &str = "SO_PREVIEW_INVALID_CONFIG";
const SO_SOURCE_GLOBAL: &str = "global";
const SO_SOURCE_ESCALATED: &str = "escalated";
const SO_SOURCE_CUSTOM: &str = "custom";
const SO_SOURCE_GRACE: &str = "grace";

fn invalid_config(msg: &str) -> ApiError {
    ApiError::new(
        StatusCode::BAD_REQUEST,
        format!("[{SO_PREVIEW_INVALID_CONFIG}] {msg}"),
    )
}

/// Python truthiness for the `or` fallback in `int(v or default)`.
fn py_truthy(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64().is_some_and(|f| f != 0.0),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}

/// Python `int()` on a JSON scalar: floats truncate toward zero, bools count,
/// digit strings parse (whitespace stripped, single between-digit underscores
/// allowed). `None` (the caller applies the `or` fallback first) and anything
/// else is an error.
fn py_int(v: &Value) -> Option<i64> {
    match v {
        Value::Number(n) => n.as_i64().or_else(|| n.as_f64().map(|f| f.trunc() as i64)),
        Value::Bool(b) => Some(i64::from(*b)),
        Value::String(s) => {
            let t = s.trim();
            if let Ok(n) = t.parse::<i64>() {
                return Some(n);
            }
            // `int("1_0")`: optional sign, then digits with single
            // underscores strictly between them.
            let (neg, rest) = match t.strip_prefix(['+', '-']) {
                Some(rest) => (t.starts_with('-'), rest),
                None => (false, t),
            };
            if rest.is_empty() {
                return None;
            }
            let mut digits = String::with_capacity(rest.len());
            let mut prev_underscore = true;
            for c in rest.chars() {
                if c == '_' {
                    if prev_underscore {
                        return None;
                    }
                    prev_underscore = true;
                } else if c.is_ascii_digit() {
                    digits.push(c);
                    prev_underscore = false;
                } else {
                    return None;
                }
            }
            if prev_underscore {
                return None;
            }
            digits.parse::<i64>().ok().map(|n| if neg { -n } else { n })
        }
        _ => None,
    }
}

/// `int(config.get(key, missing_default) or 0)`: a missing key yields the
/// default, any other falsy value yields 0, else `int()`.
fn int_or(config: &Map<String, Value>, key: &str, missing_default: i64) -> Result<i64, String> {
    let raw = config.get(key);
    let v = match raw {
        None => return Ok(missing_default),
        Some(v) if !py_truthy(v) => return Ok(0),
        Some(v) => v,
    };
    py_int(v)
        .ok_or_else(|| "max_safety_orders and grace_safety_orders must be integers".to_string())
}

/// Python `str()` interpolation for fill labels.
fn py_str(v: &Value) -> String {
    match v {
        Value::Null => "None".to_string(),
        Value::Bool(true) => "True".to_string(),
        Value::Bool(false) => "False".to_string(),
        Value::Number(n) => n.to_string(),
        Value::String(s) => s.clone(),
        // Unreachable for real condition fields (strings/numbers only);
        // JSON text stands in for Python repr here.
        other => other.to_string(),
    }
}

fn py_get<'a>(cond: &'a Map<String, Value>, key: &str, default: &'a str) -> String {
    match cond.get(key) {
        None => default.to_string(),
        Some(v) => py_str(v),
    }
}

/// Iterate flat-or-grouped expression conditions in order, dicts only.
fn iter_conditions(expression: &Value) -> Vec<&Map<String, Value>> {
    let mut out = Vec::new();
    if let Some(obj) = expression.as_object()
        && obj.contains_key("groups")
    {
        if let Some(Value::Array(groups)) = obj.get("groups") {
            for group in groups {
                if let Some(g) = group.as_object()
                    && let Some(Value::Array(conds)) = g.get("conditions")
                {
                    for cond in conds {
                        if let Some(c) = cond.as_object() {
                            out.push(c);
                        }
                    }
                }
            }
        }
        return out;
    }
    if let Some(items) = expression.as_array() {
        for cond in items {
            if let Some(c) = cond.as_object() {
                out.push(c);
            }
        }
    }
    out
}

fn flatten_so_conditions(expression: &Value) -> Vec<&Map<String, Value>> {
    iter_conditions(expression)
}

fn timeframes_of_expression(expression: &Value) -> Vec<String> {
    let mut set: Vec<String> = Vec::new();
    for cond in iter_conditions(expression) {
        if let Some(Value::String(tf)) = cond.get("timeframe")
            && !tf.is_empty()
            && !set.contains(tf)
        {
            set.push(tf.clone());
        }
    }
    set.sort();
    set
}

/// Normalize the wire override list to `{order_number: entry}`: first entry
/// wins on duplicates; non-list input (including legacy shapes) yields `{}`.
fn index_override_entries(overrides: Option<&Value>, ceiling: i64) -> Map<String, Value> {
    let mut by_order = Map::new();
    let Some(Value::Array(items)) = overrides else {
        return by_order;
    };
    for entry in items {
        let Some(obj) = entry.as_object() else {
            continue;
        };
        let Some(number) = obj.get("order_number").and_then(Value::as_i64) else {
            continue;
        };
        // `as_i64` already excludes bools, floats and strings, matching
        // `isinstance(number, int) and not isinstance(number, bool)`.
        if number <= 0 || number > ceiling {
            continue;
        }
        let key = number.to_string();
        if !by_order.contains_key(&key) {
            by_order.insert(key, entry.clone());
        }
    }
    by_order
}

/// `resolve_safety_order_sets`: per-order `{source, conditions}` for every
/// order `1..=ceiling`; orders without their own override inherit the
/// nearest-lower resolved set, orders below the first override resolve
/// global. Entries with unusable conditions keep the inherited set.
fn resolve_safety_order_sets(
    global_conditions: &Value,
    global_logic: &Value,
    by_order: &Map<String, Value>,
    ceiling: i64,
) -> Map<String, Value> {
    let mut resolved = Map::new();
    let mut current_source = SO_SOURCE_GLOBAL.to_string();
    let mut current_conditions = global_conditions.clone();
    for order in 1..=ceiling {
        if let Some(entry) = by_order.get(&order.to_string()).and_then(Value::as_object) {
            let mode = entry.get("mode").and_then(Value::as_str).unwrap_or("");
            let conditions = entry.get("conditions").cloned().unwrap_or(Value::Null);
            if (mode == "custom" || mode == "escalate")
                && count_expression_conditions(&conditions) > 0
            {
                current_source = if mode == "custom" {
                    SO_SOURCE_CUSTOM
                } else {
                    SO_SOURCE_ESCALATED
                }
                .to_string();
                current_conditions = conditions;
            }
        }
        resolved.insert(
            order.to_string(),
            json!({"source": current_source, "conditions": current_conditions, "logic": global_logic}),
        );
    }
    resolved
}

/// Count conditions exactly like Python: pairs yielded (dict or not) before
/// the dict filter.
fn count_expression_conditions(expression: &Value) -> usize {
    let mut n = 0;
    if let Some(obj) = expression.as_object()
        && obj.contains_key("groups")
    {
        if let Some(Value::Array(groups)) = obj.get("groups") {
            for group in groups {
                if let Some(g) = group.as_object()
                    && let Some(Value::Array(conds)) = g.get("conditions")
                {
                    n += conds.len();
                }
            }
        }
        return n;
    }
    if let Some(items) = expression.as_array() {
        return items.len();
    }
    0
}

/// `build_so_condition_preview`: per-order `{order_number, source, summary,
/// inherited, fills}` for orders `1..=ceiling`.
fn build_so_condition_preview(config: &Map<String, Value>) -> Result<Value, String> {
    let configured = int_or(config, "max_safety_orders", 5)?;
    let grace = int_or(config, "grace_safety_orders", 0)?;
    if configured < 0 || grace < 0 {
        return Err("max_safety_orders and grace_safety_orders must be >= 0".to_string());
    }
    let configured = configured.min(SO_PREVIEW_MAX_COUNT);
    let grace = grace.min(SO_PREVIEW_MAX_COUNT);
    let ceiling = configured + grace.max(0);
    let global_conditions = config
        .get("safety_order_conditions")
        .cloned()
        .unwrap_or(Value::Array(Vec::new()));
    let global_logic = config
        .get("safety_order_logic")
        .cloned()
        .unwrap_or(Value::String("and".to_string()));
    let entries = index_override_entries(config.get("safety_order_overrides"), ceiling);
    let resolved = resolve_safety_order_sets(&global_conditions, &global_logic, &entries, ceiling);

    let mut orders = Vec::new();
    let mut last_explicit: Option<i64> = None;
    for order in 1..=ceiling {
        let explicit = entries.contains_key(&order.to_string());
        let entry = resolved.get(&order.to_string());
        let (conditions, set_source) = match entry.and_then(Value::as_object) {
            Some(e) => (
                e.get("conditions")
                    .cloned()
                    .unwrap_or_else(|| global_conditions.clone()),
                e.get("source")
                    .and_then(Value::as_str)
                    .unwrap_or(SO_SOURCE_GLOBAL)
                    .to_string(),
            ),
            None => (global_conditions.clone(), SO_SOURCE_GLOBAL.to_string()),
        };
        let (source, inherited) = if explicit {
            last_explicit = Some(order);
            (set_source, false)
        } else if order > configured {
            (SO_SOURCE_GRACE.to_string(), true)
        } else {
            (set_source, last_explicit.is_some())
        };
        let flat = flatten_so_conditions(&conditions);
        let timeframes = timeframes_of_expression(&conditions);
        let mut fills = Vec::new();
        for (index, cond) in flat.iter().enumerate() {
            let timeframe = py_get(cond, "timeframe", "FIVE_MINUTE");
            fills.push(json!({
                "label": format!(
                    "{} {} {} @ {}",
                    py_get(cond, "type", "?"),
                    py_get(cond, "operator", "?"),
                    py_get(cond, "value", "?"),
                    timeframe,
                ),
                "index": index,
                "id": cond.get("id").cloned().unwrap_or(Value::Null),
                "type": cond.get("type").cloned().unwrap_or(Value::Null),
                "operator": cond.get("operator").cloned().unwrap_or(Value::Null),
                "value": cond.get("value").cloned().unwrap_or(Value::Null),
                "timeframe": timeframe,
            }));
        }
        let mut summary = format!("SO{order} - {source} - {} condition(s)", flat.len());
        if !timeframes.is_empty() {
            summary += &format!(" [{}]", timeframes.join(", "));
        }
        if inherited && let Some(prev) = last_explicit {
            summary += &format!(" - inherits SO{prev}");
        }
        orders.push(json!({
            "order_number": order,
            "source": source,
            "summary": summary,
            "inherited": inherited,
            "fills": fills,
        }));
    }
    Ok(json!({"orders": orders}))
}

/// POST /api/bots/so-condition-preview: backend-resolved per-order preview.
async fn so_condition_preview(
    State(_state): State<AppState>,
    Json(body): Json<Value>,
) -> ApiResult<Json<Value>> {
    let config = body
        .get("strategy_config")
        .and_then(Value::as_object)
        .ok_or_else(|| {
            ApiError::new(
                StatusCode::UNPROCESSABLE_ENTITY,
                "strategy_config must be an object",
            )
        })?;
    build_so_condition_preview(config)
        .map(Json)
        .map_err(|msg| invalid_config(&msg))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn cfg(v: Value) -> Map<String, Value> {
        v.as_object().cloned().unwrap()
    }

    #[test]
    fn empty_config_yields_five_global_orders() {
        let body = build_so_condition_preview(&cfg(json!({}))).unwrap();
        let orders = body["orders"].as_array().unwrap();
        assert_eq!(orders.len(), 5);
        assert_eq!(orders[0]["source"], "global");
        assert_eq!(orders[0]["inherited"], false);
        assert_eq!(orders[0]["summary"], "SO1 - global - 0 condition(s)");
        assert_eq!(orders[0]["fills"], json!([]));
    }

    #[test]
    fn counts_parse_like_python_int() {
        // Strings and floats convert; garbage is the named 400.
        let body = build_so_condition_preview(&cfg(json!({"max_safety_orders": "3"}))).unwrap();
        assert_eq!(body["orders"].as_array().unwrap().len(), 3);
        let err = build_so_condition_preview(&cfg(json!({"max_safety_orders": "abc"})));
        assert!(err.is_err());
        let err = build_so_condition_preview(&cfg(json!({"grace_safety_orders": -1})));
        assert!(err.is_err());
    }

    #[test]
    fn python_verified_vectors() {
        // Transcribed from real Python output (see /tmp/so_probe.py runs).
        // Whitespace/underscore counts: " 4 " -> 4, "1_0" -> 10.
        let body = build_so_condition_preview(&cfg(
            json!({"max_safety_orders": " 4 ", "grace_safety_orders": "1_0"}),
        ))
        .unwrap();
        let orders = body["orders"].as_array().unwrap();
        assert_eq!(orders.len(), 14);
        assert_eq!(orders[3]["source"], "global");
        assert_eq!(orders[4]["source"], "grace");
        assert_eq!(orders[4]["inherited"], true);

        // Grouped expression: junk skipped, missing timeframe defaults.
        let body = build_so_condition_preview(&cfg(json!({
            "max_safety_orders": 1,
            "safety_order_conditions": {"groups": [{"conditions": [
                {"type": "RSI", "operator": "<", "value": 30, "timeframe": "ONE_HOUR"},
                {"type": "EMA", "operator": ">", "value": 2},
                "junk",
            ]}]},
        })))
        .unwrap();
        assert_eq!(
            body["orders"][0],
            json!({
                "order_number": 1, "source": "global",
                "summary": "SO1 - global - 2 condition(s) [ONE_HOUR]",
                "inherited": false,
                "fills": [
                    {"label": "RSI < 30 @ ONE_HOUR", "index": 0, "id": null,
                     "type": "RSI", "operator": "<", "value": 30, "timeframe": "ONE_HOUR"},
                    {"label": "EMA > 2 @ FIVE_MINUTE", "index": 1, "id": null,
                     "type": "EMA", "operator": ">", "value": 2, "timeframe": "FIVE_MINUTE"},
                ],
            })
        );

        // First override wins; out-of-range / wrong-type order numbers die.
        let body = build_so_condition_preview(&cfg(json!({
            "max_safety_orders": 3,
            "safety_order_overrides": [
                {"order_number": 2, "mode": "escalate", "conditions": [{"type": "X"}]},
                {"order_number": 2, "mode": "custom", "conditions": [{"type": "Y"}]},
                {"order_number": 9, "mode": "custom", "conditions": [{"type": "Z"}]},
                {"order_number": 0, "mode": "custom", "conditions": [{"type": "W"}]},
                {"order_number": "2", "mode": "custom", "conditions": [{"type": "V"}]},
                {"order_number": 2.0, "mode": "custom", "conditions": [{"type": "U"}]},
            ],
        })))
        .unwrap();
        let orders = body["orders"].as_array().unwrap();
        assert_eq!(orders[1]["source"], "escalated");
        assert_eq!(orders[2]["source"], "escalated");
        assert!(
            orders[2]["summary"]
                .as_str()
                .unwrap()
                .contains("inherits SO2")
        );

        // configured=0: every order is grace.
        let body = build_so_condition_preview(&cfg(json!({
            "max_safety_orders": 0, "grace_safety_orders": 2,
        })))
        .unwrap();
        let orders = body["orders"].as_array().unwrap();
        assert_eq!(orders.len(), 2);
        assert!(
            orders
                .iter()
                .all(|o| o["source"] == "grace" && o["inherited"] == true)
        );
    }

    #[test]
    fn grace_orders_inherit_and_overrides_win() {
        let body = build_so_condition_preview(&cfg(json!({
            "max_safety_orders": 2,
            "grace_safety_orders": 1,
            "safety_order_conditions": [{"type": "RSI", "operator": "<", "value": 30, "timeframe": "ONE_HOUR"}],
            "safety_order_overrides": [
                {"order_number": 2, "mode": "custom", "conditions": [{"type": "EMA", "operator": ">", "value": 1.5}]}
            ],
        })))
        .unwrap();
        let orders = body["orders"].as_array().unwrap();
        assert_eq!(orders.len(), 3);
        assert_eq!(orders[0]["source"], "global");
        assert_eq!(orders[0]["inherited"], false);
        assert_eq!(orders[1]["source"], "custom");
        assert_eq!(orders[2]["source"], "grace");
        assert_eq!(orders[2]["inherited"], true);
        assert!(
            orders[2]["summary"]
                .as_str()
                .unwrap()
                .contains("inherits SO2")
        );
        assert_eq!(orders[1]["fills"][0]["label"], "EMA > 1.5 @ FIVE_MINUTE");
    }
}
