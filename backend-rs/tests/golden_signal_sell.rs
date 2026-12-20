//! Golden parity: the signal-processor SELL decision PURE logic vs outputs
//! generated from the authoritative Python implementation
//! (parity/golden/gen_signal_sell.py).
//!
//! Floats are compared bit-exactly (`f64::to_bits`) and raised errors assert
//! that Rust raises where Python raised, without pinning the exception type
//! across languages.
//!
//! Documented divergence: the Python mark-profit gate wraps its body in
//! `try/except` and returns the *exception text* in the block reason
//! (`"Mark price profit verification failed: ..."`). The text is language
//! specific (CPython's `'NoneType' object has no attribute 'get'`), so for those
//! cases this test pins the fail-closed outcome (blocked) and the shared prefix
//! only, exactly as the strategy golden pins "Rust raises where Python raised"
//! without pinning the message.

use serde_json::{Map, Value, json};
use zenith::engine::book_depth::{chunk_fixed_floor, chunk_no_chunk_message, max_sellable_chunk};
use zenith::engine::pyconfig::{PyResult, TypeError};
use zenith::engine::signal::collapse_gate::{collapse_product_base, safe_new_deal_block};
use zenith::engine::signal::market_context::{
    MarketCandle, MarketContextCache, build_market_context, prepare_market_context_with_previous,
};
use zenith::engine::signal::post_admission_checks::{
    ProductMinimums, apply_sellable_floor, enforce_sellable_floor, min_sellable_quote,
    run_post_admission_checks,
};
use zenith::engine::signal::sell_decision::{
    SellGateInputs, SellInputs, check_sell_gates, classify_protective_exit, decide_sell,
    decide_sell_with_market_context, force_webhook, invalid_timeframes, is_protective_exit,
    mid_price, resolve_execution_type, resolve_sell_decision,
    resolve_sell_decision_with_market_context, verify_mark_profit_allows_sell,
};
use zenith::engine::strategy::types::{DecisionConfig, Position};

fn load() -> Value {
    let path = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../parity/golden/signal_sell.json"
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

fn obj(v: &Value) -> &Map<String, Value> {
    v.as_object().unwrap()
}

fn map_of(v: &Value) -> Map<String, Value> {
    v.as_object().cloned().unwrap_or_default()
}

fn cfg_of(v: &Value) -> DecisionConfig {
    DecisionConfig::from_config(obj(v)).unwrap()
}

/// The fixture stores order-sensitive dict inputs as arrays of `[key, value]`
/// pairs so Python's insertion order survives `sort_keys`.
fn pairs(v: &Value) -> Option<Vec<(String, Value)>> {
    v.as_array().map(|a| {
        a.iter()
            .map(|p| (p[0].as_str().unwrap().to_string(), p[1].clone()))
            .collect()
    })
}

fn candles(v: &Value) -> Vec<MarketCandle> {
    v.as_array()
        .unwrap()
        .iter()
        .map(|c| MarketCandle::from_json(c).unwrap())
        .collect()
}

fn frames(v: &Value) -> Option<Vec<(String, Vec<MarketCandle>)>> {
    v.as_array().map(|a| {
        a.iter()
            .map(|p| (p[0].as_str().unwrap().to_string(), candles(&p[1])))
            .collect()
    })
}

fn position(v: &Value) -> Position {
    Position::from_json(v).unwrap()
}

/// The strategy's post-call snapshot of the mutable position fields.
fn snapshot(p: &Position) -> Value {
    json!({
        "highest_price_since_entry": p.highest_price_since_entry,
        "trailing_stop_loss_price": p.trailing_stop_loss_price,
        "trailing_tp_active": p.trailing_tp_active,
        "highest_price_since_tp": p.highest_price_since_tp,
        "tp_condition_armed": p.tp_condition_armed,
    })
}

fn as_opt_str(v: &Value) -> Option<String> {
    v.as_str().map(str::to_string)
}

// =========================================================================

#[test]
fn resolve_execution_type_matches_python() {
    let golden = load();
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "execution_type").iter().enumerate() {
        let override_ = case["execution_override"].clone();
        let config = case["config"].as_object().cloned();
        let leg = case["leg"].as_str().unwrap();
        let got = resolve_execution_type(
            if override_.is_null() {
                None
            } else {
                Some(&override_)
            },
            config.as_ref(),
            leg,
        );
        if got != case["expected"] {
            failures.push(format!("#{i} {leg}: got {got:?} want {}", case["expected"]));
        }
    }
    report("execution_type", failures);
}

#[test]
fn mid_price_matches_python() {
    let golden = load();
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "mid_price").iter().enumerate() {
        let ticker = case["ticker"].as_object().cloned();
        let got = mid_price(ticker.as_ref());
        match (&got, case.get("error").is_some()) {
            (Err(_), true) => {}
            (Ok(v), false) => {
                let want = &case["expected"];
                let want = if want.is_null() { None } else { want.as_f64() };
                let ok = match (v, want) {
                    (None, None) => true,
                    (Some(a), Some(b)) => bits(*a, b),
                    _ => false,
                };
                if !ok {
                    failures.push(format!("#{i}: got {v:?} want {want:?}"));
                }
            }
            _ => failures.push(format!("#{i}: {got:?} vs error={:?}", case.get("error"))),
        }
    }
    report("mid_price", failures);
}

#[test]
fn is_protective_exit_matches_python() {
    let golden = load();
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "is_protective_exit").iter().enumerate() {
        let sd = case["signal_data"].as_object();
        let got = is_protective_exit(case["sell_reason"].as_str().unwrap(), sd);
        if got != case["expected"].as_bool().unwrap() {
            failures.push(format!(
                "#{i} reason={:?} sd={} got {got}",
                case["sell_reason"], case["signal_data"]
            ));
        }
    }
    report("is_protective_exit", failures);
}

#[test]
fn classify_protective_exit_matches_python() {
    let golden = load();
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "classify_protective_exit")
        .iter()
        .enumerate()
    {
        let mut sd = map_of(&case["signal_data"]);
        let got = classify_protective_exit(
            case["sell_reason"].as_str().unwrap(),
            &mut sd,
            case["force_webhook"].as_bool().unwrap(),
        );
        let want = &case["expected"];
        if got != want["is_protective"].as_bool().unwrap()
            || !json_eq(&Value::Object(sd.clone()), &want["signal_data"])
        {
            failures.push(format!(
                "#{i} reason={:?} force={} got({got},{sd:?}) want {want}",
                case["sell_reason"], case["force_webhook"]
            ));
        }
    }
    report("classify_protective_exit", failures);
}

#[test]
fn resolve_sell_decision_matches_python() {
    let golden = load();
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "resolve_sell_decision").iter().enumerate() {
        let mut sd = map_of(&case["signal_data"]);
        let result = (
            case["strategy_result"][0].as_bool().unwrap(),
            case["strategy_result"][1].as_str().unwrap().to_string(),
        );
        let (should, reason, force) = resolve_sell_decision(&mut sd, result);
        let want = &case["expected"];
        let ok = should == want[0].as_bool().unwrap()
            && reason == want[1].as_str().unwrap()
            && force == want[2].as_bool().unwrap()
            && json_eq(&Value::Object(sd.clone()), &case["signal_data_after"]);
        if !ok {
            failures.push(format!(
                "#{i}: got ({should},{reason:?},{force}) sd={sd:?} want {want}"
            ));
        }
    }
    report("resolve_sell_decision", failures);
}

/// The Python version returns the exception text in the reason; assert the
/// fail-closed outcome and the shared prefix for those cases.
const VERIFY_FAILED: &str = "Mark price profit verification failed:";

#[test]
fn mark_profit_gate_matches_python() {
    let golden = load();
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "mark_profit_gate").iter().enumerate() {
        let config = map_of(&case["config"]);
        let pos = position(&case["position"]);
        let exec_type = resolve_execution_type(
            case["position"]
                .get("execution_override")
                .filter(|v| !v.is_null()),
            Some(&config),
            "take_profit_order_type",
        );
        let ticker = case["ticker"].as_object();
        let (allowed, reason) = verify_mark_profit_allows_sell(
            &exec_type,
            &pos,
            &config,
            ticker,
            case["current_price"].as_f64().unwrap(),
        );
        let want = &case["expected"];
        let want_allowed = want[0].as_bool().unwrap();
        let want_reason = want[1].as_str().unwrap();
        let ok = if want_reason.starts_with(VERIFY_FAILED) {
            allowed == want_allowed && reason.starts_with(VERIFY_FAILED)
        } else {
            allowed == want_allowed && reason == want_reason
        };
        if !ok {
            failures.push(format!(
                "#{i} cfg={} ticker={}: got ({allowed},{reason:?}) want {want}",
                case["config"], case["ticker"]
            ));
        }
    }
    report("mark_profit_gate", failures);
}

#[test]
fn check_sell_gates_matches_python() {
    let golden = load();
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "check_sell_gates").iter().enumerate() {
        let config = map_of(&case["config"]);
        let pos = position(&case["position"]);
        let is_protective = case["is_protective"].as_bool().unwrap();
        let ticker = case["ticker"].as_object();
        let current_price = case["current_price"].as_f64().unwrap();
        let exec_type = resolve_execution_type(
            case["position"]
                .get("execution_override")
                .filter(|v| !v.is_null()),
            Some(&config),
            "take_profit_order_type",
        );
        let (allowed, mark_reason) = if is_protective {
            (true, String::new())
        } else {
            verify_mark_profit_allows_sell(&exec_type, &pos, &config, ticker, current_price)
        };
        let slip_reason = as_opt_str(&case["slippage_reason"]);
        let slippage_guard = config
            .get("slippage_guard")
            .is_some_and(zenith::engine::pyconfig::truthy);
        let slippage_proceed = case["slippage_proceed"].as_bool().unwrap();
        // Chunked-exit caller precompute (same pattern as slippage): only the
        // depth-blocked non-protective MARKET+guard path reaches
        // `plan_chunked_exit` in Python. Deterministic thin-book inputs mirror
        // `gen_signal_sell.THIN_BOOK_BIDS`; `min_base` is the BTC-USD default
        // (`order_validation.DEFAULT_MINIMUMS["USD"]["base_min_size"]`).
        let depth_blocked = !is_protective
            && exec_type.as_str() == Some("market")
            && slippage_guard
            && !slippage_proceed
            && slip_reason
                .as_deref()
                .unwrap_or("None")
                .starts_with("Insufficient book depth");
        let (chunk_override, chunk_hold) = if depth_blocked {
            let thin_bids = [serde_json::json!({"price": "103.60", "size": "0.5"})];
            let total = pos.total_base_acquired.unwrap_or(0.0);
            let floor = chunk_fixed_floor(103.6, &config).unwrap();
            let (chunk, _) = max_sellable_chunk(&thin_bids, total, floor, 1e-8).unwrap();
            if chunk > 0.0 {
                (Some(chunk), None)
            } else {
                (None, Some(chunk_no_chunk_message(1e-8, floor)))
            }
        } else {
            (None, None)
        };
        let chunk_hold_ref = chunk_hold.as_deref();
        let inputs = SellGateInputs {
            is_protective,
            mark_profit_allowed: allowed,
            mark_profit_reason: &mark_reason,
            execution_type: &exec_type,
            slippage_guard,
            slippage_proceed,
            slippage_reason: slip_reason.as_deref(),
            closing_via_limit: case["position"]["closing_via_limit"]
                .as_bool()
                .unwrap_or(false),
            chunk_override,
            chunk_hold_reason: chunk_hold_ref,
        };
        let got = check_sell_gates(&inputs);
        let want = as_opt_str(&case["expected"]);
        if got != want {
            failures.push(format!("#{i}: got {got:?} want {want:?}"));
        }
    }
    report("check_sell_gates", failures);
}

#[test]
fn decide_sell_matches_python() {
    let golden = load();
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "decide_sell").iter().enumerate() {
        let cfg = cfg_of(&case["config"]);
        let config = case["position"]["strategy_config_snapshot"]
            .as_object()
            .cloned()
            .unwrap_or_default();
        let override_ = case["position"].get("execution_override").cloned();
        let override_ref = if override_.as_ref().is_none_or(Value::is_null) {
            None
        } else {
            override_.as_ref()
        };
        let ticker = case["ticker"].as_object();
        let slip_reason = as_opt_str(&case["slippage_reason"]);
        let mut inputs = SellInputs {
            cfg: &cfg,
            config: &config,
            execution_override: override_ref,
            signal_data: map_of(&case["signal_data"]),
            position: position(&case["position"]),
            current_price: case["current_price"].as_f64().unwrap(),
            now_epoch: case["now_epoch"].as_f64().unwrap(),
            ticker,
            slippage_proceed: case["slippage_proceed"].as_bool().unwrap(),
            slippage_reason: slip_reason.as_deref(),
            closing_via_limit: case["position"]["closing_via_limit"]
                .as_bool()
                .unwrap_or(false),
            // This section always proceeds through slippage, so the chunk
            // path is never taken (Python never reaches `plan_chunked_exit`).
            chunk_override: None,
            chunk_hold_reason: None,
        };
        let got = decide_sell(&mut inputs);
        if case.get("error").is_some() {
            if got.is_ok() {
                failures.push(format!("#{i}: expected an error, got Ok"));
            }
            continue;
        }
        let got = match got {
            Ok(d) => d,
            Err(e) => {
                failures.push(format!("#{i}: unexpected error {e:?}"));
                continue;
            }
        };
        let want = &case["expected"];
        let exit_kind = got
            .signal_data
            .get("exit_kind")
            .and_then(Value::as_str)
            .map(str::to_string);
        let ok = got.should_sell == want["should_sell"].as_bool().unwrap()
            && got.sell_reason == want["sell_reason"].as_str().unwrap()
            && got.force_webhook == want["force_webhook"].as_bool().unwrap()
            && got.is_protective == want["is_protective"].as_bool().unwrap()
            && exit_kind == want["exit_kind"].as_str().map(str::to_string)
            && got.gate_hold == want["gate_hold"].as_str().map(str::to_string)
            && json_eq(
                &Value::Object(got.signal_data.clone()),
                &case["signal_data_after"],
            )
            && json_eq(&snapshot(&got.position), &case["position_after"]);
        if !ok {
            failures.push(format!(
                "#{i} price={} force={}: got ({},{:?},{},{:?},{:?}) want {want}",
                case["current_price"],
                case["force_webhook"],
                got.should_sell,
                got.sell_reason,
                got.force_webhook,
                got.gate_hold,
                got.signal_data
            ));
        }
    }
    report("decide_sell", failures);
}

#[test]
fn build_market_context_matches_python() {
    let golden = load();
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "build_market_context").iter().enumerate() {
        let indicators = pairs(&case["signal_indicators"]);
        let cs = candles(&case["candles"]);
        let cbt = frames(&case["candles_by_timeframe"]);
        let got = build_market_context(
            indicators.as_deref(),
            &cs,
            cbt.as_deref(),
            case["current_price"].as_f64().unwrap(),
        );
        match got {
            Ok(m) => {
                if !json_eq(&Value::Object(m), &case["expected"]) {
                    failures.push(format!("#{i}: got a map mismatch"));
                }
            }
            Err(e) => failures.push(format!("#{i}: error {e:?}")),
        }
    }
    report("build_market_context", failures);
}

#[test]
fn prepare_market_context_matches_python() {
    let golden = load();
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "prepare_market_context").iter().enumerate() {
        let mut cache = MarketContextCache::new();
        for p in case["preload"].as_array().unwrap() {
            let key = p[0].as_str().unwrap().to_string();
            // preload values are untyped snapshots; store as-is
            cache.insert_raw(key, map_of(&p[1]));
        }
        let indicators = pairs(&case["signal_indicators"]);
        let cs = candles(&case["candles"]);
        let cbt = frames(&case["candles_by_timeframe"]);
        let got = prepare_market_context_with_previous(
            &mut cache,
            &json!(case["bot_id"]),
            case["product_id"].as_str().unwrap(),
            indicators.as_deref(),
            &cs,
            cbt.as_deref(),
            case["current_price"].as_f64().unwrap(),
        );
        match got {
            Ok(m) => {
                let mut ok = json_eq(&Value::Object(m), &case["expected"]);
                if ok {
                    let want_keys: Vec<&str> = case["cache_after"]
                        .as_array()
                        .unwrap()
                        .iter()
                        .map(|p| p[0].as_str().unwrap())
                        .collect();
                    ok = cache.keys() == want_keys;
                }
                if !ok {
                    failures.push(format!(
                        "#{i}: context/cache mismatch (keys {:?})",
                        cache.keys()
                    ));
                }
            }
            Err(e) => failures.push(format!("#{i}: error {e:?}")),
        }
    }
    report("prepare_market_context", failures);
}

#[test]
fn collapse_gate_matches_python() {
    let golden = load();
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "collapse_gate").iter().enumerate() {
        let outcome = case["outcome"].as_str().unwrap();
        let lookup: PyResult<Option<Value>> = match outcome {
            "ok_dict" => Ok(Some(json!({"block": false, "reason": null}))),
            "ok_none" => Ok(None),
            "ok_true" => Ok(Some(json!(true))),
            _ => Err(TypeError(outcome.to_string())),
        };
        let last = case["last_warn_before"].as_f64();
        let got = safe_new_deal_block(lookup, case["now"].as_f64().unwrap(), last);
        let want = &case["expected"];
        let want_last = want["last_warn_after"].as_f64();
        let result_ok = match (&got.result, &want["result"]) {
            (None, Value::Null) => true,
            (Some(v), w) => json_eq(v, w),
            _ => false,
        };
        let last_ok = match (&got.last_warn, &want_last) {
            (None, None) => true,
            (Some(a), Some(b)) => bits(*a, *b),
            _ => false,
        };
        if !result_ok || !last_ok || got.warn != want["warned"].as_bool().unwrap() {
            failures.push(format!(
                "#{i} {outcome} now={} last={last:?}: got {:?} want {want}",
                case["now"], got
            ));
        }
    }
    report("collapse_gate", failures);
    // the product base split at the IO boundary
    assert_eq!(collapse_product_base("AERO-USDC"), "AERO");
    assert_eq!(collapse_product_base("BTC-USD"), "BTC");
}

#[test]
fn min_sellable_quote_matches_python() {
    let golden = load();
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "min_sellable_quote").iter().enumerate() {
        let args: Vec<f64> = case["args"]
            .as_array()
            .unwrap()
            .iter()
            .map(|v| v.as_f64().unwrap())
            .collect();
        let got = if args.len() == 5 {
            min_sellable_quote(args[0], args[1], args[2], args[3], args[4], 0.012, 0.15)
        } else {
            min_sellable_quote(
                args[0], args[1], args[2], args[3], args[4], args[5], args[6],
            )
        };
        let want = case["expected"].as_f64().unwrap();
        if !bits(got, want) {
            failures.push(format!("#{i} args={args:?}: got {got:?} want {want:?}"));
        }
    }
    report("min_sellable_quote", failures);
}

#[test]
fn apply_sellable_floor_matches_python() {
    let golden = load();
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "apply_sellable_floor").iter().enumerate() {
        let minimums: PyResult<ProductMinimums> = match &case["minimums"] {
            Value::Null => Err(TypeError("minimums unavailable".into())),
            v => ProductMinimums::from_json(v),
        };
        let amount = case["quote_amount"].as_f64();
        let got = apply_sellable_floor(
            amount,
            case["price"].as_f64().unwrap(),
            case["budget_available"].as_f64().unwrap(),
            minimums,
        );
        let want = &case["expected"];
        let want_amount = want[0].as_f64();
        let want_reason = as_opt_str(&want[1]);
        let amount_ok = match (&got.0, &want_amount) {
            (None, None) => true,
            (Some(a), Some(b)) => bits(*a, *b),
            _ => false,
        };
        if !amount_ok || got.1 != want_reason {
            failures.push(format!("#{i} {case}: got {got:?} want {want}"));
        }
    }
    report("apply_sellable_floor", failures);
}

#[test]
fn enforce_sellable_floor_matches_python() {
    let golden = load();
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "enforce_sellable_floor").iter().enumerate() {
        let got = enforce_sellable_floor(
            case["direction"].as_str().unwrap_or("long"),
            case["market_type"].as_str().unwrap_or("spot"),
            case["quote_amount"].as_f64(),
            case["price"].as_f64().unwrap(),
            case["quote_balance"].as_f64().unwrap(),
            ProductMinimums::from_json(&case["minimums"]),
        );
        let want = &case["expected"];
        let want_amount = want["amount"].as_f64();
        let want_hold = as_opt_str(&want["hold"]);
        let amount_ok = match (&got.0, &want_amount) {
            (None, None) => true,
            (Some(a), Some(b)) => bits(*a, *b),
            _ => false,
        };
        if !amount_ok || got.1 != want_hold {
            failures.push(format!("#{i} {case}: got {got:?} want {want}"));
        }
    }
    report("enforce_sellable_floor", failures);
}

#[test]
fn post_admission_matches_python() {
    let golden = load();
    let mut failures = Vec::new();
    for (i, case) in cases(&golden, "post_admission").iter().enumerate() {
        let config = map_of(&case["config"]);
        let bot_cfg = case["bot_strategy_config"].as_object();
        let spec = case["spec_validation"]
            .as_array()
            .map(|a| (a[0].as_bool().unwrap(), a[1].as_str().unwrap().to_string()));
        let got = run_post_admission_checks(
            case["product_id"].as_str().unwrap(),
            &config,
            bot_cfg,
            case["cooldown_remaining"].as_f64(),
            spec,
        );
        match (got, case.get("error")) {
            (Err(_), Some(_)) => {}
            (Ok(reason), None) => {
                let want = &case["expected"];
                let want_blocked = want[0].as_bool().unwrap();
                let want_reason = want[1].as_str().unwrap();
                if (reason.is_some()) != want_blocked
                    || reason.as_deref().unwrap_or("") != want_reason
                {
                    failures.push(format!("#{i} {case}: got {reason:?} want {want}"));
                }
            }
            (got, err) => failures.push(format!("#{i}: got {got:?} err={err:?}")),
        }
    }
    report("post_admission", failures);
}

/// Chunked-exit mutations: the fixture cannot pin chunk math (the override
/// lives in unrecorded `signal_data`), so these committed tests pin it
/// directly against the Python oracles (`chunked_exit.py` + `book_depth_guard`
/// `_fmt_price`). Base case mirrors `gen_signal_sell.THIN_BOOK_BIDS` (0.5 base
/// at the 103.6 best bid, 1.0 total, 0.5%-default floor 103.082, min 1e-8):
/// chunk 0.5 proceeds; floor +1 tick (103.61) or a stranding `min_base` (0.6)
/// pauses with the byte-exact hold message.
#[test]
fn chunked_exit_mutations_like_python() {
    use zenith::engine::book_depth::{
        CHUNKED_NO_BIDS, chunk_fixed_floor, chunk_no_chunk_message, chunk_success_message,
    };
    use zenith::engine::signal::sell_decision::MARKET;

    assert_eq!(MARKET, "market");
    assert_eq!(CHUNKED_NO_BIDS, "Chunked exit paused: no bids");

    let thin_bids = [json!({"price": "103.60", "size": "0.5"})];
    let config: Map<String, Value> =
        serde_json::from_value(json!({"take_profit_order_type": "market", "slippage_guard": true}))
            .unwrap();

    // Fixed floor oracle: 103.6 * (1 - 0.5/100) = 103.082 (same IEEE double op
    // as Python's `sell_floor` fixed branch).
    let floor = chunk_fixed_floor(103.6, &config).unwrap();
    assert!(bits(floor, 103.6 * (1.0 - 0.5 / 100.0)));
    assert_eq!(
        chunk_success_message(0.5, 1.0, 103.6, floor),
        "Chunked exit: selling 0.50000000 of 1.00000000 base (VWAP $103.60 >= floor $103.08)"
    );

    // Base case proceeds through the slippage hold to the pending-limit dedupe.
    let (chunk, vwap) = max_sellable_chunk(&thin_bids, 1.0, floor, 1e-8).unwrap();
    assert!(bits(chunk, 0.5));
    assert!(bits(vwap, 103.6));
    let exec_market = json!("market");
    let gate_base = SellGateInputs {
        is_protective: false,
        mark_profit_allowed: true,
        mark_profit_reason: "",
        execution_type: &exec_market,
        slippage_guard: true,
        slippage_proceed: false,
        slippage_reason: Some("Insufficient book depth: only 0.5 of 1.0 base fillable"),
        closing_via_limit: false,
        chunk_override: Some(chunk),
        chunk_hold_reason: None,
    };
    assert_eq!(check_sell_gates(&gate_base), None);
    // Same chunk with a resting limit close still dedupes (fixture #177/#193).
    let gate_pending = SellGateInputs {
        closing_via_limit: true,
        ..gate_base
    };
    assert_eq!(
        check_sell_gates(&gate_pending),
        Some("Limit close order already pending".to_string())
    );

    // Floor +1 tick (103.61 > 103.60 best): no chunk clears the floor.
    let (no_chunk, no_vwap) = max_sellable_chunk(&thin_bids, 1.0, 103.61, 1e-8).unwrap();
    assert_eq!((no_chunk, no_vwap), (0.0, 0.0));
    let pause_msg = chunk_no_chunk_message(1e-8, 103.61);
    assert_eq!(
        pause_msg,
        "Chunked exit paused: no chunk >= min 1e-08 fillable at floor $103.61"
    );
    let gate_paused = SellGateInputs {
        chunk_override: None,
        chunk_hold_reason: Some(&pause_msg),
        closing_via_limit: false,
        ..gate_base
    };
    assert_eq!(
        check_sell_gates(&gate_paused),
        Some(format!("Slippage guard: {pause_msg}"))
    );

    // Stranding min_base (0.6 strands the 0.5 remainder of the 1.0 total).
    let (stranded, _) = max_sellable_chunk(&thin_bids, 1.0, floor, 0.6).unwrap();
    assert_eq!(stranded, 0.0);
    let (fits, _) = max_sellable_chunk(&thin_bids, 1.0, floor, 0.4).unwrap();
    assert!(bits(fits, 0.5));
    let strand_msg = chunk_no_chunk_message(0.6, floor);
    assert_eq!(
        strand_msg,
        "Chunked exit paused: no chunk >= min 0.6 fillable at floor $103.08"
    );
    let gate_stranded = SellGateInputs {
        chunk_override: None,
        chunk_hold_reason: Some(&strand_msg),
        closing_via_limit: false,
        ..gate_base
    };
    assert_eq!(
        check_sell_gates(&gate_stranded),
        Some(format!("Slippage guard: {strand_msg}"))
    );
}

#[test]
fn force_webhook_and_gate_helpers() {
    assert!(force_webhook(obj(&json!({"_webhook_force_sell": true}))));
    assert!(!force_webhook(obj(&json!({"_webhook_force_sell": false}))));
    assert!(force_webhook(obj(&json!({"_force_sell": 1}))));
}

/// Chunked-exit phase 2 mutations: dust terminus + stall signal (caller-side
/// data, 4b pattern). Oracles are the Python f-strings in `chunked_exit.py`:
/// `{rem}`/`{min}` render with `str(float)` (hence `py_repr_float`); `{ts}`
/// is `str(last_chunk_at)` passed through as caller-side data (the Rust
/// engine never formats timestamps). Existing vectors above are untouched.
#[test]
fn chunked_exit_dust_and_stall_mutations_like_python() {
    use zenith::engine::book_depth::{CHUNKED_DUST_REMAINDER_PREFIX, CHUNKED_STALLED_PREFIX};
    use zenith::engine::signal::sell_decision::{
        chunk_dust_message, chunk_stall_message, is_dust_remainder, is_stall_timed_out,
    };

    assert_eq!(
        CHUNKED_DUST_REMAINDER_PREFIX,
        "Chunked exit paused: dust remainder"
    );
    assert_eq!(CHUNKED_STALLED_PREFIX, "Chunked exit paused: stalled");

    // Dust message byte-mirror: f"Chunked exit paused: dust remainder {total}
    // below minimum {min_base} — chunking complete" with str(float) rendering.
    let dust_msg = chunk_dust_message(0.5, 1.0);
    assert_eq!(
        dust_msg,
        "Chunked exit paused: dust remainder 0.5 below minimum 1.0 — chunking complete"
    );
    assert!(dust_msg.starts_with(CHUNKED_DUST_REMAINDER_PREFIX));

    // Dust ±1 satoshi flips (min 0.5): 0.49999999 strands dust, 0.5 does not.
    assert!(is_dust_remainder(0.49999999, 0.5));
    assert!(!is_dust_remainder(0.5, 0.5));
    assert!(!is_dust_remainder(0.0, 0.5));
    let exec_market = serde_json::json!("market");
    let gate_base = SellGateInputs {
        is_protective: false,
        mark_profit_allowed: true,
        mark_profit_reason: "",
        execution_type: &exec_market,
        slippage_guard: true,
        slippage_proceed: false,
        slippage_reason: Some("Insufficient book depth: only 0.2 of 0.5 base fillable"),
        closing_via_limit: false,
        chunk_override: None,
        chunk_hold_reason: Some(&dust_msg),
    };
    assert_eq!(
        check_sell_gates(&gate_base),
        Some(format!("Slippage guard: {dust_msg}"))
    );

    // Stall message byte-mirror: f"Chunked exit paused: stalled — no fill
    // progress since {ts} ({n} chunks sold)"; ts arrives as caller-side data.
    let stall_msg = chunk_stall_message("2026-01-01 00:00:00", 2);
    assert_eq!(
        stall_msg,
        "Chunked exit paused: stalled — no fill progress since 2026-01-01 00:00:00 (2 chunks sold)"
    );
    assert!(stall_msg.starts_with(CHUNKED_STALLED_PREFIX));

    // Stall window ±1 min flips (window 30): 31 min stale holds, 29 min fresh proceeds.
    assert!(is_stall_timed_out(
        2,
        true,
        1_800.0,
        1_800.0 - 31.0 * 60.0,
        30.0
    ));
    assert!(!is_stall_timed_out(
        2,
        true,
        1_800.0,
        1_800.0 - 29.0 * 60.0,
        30.0
    ));
    // No chunks, or a fill since the snapshot (remainder changed): never stalled.
    assert!(!is_stall_timed_out(0, true, 1_800.0, 0.0, 30.0));
    assert!(!is_stall_timed_out(2, false, 1_800.0, 0.0, 30.0));
    // Custom window honored: 61 min stale at window 60 holds, 59 min does not.
    assert!(is_stall_timed_out(
        2,
        true,
        3_600.0,
        3_600.0 - 61.0 * 60.0,
        60.0
    ));
    assert!(!is_stall_timed_out(
        2,
        true,
        3_600.0,
        3_600.0 - 59.0 * 60.0,
        60.0
    ));
    let gate_stalled = SellGateInputs {
        chunk_override: None,
        chunk_hold_reason: Some(&stall_msg),
        ..gate_base
    };
    assert_eq!(
        check_sell_gates(&gate_stalled),
        Some(format!("Slippage guard: {stall_msg}"))
    );
}

/// M2 guard + protective exits (PR #121 Python semantics; the golden fixture's
/// `decide_sell` section builds an empty-candle context, so it never exercises
/// an invalid timeframe — these cases mirror
/// `TestResolveSellDecisionProtectiveExitsOnInvalidIndicators` in
/// `backend/tests/trading_engine/test_signal_processor.py` directly).
#[test]
fn invalid_indicators_protective_exits_like_python() {
    let base_cfg = json!({
        "take_profit_percentage": 3.0, "take_profit_mode": "fixed",
        "stop_loss_enabled": false, "trailing_stop_loss": false,
        "base_order_conditions": [], "safety_order_conditions": [],
        "take_profit_conditions": [], "base_order_logic": "and",
        "safety_order_logic": "and", "take_profit_logic": "and"
    });
    let gate_cfg: Map<String, Value> =
        serde_json::from_value(json!({"take_profit_order_type": "market",
                                      "take_profit_percentage": 3.0}))
        .unwrap();
    let base_pos = json!({
        "id": 1, "product_id": "BTC-USD", "direction": "long",
        "average_buy_price": 100.0, "total_quote_spent": 100.0,
        "total_base_acquired": 1.0, "closing_via_limit": false
    });
    let invalid_ctx: Map<String, Value> =
        serde_json::from_value(json!({"price": 85.0, "FIVE_MINUTE_indicators_valid": false}))
            .unwrap();
    assert_eq!(
        invalid_timeframes(&invalid_ctx),
        vec!["FIVE_MINUTE".to_string()]
    );
    assert!(invalid_timeframes(&map_of(&json!({"FIVE_MINUTE_indicators_valid": true}))).is_empty());
    // `value is False` only: a null marker does not trip the guard.
    assert!(invalid_timeframes(&map_of(&json!({"FIVE_MINUTE_indicators_valid": null}))).is_empty());

    let run = |cfg_json: Value,
               pos_json: Value,
               price: f64,
               signal: Map<String, Value>,
               ctx: &Map<String, Value>| {
        let cfg = cfg_of(&cfg_json);
        let mut inputs = SellInputs {
            cfg: &cfg,
            config: &gate_cfg,
            execution_override: None,
            signal_data: signal,
            position: position(&pos_json),
            current_price: price,
            now_epoch: 1_700_000_000.0,
            ticker: None,
            slippage_proceed: true,
            slippage_reason: None,
            closing_via_limit: false,
            chunk_override: None,
            chunk_hold_reason: None,
        };
        decide_sell_with_market_context(&mut inputs, ctx).unwrap()
    };
    let merged = |base: &Value, extra: Value| -> Value {
        let mut m = base.as_object().unwrap().clone();
        m.extend(extra.as_object().unwrap().clone());
        Value::Object(m)
    };

    // Crossed fixed stop (-15% vs -10%) still sells on invalid indicators.
    let cfg = merged(
        &base_cfg,
        json!({"stop_loss_enabled": true, "stop_loss_percentage": -10.0}),
    );
    let d = run(cfg, base_pos.clone(), 85.0, Map::new(), &invalid_ctx);
    assert!(d.should_sell && d.is_protective);
    assert_eq!(d.sell_reason, "Stop loss triggered at -15.00%");

    // Crossed trailing stop (120 * 0.95 = 114; price 110) still sells.
    let cfg = merged(
        &base_cfg,
        json!({"trailing_stop_loss": true, "trailing_stop_deviation": 5.0}),
    );
    let pos = merged(&base_pos, json!({"highest_price_since_entry": 120.0}));
    let d = run(cfg, pos, 110.0, Map::new(), &invalid_ctx);
    assert!(d.should_sell);
    assert_eq!(
        d.sell_reason,
        "Trailing stop loss triggered at 110.00000000"
    );

    // Pattern TSL ($90) crossed at $88 still sells.
    let pos = merged(&base_pos, json!({"entry_stop_loss": 90.0}));
    let d = run(base_cfg.clone(), pos, 88.0, Map::new(), &invalid_ctx);
    assert!(d.should_sell);
    assert!(d.sell_reason.starts_with("Pattern TSL triggered"));

    // Speculative max-hold (time-based) still sells.
    let cfg = merged(&base_cfg, json!({"speculative_max_hold_hours": 1}));
    let pos = merged(&base_pos, json!({"opened_at": 1_700_000_000.0 - 7200.0}));
    let d = run(cfg, pos, 100.0, Map::new(), &invalid_ctx);
    assert!(d.should_sell);
    assert!(d.sell_reason.starts_with("Speculative max hold"));

    // Indicator-only exit (minimum-mode TP conditions, signal set) stays
    // skipped on invalid indicators and fires on valid ones.
    let cfg = merged(
        &base_cfg,
        json!({"take_profit_mode": "minimum",
               "take_profit_conditions": [{"indicator": "rsi_14", "operator": ">", "value": 70}]}),
    );
    let mut signal = Map::new();
    signal.insert("take_profit_signal".to_string(), json!(true));
    let d = run(
        cfg.clone(),
        base_pos.clone(),
        110.0,
        signal.clone(),
        &invalid_ctx,
    );
    assert!(!d.should_sell);
    let valid_ctx: Map<String, Value> =
        serde_json::from_value(json!({"price": 110.0, "FIVE_MINUTE_indicators_valid": true}))
            .unwrap();
    let d = run(cfg, base_pos.clone(), 110.0, signal, &valid_ctx);
    assert!(d.should_sell);
    assert!(d.sell_reason.starts_with("Take profit conditions met"));

    // No protective evaluation on the strategy: the plain M2 skip reason.
    let mut sd = Map::new();
    let (should, reason, force) = resolve_sell_decision_with_market_context(
        &mut sd,
        (true, "TP hit".to_string()),
        None,
        Some(&invalid_ctx),
    );
    assert!(!should && !force);
    assert_eq!(
        reason,
        "Indicator calculation failed for FIVE_MINUTE — sell evaluation skipped this cycle"
    );

    // Force sells are exempt from the guard.
    let mut sd = map_of(&json!({"_webhook_force_sell": true}));
    let (should, _, force) = resolve_sell_decision_with_market_context(
        &mut sd,
        (false, "Holding".to_string()),
        None,
        Some(&invalid_ctx),
    );
    assert!(should && force);
}
