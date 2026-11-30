//! Read-only cycle-runner integration test (T-rust-cycle-runner, step 1).
//!
//! Own throwaway cluster loaded from `parity/schema.sql` (exact prod
//! schema). Seed: paper account 7 (bot + open position) and non-paper
//! account 11 (bot + open position). Asserts: paper accounts cycle to a
//! deterministic golden intent set; any non-paper account aborts the whole
//! tick (fail closed); no account bleeds into another's report.

mod pg;

use pg::start_postgres;
use std::collections::HashMap;
use zenith::cycle_runner::{CycleMarket, intents_json, run_cycle};
use zenith::trader_state_loaders::load_cycle_snapshot;

const SEED: &[&str] = &[
    "INSERT INTO auth.users (id, email, hashed_password) VALUES
        (1, 'alice@example.com', 'x')",
    "INSERT INTO trading.accounts (id, user_id, name, type, exchange, is_paper_trading) VALUES
        (7, 1, 'paper-a', 'cex', 'paper', true),
        (11, 1, 'live-nope', 'cex', 'coinbase', false)",
    r#"INSERT INTO trading.bots
        (id, user_id, account_id, name, exchange_type, is_active, strategy_type,
         strategy_config, product_id) VALUES
        (70, 1, 7, 'paper-a-bot', 'coinbase', true, 'indicator_based', '{"enable_bidirectional": true}', 'ETH-USD'),
        (110, 1, 11, 'live-bot', 'coinbase', true, 'indicator_based', '{"enable_bidirectional": true}', 'ETH-USD')"#,
    "INSERT INTO trading.positions
        (id, bot_id, account_id, user_id, product_id, status, direction, exchange_type,
         average_buy_price, total_quote_spent, total_base_acquired, opened_at) VALUES
        (700, 70, 7, 1, 'ETH-USD', 'open', 'long', 'coinbase', 100.0, 100.0, 1.0,
         '2026-10-26 06:00:00'),
        (1100, 110, 11, 1, 'ETH-USD', 'open', 'long', 'coinbase', 100.0, 100.0, 1.0,
         '2026-10-26 06:00:00')",
];

async fn seeded_pool() -> pg::PgCluster {
    let pg = start_postgres().await;
    for statement in SEED {
        sqlx::query(statement)
            .execute(&pg.pool)
            .await
            .unwrap_or_else(|error| panic!("seed failed: {statement}\n{error}"));
    }
    pg
}

fn market() -> CycleMarket {
    CycleMarket {
        prices: HashMap::from([("ETH-USD".to_string(), 2500.0)]),
        balances: HashMap::from([(7, 100.0), (11, 100.0)]),
        now_epoch: 1_761_600_000.0,
        signal_inputs: Default::default(),
    }
}

#[tokio::test]
async fn paper_account_cycles_to_golden_intents() {
    let pg = seeded_pool().await;
    let market = market();
    // Snapshots load through the scoped loaders (read-only transactions);
    // the runner itself takes only snapshots and market data.
    let snap7 = load_cycle_snapshot(&pg.pool, 7).await.unwrap();
    assert!(snap7.is_paper);
    let reports = run_cycle(&[snap7], &market).expect("paper runs");
    assert_eq!(reports.len(), 1);
    assert_eq!(reports[0].account_id, 7);
    // Golden: every (bot, product) evaluated exactly once, deterministic,
    // with the engine's full decision pinned field-for-field.
    let rendered = intents_json(&reports[0]);
    assert_eq!(
        rendered,
        serde_json::json!([{
            "action": "buy",
            "account_id": 7,
            "bot_id": 70,
            "position_id": 700,
            "product_id": "ETH-USD",
            "side": "BUY",
            "params": {
                "amount": 91.66666666666667,
                "reason": "Safety order #1-#3 (cascade: 3 orders)"
            }
        }])
    );
    // No bleed: the non-paper account's position never appears.
    let text = serde_json::to_string(&rendered).unwrap();
    assert!(!text.contains("1100"));
    assert!(!text.contains("110"));
    // Deterministic rerun (fresh snapshot, same inputs).
    let snap7b = load_cycle_snapshot(&pg.pool, 7).await.unwrap();
    let again = run_cycle(&[snap7b], &market).expect("paper reruns");
    assert_eq!(intents_json(&again[0]), rendered);
}

#[tokio::test]
async fn non_paper_account_aborts_the_tick() {
    let pg = seeded_pool().await;
    let market = market();
    // The non-paper seed row loads with is_paper false (fail closed).
    let snap11 = load_cycle_snapshot(&pg.pool, 11).await.unwrap();
    assert!(!snap11.is_paper);
    let error = run_cycle(std::slice::from_ref(&snap11), &market).unwrap_err();
    assert_eq!(
        error.to_string(),
        "cycle refused: account 11 is not a paper account"
    );
    // A paper snapshot earlier in the list does not save the tick: one
    // non-paper row among several still aborts everything after it ran.
    let snap7 = load_cycle_snapshot(&pg.pool, 7).await.unwrap();
    let error = run_cycle(&[snap7, snap11], &market).unwrap_err();
    assert_eq!(
        error.to_string(),
        "cycle refused: account 11 is not a paper account"
    );
}

/// Structural proof, mirroring parity/ledger.py's STAY-marker test: the
/// cycle runner must contain no database-write, network, pool, or exchange
/// surface at all (comments stripped first, so documentation cannot trip
/// the scan and a muted write cannot hide in a comment).
#[test]
fn cycle_runner_source_has_no_write_or_network_surface() {
    let path = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("src/cycle_runner.rs");
    let body = std::fs::read_to_string(&path).expect("read cycle_runner.rs");
    let code: Vec<&str> = body
        .lines()
        .map(str::trim_start)
        .filter(|l| !l.starts_with("//"))
        .collect();
    let joined = code.join("\n");
    for token in [
        "UPDATE ",
        "INSERT INTO",
        "DELETE FROM",
        ".execute(",
        "PgPool",
        "sqlx::",
        "exchange::",
        "reqwest",
        "TcpStream",
        "std::net",
        "tokio::net",
        "std::process",
        "tokio::process",
    ] {
        assert!(
            !joined.contains(token),
            "cycle_runner.rs must not contain {token:?}"
        );
    }
}

#[tokio::test]
async fn missing_balance_falls_back_to_zero_explicitly() {
    // Documents the current choice: a market snapshot without this
    // account's balance evaluates with 0.0 rather than refusing. If the
    // fallback ever changes (or should become a refusal), this pins it.
    let pg = seeded_pool().await;
    let snap = load_cycle_snapshot(&pg.pool, 7).await.unwrap();
    let mut market = market();
    market.balances.remove(&7);
    let reports = run_cycle(&[snap], &market).expect("runs with zero balance");
    let intents = intents_json(&reports[0]);
    // Pinned exactly: with no balance the same position flips from the
    // golden buy into a TP sell (note the outsized percent — computed off
    // a zero balance). This documents the fallback; whether a missing
    // balance should instead refuse the tick is an open design question.
    assert_eq!(
        intents,
        serde_json::json!([{
            "action": "sell",
            "account_id": 7,
            "bot_id": 70,
            "position_id": 700,
            "product_id": "ETH-USD",
            "side": "SELL",
            "params": {"reason": "Take profit target reached (net of fees): 2400.00%"}
        }])
    );
}
