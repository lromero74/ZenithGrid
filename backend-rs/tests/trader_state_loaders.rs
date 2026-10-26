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
//! `trading.pending_orders` has no `account_id` column, so the order loader is
//! scoped **through the position's account**. Tests run against a throwaway
//! PostgreSQL cluster loaded from `parity/schema.sql` — the exact prod schema.

mod pg;

use pg::{PgCluster, start_postgres};
use zenith::trader_state_loaders::{
    BotRow, OrderRow, PositionRow, load_bots, load_open_orders, load_open_positions,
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
async fn open_orders_loader_scopes_through_the_positions_account() {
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
