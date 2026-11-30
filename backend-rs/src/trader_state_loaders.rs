//! Account-scoped state loaders for the Rust trader runtime
//! (T-rust-state-loaders; docs/RUST_MIGRATION_PLAN.md "Open ToDos" →
//! "Build a database-backed Rust trader runtime"). `trader_runtime.rs` and
//! `shadow_runner.rs` call these loaders; the shadow cycle loads them once
//! through [`load_cycle_snapshot`] in one `REPEATABLE READ READ ONLY`
//! transaction (docs/RUST_TRADER_DISPATCH_WIRING.md increment 1).
//!
//! HARD RULE (AGENTS.md, cross-account contamination): **every** query in this
//! module filters `account_id`, so a load can never bleed rows across
//! accounts of the same user, across users, or pick up rows whose
//! `account_id` is NULL (fail closed):
//!
//! * `trading.bots` carries its own `account_id`.
//! * `trading.positions` carries its own `account_id`.
//! * `trading.pending_orders` has **no** `account_id`, so its scope is
//!   *derived* from two independent foreign keys — the order's own `bot_id`
//!   and its `position_id` — with **no consistency constraint** between them.
//!   The order loader therefore validates BOTH ends: `p.account_id = $1` AND
//!   `b.account_id = $1`. A NULL or conflicting association satisfies neither
//!   and is dropped (fail closed), instead of leaking a row whose bot belongs
//!   to another account or user of the requested scope.
//!
//! Secret columns (`wallet_private_key`, `rpc_url`, `webhook_token`) are
//! never selected; wiring extends the column list as the runtime needs more
//! (the queries themselves do not change).
//!
//! Python references:
//! * Bot order = `monitor/multi_bot_monitor.py::get_active_bots`
//!   (`ORDER BY last_signal_check ASC NULLS FIRST, id ASC`). This loader
//!   returns the account's whole bot set with `is_active` in the row; the
//!   runtime applies the active / managing-open-positions policy.
//! * Open order statuses = `trading_engine`/`services` `OPEN_STATUSES`
//!   `("pending", "partially_filled")`, matched exactly; terminal statuses
//!   (filled/canceled/…) do not load. Position `status` is NOT a filter here:
//!   Python's cancel/reconciliation paths load open orders on closed
//!   positions too.

use chrono::NaiveDateTime;
use serde_json::Value;
#[cfg(feature = "test-hooks")]
use sqlx::PgConnection;
use sqlx::{Connection, PgExecutor, PgPool};
#[cfg(feature = "test-hooks")]
use std::future::Future;
#[cfg(feature = "test-hooks")]
use std::pin::Pin;

/// One `trading.bots` row (secret columns such as `wallet_private_key` are
/// never selected).
#[derive(Debug, Clone, PartialEq, sqlx::FromRow, serde::Deserialize)]
pub struct BotRow {
    pub id: i32,
    pub user_id: Option<i32>,
    pub account_id: Option<i32>,
    pub name: Option<String>,
    pub is_active: Option<bool>,
    pub exchange_type: String,
    pub market_type: Option<String>,
    pub strategy_type: Option<String>,
    pub strategy_config: Option<Value>,
    pub product_id: Option<String>,
    pub product_ids: Option<Value>,
    pub check_interval_seconds: Option<i32>,
    pub last_signal_check: Option<NaiveDateTime>,
}

/// One `trading.positions` row for an **open** position.
#[derive(Debug, Clone, PartialEq, sqlx::FromRow, serde::Deserialize)]
pub struct PositionRow {
    pub id: i32,
    pub bot_id: Option<i32>,
    pub account_id: Option<i32>,
    pub user_id: Option<i32>,
    pub product_id: Option<String>,
    pub status: Option<String>,
    pub direction: Option<String>,
    pub exchange_type: String,
    pub opened_at: Option<NaiveDateTime>,
    pub entry_price: Option<f64>,
    pub average_buy_price: Option<f64>,
    pub short_average_sell_price: Option<f64>,
    pub total_quote_spent: Option<f64>,
    pub total_base_acquired: Option<f64>,
    pub short_total_sold_quote: Option<f64>,
    pub short_total_sold_base: Option<f64>,
    pub entry_fees_quote: Option<f64>,
    pub exit_fees_quote: Option<f64>,
    pub total_quote_received: Option<f64>,
    pub profit_quote: Option<f64>,
    pub max_quote_allowed: Option<f64>,
    pub entry_stop_loss: Option<f64>,
    pub entry_take_profit_target: Option<f64>,
    pub trailing_stop_loss_price: Option<f64>,
    pub trailing_tp_active: Option<bool>,
    pub highest_price_since_tp: Option<f64>,
    pub highest_price_since_entry: Option<f64>,
    pub tp_condition_armed: Option<bool>,
    pub previous_indicators: Option<Value>,
    pub product_type: Option<String>,
    pub leverage: Option<i32>,
    pub strategy_config_snapshot: Option<Value>,
    pub safety_order_plan: Option<Value>,
    pub trades: Value,
}

/// One `trading.pending_orders` row in an open status.
#[derive(Debug, Clone, PartialEq, sqlx::FromRow, serde::Deserialize)]
pub struct OrderRow {
    pub id: i32,
    pub position_id: i32,
    pub bot_id: i32,
    pub order_id: String,
    pub product_id: String,
    pub side: String,
    pub order_type: String,
    pub limit_price: f64,
    pub quote_amount: f64,
    pub base_amount: Option<f64>,
    pub trade_type: String,
    pub status: String,
    pub created_at: NaiveDateTime,
    pub filled_at: Option<NaiveDateTime>,
    pub filled_price: Option<f64>,
    pub filled_quote_amount: Option<f64>,
    pub filled_base_amount: Option<f64>,
    pub remaining_base_amount: Option<f64>,
    pub reserved_amount_quote: f64,
    pub reserved_amount_base: f64,
    pub time_in_force: String,
    pub is_manual: bool,
}

/// Every bot belonging to `account_id`, in the Python monitor's evaluation
/// order (`last_signal_check` ASC NULLS FIRST, then id). Rows with a NULL
/// `account_id` never load: `NULL = $1` is not true, so an unknown or NULL
/// scope yields an empty vec rather than someone else's bots.
pub async fn load_bots<'e>(db: impl PgExecutor<'e>, account_id: i32) -> sqlx::Result<Vec<BotRow>> {
    sqlx::query_as::<_, BotRow>(
        "SELECT b.id, b.user_id, b.account_id, b.name, b.is_active, b.exchange_type, \
                b.market_type, b.strategy_type, b.strategy_config, b.product_id, \
                b.product_ids, b.check_interval_seconds, b.last_signal_check \
         FROM trading.bots AS b \
         WHERE b.account_id = $1 \
         ORDER BY b.last_signal_check ASC NULLS FIRST, b.id ASC",
    )
    .bind(account_id)
    .fetch_all(db)
    .await
}

/// The account's open positions (`status = 'open'`), newest opened first,
/// matching Python's active-position selection order.
pub async fn load_open_positions<'e>(
    db: impl PgExecutor<'e>,
    account_id: i32,
) -> sqlx::Result<Vec<PositionRow>> {
    sqlx::query_as::<_, PositionRow>(
        "SELECT p.id, p.bot_id, p.account_id, p.user_id, p.product_id, p.status, \
                p.direction, p.exchange_type, p.opened_at, p.entry_price, \
                p.average_buy_price, p.short_average_sell_price, p.total_quote_spent, \
                p.total_base_acquired, p.short_total_sold_quote, p.short_total_sold_base, \
                p.entry_fees_quote, p.exit_fees_quote, p.total_quote_received, \
                p.profit_quote, p.max_quote_allowed, p.entry_stop_loss, \
                p.entry_take_profit_target, p.trailing_stop_loss_price, \
                p.trailing_tp_active, p.highest_price_since_tp, p.highest_price_since_entry, \
                p.tp_condition_armed, p.previous_indicators, p.product_type, p.leverage, \
                p.strategy_config_snapshot, p.safety_order_plan, \
                COALESCE((SELECT jsonb_agg(jsonb_build_object( \
                    'side', t.side, \
                    'timestamp', extract(epoch FROM t.\"timestamp\"), \
                    'price', t.price, \
                    'quote_amount', t.quote_amount, \
                    'dca_levels', t.dca_levels \
                ) ORDER BY t.id ASC) FROM trading.trades AS t WHERE t.position_id = p.id), \
                '[]'::jsonb) AS trades \
         FROM trading.positions AS p \
         WHERE p.account_id = $1 AND p.status = 'open' \
         ORDER BY p.opened_at DESC, p.id DESC",
    )
    .bind(account_id)
    .fetch_all(db)
    .await
}

/// The account's open orders (`OPEN_STATUSES`), id-ordered.
///
/// `pending_orders` has no `account_id` column and two independent foreign
/// keys (`position_id`, `bot_id`) with no consistency constraint, so scope is
/// validated on **both** ends:
///
/// * `p.account_id = $1` — the order's position belongs to the account, and
/// * `b.account_id = $1` — the order's own bot belongs to the same account.
///
/// A NULL or conflicting association matches neither predicate and never
/// loads (fail closed). An order whose bot lives in another account — or
/// another user's account — is dropped rather than leaked into either scope.
/// Open-status orders on CLOSED positions still load as long as both ends
/// agree (Python's cancel/reconciliation paths need them).
pub async fn load_open_orders<'e>(
    db: impl PgExecutor<'e>,
    account_id: i32,
) -> sqlx::Result<Vec<OrderRow>> {
    sqlx::query_as::<_, OrderRow>(
        "SELECT o.id, o.position_id, o.bot_id, o.order_id, o.product_id, o.side, \
                o.order_type, o.limit_price, o.quote_amount, o.base_amount, \
                o.trade_type, o.status, o.created_at, o.filled_at, o.filled_price, \
                o.filled_quote_amount, o.filled_base_amount, o.remaining_base_amount, \
                o.reserved_amount_quote, o.reserved_amount_base, o.time_in_force, \
                o.is_manual \
         FROM trading.pending_orders AS o \
         JOIN trading.positions AS p ON p.id = o.position_id \
         JOIN trading.bots AS b ON b.id = o.bot_id \
         WHERE p.account_id = $1 \
           AND b.account_id = $1 \
           AND o.status IN ('pending', 'partially_filled') \
         ORDER BY o.id ASC",
    )
    .bind(account_id)
    .fetch_all(db)
    .await
}

/// Exact query for [`load_paper_flag`], exposed so tests can assert it names
/// no secret column (`SELECT *` would silently sweep in `api_private_key`,
/// wallet material, and RPC credentials on schema changes).
pub const PAPER_FLAG_QUERY: &str =
    "SELECT id, is_paper_trading FROM trading.accounts WHERE id = $1";

/// Whether `account_id` is flagged paper trading. Unknown or missing accounts
/// read as non-paper (fail closed: the runner refuses anything it cannot
/// prove is a paper account).
pub async fn load_paper_flag<'e>(db: impl PgExecutor<'e>, account_id: i32) -> sqlx::Result<bool> {
    let row: Option<(i32, Option<bool>)> = sqlx::query_as(PAPER_FLAG_QUERY)
        .bind(account_id)
        .fetch_optional(db)
        .await?;
    Ok(row.is_some_and(|(_, flag)| flag.unwrap_or(false)))
}

/// An open position of one of the account's bots whose own `account_id` is
/// NULL. It never loads as a position (fail closed); the core only needs its
/// bot and product to refuse a decision it could shadow.
#[derive(Debug, Clone, PartialEq, Eq, sqlx::FromRow, serde::Deserialize)]
pub struct UnscopedOpenPosition {
    pub bot_id: i32,
    pub product_id: Option<String>,
}

/// Everything one shadow cycle reads, taken from one database snapshot and
/// scoped to `account_id`.
#[derive(Debug, Clone, serde::Deserialize)]
pub struct CycleSnapshot {
    pub account_id: i32,
    pub is_paper: bool,
    pub bots: Vec<BotRow>,
    pub open_positions: Vec<PositionRow>,
    pub unscoped_open_positions: Vec<UnscopedOpenPosition>,
}

/// Open positions with a NULL `account_id` whose bot belongs to `account_id`.
async fn load_unscoped_open_positions<'e>(
    db: impl PgExecutor<'e>,
    account_id: i32,
) -> sqlx::Result<Vec<UnscopedOpenPosition>> {
    sqlx::query_as::<_, UnscopedOpenPosition>(
        "SELECT p.bot_id, p.product_id \
         FROM trading.positions AS p \
         JOIN trading.bots AS b ON b.id = p.bot_id \
         WHERE b.account_id = $1 AND p.account_id IS NULL AND p.status = 'open' \
         ORDER BY p.id ASC",
    )
    .bind(account_id)
    .fetch_all(db)
    .await
}

/// Transaction isolation used by the snapshot loader. Production uses
/// `RepeatableRead`; `ReadCommitted` exists only so a test can prove the
/// difference. Compiled only with the `test-hooks` feature.
#[cfg(feature = "test-hooks")]
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SnapshotIsolation {
    RepeatableRead,
    ReadCommitted,
}

/// Test hook run between the bots statement and the positions statement.
/// Compiled only with the `test-hooks` feature.
#[cfg(feature = "test-hooks")]
pub type BetweenStatements<'a> = Box<
    dyn for<'c> FnOnce(&'c mut PgConnection) -> Pin<Box<dyn Future<Output = ()> + Send + 'c>>
        + Send
        + 'a,
>;

/// Load one account-scoped cycle snapshot in a single explicit PostgreSQL
/// `REPEATABLE READ READ ONLY` transaction, so every statement (and so every
/// pair evaluated from the snapshot) sees the same database state.
#[cfg(not(feature = "test-hooks"))]
pub async fn load_cycle_snapshot(db: &PgPool, account_id: i32) -> sqlx::Result<CycleSnapshot> {
    load_cycle_snapshot_inner(db, account_id).await
}

/// Production loader (see the non-`test-hooks` build): the same inner path
/// with the production isolation and a no-op hook.
#[cfg(feature = "test-hooks")]
pub async fn load_cycle_snapshot(db: &PgPool, account_id: i32) -> sqlx::Result<CycleSnapshot> {
    load_cycle_snapshot_with(db, account_id, Box::new(|_| Box::pin(async {}))).await
}

/// [`load_cycle_snapshot`] with a hook between statements (tests only).
#[cfg(feature = "test-hooks")]
pub async fn load_cycle_snapshot_with(
    db: &PgPool,
    account_id: i32,
    between: BetweenStatements<'_>,
) -> sqlx::Result<CycleSnapshot> {
    load_cycle_snapshot_with_isolation(db, account_id, SnapshotIsolation::RepeatableRead, between)
        .await
}

/// [`load_cycle_snapshot_with`] with a chosen isolation (tests only).
#[cfg(feature = "test-hooks")]
pub async fn load_cycle_snapshot_with_isolation(
    db: &PgPool,
    account_id: i32,
    isolation: SnapshotIsolation,
    between: BetweenStatements<'_>,
) -> sqlx::Result<CycleSnapshot> {
    load_cycle_snapshot_inner(db, account_id, isolation, between).await
}

/// The one loader implementation. The `test-hooks` build adds an isolation
/// choice and a between-statements hook; the production build has neither.
async fn load_cycle_snapshot_inner(
    db: &PgPool,
    account_id: i32,
    #[cfg(feature = "test-hooks")] isolation: SnapshotIsolation,
    #[cfg(feature = "test-hooks")] between: BetweenStatements<'_>,
) -> sqlx::Result<CycleSnapshot> {
    let mut conn = db.acquire().await?;
    let mut tx = conn.begin().await?;
    // First statement of the transaction: it fixes the isolation level before
    // any snapshot is taken.
    #[cfg(not(feature = "test-hooks"))]
    let isolation_sql = "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY";
    #[cfg(feature = "test-hooks")]
    let isolation_sql = match isolation {
        SnapshotIsolation::RepeatableRead => {
            "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"
        }
        SnapshotIsolation::ReadCommitted => {
            "SET TRANSACTION ISOLATION LEVEL READ COMMITTED READ ONLY"
        }
    };
    sqlx::query(isolation_sql).execute(&mut *tx).await?;
    let is_paper = load_paper_flag(&mut *tx, account_id).await?;
    let bots = load_bots(&mut *tx, account_id).await?;
    #[cfg(feature = "test-hooks")]
    between(&mut tx).await;
    let open_positions = load_open_positions(&mut *tx, account_id).await?;
    let unscoped_open_positions = load_unscoped_open_positions(&mut *tx, account_id).await?;
    tx.commit().await?;
    Ok(CycleSnapshot {
        account_id,
        is_paper,
        bots,
        open_positions,
        unscoped_open_positions,
    })
}
