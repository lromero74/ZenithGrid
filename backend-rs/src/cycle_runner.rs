//! Read-only paper-trading cycle runner (T-rust-cycle-runner, step 1).
//!
//! Pre-loaded snapshots -> evaluate (engine evaluators) -> log intents.
//! Snapshots come from the scoped loaders (read-only transactions); this
//! module takes only snapshots and market data, never a database pool or
//! an exchange client, so writes and live fetches are impossible by
//! construction (compile-time proof: no `sqlx`, no `exchange` import).
//! Paper accounts only: the tick aborts unless EVERY snapshot is paper
//! (fail closed, like `load_paper_flag`).
//! Library + tests; nothing here is wired into the server.

use std::collections::{BTreeMap, BTreeSet, HashMap};

use serde_json::{Map, Value, json};

use crate::engine::pnl::resolve_take_profit_mode;
use crate::engine::pyconfig::truthy;
use crate::engine::strategy::intent::TraderIntent;
use crate::trader_runtime::{
    CapturedDecisionSnapshot, RuntimeDecisionError, evaluate_account_bot_product,
};
use crate::trader_state_loaders::{BotRow, CycleSnapshot, PositionRow};

/// Market view for one tick. Recorded/test data only: the runner never
/// fetches anything itself, so no live price can leak into a decision.
#[derive(Debug, Clone, Default, serde::Deserialize)]
pub struct CycleMarket {
    pub prices: HashMap<String, f64>,
    pub balances: HashMap<i32, f64>,
    pub now_epoch: f64,
    pub signal_inputs: Map<String, Value>,
}

/// One evaluated intent: the flat comparison unit for parity.
#[derive(Debug, Clone, PartialEq, serde::Serialize)]
pub struct CycleIntent {
    pub action: String,
    pub account_id: i32,
    pub bot_id: i32,
    pub position_id: Option<i32>,
    pub product_id: String,
    pub side: Option<String>,
    pub params: Value,
}

/// Everything one account's tick decided, plus its deterministic log.
#[derive(Debug, Clone)]
pub struct CycleReport {
    pub account_id: i32,
    pub intents: Vec<CycleIntent>,
    pub log: Vec<String>,
}

/// The tick aborts on the first snapshot it cannot prove is paper.
#[derive(Debug, Clone, PartialEq)]
pub enum CycleRefusal {
    NotPaperAccount(i32),
}

impl std::fmt::Display for CycleRefusal {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::NotPaperAccount(id) => {
                write!(f, "cycle refused: account {id} is not a paper account")
            }
        }
    }
}

impl std::error::Error for CycleRefusal {}

/// Candidate products for a bot: its configured single product, its
/// configured list, and products of its open positions in this snapshot.
/// Sorted for deterministic evaluation order.
fn insert_product(set: &mut BTreeSet<String>, pid: Option<&str>) {
    if let Some(pid) = pid.map(str::trim).filter(|p| !p.is_empty()) {
        set.insert(pid.to_string());
    }
}

fn candidate_products(
    bot: &crate::trader_state_loaders::BotRow,
    snapshot: &CycleSnapshot,
) -> Vec<String> {
    let mut set = BTreeSet::new();
    insert_product(&mut set, bot.product_id.as_deref());
    if let Some(list) = bot.product_ids.as_ref().and_then(Value::as_array) {
        for value in list {
            insert_product(&mut set, value.as_str());
        }
    }
    for row in &snapshot.open_positions {
        if row.bot_id == Some(bot.id) {
            insert_product(&mut set, row.product_id.as_deref());
        }
    }
    set.into_iter().collect()
}

fn error_intent(
    account_id: i32,
    bot_id: i32,
    position_id: Option<i32>,
    product_id: &str,
    error: &RuntimeDecisionError,
) -> CycleIntent {
    let (kind, detail) = match error {
        RuntimeDecisionError::Scope(reason) => ("scope", reason.clone()),
        RuntimeDecisionError::Configuration(reason) => ("configuration", reason.clone()),
        RuntimeDecisionError::Dispatch(error) => ("dispatch", error.0.clone()),
    };
    CycleIntent {
        action: "error".to_string(),
        account_id,
        bot_id,
        position_id,
        product_id: product_id.to_string(),
        side: None,
        params: json!({"kind": kind, "detail": detail}),
    }
}

/// Config keys the cycle flow cannot evaluate: it never runs phase
/// evaluation, so indicator-gated conditions, per-order condition sets,
/// and non-indicator strategy handling have no live counterpart here.
/// Returns the offending key when the bot's EFFECTIVE config (position
/// snapshot wins, else bot config — same resolution as
/// evaluate_account_bot_product) carries one and it matters, so the tick
/// can fail closed instead of silently deciding. Only present-and-nonempty
/// keys refuse; inert combinations (fixed/trailing TP conditions,
/// bidirectional base conditions) evaluate normally.
fn unsupported_config_key(bot: &BotRow, position: Option<&PositionRow>) -> Option<&'static str> {
    let cfg_value = position
        .and_then(|row| row.strategy_config_snapshot.as_ref())
        .filter(|value| !value.is_null())
        .or(bot.strategy_config.as_ref());
    let cfg = cfg_value?.as_object()?;
    let present = |key: &str| cfg.get(key).is_some_and(truthy);
    if present("safety_order_conditions") {
        return Some("safety_order_conditions");
    }
    if present("safety_order_overrides") {
        return Some("safety_order_overrides");
    }
    for key in ["take_profit_conditions", "short_take_profit_conditions"] {
        if present(key) && resolve_take_profit_mode(Some(cfg)) == "minimum" {
            return Some(key);
        }
    }
    if !cfg.get("enable_bidirectional").is_some_and(truthy) {
        for key in ["base_order_conditions", "short_base_order_conditions"] {
            if present(key) {
                return Some(key);
            }
        }
    }
    None
}

fn evaluate_one(
    cycle: &CycleSnapshot,
    bot_id: i32,
    product_id: &str,
    market: &CycleMarket,
) -> CycleIntent {
    let position_row = cycle.open_positions.iter().find(|row| {
        row.account_id == Some(cycle.account_id)
            && row.bot_id == Some(bot_id)
            && row.product_id.as_deref() == Some(product_id)
            && row.status.as_deref() == Some("open")
    });
    let position_id = position_row.map(|row| row.id);
    let Some(price) = market.prices.get(product_id).copied() else {
        return CycleIntent {
            action: "error".to_string(),
            account_id: cycle.account_id,
            bot_id,
            position_id,
            product_id: product_id.to_string(),
            side: None,
            params: json!({"kind": "scope", "detail": "no market price for product"}),
        };
    };
    let Some(balance) = market.balances.get(&cycle.account_id).copied() else {
        return CycleIntent {
            action: "error".to_string(),
            account_id: cycle.account_id,
            bot_id,
            position_id,
            product_id: product_id.to_string(),
            side: None,
            params: json!({"kind": "inputs", "detail": "no balance for account"}),
        };
    };
    // Fail closed on configs the cycle flow cannot evaluate (no phase
    // evaluation runs here). A missing bot row is not a refusal:
    // evaluate_account_bot_product reports it as a scope error below.
    if let Some(bot) = cycle
        .bots
        .iter()
        .find(|row| row.id == bot_id && row.account_id == Some(cycle.account_id))
    {
        if let Some(key) = unsupported_config_key(bot, position_row) {
            return CycleIntent {
                action: "error".to_string(),
                account_id: cycle.account_id,
                bot_id,
                position_id,
                product_id: product_id.to_string(),
                side: None,
                params: json!({"kind": "unsupported", "detail": key}),
            };
        }
    }
    // Live pair_processor.py always evaluates with the fetched quote in
    // signal_data["price"]; mirror it here so evaluators never silently
    // run at price 0. setdefault (not overwrite): an explicit fixture
    // value wins, which keeps missing-price tests expressible.
    // NOTE: market.signal_inputs is one global map applied to EVERY product
    // in this cycle. That is a harness simplification: live, each product
    // gets its own fetched signal set. Fixtures with >1 product and
    // product-specific signals would need a per-product map here.
    let mut signal_data = market.signal_inputs.clone();
    signal_data
        .entry("price".to_string())
        .or_insert(json!(price));
    let mut snapshot = CapturedDecisionSnapshot {
        account_id: cycle.account_id,
        bot_id,
        product_id: product_id.to_string(),
        signal_data,
        inputs: market.signal_inputs.clone(),
        balance,
        current_price: price,
        now_epoch: market.now_epoch,
    };
    match evaluate_account_bot_product(cycle, bot_id, product_id, &mut snapshot) {
        Ok(TraderIntent::Buy { amount, reason }) => CycleIntent {
            action: "buy".to_string(),
            account_id: cycle.account_id,
            bot_id,
            position_id,
            product_id: product_id.to_string(),
            side: Some("BUY".to_string()),
            params: json!({"amount": amount, "reason": reason}),
        },
        Ok(TraderIntent::Sell { reason }) => CycleIntent {
            action: "sell".to_string(),
            account_id: cycle.account_id,
            bot_id,
            position_id,
            product_id: product_id.to_string(),
            side: Some("SELL".to_string()),
            params: json!({"reason": reason}),
        },
        Ok(TraderIntent::Hold { reason }) => CycleIntent {
            action: "hold".to_string(),
            account_id: cycle.account_id,
            bot_id,
            position_id,
            product_id: product_id.to_string(),
            side: None,
            params: json!({"reason": reason}),
        },
        Ok(TraderIntent::NoAction { reason }) => CycleIntent {
            action: "none".to_string(),
            account_id: cycle.account_id,
            bot_id,
            position_id,
            product_id: product_id.to_string(),
            side: None,
            params: json!({"reason": reason}),
        },
        Err(error) => error_intent(cycle.account_id, bot_id, position_id, product_id, &error),
    }
}

/// Run one read-only tick over pre-loaded `snapshots`: refuse the whole tick
/// on the first snapshot that is not provably paper, evaluate every (bot,
/// product) pair, and return per-account intent reports. Bots evaluate in
/// snapshot order; products in sorted order, so the run is deterministic for
/// fixed inputs. Snapshots come from the scoped loaders (read-only
/// transactions); this function performs no I/O at all.
pub fn run_cycle(
    snapshots: &[CycleSnapshot],
    market: &CycleMarket,
) -> Result<Vec<CycleReport>, CycleRefusal> {
    let mut reports = vec![];
    for snapshot in snapshots {
        let account_id = snapshot.account_id;
        if !snapshot.is_paper {
            // Fail closed, exactly like `load_paper_flag`: unknown, missing,
            // or non-paper reads as non-paper, and the tick aborts.
            return Err(CycleRefusal::NotPaperAccount(account_id));
        }
        let mut intents = vec![];
        let mut log = vec![format!(
            "account {}: snapshot {} bots {} open positions",
            account_id,
            snapshot.bots.len(),
            snapshot.open_positions.len()
        )];
        for bot in &snapshot.bots {
            for product_id in candidate_products(bot, snapshot) {
                let intent = evaluate_one(snapshot, bot.id, &product_id, market);
                log.push(format!(
                    "intent {} bot {} product {} position {:?}",
                    intent.action, bot.id, product_id, intent.position_id
                ));
                intents.push(intent);
            }
        }
        reports.push(CycleReport {
            account_id,
            intents,
            log,
        });
    }
    Ok(reports)
}

/// Deterministic JSON rendering of a report's intents (the golden-run
/// comparison unit). Sorted by (bot_id, product_id); amounts round-trip
/// exactly (serde_json float_roundtrip).
pub fn intents_json(report: &CycleReport) -> Value {
    let mut by_bot: BTreeMap<(i32, String), &CycleIntent> = BTreeMap::new();
    for intent in &report.intents {
        by_bot.insert((intent.bot_id, intent.product_id.clone()), intent);
    }
    Value::Array(
        by_bot
            .values()
            .map(|intent| {
                json!({
                    "action": intent.action,
                    "account_id": intent.account_id,
                    "bot_id": intent.bot_id,
                    "position_id": intent.position_id,
                    "product_id": intent.product_id,
                    "side": intent.side,
                    "params": intent.params,
                })
            })
            .collect(),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::trader_state_loaders::{BotRow, PositionRow};

    fn bot(id: i32, product_id: Option<&str>, product_ids: Option<Value>) -> BotRow {
        BotRow {
            id,
            user_id: Some(7),
            account_id: Some(7),
            name: None,
            is_active: Some(true),
            exchange_type: "coinbase".to_string(),
            market_type: None,
            strategy_type: Some("indicator_based".to_string()),
            strategy_config: Some(json!({"enable_bidirectional": true})),
            product_id: product_id.map(str::to_string),
            product_ids,
            check_interval_seconds: None,
            last_signal_check: None,
        }
    }

    fn position(id: i32, bot: i32, product: &str) -> PositionRow {
        PositionRow {
            id,
            bot_id: Some(bot),
            account_id: Some(7),
            user_id: Some(7),
            product_id: Some(product.to_string()),
            status: Some("open".to_string()),
            direction: Some("long".to_string()),
            exchange_type: "coinbase".to_string(),
            opened_at: None,
            entry_price: None,
            average_buy_price: Some(30.0),
            short_average_sell_price: None,
            total_quote_spent: Some(100.0),
            total_base_acquired: Some(2.0),
            short_total_sold_quote: None,
            short_total_sold_base: None,
            entry_fees_quote: None,
            exit_fees_quote: None,
            total_quote_received: None,
            profit_quote: None,
            max_quote_allowed: None,
            entry_stop_loss: None,
            entry_take_profit_target: None,
            trailing_stop_loss_price: None,
            trailing_tp_active: None,
            highest_price_since_tp: None,
            highest_price_since_entry: None,
            tp_condition_armed: None,
            previous_indicators: None,
            product_type: None,
            leverage: None,
            strategy_config_snapshot: None,
            safety_order_plan: None,
            trades: Value::Array(vec![]),
        }
    }

    fn snapshot() -> CycleSnapshot {
        CycleSnapshot {
            account_id: 7,
            is_paper: true,
            bots: vec![bot(10, Some("ETH-USD"), None)],
            open_positions: vec![position(100, 10, "ETH-USD")],
            unscoped_open_positions: vec![],
        }
    }

    fn market() -> CycleMarket {
        let mut prices = HashMap::new();
        prices.insert("ETH-USD".to_string(), 2500.0);
        let mut balances = HashMap::new();
        balances.insert(7, 100.0);
        CycleMarket {
            prices,
            balances,
            now_epoch: 1_761_600_000.0,
            signal_inputs: Map::new(),
        }
    }

    #[test]
    fn poisoned_snapshot_cannot_bleed_across_accounts() {
        // A position row carrying another account's id must never match,
        // even if bot/product/status all line up (defense in depth behind
        // the scoped loader). The poison row goes FIRST so a missing
        // account check would attach it.
        let mut snap = snapshot();
        let mut poisoned = vec![PositionRow {
            id: 999,
            bot_id: Some(10),
            account_id: Some(11),
            ..position(999, 10, "ETH-USD")
        }];
        poisoned.append(&mut snap.open_positions);
        snap.open_positions = poisoned;
        let reports = run_cycle(&[snap], &market()).expect("paper runs");
        assert_eq!(reports.len(), 1);
        let ours: Vec<i32> = reports[0]
            .intents
            .iter()
            .filter_map(|i| i.position_id)
            .collect();
        assert_eq!(ours, vec![100]);
    }

    #[test]
    fn poisoned_snapshot_cannot_bleed_across_bots() {
        // Same product/account, different bot: must not attach.
        let mut snap = snapshot();
        snap.bots.push(bot(11, Some("ETH-USD"), None));
        snap.open_positions.push(position(101, 11, "ETH-USD"));
        let reports = run_cycle(&[snap], &market()).expect("paper runs");
        for intent in &reports[0].intents {
            if intent.bot_id == 10 {
                assert_eq!(intent.position_id, Some(100));
            } else {
                assert_eq!(intent.bot_id, 11);
                assert_eq!(intent.position_id, Some(101));
            }
        }
    }

    #[test]
    fn candidate_products_union_sorted_deduped() {
        let mut snap = snapshot();
        snap.bots.push(bot(
            11,
            Some("BTC-USD"),
            Some(json!(["BTC-USD", "ETH-USD", "", "SOL-USD"])),
        ));
        snap.open_positions.push(position(101, 11, "DOGE-USD"));
        let got = candidate_products(&snap.bots[1], &snap);
        assert_eq!(got, vec!["BTC-USD", "DOGE-USD", "ETH-USD", "SOL-USD"]);
    }

    #[test]
    fn error_intent_maps_kinds() {
        let scope = error_intent(
            7,
            10,
            Some(100),
            "ETH-USD",
            &RuntimeDecisionError::Scope("nope".into()),
        );
        assert_eq!(scope.action, "error");
        assert_eq!(scope.position_id, Some(100));
        assert_eq!(scope.params["kind"], json!("scope"));
        let cfg = error_intent(
            7,
            10,
            None,
            "ETH-USD",
            &RuntimeDecisionError::Configuration("bad".into()),
        );
        assert_eq!(cfg.position_id, None);
        assert_eq!(cfg.params["kind"], json!("configuration"));
    }

    #[test]
    fn intents_json_sorts_by_bot_then_product() {
        let report = CycleReport {
            account_id: 7,
            intents: vec![
                CycleIntent {
                    action: "none".into(),
                    account_id: 7,
                    bot_id: 11,
                    position_id: None,
                    product_id: "BTC-USD".into(),
                    side: None,
                    params: json!({}),
                },
                CycleIntent {
                    action: "hold".into(),
                    account_id: 7,
                    bot_id: 10,
                    position_id: Some(100),
                    product_id: "ETH-USD".into(),
                    side: None,
                    params: json!({}),
                },
            ],
            log: vec![],
        };
        let rendered = intents_json(&report);
        assert_eq!(rendered[0]["bot_id"], json!(10));
        assert_eq!(rendered[1]["bot_id"], json!(11));
        // Deterministic: same rendering twice.
        assert_eq!(rendered, intents_json(&report));
    }

    #[test]
    fn safety_order_conditions_refuse_fail_closed() {
        // The cycle flow never runs phase evaluation, so indicator-gated
        // safety conditions cannot be honored: refuse with an explicit
        // unsupported intent instead of silently deciding.
        let mut snap = snapshot();
        snap.bots[0].strategy_config = Some(json!({
            "enable_bidirectional": true,
            "max_safety_orders": 5,
            "price_deviation": 2.0,
            "safety_order_conditions": [
                {"type": "rsi", "operator": "less_than", "value": 30}
            ],
        }));
        let reports = run_cycle(&[snap], &market()).expect("paper runs");
        assert_eq!(reports.len(), 1);
        assert_eq!(reports[0].intents.len(), 1);
        let intent = &reports[0].intents[0];
        assert_eq!(intent.action, "error", "{intent:?}");
        assert_eq!(intent.params["kind"], "unsupported", "{intent:?}");
        assert_eq!(
            intent.params["detail"], "safety_order_conditions",
            "{intent:?}"
        );
    }

    #[test]
    fn safety_order_overrides_refuse_fail_closed() {
        // Per-order condition sets need the cascade's per-level gate,
        // which the cycle DCA path does not implement: refuse.
        let mut snap = snapshot();
        snap.bots[0].strategy_config = Some(json!({
            "enable_bidirectional": true,
            "max_safety_orders": 5,
            "price_deviation": 2.0,
            "safety_order_overrides": [{"order": 1, "conditions": []}],
        }));
        let reports = run_cycle(&[snap], &market()).expect("paper runs");
        let intent = &reports[0].intents[0];
        assert_eq!(intent.action, "error", "{intent:?}");
        assert_eq!(intent.params["kind"], "unsupported", "{intent:?}");
        assert_eq!(
            intent.params["detail"], "safety_order_overrides",
            "{intent:?}"
        );
    }

    #[test]
    fn minimum_mode_take_profit_conditions_refuse_fail_closed() {
        // Minimum mode fires only on the phase-evaluated take-profit
        // signal, which the cycle flow never computes: refuse.
        let mut snap = snapshot();
        snap.bots[0].strategy_config = Some(json!({
            "enable_bidirectional": true,
            "take_profit_mode": "minimum",
            "take_profit_conditions": [
                {"type": "rsi", "operator": "greater_than", "value": 70}
            ],
        }));
        let reports = run_cycle(&[snap], &market()).expect("paper runs");
        let intent = &reports[0].intents[0];
        assert_eq!(intent.action, "error", "{intent:?}");
        assert_eq!(intent.params["kind"], "unsupported", "{intent:?}");
        assert_eq!(
            intent.params["detail"], "take_profit_conditions",
            "{intent:?}"
        );
    }

    #[test]
    fn fixed_mode_take_profit_conditions_are_inert() {
        // No false positive: in fixed mode both sides ignore the
        // conditions list, so evaluation proceeds normally.
        let mut snap = snapshot();
        snap.bots[0].strategy_config = Some(json!({
            "enable_bidirectional": true,
            "take_profit_mode": "fixed",
            "take_profit_percentage": 3.0,
            "take_profit_conditions": [
                {"type": "rsi", "operator": "greater_than", "value": 70}
            ],
        }));
        let reports = run_cycle(&[snap], &market()).expect("paper runs");
        assert_ne!(reports[0].intents[0].action, "error");
    }

    #[test]
    fn bidirectional_base_conditions_use_recorded_signals() {
        // No false positive: bidirectional entry honors the recorded
        // entry signals, so base conditions need no refusal.
        let mut snap = snapshot();
        snap.bots[0].strategy_config = Some(json!({
            "enable_bidirectional": true,
            "base_order_conditions": [
                {"type": "rsi", "operator": "less_than", "value": 30}
            ],
        }));
        let reports = run_cycle(&[snap], &market()).expect("paper runs");
        assert_ne!(reports[0].intents[0].action, "error");
    }

    #[test]
    fn non_indicator_strategy_type_is_already_refused() {
        // Confirmation (b): trader_runtime refuses non-indicator
        // strategies before any evaluation; the cycle flow surfaces it
        // as a configuration error intent. Pinned, not changed here.
        let mut snap = snapshot();
        snap.bots[0].strategy_type = Some("grid_trading".to_string());
        let reports = run_cycle(&[snap], &market()).expect("paper runs");
        let intent = &reports[0].intents[0];
        assert_eq!(intent.action, "error", "{intent:?}");
        assert_eq!(intent.params["kind"], "configuration", "{intent:?}");
        assert!(
            intent.params["detail"]
                .as_str()
                .unwrap_or("")
                .contains("unsupported strategy type"),
            "{intent:?}"
        );
    }

    #[test]
    fn refusal_message_names_account() {
        assert_eq!(
            CycleRefusal::NotPaperAccount(3).to_string(),
            "cycle refused: account 3 is not a paper account"
        );
    }
}
