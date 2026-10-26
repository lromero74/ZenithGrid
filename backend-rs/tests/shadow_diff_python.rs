//! Python-side decision loader for the shadow parity diff
//! (T-rust-shadow-diff-harness; docs/RUST_MIGRATION_PLAN.md "Prove engine
//! shadow parity").
//!
//! READ-ONLY: every statement the loader issues is a SELECT. The tests below
//! seed a throwaway PostgreSQL cluster loaded from `parity/schema.sql` (the
//! exact production schema) and assert both what loads and that nothing was
//! written.
//!
//! The four decision families and their account anchors (none of
//! `signals` / `trades` / `order_history` carries `account_id`):
//!   signal      → signals → positions.account_id + bots.account_id
//!   sizing      → trades  → positions.account_id + bots.account_id
//!   order_intent→ order_history → bots.account_id (+ position when present)
//!   exit        → positions.closed_at in the day, positions + bots account

mod pg;

use std::collections::BTreeSet;

use pg::{PgCluster, start_postgres};
use serde_json::json;
use zenith::shadow_diff::{
    DecisionCategory, DecisionRecord, DiffReport, diff_day, load_journal, load_python_day,
};

use chrono::{NaiveDate, NaiveDateTime};

const DAY: &str = "2026-10-26";

/// Seed data. Conflict rows are the whole point: `pending_orders`-style
/// independent FKs with no consistency constraint, NULL scopes, cross-account
/// and cross-user counterparts, and day-boundary rows on both sides.
const SEED: &[&str] = &[
    r#"INSERT INTO auth.users (id, email, hashed_password) VALUES
        (1, 'alice@example.com', 'x'),
        (2, 'bob@example.com', 'x')"#,
    r#"INSERT INTO trading.accounts (id, user_id, name, type) VALUES
        (10, 1, 'alice-main', 'exchange'),
        (11, 1, 'alice-second', 'exchange'),
        (20, 2, 'bob-main', 'exchange')"#,
    r#"INSERT INTO trading.bots
        (id, user_id, account_id, name, exchange_type, is_active, product_id) VALUES
        (100, 1, 10,    'alice-main-bot',   'coinbase', true, 'ETH-USD'),
        (101, 1, 11,    'alice-second-bot', 'coinbase', true, 'ETH-USD'),
        (200, 2, 20,    'bob-bot',          'coinbase', true, 'ETH-USD'),
        (150, 1, NULL,  'orphan-bot',       'coinbase', true, 'SOL-USD')"#,
    // 1000/1010/2000/1500: open, in-day, one per scope (no exit record).
    // 1001: exits INSIDE the day. 1002/1003: exit one second either side of it.
    // 1999: position of account 10 whose BOT belongs to account 11 — conflict.
    r#"INSERT INTO trading.positions
        (id, bot_id, account_id, user_id, product_id, status, direction, exchange_type,
         opened_at, closed_at, exit_reason, exit_source, exit_trigger_reason, profit_quote) VALUES
        (1000, 100, 10,    1, 'ETH-USD',  'open',   'long', 'coinbase',
            '2026-10-26 06:00:00', NULL, NULL, NULL, NULL, NULL),
        (1001, 100, 10,    1, 'BTC-USD',  'closed', 'long', 'coinbase',
            '2026-10-25 06:00:00', '2026-10-26 09:30:00', 'take_profit', 'strategy', 'tp hit', 12.5),
        (1002, 100, 10,    1, 'SOL-USD',  'closed', 'long', 'coinbase',
            '2026-10-24 06:00:00', '2026-10-25 23:59:59', 'stop_loss', 'strategy', 'sl hit', -3.0),
        (1003, 100, 10,    1, 'DOGE-USD', 'closed', 'long', 'coinbase',
            '2026-10-25 06:00:00', '2026-10-27 00:00:00', 'manual', 'user', 'user close', 1.0),
        (1999, 101, 10,    1, 'AVAX-USD', 'closed', 'long', 'coinbase',
            '2026-10-25 06:00:00', '2026-10-26 10:00:00', 'take_profit', 'strategy', 'tp hit', 2.0),
        (1010, 101, 11,    1, 'ETH-USD',  'open',   'long', 'coinbase',
            '2026-10-26 06:00:00', NULL, NULL, NULL, NULL, NULL),
        (1011, 101, 11,    1, 'ETH-USD',  'closed', 'long', 'coinbase',
            '2026-10-25 06:00:00', '2026-10-26 10:00:00', 'take_profit', 'strategy', 'tp hit', 4.0),
        (2000, 200, 20,    2, 'ETH-USD',  'open',   'long', 'coinbase',
            '2026-10-26 06:00:00', NULL, NULL, NULL, NULL, NULL),
        (2001, 200, 20,    2, 'ETH-USD',  'closed', 'long', 'coinbase',
            '2026-10-25 06:00:00', '2026-10-26 10:00:00', 'take_profit', 'strategy', 'tp hit', 5.0),
        (1500, 150, NULL,  1, 'SOL-USD',  'open',   'long', 'coinbase',
            '2026-10-26 06:00:00', NULL, NULL, NULL, NULL, NULL),
        (1501, 150, NULL,  1, 'SOL-USD',  'closed', 'long', 'coinbase',
            '2026-10-25 06:00:00', '2026-10-26 10:00:00', 'take_profit', 'strategy', 'tp hit', 6.0)"#,
    // Signals: 1/3/5/11 in scope for account 10; 2 and 4 straddle the day;
    // 6/7/8 are other scopes; 9 is the conflicting-bot row; 10 has no position.
    r#"INSERT INTO trading.signals
        (id, position_id, "timestamp", signal_type, action_taken, reason, price) VALUES
        (1,  1000, '2026-10-26 06:05:00', 'macd', 'buy',  'macd crossover',   2500.5),
        (2,  1000, '2026-10-25 23:59:59', 'macd', 'buy',  'previous day',     2500.5),
        (3,  1000, '2026-10-26 23:59:59', 'macd', 'sell', 'last second',      2600.0),
        (4,  1000, '2026-10-27 00:00:00', 'macd', 'buy',  'next day',         2600.0),
        (5,  1000, '2026-10-26 00:00:00', 'macd', 'buy',  'first second',     2400.0),
        (6,  1010, '2026-10-26 07:00:00', 'macd', 'buy',  'account 11',       2500.0),
        (7,  2000, '2026-10-26 07:00:00', 'macd', 'buy',  'account 20',       2500.0),
        (8,  1500, '2026-10-26 07:00:00', 'macd', 'buy',  'null account',     2500.0),
        (9,  1999, '2026-10-26 07:00:00', 'macd', 'buy',  'conflicting bot',  2500.0),
        (10, NULL, '2026-10-26 07:00:00', 'macd', 'buy',  'no position',      2500.0),
        (11, 1001, '2026-10-26 09:00:00', 'macd', 'sell', 'exit signal',      3000.0)"#,
    // Trades: 1/2 in scope; 3 previous day; 4-7 other/conflicting scopes.
    r#"INSERT INTO trading.trades
        (id, position_id, "timestamp", side, quote_amount, base_amount, price, trade_type,
         order_id, dca_levels, fee_quote, trigger_reason) VALUES
        (1, 1000, '2026-10-26 06:10:00', 'BUY', 50.0, 0.02, 2500.0, 'base_order',
            't1', 1, 0.0, 'signal'),
        (2, 1000, '2026-10-26 00:00:00', 'BUY', 25.0, 0.01, 2500.0, 'safety_order',
            't2', 2, 0.0, 'dca'),
        (3, 1000, '2026-10-25 12:00:00', 'BUY', 25.0, 0.01, 2500.0, 'safety_order',
            't3', 2, 0.0, 'previous day'),
        (4, 1010, '2026-10-26 07:00:00', 'BUY', 50.0, 0.02, 2500.0, 'base_order',
            't4', 1, 0.0, 'account 11'),
        (5, 2000, '2026-10-26 07:00:00', 'BUY', 50.0, 0.02, 2500.0, 'base_order',
            't5', 1, 0.0, 'account 20'),
        (6, 1500, '2026-10-26 07:00:00', 'BUY', 50.0, 0.02, 2500.0, 'base_order',
            't6', 1, 0.0, 'null account'),
        (7, 1999, '2026-10-26 07:00:00', 'BUY', 50.0, 0.02, 2500.0, 'base_order',
            't7', 1, 0.0, 'conflicting bot')"#,
    // order_history: 1/7 in scope; 2 previous day; 3/4 other accounts;
    // 5 NULL-account bot; 6 bot(acct 10)+position(acct 20) conflict;
    // 8 bot(acct 11)+position(acct 10) conflict in the other direction.
    r#"INSERT INTO trading.order_history
        (id, "timestamp", bot_id, position_id, product_id, side, order_type, trade_type,
         quote_amount, base_amount, price, status, order_id, error_message) VALUES
        (1, '2026-10-26 06:15:00', 100, 1000, 'ETH-USD',  'BUY',  'LIMIT', 'base_order',
            50.0, 0.02, 2500.0, 'filled',  'oh1', NULL),
        (2, '2026-10-25 12:00:00', 100, 1000, 'ETH-USD',  'BUY',  'LIMIT', 'base_order',
            50.0, 0.02, 2500.0, 'filled',  'oh2', NULL),
        (3, '2026-10-26 07:30:00', 101, 1010, 'ETH-USD',  'BUY',  'LIMIT', 'base_order',
            50.0, 0.02, 2500.0, 'filled',  'oh3', NULL),
        (4, '2026-10-26 07:30:00', 200, 2000, 'ETH-USD',  'BUY',  'LIMIT', 'base_order',
            50.0, 0.02, 2500.0, 'filled',  'oh4', NULL),
        (5, '2026-10-26 07:30:00', 150, 1500, 'SOL-USD',  'BUY',  'LIMIT', 'base_order',
            20.0, 0.50, 40.0,    'filled',  'oh5', NULL),
        (6, '2026-10-26 07:35:00', 100, 2000, 'ETH-USD',  'BUY',  'LIMIT', 'safety_order',
            25.0, 0.01, 2500.0, 'pending', 'oh6', NULL),
        (7, '2026-10-26 08:00:00', 100, NULL, 'BTC-USD',  'SELL', 'LIMIT', 'base_order',
            50.0, 0.001, 50000.0, 'canceled', 'oh7', NULL),
        (8, '2026-10-26 08:05:00', 101, 1000, 'ETH-USD',  'BUY',  'LIMIT', 'base_order',
            50.0, 0.02, 2500.0, 'pending', 'oh8', NULL)"#,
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

fn day() -> NaiveDate {
    NaiveDate::parse_from_str(DAY, "%Y-%m-%d").expect("day literal")
}

fn ts(s: &str) -> NaiveDateTime {
    NaiveDateTime::parse_from_str(s, "%Y-%m-%d %H:%M:%S").expect("timestamp literal")
}

fn key(r: &DecisionRecord) -> (DecisionCategory, i32, NaiveDateTime) {
    (r.category, r.bot_id, r.timestamp)
}

async fn load(pool: &sqlx::PgPool, account: i32) -> Vec<DecisionRecord> {
    load_python_day(pool, account, day())
        .await
        .unwrap_or_else(|e| panic!("load_python_day({account}): {e}"))
}

async fn count(pool: &sqlx::PgPool, table: &str) -> i64 {
    let q = format!("SELECT count(*) FROM {table}");
    sqlx::query_scalar::<_, i64>(&q)
        .fetch_one(pool)
        .await
        .unwrap_or_else(|e| panic!("count {table}: {e}"))
}

// ── scope: exactly one account, exactly one UTC day ─────────────────────────

#[tokio::test]
async fn python_day_loads_exactly_the_requested_account_and_day() {
    let pg = seeded_cluster().await;

    // Account 10, 2026-10-26: 4 signals + 2 sizing + 2 order intents + 1 exit.
    let rows = load(&pg.pool, 10).await;
    let keys: BTreeSet<_> = rows.iter().map(key).collect();
    let expected: BTreeSet<(DecisionCategory, i32, NaiveDateTime)> = [
        (DecisionCategory::Signal, 100, ts("2026-10-26 06:05:00")),
        (DecisionCategory::Signal, 100, ts("2026-10-26 23:59:59")),
        (DecisionCategory::Signal, 100, ts("2026-10-26 00:00:00")),
        (DecisionCategory::Signal, 100, ts("2026-10-26 09:00:00")),
        (DecisionCategory::Sizing, 100, ts("2026-10-26 06:10:00")),
        (DecisionCategory::Sizing, 100, ts("2026-10-26 00:00:00")),
        (
            DecisionCategory::OrderIntent,
            100,
            ts("2026-10-26 06:15:00"),
        ),
        (
            DecisionCategory::OrderIntent,
            100,
            ts("2026-10-26 08:00:00"),
        ),
        (DecisionCategory::Exit, 100, ts("2026-10-26 09:30:00")),
    ]
    .into_iter()
    .collect();
    assert_eq!(
        keys, expected,
        "account 10 on {DAY} loaded the wrong record set (got {keys:?})"
    );
    assert_eq!(rows.len(), expected.len(), "duplicate records returned");

    // Every record is scoped and bucketed correctly.
    for r in &rows {
        assert_eq!(r.account_id, 10, "cross-account record: {r:?}");
        assert_eq!(r.day, day(), "wrong day bucket: {r:?}");
        assert!(
            r.timestamp >= ts("2026-10-26 00:00:00") && r.timestamp <= ts("2026-10-26 23:59:59"),
            "record outside the requested day: {r:?}"
        );
    }

    // All four decision families the plan requires are represented.
    let cats: BTreeSet<_> = rows.iter().map(|r| r.category).collect();
    assert_eq!(
        cats,
        [
            DecisionCategory::Signal,
            DecisionCategory::Sizing,
            DecisionCategory::Exit,
            DecisionCategory::OrderIntent,
        ]
        .into_iter()
        .collect(),
        "all four families must be reported"
    );

    // Cross-ACCOUNT (same user) and cross-USER counterparts.
    let eleven = load(&pg.pool, 11).await;
    assert_eq!(
        eleven.iter().map(key).collect::<BTreeSet<_>>(),
        [
            (DecisionCategory::Signal, 101, ts("2026-10-26 07:00:00")),
            (DecisionCategory::Sizing, 101, ts("2026-10-26 07:00:00")),
            (
                DecisionCategory::OrderIntent,
                101,
                ts("2026-10-26 07:30:00")
            ),
            (DecisionCategory::Exit, 101, ts("2026-10-26 10:00:00")),
        ]
        .into_iter()
        .collect::<BTreeSet<_>>(),
        "account 11 must see exactly its own four records"
    );

    let twenty = load(&pg.pool, 20).await;
    assert_eq!(
        twenty.iter().map(key).collect::<BTreeSet<_>>(),
        [
            (DecisionCategory::Signal, 200, ts("2026-10-26 07:00:00")),
            (DecisionCategory::Sizing, 200, ts("2026-10-26 07:00:00")),
            (
                DecisionCategory::OrderIntent,
                200,
                ts("2026-10-26 07:30:00")
            ),
            (DecisionCategory::Exit, 200, ts("2026-10-26 10:00:00")),
        ]
        .into_iter()
        .collect::<BTreeSet<_>>(),
        "account 20 must see exactly its own four records"
    );

    // Unknown account: empty, not an error.
    assert!(
        load(&pg.pool, 999).await.is_empty(),
        "unknown account must load nothing"
    );
}

// ── fail closed: NULL, conflicting, and foreign associations ────────────────

#[tokio::test]
async fn python_day_fails_closed_on_null_and_conflicting_associations() {
    let pg = seeded_cluster().await;

    // Seed sanity: the conflict rows really are there and really are
    // inconsistent, so a passing assertion below is caused by the loader's
    // predicates and not by missing data.
    let conflicts: i64 = sqlx::query_scalar(
        "SELECT count(*) FROM trading.positions WHERE id = 1999 \
         AND account_id = 10 AND bot_id IN (SELECT id FROM trading.bots WHERE account_id = 11)",
    )
    .fetch_one(&pg.pool)
    .await
    .expect("conflict position");
    assert_eq!(conflicts, 1, "seed: position 1999 must be a real conflict");
    let order_conflicts: i64 = sqlx::query_scalar(
        "SELECT count(*) FROM trading.order_history \
         WHERE (id = 6 AND bot_id = 100 AND position_id = 2000) \
            OR (id = 8 AND bot_id = 101 AND position_id = 1000)",
    )
    .fetch_one(&pg.pool)
    .await
    .expect("conflict orders");
    assert_eq!(order_conflicts, 2, "seed: both order conflicts must exist");

    let rows = load(&pg.pool, 10).await;
    let bot_ids: BTreeSet<i32> = rows.iter().map(|r| r.bot_id).collect();
    assert_eq!(
        bot_ids,
        [100].into_iter().collect::<BTreeSet<_>>(),
        "a bot of another account (or of none) leaked: {bot_ids:?}"
    );
    let products: BTreeSet<&str> = rows.iter().map(|r| r.product_id.as_str()).collect();
    for forbidden in ["AVAX-USD", "SOL-USD", "DOGE-USD"] {
        assert!(
            !products.contains(forbidden),
            "product {forbidden} belongs to a foreign/NULL scope but loaded: {products:?}"
        );
    }

    // Cross-ACCOUNT row 1999 is invisible to BOTH accounts it straddles.
    for account in [10, 11] {
        let products: BTreeSet<String> = load(&pg.pool, account)
            .await
            .into_iter()
            .map(|r| r.product_id)
            .collect();
        assert!(
            !products.contains("AVAX-USD"),
            "conflicting position 1999 leaked into account {account}"
        );
    }

    // Cross-USER row 1999's bot is account 11 of user 1 — never account 20.
    let twenty_products: BTreeSet<String> = load(&pg.pool, 20)
        .await
        .into_iter()
        .map(|r| r.product_id)
        .collect();
    for forbidden in ["AVAX-USD", "BTC-USD", "SOL-USD", "DOGE-USD"] {
        assert!(
            !twenty_products.contains(forbidden),
            "foreign product {forbidden} leaked into account 20: {twenty_products:?}"
        );
    }

    // The NULL-account bot (150) and NULL-account position never load.
    for account in [10, 11, 20] {
        let bot_ids: BTreeSet<i32> = load(&pg.pool, account)
            .await
            .into_iter()
            .map(|r| r.bot_id)
            .collect();
        assert!(
            !bot_ids.contains(&150),
            "NULL-account bot 150 leaked into account {account}"
        );
    }

    // Both order_history conflict directions are excluded for both accounts.
    let ten_oi: BTreeSet<NaiveDateTime> = load(&pg.pool, 10)
        .await
        .into_iter()
        .filter(|r| r.category == DecisionCategory::OrderIntent)
        .map(|r| r.timestamp)
        .collect();
    assert!(
        !ten_oi.contains(&ts("2026-10-26 07:35:00")),
        "order 6 (bot 100, position of account 20) leaked into account 10"
    );
    assert!(
        !ten_oi.contains(&ts("2026-10-26 08:05:00")),
        "order 8 (bot 101, position of account 10) leaked into account 10"
    );
    let twenty_oi: BTreeSet<NaiveDateTime> = load(&pg.pool, 20)
        .await
        .into_iter()
        .filter(|r| r.category == DecisionCategory::OrderIntent)
        .map(|r| r.timestamp)
        .collect();
    assert!(
        !twenty_oi.contains(&ts("2026-10-26 07:35:00")),
        "order 6 leaked into account 20"
    );
    let eleven_oi: BTreeSet<NaiveDateTime> = load(&pg.pool, 11)
        .await
        .into_iter()
        .filter(|r| r.category == DecisionCategory::OrderIntent)
        .map(|r| r.timestamp)
        .collect();
    assert!(
        !eleven_oi.contains(&ts("2026-10-26 08:05:00")),
        "order 8 leaked into account 11"
    );
}

// ── the daily window is half-open and exact ─────────────────────────────────

#[tokio::test]
async fn python_day_window_is_half_open_and_exact() {
    let pg = seeded_cluster().await;
    let rows = load(&pg.pool, 10).await;

    let seen: BTreeSet<NaiveDateTime> = rows.iter().map(|r| r.timestamp).collect();

    // Boundaries INSIDE the day.
    assert!(
        seen.contains(&ts("2026-10-26 00:00:00")),
        "first second of the day must load"
    );
    assert!(
        seen.contains(&ts("2026-10-26 23:59:59")),
        "last second of the day must load"
    );

    // Boundaries OUTSIDE the day: signals, trades, order history and exits
    // all sit within one second of the window on both sides.
    let outside: [NaiveDateTime; 5] = [
        ts("2026-10-25 23:59:59"), // signal 2 + position 1002 exit
        ts("2026-10-27 00:00:00"), // signal 4 + position 1003 exit
        ts("2026-10-25 12:00:00"), // trade 3 + order_history 2
        ts("2026-10-24 06:00:00"),
        ts("2026-10-27 12:00:00"),
    ];
    for o in outside {
        assert!(
            !seen.contains(&o),
            "row at {o} is outside {DAY} but loaded: {seen:?}"
        );
    }

    // One day earlier and later are entirely separate: each holds exactly the
    // rows seeded at its own timestamps and nothing from {DAY}.
    let prev_day = day().pred_opt().expect("prev day");
    let prev = load_python_day(&pg.pool, 10, prev_day)
        .await
        .expect("previous day");
    assert_eq!(
        prev.iter().map(key).collect::<BTreeSet<_>>(),
        [
            (DecisionCategory::Signal, 100, ts("2026-10-25 23:59:59")),
            (DecisionCategory::Sizing, 100, ts("2026-10-25 12:00:00")),
            (
                DecisionCategory::OrderIntent,
                100,
                ts("2026-10-25 12:00:00")
            ),
            (DecisionCategory::Exit, 100, ts("2026-10-25 23:59:59")),
        ]
        .into_iter()
        .collect::<BTreeSet<_>>(),
        "2026-10-25 must hold exactly its own four rows (signal 2, trade 3, \
         order 2, exit of position 1002) and nothing from {DAY}"
    );
    assert!(
        prev.iter().all(|r| r.day == prev_day),
        "record bucketed into the wrong day"
    );

    let next_day = day().succ_opt().expect("next day");
    let next = load_python_day(&pg.pool, 10, next_day)
        .await
        .expect("next day");
    assert_eq!(
        next.iter().map(key).collect::<BTreeSet<_>>(),
        [
            (DecisionCategory::Signal, 100, ts("2026-10-27 00:00:00")),
            (DecisionCategory::Exit, 100, ts("2026-10-27 00:00:00")),
        ]
        .into_iter()
        .collect::<BTreeSet<_>>(),
        "2026-10-27 must hold exactly its own two rows (signal 4, exit of \
         position 1003) and nothing from {DAY}"
    );
    assert!(
        next.iter().all(|r| r.day == next_day),
        "record bucketed into the wrong day"
    );
}

// ── read-only: nothing is written ───────────────────────────────────────────

#[tokio::test]
async fn python_day_loader_writes_nothing() {
    let pg = seeded_cluster().await;
    let tables = [
        "trading.signals",
        "trading.trades",
        "trading.order_history",
        "trading.positions",
        "trading.bots",
    ];
    let before: Vec<i64> = {
        let mut v = Vec::new();
        for t in tables {
            v.push(count(&pg.pool, t).await);
        }
        v
    };

    load(&pg.pool, 10).await;
    load(&pg.pool, 11).await;
    load(&pg.pool, 20).await;
    load(&pg.pool, 999).await;

    for (t, b) in tables.iter().zip(before.iter()) {
        assert_eq!(
            count(&pg.pool, t).await,
            *b,
            "READ-ONLY violation: {t} row count changed"
        );
    }
}

// ── payloads: exact, JSON-serializable, diffable against the journal ────────

#[tokio::test]
async fn python_day_payloads_are_exact_and_json_serializable() {
    let pg = seeded_cluster().await;
    let rows = load(&pg.pool, 10).await;

    let find = |c: DecisionCategory, at: &str| {
        rows.iter()
            .find(|r| r.category == c && r.timestamp == ts(at))
            .unwrap_or_else(|| panic!("missing {c:?} at {at}"))
    };

    assert_eq!(
        find(DecisionCategory::Signal, "2026-10-26 06:05:00").payload,
        json!({
            "signal_type": "macd",
            "action_taken": "buy",
            "reason": "macd crossover",
            "price": 2500.5
        }),
        "signal payload mismatch"
    );
    assert_eq!(
        find(DecisionCategory::Sizing, "2026-10-26 06:10:00").payload,
        json!({
            "side": "BUY",
            "quote_amount": 50.0,
            "base_amount": 0.02,
            "price": 2500.0,
            "trade_type": "base_order",
            "dca_levels": 1,
            "trigger_reason": "signal"
        }),
        "sizing payload mismatch"
    );
    assert_eq!(
        find(DecisionCategory::OrderIntent, "2026-10-26 06:15:00").payload,
        json!({
            "side": "BUY",
            "order_type": "LIMIT",
            "trade_type": "base_order",
            "quote_amount": 50.0,
            "base_amount": 0.02,
            "price": 2500.0,
            "status": "filled"
        }),
        "order-intent payload mismatch"
    );
    assert_eq!(
        find(DecisionCategory::Exit, "2026-10-26 09:30:00").payload,
        json!({
            "status": "closed",
            "direction": "long",
            "exit_reason": "take_profit",
            "exit_source": "strategy",
            "exit_trigger_reason": "tp hit",
            "profit_quote": 12.5
        }),
        "exit payload mismatch"
    );

    // NULL columns are never invented: a record carries only the columns the
    // decision family actually has.
    let exit = find(DecisionCategory::Exit, "2026-10-26 09:30:00");
    assert!(exit.payload.get("entry_price").is_none());

    for r in &rows {
        let _ = serde_json::to_value(r)
            .unwrap_or_else(|e| panic!("not JSON-serializable: {e} — {r:?}"));
    }
}

// ── end to end: Python records and Rust journal records pair in the differ ──

#[tokio::test]
async fn python_records_and_rust_journal_records_pair_in_the_differ() {
    let pg = seeded_cluster().await;
    let python = load(&pg.pool, 10).await;
    assert_eq!(
        python.len(),
        9,
        "expected 9 Python decisions for account 10"
    );

    // Build a journal that agrees with Python on 8 records, disagrees on one,
    // and carries one extra Rust-only decision as the TAIL of its own group
    // (bot 100 / BTC-USD, whose only Python record is the 09:00 exit signal).
    let mut journal: Vec<String> = Vec::new();
    for (i, r) in python.iter().enumerate() {
        let mut line = serde_json::to_string(r).expect("serialize");
        if i == 0 {
            let mut changed = r.clone();
            changed.payload = json!({
                "signal_type": "macd",
                "action_taken": "sell",
                "reason": "macd crossover",
                "price": 2500.5
            });
            line = serde_json::to_string(&changed).expect("serialize mismatch");
        }
        journal.push(line);
    }
    let mut extra = python[3].clone();
    extra.timestamp = ts("2026-10-26 09:30:00");
    extra.payload = json!({
        "signal_type": "macd",
        "action_taken": "buy",
        "reason": "rust only",
        "price": 3100.0
    });
    journal.push(serde_json::to_string(&extra).expect("serialize extra"));

    let dir = tempfile::tempdir().expect("tempdir");
    let path = dir.path().join("decisions.jsonl");
    std::fs::write(&path, journal.join("\n") + "\n").expect("write journal");

    let rust = load_journal(&path, 10, day()).expect("load_journal");
    assert_eq!(rust.len(), 10, "journal must yield 9 agreeing + 1 extra");

    let report: DiffReport = diff_day(10, day(), &python, &rust).expect("diff_day");
    assert_eq!(report.account_id, 10);
    assert_eq!(report.day, day());

    let signal = report
        .category(DecisionCategory::Signal)
        .expect("signal category");
    assert_eq!(
        signal.mismatches.len(),
        1,
        "exactly one deliberate mismatch"
    );
    assert_eq!(signal.python_only.len(), 0, "no Python-only signals");
    assert_eq!(
        signal.rust_only.len(),
        1,
        "the extra Rust signal is only-Rust"
    );

    for c in [
        DecisionCategory::Sizing,
        DecisionCategory::Exit,
        DecisionCategory::OrderIntent,
    ] {
        let cat = report.category(c).expect("category present");
        assert_eq!(
            cat.mismatches.len(),
            0,
            "{c:?} must pair exactly: {:?}",
            cat.mismatches
        );
        assert_eq!(cat.python_only.len(), 0, "{c:?} python_only must be empty");
        assert_eq!(cat.rust_only.len(), 0, "{c:?} rust_only must be empty");
    }

    assert_eq!(report.total_mismatches(), 1, "only the deliberate mismatch");

    // The report itself is JSON-serializable (the daily artefact).
    let value = serde_json::to_value(&report).expect("report serializes");
    assert_eq!(value["account_id"], 10);
    assert!(value["categories"]["signal"]["mismatches"].is_array());
}
