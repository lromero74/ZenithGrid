//! Read-only account-scoped composition of database state and the pure intent dispatcher.

mod pg;

use pg::start_postgres;
use serde_json::Map;
use zenith::engine::strategy::intent::TraderIntent;
use zenith::trader_runtime::{
    CapturedDecisionSnapshot, RuntimeDecisionError, evaluate_account_bot_product,
};
use zenith::trader_state_loaders::load_cycle_snapshot;

/// Load one cycle snapshot for `account_id`, then evaluate one pair from it.
async fn evaluate(
    pool: &sqlx::PgPool,
    account_id: i32,
    bot_id: i32,
    product_id: &str,
    snapshot: &mut CapturedDecisionSnapshot,
) -> Result<TraderIntent, RuntimeDecisionError> {
    let cycle = load_cycle_snapshot(pool, account_id)
        .await
        .expect("cycle snapshot loads from the test database");
    evaluate_account_bot_product(&cycle, bot_id, product_id, snapshot)
}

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
        (70, 1, 7, 'paper-a-bot', 'coinbase', true, 'indicator_based', '{"enable_bidirectional": true}', 'ETH-USD'),
        (71, 1, 7, 'paper-a-flat-bot', 'coinbase', true, 'indicator_based', '{"enable_bidirectional": true}', 'ETH-USD'),
        (72, 1, 7, 'paper-a-dca-bot', 'coinbase', true, 'conditional_dca', '{"enable_bidirectional": true, "dca_target_reference": "last_buy", "max_safety_orders": 5, "price_deviation": 10.0}', 'ETH-USD'),
        (80, 1, 8, 'paper-b-bot', 'coinbase', true, 'indicator_based', '{"enable_bidirectional": true}', 'ETH-USD'),
        (90, 2, 9, 'paper-c-bot', 'coinbase', true, 'indicator_based', '{"enable_bidirectional": true}', 'ETH-USD')"#,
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

    let decision = evaluate(&pg.pool, 7, 71, "ETH-USD", &mut snapshot(7, 71, "ETH-USD"))
        .await
        .expect("scoped paper decision");
    assert!(
        matches!(decision, TraderIntent::NoAction { .. }),
        "empty strategy conditions should yield no entry intent: {decision:?}"
    );

    for (foreign_account, foreign_bot) in [(7, 80), (7, 90)] {
        let error = evaluate(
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

    let error = evaluate(&pg.pool, 7, 70, "ETH-USD", &mut snapshot(7, 70, "ETH-USD"))
        .await
        .expect_err("ambiguous position scope must refuse this runtime decision");
    assert!(
        matches!(error, RuntimeDecisionError::Scope(_)),
        "ambiguous position scope must be explicit: {error:?}"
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
    let error = evaluate(&pg.pool, 7, 70, "ETH-USD", &mut captured)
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
    let decision = evaluate(&pg.pool, 7, 72, "ETH-USD", &mut above_target)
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
    let decision = evaluate(&pg.pool, 7, 72, "ETH-USD", &mut at_target)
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

    let decision = evaluate(&pg.pool, 7, 70, "ETH-USD", &mut captured)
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

    let error = evaluate(&pg.pool, 7, 71, "ETH-USD", &mut snapshot(8, 80, "ETH-USD"))
        .await
        .expect_err("captured snapshot identity must match explicit request scope");
    assert!(matches!(error, RuntimeDecisionError::Scope(_)));
}

#[tokio::test]
async fn one_shot_dispatch_uses_the_open_positions_frozen_strategy_config() {
    let pg = seeded_database().await;
    sqlx::query(
        "INSERT INTO trading.bots
            (id, user_id, account_id, name, exchange_type, is_active, strategy_type,
             strategy_config, product_id)
         VALUES (73, 1, 7, 'frozen-config-bot', 'coinbase', true, 'conditional_dca',
                 '{\"enable_bidirectional\": true, \"max_safety_orders\": 3, \"price_deviation\": 10.0}',
                 'ETH-USD')",
    )
    .execute(&pg.pool)
    .await
    .expect("seed frozen-config bot");
    sqlx::query(
        "INSERT INTO trading.positions
            (id, bot_id, account_id, user_id, product_id, status, direction, exchange_type,
             average_buy_price, total_quote_spent, total_base_acquired, opened_at,
             strategy_config_snapshot)
         VALUES (703, 73, 7, 1, 'ETH-USD', 'open', 'long', 'coinbase', 100.0, 40.0, 0.4,
                 '2026-10-26 07:00:00',
                 '{\"enable_bidirectional\": true, \"max_safety_orders\": 3, \"price_deviation\": 2.0}')",
    )
    .execute(&pg.pool)
    .await
    .expect("seed frozen-config position");
    sqlx::query(
        "INSERT INTO trading.trades
            (id, position_id, \"timestamp\", side, quote_amount, base_amount, price, trade_type, dca_levels)
         VALUES (7003, 703, '2026-10-26 07:00:00', 'buy', 40.0, 0.4, 100.0, 'initial', 1)",
    )
    .execute(&pg.pool)
    .await
    .expect("seed frozen-config position trade");

    let mut captured = snapshot(7, 73, "ETH-USD");
    captured.balance = 100.0;
    captured.current_price = 97.0;
    captured
        .signal_data
        .insert("price".into(), serde_json::json!(97.0));
    let decision = evaluate(&pg.pool, 7, 73, "ETH-USD", &mut captured)
        .await
        .expect("frozen-config decision");
    match decision {
        TraderIntent::Buy { reason, .. } => assert!(
            reason.starts_with("Safety order #1"),
            "unexpected safety order reason: {reason}"
        ),
        other => panic!(
            "frozen 2% deviation must trigger SO #1 at 97; current 10% config would hold: {other:?}"
        ),
    }
}

#[tokio::test]
async fn one_shot_dispatch_refuses_unsupported_strategy_types() {
    let pg = seeded_database().await;
    for strategy_type in ["grid_trading", "bull_flag"] {
        sqlx::query("UPDATE trading.bots SET strategy_type = $1 WHERE id = 71")
            .bind(strategy_type)
            .execute(&pg.pool)
            .await
            .expect("set unsupported strategy type");
        let error = evaluate(&pg.pool, 7, 71, "ETH-USD", &mut snapshot(7, 71, "ETH-USD"))
            .await
            .expect_err("unsupported strategy must fail closed");
        assert!(
            matches!(error, RuntimeDecisionError::Configuration(_)),
            "{strategy_type} must not reach indicator dispatch: {error:?}"
        );
    }
}

#[tokio::test]
async fn one_shot_dispatch_refuses_matching_open_positions_with_null_account_scope() {
    let pg = seeded_database().await;
    sqlx::query(
        "INSERT INTO trading.positions
            (id, bot_id, account_id, user_id, product_id, status, direction, exchange_type)
         VALUES (710, 71, NULL, 1, 'ETH-USD', 'open', 'long', 'coinbase'),
                (810, 80, NULL, 1, 'ETH-USD', 'open', 'long', 'coinbase')",
    )
    .execute(&pg.pool)
    .await
    .expect("seed null-account positions");

    let error = evaluate(&pg.pool, 7, 71, "ETH-USD", &mut snapshot(7, 71, "ETH-USD"))
        .await
        .expect_err("matching null-account position must not look flat");
    assert!(
        matches!(error, RuntimeDecisionError::Scope(_)),
        "uncertain matching position scope must fail closed: {error:?}"
    );

    sqlx::query("DELETE FROM trading.positions WHERE id = 710")
        .execute(&pg.pool)
        .await
        .expect("remove matching null-account position for foreign-scope control");
    let foreign = evaluate(&pg.pool, 7, 71, "ETH-USD", &mut snapshot(7, 71, "ETH-USD"))
        .await
        .expect("another account's null-account position must not contaminate this account");
    assert!(matches!(foreign, TraderIntent::NoAction { .. }));
}

#[tokio::test]
async fn open_positions_loader_orders_newest_opened_position_first() {
    let pg = seeded_database().await;
    sqlx::query(
        "INSERT INTO trading.positions
            (id, bot_id, account_id, user_id, product_id, status, direction, exchange_type, opened_at)
         VALUES (704, 71, 7, 1, 'ETH-USD', 'open', 'long', 'coinbase', '2026-10-26 08:00:00')",
    )
    .execute(&pg.pool)
    .await
    .expect("seed newest position");
    let rows = zenith::trader_state_loaders::load_open_positions(&pg.pool, 7)
        .await
        .expect("load scoped open positions");
    let ids = rows.iter().map(|row| row.id).collect::<Vec<_>>();
    assert_eq!(ids, vec![704, 702, 700]);
}

#[tokio::test]
async fn one_shot_dispatch_refuses_same_bot_open_positions_without_product_scope() {
    let pg = seeded_database().await;
    sqlx::query(
        "INSERT INTO trading.positions
            (id, bot_id, account_id, user_id, product_id, status, direction, exchange_type)
         VALUES (711, 71, 7, 1, NULL, 'open', 'long', 'coinbase')",
    )
    .execute(&pg.pool)
    .await
    .expect("seed open position with unknown product");

    let error = evaluate(&pg.pool, 7, 71, "ETH-USD", &mut snapshot(7, 71, "ETH-USD"))
        .await
        .expect_err("same-bot open position without a product must fail closed");
    assert!(
        matches!(error, RuntimeDecisionError::Scope(_)),
        "missing position product scope must be explicit: {error:?}"
    );
}

#[tokio::test]
async fn one_shot_dispatch_ignores_other_bot_open_position_without_product_scope() {
    let pg = seeded_database().await;
    sqlx::query(
        "INSERT INTO trading.positions
            (id, bot_id, account_id, user_id, product_id, status, direction, exchange_type)
         VALUES (713, 70, 7, 1, NULL, 'open', 'long', 'coinbase')",
    )
    .execute(&pg.pool)
    .await
    .expect("seed same-account other-bot open position with unknown product");

    let decision = evaluate(&pg.pool, 7, 71, "ETH-USD", &mut snapshot(7, 71, "ETH-USD"))
        .await
        .expect("another bot's uncertain position must not refuse this decision");
    assert!(matches!(decision, TraderIntent::NoAction { .. }));
}

#[tokio::test]
async fn one_shot_dispatch_ignores_null_account_position_for_another_accounts_bot() {
    let pg = seeded_database().await;
    sqlx::query(
        "INSERT INTO trading.positions
            (id, bot_id, account_id, user_id, product_id, status, direction, exchange_type)
         VALUES (811, 80, NULL, 1, 'ETH-USD', 'open', 'long', 'coinbase')",
    )
    .execute(&pg.pool)
    .await
    .expect("seed another account bot's null-account position");

    let decision = evaluate(&pg.pool, 7, 71, "ETH-USD", &mut snapshot(7, 71, "ETH-USD"))
        .await
        .expect("another account's orphan must not contaminate this decision");
    assert!(matches!(decision, TraderIntent::NoAction { .. }));
}

#[tokio::test]
async fn one_shot_dispatch_ignores_null_account_position_for_another_bot_in_same_account() {
    let pg = seeded_database().await;
    sqlx::query(
        "INSERT INTO trading.positions
            (id, bot_id, account_id, user_id, product_id, status, direction, exchange_type)
         VALUES (712, 70, NULL, 1, 'ETH-USD', 'open', 'long', 'coinbase')",
    )
    .execute(&pg.pool)
    .await
    .expect("seed same account's other bot null-account position");

    let decision = evaluate(&pg.pool, 7, 71, "ETH-USD", &mut snapshot(7, 71, "ETH-USD"))
        .await
        .expect("another bot's orphan must not contaminate this decision");
    assert!(matches!(decision, TraderIntent::NoAction { .. }));
}

#[tokio::test]
async fn one_shot_dispatch_treats_empty_position_config_snapshot_as_frozen() {
    let pg = seeded_database().await;
    sqlx::query(
        "INSERT INTO trading.bots
            (id, user_id, account_id, name, exchange_type, is_active, strategy_type,
             strategy_config, product_id)
         VALUES (74, 1, 7, 'empty-frozen-config-bot', 'coinbase', true, 'conditional_dca',
                 '{\"enable_bidirectional\": true, \"max_safety_orders\": 3, \"price_deviation\": 10.0}',
                 'ETH-USD')",
    )
    .execute(&pg.pool)
    .await
    .expect("seed empty-snapshot bot");
    sqlx::query(
        "INSERT INTO trading.positions
            (id, bot_id, account_id, user_id, product_id, status, direction, exchange_type,
             average_buy_price, total_quote_spent, total_base_acquired, opened_at,
             strategy_config_snapshot)
         VALUES (705, 74, 7, 1, 'ETH-USD', 'open', 'long', 'coinbase', 100.0, 40.0, 0.4,
                 '2026-10-26 07:10:00', '{}')",
    )
    .execute(&pg.pool)
    .await
    .expect("seed empty frozen snapshot");
    sqlx::query(
        "INSERT INTO trading.trades
            (id, position_id, \"timestamp\", side, quote_amount, base_amount, price, trade_type, dca_levels)
         VALUES (7004, 705, '2026-10-26 07:10:00', 'buy', 40.0, 0.4, 100.0, 'initial', 1)",
    )
    .execute(&pg.pool)
    .await
    .expect("seed empty-snapshot position trade");

    let mut captured = snapshot(7, 74, "ETH-USD");
    captured.balance = 100.0;
    captured.current_price = 95.0;
    captured
        .signal_data
        .insert("price".into(), serde_json::json!(95.0));
    let decision = evaluate(&pg.pool, 7, 74, "ETH-USD", &mut captured)
        .await
        .expect("empty frozen snapshot decision");
    match decision {
        TraderIntent::Buy { reason, .. } => assert!(
            reason.starts_with("Safety order #1"),
            "unexpected safety order reason: {reason}"
        ),
        other => panic!(
            "empty frozen snapshot's 2% default must trigger at 95; current 10% bot config would hold: {other:?}"
        ),
    }
}

#[tokio::test]
async fn every_pair_of_one_cycle_evaluates_from_the_same_loaded_snapshot() {
    let pg = seeded_database().await;
    let cycle = load_cycle_snapshot(&pg.pool, 7)
        .await
        .expect("cycle snapshot");

    let mut first = snapshot(7, 70, "ETH-USD");
    first.current_price = 90.0;
    let before =
        evaluate_account_bot_product(&cycle, 70, "ETH-USD", &mut first).expect("first pair");
    assert!(matches!(before, TraderIntent::Sell { .. }), "{before:?}");

    // The database changes after the snapshot was taken: bot 72 is deactivated
    // and position 700 is closed. The loaded snapshot must not notice.
    for statement in [
        "UPDATE trading.bots SET is_active = false WHERE id = 72",
        "UPDATE trading.positions SET status = 'closed' WHERE id = 700",
    ] {
        sqlx::query(statement)
            .execute(&pg.pool)
            .await
            .expect("mutate");
    }
    let mut again = snapshot(7, 70, "ETH-USD");
    again.current_price = 90.0;
    let repeat = evaluate_account_bot_product(&cycle, 70, "ETH-USD", &mut again)
        .expect("same pair from the same snapshot");
    assert_eq!(format!("{before:?}"), format!("{repeat:?}"));
    let mut second = snapshot(7, 72, "ETH-USD");
    second.balance = 45.0;
    evaluate_account_bot_product(&cycle, 72, "ETH-USD", &mut second)
        .expect("bot 72 is still active in the loaded snapshot");

    // A fresh snapshot sees the new state.
    let fresh = load_cycle_snapshot(&pg.pool, 7).await.expect("fresh");
    let mut stale = snapshot(7, 72, "ETH-USD");
    let error = evaluate_account_bot_product(&fresh, 72, "ETH-USD", &mut stale)
        .expect_err("deactivated bot refused in a fresh snapshot");
    assert!(matches!(error, RuntimeDecisionError::Scope(_)), "{error:?}");
}

/// The old per-pair SQL treated a product as blank only when it was NULL or
/// `btrim(product_id) = ''`; `btrim` strips ASCII spaces only. Tabs, newlines
/// and NBSP are NOT blank and must not be refused as "no product scope".
#[tokio::test]
async fn blank_product_scope_matches_btrim_space_only_semantics() {
    let pg = seeded_database().await;
    for (product, refused) in [
        ("", true),
        ("   ", true),
        ("\t", false),
        ("\n", false),
        ("\u{a0}", false),
    ] {
        for account_scope in ["7", "NULL"] {
            sqlx::query(&format!(
                "INSERT INTO trading.positions
                    (id, bot_id, account_id, user_id, product_id, status, direction, exchange_type, opened_at)
                 VALUES (7100, 71, {account_scope}, 1, $1, 'open', 'long', 'coinbase', '2026-10-26 06:00:00')"
            ))
            .bind(product)
            .execute(&pg.pool)
            .await
            .expect("insert");
            let result =
                evaluate(&pg.pool, 7, 71, "ETH-USD", &mut snapshot(7, 71, "ETH-USD")).await;
            sqlx::query("DELETE FROM trading.positions WHERE id = 7100")
                .execute(&pg.pool)
                .await
                .expect("cleanup");
            let case = format!("product {product:?}, account_id {account_scope}");
            if refused {
                assert!(
                    matches!(result, Err(RuntimeDecisionError::Scope(_))),
                    "{case} must be refused: {result:?}"
                );
            } else {
                assert!(result.is_ok(), "{case} must not count as blank: {result:?}");
            }
        }
    }
}
