//! Account-scoped state loaders for the Rust trader runtime
//! (T-rust-state-loaders; docs/RUST_MIGRATION_PLAN.md "Open ToDos").
//!
//! HARD RULE (AGENTS.md, cross-account contamination): every query touching
//! `trading.bots`, `trading.positions` or `trading.pending_orders` filters
//! `account_id`. A loader must never bleed rows into a load for
//!   * another account of the **same user** (cross-account), nor
//!   * an account of a **different user** (cross-user), nor
//!   * rows whose `account_id` is NULL (fail closed).
//!
//! `trading.pending_orders` has no `account_id` column and two independent
//! foreign keys (`position_id`, `bot_id`) with no consistency constraint, so
//! the order loader validates **both** the position's and the order's own
//! bot's `account_id`, failing closed on a NULL or conflicting association.
//! Tests run against a throwaway PostgreSQL cluster loaded from
//! `parity/schema.sql` — the exact prod schema.

mod pg;

use pg::{PgCluster, start_postgres};
use std::sync::{Arc, Mutex};
use zenith::trader_state_loaders::{
    BotRow, CycleSnapshot, OrderRow, PositionRow, SnapshotIsolation, UnscopedOpenPosition,
    load_bots, load_cycle_snapshot, load_cycle_snapshot_with, load_cycle_snapshot_with_isolation,
    load_open_orders, load_open_positions,
};

/// Seed data (one statement per sqlx prepared query):
///   * user 1 (alice) owns accounts 10 and 11 — cross-ACCOUNT pairs,
///   * user 2 (bob) owns account 20        — cross-USER counterpart,
///   * bot/position 150/1500 have `account_id = NULL` — must never load.
const SEED: &[&str] = &[
    "INSERT INTO auth.users (id, email, hashed_password) VALUES
        (1, 'alice@example.com', 'x'),
        (2, 'bob@example.com', 'x')",
    "INSERT INTO trading.accounts (id, user_id, name, type) VALUES
        (10, 1, 'alice-main', 'exchange'),
        (11, 1, 'alice-second', 'exchange'),
        (20, 2, 'bob-main', 'exchange')",
    // last_signal_check pins Python monitor ordering: NULLS FIRST, then
    // timestamp asc, then id asc (100, 103+105 at 08:00, 102 at 12:00).
    "INSERT INTO trading.bots
        (id, user_id, account_id, name, exchange_type, is_active, strategy_type,
         strategy_config, product_id, last_signal_check) VALUES
        (100, 1, 10, 'alice-main-bot',      'coinbase', true,  'rsi', '{\"period\": 14}', 'ETH-USD', NULL),
        (102, 1, 10, 'alice-latest-check',  'coinbase', true,  'rsi', NULL, 'ETH-USD', '2026-10-26 12:00:00'),
        (103, 1, 10, 'alice-old-check',     'coinbase', true,  'dca', NULL, 'BTC-USD', '2026-10-26 08:00:00'),
        (105, 1, 10, 'alice-tie-broken-by-id', 'coinbase', false, 'dca', NULL, 'SOL-USD', '2026-10-26 08:00:00'),
        (101, 1, 11, 'alice-second-acct-bot', 'coinbase', true, 'rsi', NULL, 'ETH-USD', '2026-10-26 09:00:00'),
        (200, 2, 20, 'bob-bot',             'coinbase', true,  'rsi', NULL, 'ETH-USD', '2026-10-26 07:00:00'),
        (150, 1, NULL, 'orphan-bot',        'coinbase', true,  'rsi', NULL, 'ETH-USD', NULL)",
    "INSERT INTO trading.positions
        (id, bot_id, account_id, user_id, product_id, status, direction, exchange_type, opened_at) VALUES
        (1000, 100, 10,    1, 'ETH-USD', 'open',   'long', 'coinbase', '2026-10-26 06:00:00'),
        (1001, 100, 10,    1, 'BTC-USD', 'closed', 'long', 'coinbase', '2026-10-25 06:00:00'),
        (1010, 101, 11,    1, 'ETH-USD', 'open',   'long', 'coinbase', '2026-10-26 06:00:00'),
        (2000, 200, 20,    2, 'ETH-USD', 'open',   'long', 'coinbase', '2026-10-26 06:00:00'),
        (1500, 150, NULL,  1, 'SOL-USD', 'open',   'long', 'coinbase', '2026-10-26 06:00:00')",
    // Open statuses = Python OPEN_STATUSES ("pending", "partially_filled");
    // filled/canceled are terminal and must not load.
    "INSERT INTO trading.pending_orders
        (id, position_id, bot_id, order_id, product_id, side, order_type, limit_price,
         quote_amount, trade_type, status, created_at, reserved_amount_quote,
         reserved_amount_base, time_in_force, is_manual) VALUES
        (3000, 1000, 100, 'oa1', 'ETH-USD', 'BUY',  'LIMIT', 100.0, 50.0, 'base_order',
         'pending',          '2026-10-26 07:00:00', 50.0, 0.0, 'GTC', false),
        (3001, 1000, 100, 'oa2', 'ETH-USD', 'SELL', 'LIMIT', 200.0, 50.0, 'safety_order_1',
         'partially_filled', '2026-10-26 07:01:00', 0.0,  0.0, 'GTC', false),
        (3002, 1000, 100, 'oa3', 'ETH-USD', 'BUY',  'LIMIT', 100.0, 50.0, 'base_order',
         'filled',           '2026-10-26 07:02:00', 0.0,  0.0, 'GTC', false),
        (3003, 1000, 100, 'oa4', 'ETH-USD', 'BUY',  'LIMIT', 100.0, 50.0, 'safety_order_2',
         'canceled',         '2026-10-26 07:03:00', 0.0,  0.0, 'GTC', false),
        (3004, 1001, 100, 'oa5', 'BTC-USD', 'SELL', 'LIMIT', 50000.0, 25.0, 'base_order',
         'pending',          '2026-10-26 07:04:00', 25.0, 0.0, 'GTC', false),
        (3010, 1010, 101, 'ob1', 'ETH-USD', 'BUY',  'LIMIT', 100.0, 50.0, 'base_order',
         'pending',          '2026-10-26 07:00:00', 50.0, 0.0, 'GTC', false),
        (3020, 2000, 200, 'oc1', 'ETH-USD', 'BUY',  'LIMIT', 100.0, 50.0, 'base_order',
         'pending',          '2026-10-26 07:00:00', 50.0, 0.0, 'GTC', false),
        (3050, 1500, 150, 'oz1', 'SOL-USD', 'BUY',  'LIMIT', 10.0,  20.0, 'base_order',
         'pending',          '2026-10-26 07:00:00', 20.0, 0.0, 'GTC', false)",
    // Cross-FK conflict regressions (codex P2 #6279, orchestrator #6280):
    // trading.pending_orders has independent FKs to positions and bots and
    // NO consistency constraint, so an open order may name a bot owned by a
    // different account (or user, or none) than its position. Every one of
    // these must never load for ANY account.
    //   3005: position 1000 (account 10) + bot 101 (account 11, same user)
    //   3006: position 1000 (account 10) + bot 200 (account 20, other user)
    //   3007: position 1000 (account 10) + bot 150 (account NULL)
    //   3008: position 2000 (account 20) + bot 100 (account 10, other user)
    "INSERT INTO trading.pending_orders
        (id, position_id, bot_id, order_id, product_id, side, order_type, limit_price,
         quote_amount, trade_type, status, created_at, reserved_amount_quote,
         reserved_amount_base, time_in_force, is_manual) VALUES
        (3005, 1000, 101, 'oa6', 'ETH-USD', 'BUY', 'LIMIT', 100.0, 50.0, 'base_order',
         'pending', '2026-10-26 07:05:00', 50.0, 0.0, 'GTC', false),
        (3006, 1000, 200, 'oa7', 'ETH-USD', 'BUY', 'LIMIT', 100.0, 50.0, 'base_order',
         'pending', '2026-10-26 07:06:00', 50.0, 0.0, 'GTC', false),
        (3007, 1000, 150, 'oa8', 'ETH-USD', 'BUY', 'LIMIT', 100.0, 50.0, 'base_order',
         'pending', '2026-10-26 07:07:00', 50.0, 0.0, 'GTC', false),
        (3008, 2000, 100, 'oc2', 'ETH-USD', 'BUY', 'LIMIT', 100.0, 50.0, 'base_order',
         'pending', '2026-10-26 07:08:00', 50.0, 0.0, 'GTC', false)",
];

async fn exec(pool: &sqlx::PgPool, sql: &str) {
    sqlx::query(sql)
        .execute(pool)
        .await
        .unwrap_or_else(|e| panic!("seed failed: {sql}\n{e}"));
}

async fn seeded_cluster() -> PgCluster {
    let pg = start_postgres().await;
    for stmt in SEED {
        exec(&pg.pool, stmt).await;
    }
    pg
}

fn bot_ids(rows: Vec<BotRow>) -> Vec<i32> {
    rows.into_iter().map(|r| r.id).collect()
}

fn position_ids(rows: Vec<PositionRow>) -> Vec<i32> {
    rows.into_iter().map(|r| r.id).collect()
}

fn order_ids(rows: Vec<OrderRow>) -> Vec<i32> {
    rows.into_iter().map(|r| r.id).collect()
}

// ── bots ────────────────────────────────────────────────────────────────────

#[tokio::test]
async fn bots_loader_is_scoped_by_account_within_and_across_users() {
    let pg = seeded_cluster().await;

    // Account 10 (alice): exactly her bots for account 10, in Python monitor
    // order (last_signal_check ASC NULLS FIRST, id ASC): NULL, 08:00 (103,
    // then 105 by id tie-break), 12:00 (102) — note 102 sorts last although
    // its id would sort second.
    let bots = load_bots(&pg.pool, 10).await.expect("load_bots(10)");
    let ids = bot_ids(bots.clone());
    assert_eq!(
        ids,
        vec![100, 103, 105, 102],
        "account 10 bots missing/misordered"
    );

    // Cross-ACCOUNT bleed (alice owns accounts 10 and 11).
    assert!(
        !ids.contains(&101),
        "cross-account bleed: bot 101 (account 11) returned for account 10: {ids:?}"
    );
    // Cross-USER bleed (bob's bot 200).
    assert!(
        !ids.contains(&200),
        "cross-user bleed: bot 200 (user 2) returned for account 10: {ids:?}"
    );
    // NULL-account rows fail closed.
    assert!(
        !ids.contains(&150),
        "NULL-account bot 150 returned for account 10: {ids:?}"
    );

    // Column mapping round-trip (json, bool, text, timestamp).
    let b = bots.iter().find(|b| b.id == 100).expect("bot 100");
    assert_eq!(b.name.as_deref(), Some("alice-main-bot"));
    assert_eq!(b.exchange_type, "coinbase");
    assert_eq!(b.is_active, Some(true));
    assert_eq!(b.strategy_config, Some(serde_json::json!({"period": 14})));
    assert_eq!(b.product_id.as_deref(), Some("ETH-USD"));
    assert_eq!(b.account_id, Some(10));
    assert_eq!(b.user_id, Some(1));
    assert_eq!(b.last_signal_check, None);

    // Account 11 (same user, other account): only its own bot.
    let other = bot_ids(load_bots(&pg.pool, 11).await.expect("load_bots(11)"));
    assert_eq!(other, vec![101], "account 11 must see only its own bot");
    assert!(
        !other.contains(&100),
        "cross-account bleed: bot 100 (account 10) returned for account 11: {other:?}"
    );

    // Account 20 (bob): only his bot — cross-user isolation both ways.
    let bobs = bot_ids(load_bots(&pg.pool, 20).await.expect("load_bots(20)"));
    assert_eq!(bobs, vec![200], "account 20 must see only its own bot");

    // Unknown account: empty, not an error.
    let unknown = load_bots(&pg.pool, 999).await.expect("load_bots(999)");
    assert!(unknown.is_empty(), "unknown account must load nothing");
}

// ── open positions ──────────────────────────────────────────────────────────

#[tokio::test]
async fn open_positions_loader_is_scoped_by_account_and_status() {
    let pg = seeded_cluster().await;

    // Account 10: only its OPEN position (1001 is closed).
    let rows = load_open_positions(&pg.pool, 10)
        .await
        .expect("load_open_positions(10)");
    let ids = position_ids(rows.clone());
    assert_eq!(ids, vec![1000], "account 10 open positions wrong");
    assert!(
        !ids.contains(&1010),
        "cross-account bleed: position 1010 (account 11) returned for account 10: {ids:?}"
    );
    assert!(
        !ids.contains(&2000),
        "cross-user bleed: position 2000 (user 2) returned for account 10: {ids:?}"
    );
    assert!(
        !ids.contains(&1500),
        "NULL-account position 1500 returned for account 10: {ids:?}"
    );

    let p = rows.iter().find(|r| r.id == 1000).expect("position 1000");
    assert_eq!(p.status.as_deref(), Some("open"));
    assert_eq!(p.product_id.as_deref(), Some("ETH-USD"));
    assert_eq!(p.direction.as_deref(), Some("long"));
    assert_eq!(p.exchange_type, "coinbase");
    assert_eq!(p.account_id, Some(10));
    assert_eq!(p.bot_id, Some(100));
    assert_eq!(p.user_id, Some(1));

    // Account 11 (same user): its own open position only.
    let other = position_ids(
        load_open_positions(&pg.pool, 11)
            .await
            .expect("load_open_positions(11)"),
    );
    assert_eq!(other, vec![1010], "account 11 must see only its own");

    // Account 20 (bob): his own only.
    let bobs = position_ids(
        load_open_positions(&pg.pool, 20)
            .await
            .expect("load_open_positions(20)"),
    );
    assert_eq!(bobs, vec![2000], "account 20 must see only its own");

    // Unknown account: empty.
    let unknown = load_open_positions(&pg.pool, 999)
        .await
        .expect("load_open_positions(999)");
    assert!(unknown.is_empty(), "unknown account must load nothing");
}

// ── open orders ─────────────────────────────────────────────────────────────

#[tokio::test]
async fn open_orders_loader_scopes_through_position_and_bot_account() {
    let pg = seeded_cluster().await;

    // Account 10 has two open orders on position 1000 (pending,
    // partially_filled) plus 3004 pending on CLOSED position 1001 — Python
    // loads open-status orders regardless of position status (the
    // reconciliation/auto-cancel paths need them). Terminal statuses
    // filled (3002) and canceled (3003) must not load.
    let rows = load_open_orders(&pg.pool, 10)
        .await
        .expect("load_open_orders(10)");
    let ids = order_ids(rows.clone());
    assert_eq!(ids, vec![3000, 3001, 3004], "account 10 open orders wrong");
    assert!(
        !ids.contains(&3010),
        "cross-account bleed: order 3010 (account 11) returned for account 10: {ids:?}"
    );
    assert!(
        !ids.contains(&3020),
        "cross-user bleed: order 3020 (user 2) returned for account 10: {ids:?}"
    );
    assert!(
        !ids.contains(&3050),
        "NULL-account order 3050 returned for account 10: {ids:?}"
    );

    let o = rows.iter().find(|r| r.id == 3000).expect("order 3000");
    assert_eq!(o.order_id, "oa1");
    assert_eq!(o.position_id, 1000);
    assert_eq!(o.bot_id, 100);
    assert_eq!(o.side, "BUY");
    assert_eq!(o.order_type, "LIMIT");
    assert_eq!(o.status, "pending");
    assert_eq!(o.product_id, "ETH-USD");
    assert_eq!(o.limit_price, 100.0);
    assert_eq!(o.quote_amount, 50.0);
    assert_eq!(o.reserved_amount_quote, 50.0);
    assert_eq!(o.time_in_force, "GTC");
    assert!(!o.is_manual);
    assert_eq!(rows[1].status, "partially_filled");

    // Account 11 (same user, other account): scoped through ITS position.
    let other = order_ids(
        load_open_orders(&pg.pool, 11)
            .await
            .expect("load_open_orders(11)"),
    );
    assert_eq!(other, vec![3010], "account 11 must see only its own");

    // Account 20 (bob): his own only.
    let bobs = order_ids(
        load_open_orders(&pg.pool, 20)
            .await
            .expect("load_open_orders(20)"),
    );
    assert_eq!(bobs, vec![3020], "account 20 must see only its own");

    // Unknown account: empty.
    let unknown = load_open_orders(&pg.pool, 999)
        .await
        .expect("load_open_orders(999)");
    assert!(unknown.is_empty(), "unknown account must load nothing");
}

/// Regression for codex P2 #6279 / orchestrator #6280: the order loader used
/// to scope ONLY through `position.account_id`, ignoring the order's own
/// `bot_id` account. `pending_orders` has independent FKs and no consistency
/// constraint, so an open order whose bot belongs to another account (or to
/// none) leaked into the load. Scope must be validated on BOTH ends and fail
/// closed on a NULL or conflicting association.
#[tokio::test]
async fn open_orders_fail_closed_when_the_orders_bot_account_conflicts() {
    let pg = seeded_cluster().await;

    async fn loaded(account: i32, pg: &PgCluster) -> Vec<i32> {
        order_ids(
            load_open_orders(&pg.pool, account)
                .await
                .unwrap_or_else(|e| panic!("load_open_orders({account}): {e}")),
        )
    }

    // 3005: same USER, other ACCOUNT — position 1000 is account 10, its bot
    // 101 is account 11. Neither account may see it: for 10 the bot is
    // foreign, for 11 the position is foreign.
    assert!(
        !loaded(10, &pg).await.contains(&3005),
        "cross-account bleed: order 3005 (bot 101 of account 11) loaded for account 10"
    );
    assert!(
        !loaded(11, &pg).await.contains(&3005),
        "conflicting association leaked: order 3005 (position of account 10) loaded for account 11"
    );

    // 3006: different USER — position 1000 is alice's account 10, bot 200 is
    // bob's account 20.
    assert!(
        !loaded(10, &pg).await.contains(&3006),
        "cross-user bleed: order 3006 (bot 200 of user 2) loaded for account 10"
    );
    assert!(
        !loaded(20, &pg).await.contains(&3006),
        "conflicting association leaked: order 3006 (position of account 10) loaded for account 20"
    );

    // 3007: the order's bot has account_id NULL — must fail closed, never
    // fall back to the position's scope alone.
    assert!(
        !loaded(10, &pg).await.contains(&3007),
        "fail-closed violated: order 3007 (NULL-account bot 150) loaded for account 10"
    );

    // 3008: the mirror direction — position 2000 is bob's account 20, bot 100
    // is alice's account 10.
    assert!(
        !loaded(20, &pg).await.contains(&3008),
        "cross-user bleed: order 3008 (bot 100 of user 1) loaded for account 20"
    );
    assert!(
        !loaded(10, &pg).await.contains(&3008),
        "conflicting association leaked: order 3008 (position of account 20) loaded for account 10"
    );

    // The four conflict rows must not show up anywhere else either.
    for account in [10, 11, 20, 999] {
        let ids = loaded(account, &pg).await;
        for conflict in [3005, 3006, 3007, 3008] {
            assert!(
                !ids.contains(&conflict),
                "conflict order {conflict} loaded for account {account}: {ids:?}"
            );
        }
    }

    // Scopes that DO agree still load, including an open-status order on a
    // CLOSED position (Python reconciliation needs it): 3004 sits on closed
    // position 1001 with bot 100, all account 10.
    assert_eq!(
        loaded(10, &pg).await,
        vec![3000, 3001, 3004],
        "orders with agreeing scopes (incl. closed-position 3004) must still load"
    );
    assert!(loaded(10, &pg).await.contains(&3004));
    assert_eq!(loaded(11, &pg).await, vec![3010]);
    assert_eq!(loaded(20, &pg).await, vec![3020]);
}

// ── cycle snapshot (one REPEATABLE READ READ ONLY transaction) ───────────────

fn snapshot_bot_ids(s: &CycleSnapshot) -> Vec<i32> {
    s.bots.iter().map(|b| b.id).collect()
}

fn snapshot_position_ids(s: &CycleSnapshot) -> Vec<i32> {
    s.open_positions.iter().map(|p| p.id).collect()
}

#[tokio::test]
async fn cycle_snapshot_is_scoped_by_account_across_same_user_and_other_user() {
    let pg = seeded_cluster().await;

    let a10 = load_cycle_snapshot(&pg.pool, 10)
        .await
        .expect("snapshot 10");
    assert_eq!(a10.account_id, 10);
    assert_eq!(snapshot_bot_ids(&a10), vec![100, 103, 105, 102]);
    assert_eq!(snapshot_position_ids(&a10), vec![1000]);
    assert!(!a10.is_paper, "NULL paper flag must read as non-paper");

    // Same user, second account: only its own rows.
    let a11 = load_cycle_snapshot(&pg.pool, 11)
        .await
        .expect("snapshot 11");
    assert_eq!(snapshot_bot_ids(&a11), vec![101]);
    assert_eq!(snapshot_position_ids(&a11), vec![1010]);

    // Different user: only its own rows.
    let a20 = load_cycle_snapshot(&pg.pool, 20)
        .await
        .expect("snapshot 20");
    assert_eq!(snapshot_bot_ids(&a20), vec![200]);
    assert_eq!(snapshot_position_ids(&a20), vec![2000]);

    // NULL-account bot/position never load; unknown account is empty.
    for snap in [&a10, &a11, &a20] {
        assert!(!snapshot_bot_ids(snap).contains(&150));
        assert!(!snapshot_position_ids(snap).contains(&1500));
    }
    let none = load_cycle_snapshot(&pg.pool, 999)
        .await
        .expect("snapshot 999");
    assert!(none.bots.is_empty() && none.open_positions.is_empty());
    assert!(none.unscoped_open_positions.is_empty() && !none.is_paper);
}

#[tokio::test]
async fn cycle_snapshot_reports_null_account_positions_only_as_unscoped_markers() {
    let pg = seeded_cluster().await;
    exec(
        &pg.pool,
        "INSERT INTO trading.positions
            (id, bot_id, account_id, user_id, product_id, status, direction, exchange_type, opened_at)
         VALUES (1600, 100, NULL, 1, 'SOL-USD', 'open', 'long', 'coinbase', '2026-10-26 06:30:00'),
                (1601, 100, NULL, 1, 'SOL-USD', 'closed', 'long', 'coinbase', '2026-10-26 06:30:00')",
    )
    .await;

    let a10 = load_cycle_snapshot(&pg.pool, 10)
        .await
        .expect("snapshot 10");
    assert!(!snapshot_position_ids(&a10).contains(&1600));
    assert_eq!(
        a10.unscoped_open_positions,
        vec![UnscopedOpenPosition {
            bot_id: 100,
            product_id: Some("SOL-USD".into())
        }]
    );
    // Bot 100 belongs to account 10: another account (same user or not) sees nothing.
    for other in [11, 20] {
        let snap = load_cycle_snapshot(&pg.pool, other)
            .await
            .expect("snapshot");
        assert!(
            snap.unscoped_open_positions.is_empty(),
            "bleed into {other}"
        );
    }
}

#[tokio::test]
async fn cycle_snapshot_transaction_is_repeatable_read_and_read_only() {
    let pg = seeded_cluster().await;
    let seen = Arc::new(Mutex::new(Vec::<String>::new()));
    let sink = seen.clone();
    load_cycle_snapshot_with(
        &pg.pool,
        10,
        Box::new(move |conn| {
            Box::pin(async move {
                for setting in ["transaction_isolation", "transaction_read_only"] {
                    let value: String = sqlx::query_scalar(&format!("SHOW {setting}"))
                        .fetch_one(&mut *conn)
                        .await
                        .expect("SHOW");
                    sink.lock().unwrap().push(value);
                }
            })
        }),
    )
    .await
    .expect("snapshot");
    assert_eq!(*seen.lock().unwrap(), vec!["repeatable read", "on"]);
}

#[tokio::test]
async fn cycle_snapshot_transaction_rejects_writes() {
    let pg = seeded_cluster().await;
    let code = Arc::new(Mutex::new(None::<String>));
    let sink = code.clone();
    let result = load_cycle_snapshot_with(
        &pg.pool,
        10,
        Box::new(move |conn| {
            Box::pin(async move {
                let error = sqlx::query("UPDATE trading.bots SET name = 'x' WHERE id = 100")
                    .execute(&mut *conn)
                    .await
                    .expect_err("write inside the loader transaction must fail");
                *sink.lock().unwrap() = error
                    .as_database_error()
                    .and_then(|e| e.code().map(|c| c.to_string()));
            })
        }),
    )
    .await;
    // 25006 = read_only_sql_transaction; the aborted transaction then fails the load.
    assert_eq!(code.lock().unwrap().as_deref(), Some("25006"));
    assert!(result.is_err());
    let name: Option<String> = sqlx::query_scalar("SELECT name FROM trading.bots WHERE id = 100")
        .fetch_one(&pg.pool)
        .await
        .expect("name");
    assert_eq!(name.as_deref(), Some("alice-main-bot"));
}

/// Commit, from a second connection, a NEW bot and an open position of that
/// bot (account 10) after the loader's bots statement ran.
fn commit_new_bot_and_position(pool: sqlx::PgPool) -> BetweenFn {
    Box::new(move |_conn| {
        Box::pin(async move {
            exec(
                &pool,
                "INSERT INTO trading.bots
                    (id, user_id, account_id, name, exchange_type, is_active, strategy_type, product_id)
                 VALUES (106, 1, 10, 'late-bot', 'coinbase', true, 'rsi', 'ETH-USD')",
            )
            .await;
            exec(
                &pool,
                "INSERT INTO trading.positions
                    (id, bot_id, account_id, user_id, product_id, status, direction, exchange_type, opened_at)
                 VALUES (1700, 106, 10, 1, 'ETH-USD', 'open', 'long', 'coinbase', '2026-10-26 07:00:00')",
            )
            .await;
        })
    })
}

type BetweenFn = zenith::trader_state_loaders::BetweenStatements<'static>;

/// A snapshot is coherent when every open position's bot is in the bot set.
fn orphan_positions(snap: &CycleSnapshot) -> Vec<i32> {
    let bots = snapshot_bot_ids(snap);
    snap.open_positions
        .iter()
        .filter(|p| p.bot_id.is_none_or(|b| !bots.contains(&b)))
        .map(|p| p.id)
        .collect()
}

#[tokio::test]
async fn cycle_snapshot_is_stable_while_another_connection_commits_between_statements() {
    let pg = seeded_cluster().await;
    let snap = load_cycle_snapshot_with(&pg.pool, 10, commit_new_bot_and_position(pg.pool.clone()))
        .await
        .expect("snapshot");
    // The commit really happened...
    let fresh = load_cycle_snapshot(&pg.pool, 10).await.expect("fresh");
    assert!(snapshot_bot_ids(&fresh).contains(&106));
    assert!(snapshot_position_ids(&fresh).contains(&1700));
    // ...but the in-flight snapshot saw neither half of it.
    assert_eq!(snapshot_bot_ids(&snap), vec![100, 103, 105, 102]);
    assert_eq!(snapshot_position_ids(&snap), vec![1000]);
    assert!(orphan_positions(&snap).is_empty());
}

/// Negative control: the identical sequence through a READ COMMITTED loader
/// mixes database states (position 1700 without its bot), which is exactly
/// what the stable-snapshot test above would catch in a naive implementation.
#[tokio::test]
async fn read_committed_loader_mixes_states_so_the_stability_test_is_meaningful() {
    let pg = seeded_cluster().await;
    let snap = load_cycle_snapshot_with_isolation(
        &pg.pool,
        10,
        SnapshotIsolation::ReadCommitted,
        commit_new_bot_and_position(pg.pool.clone()),
    )
    .await
    .expect("snapshot");
    assert_eq!(snapshot_bot_ids(&snap), vec![100, 103, 105, 102]);
    assert!(snapshot_position_ids(&snap).contains(&1700));
    assert_eq!(orphan_positions(&snap), vec![1700]);
}

#[tokio::test]
async fn shadow_cycle_transaction_keeps_one_read_only_snapshot_across_loader_queries() {
    let pg = seeded_cluster().await;
    let pool = pg.pool.clone();
    // After the bots statement, another connection commits: it closes open
    // position 1000 (read by the later positions statement) and adds a
    // NULL-account open position on bot 100 (read by the last statement).
    let snap = load_cycle_snapshot_with(
        &pg.pool,
        10,
        Box::new(move |_conn| {
            Box::pin(async move {
                exec(
                    &pool,
                    "UPDATE trading.positions SET status = 'closed' WHERE id = 1000",
                )
                .await;
                exec(
                    &pool,
                    "INSERT INTO trading.positions
                        (id, bot_id, account_id, user_id, product_id, status, direction, exchange_type)
                     VALUES (1800, 100, NULL, 1, 'SOL-USD', 'open', 'long', 'coinbase')",
                )
                .await;
            })
        }),
    )
    .await
    .expect("snapshot");
    // The snapshot still shows the pre-commit state in every loader query.
    assert_eq!(snapshot_position_ids(&snap), vec![1000]);
    assert!(
        snap.unscoped_open_positions.is_empty(),
        "unscoped query must see the same point in time"
    );
    // The commits really happened.
    let fresh = load_cycle_snapshot(&pg.pool, 10).await.expect("fresh");
    assert!(snapshot_position_ids(&fresh).is_empty());
    assert_eq!(fresh.unscoped_open_positions.len(), 1);
}

#[tokio::test]
async fn unscoped_positions_loader_is_limited_to_the_owned_bot_account() {
    let pg = seeded_cluster().await;
    // NULL-account open positions on bots of account 10 (alice), account 11
    // (same user, other account), account 20 (bob) and the NULL-account bot.
    exec(
        &pg.pool,
        "INSERT INTO trading.positions
            (id, bot_id, account_id, user_id, product_id, status, direction, exchange_type) VALUES
            (1501, 100, NULL, 1, 'ETH-USD', 'open', 'long', 'coinbase'),
            (1502, 101, NULL, 1, 'ETH-USD', 'open', 'long', 'coinbase'),
            (1503, 200, NULL, 2, 'ETH-USD', 'open', 'long', 'coinbase')",
    )
    .await;
    // Position 1500 (seed) sits on NULL-account bot 150: owned by no account.
    for (account, bot) in [(10, 100), (11, 101), (20, 200)] {
        let snap = load_cycle_snapshot(&pg.pool, account)
            .await
            .expect("snapshot");
        assert_eq!(
            snap.unscoped_open_positions,
            vec![UnscopedOpenPosition {
                bot_id: bot,
                product_id: Some("ETH-USD".into())
            }],
            "account {account} must see only its own bot's unscoped rows"
        );
    }
    let none = load_cycle_snapshot(&pg.pool, 999).await.expect("snapshot");
    assert!(none.unscoped_open_positions.is_empty());
}
