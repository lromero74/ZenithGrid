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
    let reports = run_cycle(&pg.pool, &[7], &market)
        .await
        .expect("paper runs");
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
    // Deterministic rerun.
    let again = run_cycle(&pg.pool, &[7], &market)
        .await
        .expect("paper reruns");
    assert_eq!(intents_json(&again[0]), rendered);
}

#[tokio::test]
async fn non_paper_account_aborts_the_tick() {
    let pg = seeded_pool().await;
    let market = market();
    let error = run_cycle(&pg.pool, &[11], &market).await.unwrap_err();
    assert_eq!(
        error.to_string(),
        "cycle refused: account 11 is not a paper account"
    );
    // A paper account earlier in the list does not save the tick.
    let error = run_cycle(&pg.pool, &[7, 11], &market).await.unwrap_err();
    assert_eq!(
        error.to_string(),
        "cycle refused: account 11 is not a paper account"
    );
}
