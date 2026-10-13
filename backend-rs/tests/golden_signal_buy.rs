//! Golden parity: the signal-processor BUY decision PURE logic vs outputs
//! generated from the authoritative Python implementation
//! (parity/golden/gen_signal_buy.py).
//!
//! Floats are compared bit-exactly (`f64::to_bits`); raised errors assert that
//! Rust raises where Python raised, without pinning the exception type across
//! languages.
//!
//! Documented normalization: Python returns the int `0` as the "no amount"
//! sentinel (`_decide_buy`/`_decide_buy_bot_stopped`), while the Rust port models
//! "no amount" as `None`. The generator stores a falsy amount as `null`, so the
//! test compares `None` with `null` and floats bit-exactly. The amount is only
//! readable when `should_buy` is true, exactly as in the callers.

use serde_json::{Map, Value, json};
use zenith::engine::pyconfig::{PyConfig, PyResult, TypeError, truthy};
use zenith::engine::signal::buy_budget::{
    BudgetAllocationInputs, allocate_budget, deals_for_split, deployed_quote, grace_expanded_budget,
};
use zenith::engine::signal::buy_ceiling::CeilingReservations;
use zenith::engine::signal::buy_decision::{
    NewPositionInputs, apply_quote_amount_override, balance_toctou_hold,
    balance_verification_failed_reason, bot_stopped_dca_reason, buy_budget_exhausted,
    dca_restricted_pair_guard_applies, dca_rounding_tolerance, dca_slippage_guard_applies,
    decide_bot_stopped, decide_new_position, dispatch_route, execution_type_str,
    is_budget_blocker_reason, new_entry_slippage_guard_applies, order_below_minimum_reason,
    restricted_pair_guard_applies,
};
use zenith::engine::signal::buy_preflight::{
    AllowedCategories, BlacklistEntry, CeilingType, admit_or_block, blacklist_category,
    evaluate_blacklist_category, is_stable_pair, resolve_allowed_categories,
    select_blacklist_entry, skip_stable_pairs,
};
use zenith::engine::signal::soft_ceiling::{
    SoftCeilingInputs, calculate_soft_ceiling, get_configured_max_concurrent_deals,
    is_soft_ceiling_enabled, largest_quote_minimum, needs_aggregate_for_ceiling,
    quote_representatives, soft_ceiling_effective_deals, soft_ceiling_max,
};
use zenith::engine::sizing::get_total_multiplier;
use zenith::engine::strategy::types::Position;

fn load() -> Value {
    let path = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../parity/golden/signal_buy.json"
    );
    serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap()
}

fn bits(a: f64, b: f64) -> bool {
    a.to_bits() == b.to_bits()
}

/// Exact structural equality with bit-exact floats (and int/float kind).
fn json_eq(got: &Value, expected: &Value) -> bool {
    match (got, expected) {
        (Value::Number(a), Value::Number(b)) => {
            let a_int = a.is_i64() || a.is_u64();
            let b_int = b.is_i64() || b.is_u64();
            if a_int != b_int {
                return false;
            }
            if a_int {
                return a == b;
            }
            match (a.as_f64(), b.as_f64()) {
                (Some(x), Some(y)) => bits(x, y),
                _ => false,
            }
        }
        (Value::Object(a), Value::Object(b)) => {
            a.len() == b.len()
                && a.iter()
                    .all(|(k, v)| b.get(k).is_some_and(|w| json_eq(v, w)))
        }
        (Value::Array(a), Value::Array(b)) => {
            a.len() == b.len() && a.iter().zip(b).all(|(x, y)| json_eq(x, y))
        }
        _ => got == expected,
    }
}

fn report(name: &str, failures: Vec<String>) {
    assert!(
        failures.is_empty(),
        "{name}: {} mismatches:\n{}",
        failures.len(),
        failures[..failures.len().min(15)].join("\n")
    );
}

fn cases<'a>(golden: &'a Value, name: &str) -> &'a Vec<Value> {
    golden[name].as_array().unwrap()
}

fn map_of(v: &Value) -> Map<String, Value> {
    v.as_object().cloned().unwrap_or_default()
}

fn as_opt_str(v: &Value) -> Option<String> {
    v.as_str().map(str::to_string)
}

// =========================================================================
// stable pairs
// =========================================================================

#[test]
fn stable_pair_matches_python() {
    let golden = load();
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "stable_pair").iter().enumerate() {
        if case["kind"] == "is_stable" {
            let got = is_stable_pair(case["product_id"].as_str().unwrap());
            if got != case["expected"].as_bool().unwrap() {
                failures.push(format!("#{i} {}: got {got}", case["product_id"]));
            }
        } else {
            let cfg = case["config"].as_object();
            let got = skip_stable_pairs(cfg);
            if got != case["expected"].as_bool().unwrap() {
                failures.push(format!("#{i} skip_stable {}: got {got}", case["config"]));
            }
        }
    }
    report("stable_pair", failures);
}

// =========================================================================
// ceiling admission
// =========================================================================

#[test]
fn ceiling_reason_matches_python() {
    let golden = load();
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "ceiling_reason").iter().enumerate() {
        let t = if case["soft_ceiling"].as_bool().unwrap() {
            CeilingType::SoftCeiling
        } else {
            CeilingType::MaxConcurrentDeals
        };
        let max_deals = case["max_deals"].clone();
        let got = admit_or_block(
            case["open"].as_i64().unwrap(),
            case["in_flight"].as_i64().unwrap(),
            &max_deals,
            t,
        );
        let want = &case["expected"];
        let ok = match (&got, want.get("error")) {
            (Err(_), Some(_)) => true,
            (Ok(a), None) => {
                a.projected_open == want["projected_open"].as_i64().unwrap()
                    && a.blocked == want["blocked"].as_bool().unwrap()
                    && a.reason == want["reason"].as_str().unwrap()
            }
            _ => false,
        };
        if !ok {
            failures.push(format!("#{i} {case}: got {got:?} want {want}"));
        }
    }
    report("ceiling_reason", failures);
}

#[test]
fn soft_ceiling_deals_matches_python() {
    let golden = load();
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "soft_ceiling_deals").iter().enumerate() {
        let got = soft_ceiling_effective_deals(&case["value"]);
        let want = &case["expected"];
        let ok = match (&got, want.get("error")) {
            (Err(_), Some(_)) => true,
            (Ok(v), None) => bits(*v, want["deals"].as_f64().unwrap()),
            _ => false,
        };
        if !ok {
            failures.push(format!("#{i} {case}: got {got:?} want {want}"));
        }
    }
    report("soft_ceiling_deals", failures);
}

// =========================================================================
// blacklist
// =========================================================================

#[test]
fn blacklist_matches_python() {
    let golden = load();
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "blacklist").iter().enumerate() {
        let entries: Vec<BlacklistEntry> = case["entries"]
            .as_array()
            .unwrap()
            .iter()
            .map(|e| BlacklistEntry {
                user_id: e["user_id"].as_i64(),
                reason: e["reason"].as_str().map(str::to_string),
            })
            .collect();
        let selected = select_blacklist_entry(&entries);
        let want = &case["expected"];
        let sel_ok = match (
            selected,
            &want["selected_user_id"],
            &want["selected_reason"],
        ) {
            (None, Value::Null, Value::Null) => true,
            (Some(e), uid, reason) => {
                e.user_id == uid.as_i64() && e.reason.as_deref() == reason.as_str()
            }
            _ => false,
        };
        let cats = resolve_allowed_categories(case["config"].as_object());
        // No entry at all is the Python early return `(True, "", "")`; a
        // selected entry (even a null reason) is classified.
        let got = match selected {
            None => Ok((true, String::new(), String::new())),
            Some(e) => evaluate_blacklist_category(
                case["base_symbol"].as_str().unwrap(),
                e.reason.as_deref(),
                &cats,
            ),
        };
        let ok = match got {
            Ok((allowed, category, reason)) => {
                sel_ok
                    && allowed == want["allowed"].as_bool().unwrap()
                    && category == want["category"].as_str().unwrap()
                    && reason == want["block_reason"].as_str().unwrap()
            }
            Err(e) => {
                failures.push(format!("#{i}: unexpected error {e:?}"));
                false
            }
        };
        if !ok && sel_ok {
            failures.push(format!("#{i} {case}: got a mismatch"));
        } else if !sel_ok {
            failures.push(format!("#{i} {case}: selection mismatch"));
        }
    }
    report("blacklist", failures);
    // classification helper spot-checks
    assert_eq!(blacklist_category("[APPROVED] x"), "APPROVED");
    assert_eq!(blacklist_category("untagged"), "BLACKLISTED");
}

// =========================================================================
// soft ceiling
// =========================================================================

#[test]
fn soft_ceiling_enabled_matches_python() {
    let golden = load();
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "soft_ceiling_enabled").iter().enumerate() {
        let column = &case["column"];
        let column = if column.is_null() { None } else { Some(column) };
        let got = is_soft_ceiling_enabled(column, case["config"].as_object());
        if got != case["expected"].as_bool().unwrap() {
            failures.push(format!("#{i} {case}: got {got}"));
        }
    }
    report("soft_ceiling_enabled", failures);
}

#[test]
fn configured_max_matches_python() {
    let golden = load();
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "configured_max").iter().enumerate() {
        let got = get_configured_max_concurrent_deals(&map_of(&case["config"]));
        match (&got, case.get("error").is_some()) {
            (Ok(v), false) => {
                if *v != case["expected"].as_i64().unwrap() {
                    failures.push(format!("#{i} {case}: got {v}"));
                }
            }
            (Err(_), true) => {}
            _ => failures.push(format!("#{i} {case}: got {got:?}")),
        }
    }
    report("configured_max", failures);
}

#[test]
fn largest_quote_minimum_matches_python() {
    let golden = load();
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "largest_quote_minimum").iter().enumerate() {
        let products: Vec<String> = case["product_ids"]
            .as_array()
            .unwrap()
            .iter()
            .map(|v| v.as_str().unwrap().to_string())
            .collect();
        let reps = quote_representatives(&products);
        let want_reps: Vec<(String, String)> = case["expected"]["representatives"]
            .as_array()
            .unwrap()
            .iter()
            .map(|p| {
                (
                    p[0].as_str().unwrap().to_string(),
                    p[1].as_str().unwrap().to_string(),
                )
            })
            .collect();
        let minimums = case["minimums"].as_object().unwrap();
        let got = largest_quote_minimum(&reps, |pid| match minimums.get(pid) {
            // `min_info.get("quote_min_size", 0.0001)`
            None => Ok(0.0001),
            Some(Value::Null) => Err(TypeError("float(None)".into())),
            Some(v) => zenith::engine::pyconfig::py_float(v),
        });
        let want = case["expected"]["largest"].as_f64().unwrap();
        if reps != want_reps {
            failures.push(format!("#{i} reps: got {reps:?} want {want_reps:?}"));
        }
        if !bits(got, want) {
            failures.push(format!("#{i} largest: got {got} want {want}"));
        }
    }
    report("largest_quote_minimum", failures);
}

#[test]
fn soft_ceiling_max_matches_python() {
    let golden = load();
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "soft_ceiling_max").iter().enumerate() {
        let got = soft_ceiling_max(
            case["total_budget"].as_f64().unwrap(),
            case["required_per_deal"].as_f64().unwrap(),
            case["user_max"].as_i64().unwrap(),
        );
        if got != case["expected"].as_i64().unwrap() {
            failures.push(format!("#{i} {case}: got {got}"));
        }
    }
    report("soft_ceiling_max", failures);
}

#[test]
fn calculate_soft_ceiling_matches_python() {
    let golden = load();
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "calculate_soft_ceiling").iter().enumerate() {
        let config = map_of(&case["config"]);
        let dynamic: PyResult<Option<i64>> = match &case["dynamic"] {
            Value::String(s) if s == "keep" => Ok(None),
            Value::Array(a) => match a[0].as_str().unwrap() {
                "err" => Err(TypeError("dynamic boom".into())),
                _ => Ok(a[1].as_i64()),
            },
            _ => unreachable!(),
        };
        let inputs = SoftCeilingInputs {
            enabled: case["enabled"].as_bool().unwrap(),
            config: &config,
            total_budget: case["total_budget"].as_f64().unwrap(),
            max_min_quote: case["max_min_quote"].as_f64().unwrap(),
            dynamic,
        };
        let got = calculate_soft_ceiling(&inputs, || get_total_multiplier(&PyConfig(&config)));
        match got {
            Ok(v) => {
                if !json_eq(&v, &case["expected"]) {
                    failures.push(format!(
                        "#{i} {}: got {v} want {}",
                        case["note"], case["expected"]
                    ));
                }
            }
            Err(e) => failures.push(format!("#{i} {}: unexpected error {e:?}", case["note"])),
        }
    }
    report("calculate_soft_ceiling", failures);
}

// =========================================================================
// budget
// =========================================================================

#[test]
fn needs_aggregate_for_ceiling_matches_python() {
    let golden = load();
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "needs_aggregate").iter().enumerate() {
        let got = needs_aggregate_for_ceiling(
            case["budget_percentage"].as_f64().unwrap(),
            case["soft_ceiling_enabled"].as_bool().unwrap(),
        );
        if got != case["expected"].as_bool().unwrap() {
            failures.push(format!("#{i} {case}: got {got}"));
        }
    }
    report("needs_aggregate", failures);
}

fn position_of(v: &Value) -> Position {
    Position::from_json(v).unwrap()
}

#[test]
fn deployed_quote_matches_python() {
    let golden = load();
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "deployed_quote").iter().enumerate() {
        let got = deployed_quote(
            case["direction"].as_str(),
            case["total_quote_spent"].as_f64(),
            case["short_total_sold_quote"].as_f64(),
        );
        if !bits(got, case["expected"].as_f64().unwrap()) {
            failures.push(format!("#{i} {case}: got {got}"));
        }
    }
    report("deployed_quote", failures);
}

#[test]
fn deals_for_split_matches_python() {
    let golden = load();
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "deals_for_split").iter().enumerate() {
        let got = deals_for_split(
            &map_of(&case["config"]),
            case["effective_max_deals"].as_i64(),
        );
        match (&got, case.get("error").is_some()) {
            (Ok(v), false) => {
                if !bits(*v, case["expected"].as_f64().unwrap()) {
                    failures.push(format!("#{i} {case}: got {v}"));
                }
            }
            (Err(_), true) => {}
            _ => failures.push(format!("#{i} {case}: got {got:?}")),
        }
    }
    report("deals_for_split", failures);
}

#[test]
fn budget_matches_python() {
    let golden = load();
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "budget").iter().enumerate() {
        if case["kind"] == "grace" {
            let got = grace_expanded_budget(
                &map_of(&case["config"]),
                case["deployed_safety_orders"].as_i64().unwrap(),
                case["base_order_size"].as_f64().unwrap(),
                case["aggregate_value"].as_f64().unwrap(),
            );
            match got {
                Ok(v) => {
                    if !bits(v, case["expected"].as_f64().unwrap()) {
                        failures.push(format!("#{i} grace: got {v} want {}", case["expected"]));
                    }
                }
                Err(e) => failures.push(format!("#{i} grace: unexpected error {e:?}")),
            }
            continue;
        }
        let position = if case["position"].is_null() {
            None
        } else {
            Some(position_of(&case["position"]))
        };
        let snapshot = position.as_ref().and_then(|_| {
            case["position"]["strategy_config_snapshot"]
                .as_object()
                .cloned()
        });
        let inputs = BudgetAllocationInputs {
            reserved_balance: case["reserved_balance"].as_f64().unwrap(),
            split_budget_across_pairs: case["split"].as_bool().unwrap(),
            deals_for_split: case["deals_for_split"].as_f64().unwrap(),
            position: position.as_ref(),
            total_in_positions: case["total_in_positions"].as_f64().unwrap(),
            product_id: case["product_id"].as_str().unwrap(),
            quote_currency: case["quote_currency"].as_str().unwrap(),
            strategy_config_snapshot: snapshot.as_ref(),
            aggregate_value: case["aggregate_value"].as_f64().unwrap(),
        };
        let want = &case["expected"];
        let got = match allocate_budget(&inputs) {
            Ok(v) => v,
            Err(e) => {
                if want.get("error").is_some() {
                    continue; // Python raised too
                }
                failures.push(format!("#{i} {}: unexpected error {e:?}", case["name"]));
                continue;
            }
        };
        if want.get("error").is_some() {
            failures.push(format!("#{i} {}: expected an error, got Ok", case["name"]));
            continue;
        }
        if !bits(got.quote_balance, want["quote_balance"].as_f64().unwrap()) {
            failures.push(format!(
                "#{i} {}: balance got {} want {}",
                case["name"], got.quote_balance, want["quote_balance"]
            ));
        }
        if got.budget_note.as_deref() != want["budget_note"].as_str() {
            failures.push(format!(
                "#{i} {}: note got {:?} want {:?}",
                case["name"], got.budget_note, want["budget_note"]
            ));
        }
        let want_expanded = want["expanded_max_quote_allowed"].as_f64();
        let expanded_ok = match (&got.expanded_max_quote_allowed, &want_expanded) {
            (None, None) => true,
            (Some(a), Some(b)) => bits(*a, *b),
            _ => false,
        };
        if !expanded_ok {
            failures.push(format!(
                "#{i} {}: expanded got {:?} want {want_expanded:?}",
                case["name"], got.expanded_max_quote_allowed
            ));
        }
    }
    report("budget", failures);
}

// =========================================================================
// ceiling reservations
// =========================================================================

#[test]
fn reservation_matches_python() {
    let golden = load();
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "reservation").iter().enumerate() {
        let mut r = CeilingReservations::new();
        let mut held: Vec<zenith::engine::signal::buy_ceiling::CeilingReservation> = Vec::new();
        for op in case["ops"].as_array().unwrap() {
            let kind = op[0].as_str().unwrap();
            if kind == "claim" {
                held.push(r.claim(op[1].as_i64().unwrap()));
            } else {
                let idx = op[1].as_i64().unwrap() as usize;
                r.release(&mut held[idx]);
            }
        }
        let want = &case["expected"];
        let want_in_flight = want["in_flight"].as_object().unwrap();
        let mut got_in_flight: Vec<(String, i64)> = Vec::new();
        for id in 0..=3i64 {
            let n = r.get(id);
            if n != 0 {
                got_in_flight.push((id.to_string(), n));
            }
        }
        let mut want_list: Vec<(String, i64)> = want_in_flight
            .iter()
            .map(|(k, v)| (k.clone(), v.as_i64().unwrap()))
            .collect();
        want_list.sort_by_key(|(k, _)| k.parse::<i64>().unwrap());
        if got_in_flight != want_list {
            failures.push(format!(
                "#{i} {case}: in_flight got {got_in_flight:?} want {want_list:?}"
            ));
        }
        let released: Vec<bool> = held.iter().map(|h| h.released).collect();
        let want_released: Vec<bool> = want["released"]
            .as_array()
            .unwrap()
            .iter()
            .map(|v| v.as_bool().unwrap())
            .collect();
        if released != want_released {
            failures.push(format!(
                "#{i} {case}: released got {released:?} want {want_released:?}"
            ));
        }
    }
    report("reservation", failures);
}

// =========================================================================
// small helpers
// =========================================================================

#[test]
fn buy_helpers_match_python() {
    let golden = load();
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "buy_helpers").iter().enumerate() {
        let kind = case["kind"].as_str().unwrap();
        let ok = match kind {
            "dca_rounding_tolerance" => bits(
                dca_rounding_tolerance(
                    case["base_increment"].as_f64().unwrap(),
                    case["current_price"].as_f64().unwrap(),
                    case["quote_increment"].as_f64().unwrap(),
                ),
                case["expected"].as_f64().unwrap(),
            ),
            "quote_override" => {
                let sd = if case["raw"].is_null() {
                    None
                } else {
                    Some(json!({"_quote_amount_override": case["raw"].clone()}))
                };
                let got = apply_quote_amount_override(
                    sd.as_ref().and_then(Value::as_object),
                    case["quote_amount"].as_f64(),
                    case["quote_balance"].as_f64(),
                );
                match (got, case["expected"].as_f64()) {
                    (None, None) => true,
                    (Some(a), Some(b)) => bits(a, b),
                    _ => false,
                }
            }
            "budget_blocker" => {
                is_budget_blocker_reason(case["reason"].as_str())
                    == case["expected"].as_bool().unwrap()
            }
            "bot_stopped_dca" => {
                let result = (
                    case["strategy_should_buy"].as_bool().unwrap(),
                    case["expected"][1].as_f64(),
                    case["strategy_reason"].as_str().unwrap().to_string(),
                );
                match decide_bot_stopped(true, Ok(result)) {
                    Ok((should, amount, reason)) => {
                        should == case["expected"][0].as_bool().unwrap()
                            && amount.map(f64::to_bits)
                                == case["expected"][1].as_f64().map(f64::to_bits)
                            && reason == case["expected"][2].as_str().unwrap()
                    }
                    Err(_) => false,
                }
            }
            "order_below_minimum" => {
                order_below_minimum_reason(case["validation_error"].as_str().unwrap())
                    == case["expected"].as_str().unwrap()
            }
            "toctou" => {
                let got = balance_toctou_hold(
                    case["quote_currency"].as_str().unwrap(),
                    case["fresh"].as_f64().unwrap(),
                    case["quote_amount"].as_f64().unwrap(),
                );
                got.as_deref() == case["expected"].as_str()
            }
            "toctou_verify_failed" => {
                balance_verification_failed_reason(
                    case["quote_currency"].as_str().unwrap(),
                    case["error"].as_str().unwrap(),
                ) == case["expected"].as_str().unwrap()
            }
            "dispatch_route" => {
                let got = match dispatch_route(
                    case["market_type"].as_str().unwrap(),
                    case["is_short"].as_bool().unwrap(),
                ) {
                    zenith::engine::signal::buy_decision::DispatchRoute::Perps => "perps",
                    zenith::engine::signal::buy_decision::DispatchRoute::Short => "short",
                    zenith::engine::signal::buy_decision::DispatchRoute::Long => "long",
                };
                got == case["expected"].as_str().unwrap()
            }
            "new_entry_slippage_guard" => {
                new_entry_slippage_guard_applies(case["config"].as_object())
                    == case["expected"].as_bool().unwrap()
            }
            "restricted_pair_guard" => {
                restricted_pair_guard_applies(
                    case["is_new_position"].as_bool().unwrap(),
                    case["is_short"].as_bool().unwrap(),
                    case["market_type"].as_str().unwrap(),
                    case["config"].as_object(),
                ) == case["expected"].as_bool().unwrap()
            }
            "dca_restricted_pair_guard" => {
                dca_restricted_pair_guard_applies(
                    case["is_new_position"].as_bool().unwrap(),
                    case["market_type"].as_str().unwrap(),
                    case["config"].as_object(),
                ) == case["expected"].as_bool().unwrap()
            }
            "dca_slippage_guard" => {
                dca_slippage_guard_applies(
                    case["is_new_position"].as_bool().unwrap(),
                    case["config"].as_object(),
                ) == case["expected"].as_bool().unwrap()
            }
            "buy_budget_exhausted" => {
                buy_budget_exhausted(case["remaining"].as_f64())
                    == case["expected"].as_bool().unwrap()
            }
            other => {
                failures.push(format!("#{i}: unknown kind {other}"));
                false
            }
        };
        if !ok {
            failures.push(format!("#{i} {kind} {case}: mismatch"));
        }
    }
    report("buy_helpers", failures);
    // reason helpers not carried as fixture rows
    assert_eq!(bot_stopped_dca_reason("x"), "Bot stopped, DCA check: x");
    assert_eq!(
        execution_type_str(None, "initial").as_deref(),
        Some("market")
    );
    assert!(truthy(&json!(true)));
}

// =========================================================================
// composed decision
// =========================================================================

#[test]
fn decide_buy_matches_python() {
    let golden = load();
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "decide_buy").iter().enumerate() {
        let bot_id = case["bot_id"].as_i64().unwrap();
        let mut reservations = CeilingReservations::new();
        for _ in 0..case["pre_in_flight"].as_i64().unwrap() {
            reservations.claim(bot_id);
        }
        let strategy = &case["strategy"];
        let strategy_result: PyResult<(bool, Option<f64>, String)> =
            if case["strategy_error"].as_bool().unwrap() {
                Err(TypeError("boom".into()))
            } else {
                Ok((
                    strategy["should_buy"].as_bool().unwrap(),
                    strategy["quote_amount"].as_f64(),
                    strategy["reason"].as_str().unwrap().to_string(),
                ))
            };
        let spec_validation = case["spec_validation"]
            .as_array()
            .map(|a| (a[0].as_bool().unwrap(), a[1].as_str().unwrap().to_string()));
        let inputs = NewPositionInputs {
            bot_id,
            product_id: case["product_id"].as_str().unwrap(),
            bot_strategy_config: case["bot_strategy_config"].as_object(),
            strategy_config: case["strategy_config"].as_object().unwrap(),
            open_positions_count: case["open_positions_count"].as_i64().unwrap(),
            max_deals: &case["max_deals"],
            soft_ceiling_enabled: case["soft_ceiling_enabled"].as_bool().unwrap(),
            cooldown_remaining: case["cooldown_remaining"].as_f64(),
            spec_validation,
            blacklist: Ok((
                case["blacklist"][0].as_bool().unwrap(),
                as_opt_str(&case["blacklist"][1]).unwrap_or_default(),
            )),
            collapse_block: as_opt_str(&case["collapse_block"]),
            strategy_result,
            signal_data: map_of(&case["signal_data"]),
            quote_balance: Some(case["quote_balance"].as_f64().unwrap()),
        };
        let got = decide_new_position(&mut reservations, &inputs);
        let want = &case["expected"];
        let want_error = want["error"].as_str();
        match (got, want_error) {
            (Err(_), Some(_)) => {}
            (Ok(d), None) => {
                let amount_ok = match (d.quote_amount, want["quote_amount"].as_f64()) {
                    (None, None) => true,
                    (Some(a), Some(b)) => bits(a, b),
                    _ => false,
                };
                let in_flight = reservations.get(bot_id);
                if d.should_buy != want["should_buy"].as_bool().unwrap()
                    || !amount_ok
                    || d.buy_reason != want["reason"].as_str().unwrap()
                    || in_flight != want["in_flight_after"].as_i64().unwrap()
                {
                    failures.push(format!(
                        "#{i} {}: got ({},{:?},{:?}) in_flight={in_flight} want {want}",
                        case["name"], d.should_buy, d.quote_amount, d.buy_reason
                    ));
                }
            }
            (got, err) => failures.push(format!(
                "#{i} {}: got {got:?} want error {err:?}",
                case["name"]
            )),
        }
    }
    report("decide_buy", failures);
}

#[test]
fn allowed_categories_default_and_string() {
    let empty = Map::new();
    assert_eq!(
        resolve_allowed_categories(Some(&empty)),
        AllowedCategories::Default
    );
    let s: Map<String, Value> =
        serde_json::from_str(r#"{"allowed_categories":"APPROVED,MEME"}"#).unwrap();
    let cats = resolve_allowed_categories(Some(&s));
    assert!(cats.contains("MEME").unwrap());
    assert!(!cats.contains("BLACKLISTED").unwrap());
}
