//! Read-only account-scoped composition of database state and the pure intent dispatcher.

mod pg;

use pg::start_postgres;
use serde_json::Map;
use zenith::engine::strategy::intent::TraderIntent;
use zenith::trader_runtime::{
    CapturedDecisionSnapshot, RuntimeDecisionError, evaluate_account_bot_product,
};

const SEED: &[&str] = &[
    "INSERT INTO auth.users (id, email, hashed_password) VALUES
        (1, 'alice@example.com', 'x'), (2, 'bob@example.com', 'x')",
    "INSERT INTO trading.accounts (id, user_id, name, type, is_paper_trading) VALUES
        (7, 1, 'paper-a', 'paper', true),
        (8, 1, 'paper-b', 'paper', true),
        (9, 2, 'paper-c', 'paper', true)",
    r#"INSERT INTO trading.bots
        (id, user_id, account_id, name, exchange_type, is_active, strategy_type,
         strategy_config, product_id) VALUES
        (70, 1, 7, 'paper-a-bot', 'coinbase', true, 'rsi', '{"enable_bidirectional": true}', 'ETH-USD'),
        (71, 1, 7, 'paper-a-flat-bot', 'coinbase', true, 'rsi', '{"enable_bidirectional": true}', 'ETH-USD'),
        (72, 1, 7, 'paper-a-dca-bot', 'coinbase', true, 'rsi', '{"enable_bidirectional": true, "dca_target_reference": "last_buy", "max_safety_orders": 5, "price_deviation": 10.0}', 'ETH-USD'),
        (80, 1, 8, 'paper-b-bot', 'coinbase', true, 'rsi', '{"enable_bidirectional": true}', 'ETH-USD'),
        (90, 2, 9, 'paper-c-bot', 'coinbase', true, 'rsi', '{"enable_bidirectional": true}', 'ETH-USD')"#,
    "INSERT INTO trading.positions
        (id, bot_id, account_id, user_id, product_id, status, direction, exchange_type,
         average_buy_price, total_quote_spent, total_base_acquired, entry_stop_loss, opened_at) VALUES
        (700, 70, 7, 1, 'ETH-USD', 'open', 'long', 'coinbase', 100.0, 100.0, 1.0, 95.0,
         '2026-10-26 06:00:00'),
        (702, 72, 7, 1, 'ETH-USD', 'open', 'long', 'coinbase', 100.0, 100.0, 1.0, NULL,
         '2026-10-26 06:00:00'),
        (800, 80, 8, 1, 'ETH-USD', 'open', 'long', 'coinbase', 100.0, 100.0, 1.0, NULL,
         '2026-10-26 06:00:00'),
        (900, 90, 9, 2, 'ETH-USD', 'open', 'long', 'coinbase', 100.0, 100.0, 1.0, NULL,
         '2026-10-26 06:00:00')",
    "INSERT INTO trading.trades
        (id, position_id, \"timestamp\", side, quote_amount, base_amount, price, trade_type, dca_levels)
     VALUES (7000, 700, '2026-10-26 06:00:00', 'buy', 100.0, 1.0, 100.0, 'initial', 1),
            (7001, 702, '2026-10-26 06:10:00', 'buy', 80.0, 1.0, 90.0, 'dca', 2),
            (7002, 702, '2026-10-26 06:00:00', 'buy', 40.0, 1.0, 100.0, 'initial', 1)",
];

async fn seeded_database() -> pg::PgCluster {
    let pg = start_postgres().await;
    for statement in SEED {
        sqlx::query(statement)
            .execute(&pg.pool)
            .await
            .unwrap_or_else(|error| panic!("seed failed: {statement}\n{error}"));
    }
    pg
}

fn snapshot(account_id: i32, bot_id: i32, product_id: &str) -> CapturedDecisionSnapshot {
    CapturedDecisionSnapshot {
        account_id,
        bot_id,
        product_id: product_id.to_owned(),
        signal_data: Map::new(),
        inputs: Map::new(),
        balance: 1_000.0,
        current_price: 100.0,
        now_epoch: 1_793_000_000.0,
    }
}

#[tokio::test]
async fn one_shot_dispatch_uses_only_the_requested_account_bot_and_product() {
    let pg = seeded_database().await;

    let decision =
        evaluate_account_bot_product(&pg.pool, 7, 71, "ETH-USD", &mut snapshot(7, 71, "ETH-USD"))
            .await
            .expect("scoped paper decision");
    assert!(
        matches!(decision, TraderIntent::NoAction { .. }),
        "empty strategy conditions should yield no entry intent: {decision:?}"
    );

    for (foreign_account, foreign_bot) in [(7, 80), (7, 90)] {
        let error = evaluate_account_bot_product(
            &pg.pool,
            foreign_account,
            foreign_bot,
            "ETH-USD",
            &mut snapshot(foreign_account, foreign_bot, "ETH-USD"),
        )
        .await
        .expect_err("same-user foreign account and different-user bot must be refused");
        assert!(
            matches!(error, RuntimeDecisionError::Scope(_)),
            "foreign bot must fail as an invalid account/bot scope: {error:?}"
        );
    }
}

#[tokio::test]
async fn one_shot_dispatch_fails_closed_for_ambiguous_open_position_rows() {
    let pg = seeded_database().await;
    sqlx::query(
        "INSERT INTO trading.positions
            (id, bot_id, account_id, user_id, product_id, status, direction, exchange_type)
         VALUES (701, 70, 7, 1, NULL, 'open', 'long', 'coinbase')",
    )
    .execute(&pg.pool)
    .await
    .expect("seed ambiguous open position");

    let decision =
        evaluate_account_bot_product(&pg.pool, 7, 70, "ETH-USD", &mut snapshot(7, 70, "ETH-USD"))
            .await
            .expect("ambiguous scope is a no-action decision, not a DB error");
    assert_eq!(
        decision,
        TraderIntent::NoAction {
            reason: "Position scope has an ambiguous open row".to_owned()
        }
    );
}

#[tokio::test]
async fn one_shot_dispatch_refuses_duplicate_complete_positions_for_the_scope() {
    let pg = seeded_database().await;
    sqlx::query(
        "INSERT INTO trading.positions
            (id, bot_id, account_id, user_id, product_id, status, direction, exchange_type,
             average_buy_price, total_quote_spent, total_base_acquired, entry_stop_loss)
         VALUES (701, 70, 7, 1, 'ETH-USD', 'open', 'long', 'coinbase', 100.0, 100.0, 1.0, 95.0)",
    )
    .execute(&pg.pool)
    .await
    .expect("seed duplicate fully-scoped position");

    let mut captured = snapshot(7, 70, "ETH-USD");
    captured.current_price = 90.0;
    let error = evaluate_account_bot_product(&pg.pool, 7, 70, "ETH-USD", &mut captured)
        .await
        .expect_err("two complete matching open positions must fail closed");
    assert!(
        matches!(error, RuntimeDecisionError::Scope(ref reason) if reason == "ambiguous open positions"),
        "duplicate matching positions must be an explicit scope refusal: {error:?}"
    );
}

#[tokio::test]
async fn one_shot_dispatch_uses_persisted_trade_fields_for_dca_decisions() {
    let pg = seeded_database().await;
    let mut above_target = snapshot(7, 72, "ETH-USD");
    above_target.balance = 45.0;
    above_target.current_price = 68.0;
    above_target
        .signal_data
        .insert("price".into(), serde_json::json!(68.0));
    let decision = evaluate_account_bot_product(&pg.pool, 7, 72, "ETH-USD", &mut above_target)
        .await
        .expect("decision from timestamp-ordered DCA history");
    assert!(
        matches!(decision, TraderIntent::Hold { .. }),
        "timestamp and price must select the newest trade reference and avoid SO #3: {decision:?}"
    );

    let mut at_target = snapshot(7, 72, "ETH-USD");
    at_target.balance = 45.0;
    at_target.current_price = 60.0;
    at_target
        .signal_data
        .insert("price".into(), serde_json::json!(60.0));
    let decision = evaluate_account_bot_product(&pg.pool, 7, 72, "ETH-USD", &mut at_target)
        .await
        .expect("safety order uses the persisted base-trade quote amount");
    match decision {
        TraderIntent::Buy { amount, reason } => {
            assert!(
                (amount - 20.0).abs() < 1e-9,
                "expected 50% of the $40 base trade: {amount}"
            );
            assert_eq!(reason, "Safety order #3");
        }
        other => panic!("expected the persisted DCA ledger to request SO #3: {other:?}"),
    }
}

#[tokio::test]
async fn one_shot_dispatch_preserves_persisted_exit_state() {
    let pg = seeded_database().await;
    let rows = zenith::trader_state_loaders::load_open_positions(&pg.pool, 7)
        .await
        .expect("scoped open positions load");
    let persisted = rows.iter().find(|row| row.id == 700).expect("position 700");
    assert_eq!(persisted.entry_stop_loss, Some(95.0));
    assert_eq!(persisted.trades.as_array().map(Vec::len), Some(1));

    let mut captured = snapshot(7, 70, "ETH-USD");
    captured.current_price = 90.0;

    let decision = evaluate_account_bot_product(&pg.pool, 7, 70, "ETH-USD", &mut captured)
        .await
        .expect("scoped position exit evaluation");
    assert!(
        matches!(decision, TraderIntent::Sell { .. }),
        "persisted entry stop must reach the canonical exit evaluator: {decision:?}"
    );
}

#[tokio::test]
async fn one_shot_dispatch_rejects_a_captured_snapshot_from_another_scope() {
    let pg = seeded_database().await;

    let error =
        evaluate_account_bot_product(&pg.pool, 7, 71, "ETH-USD", &mut snapshot(8, 80, "ETH-USD"))
            .await
            .expect_err("captured snapshot identity must match explicit request scope");
    assert!(matches!(error, RuntimeDecisionError::Scope(_)));
}
