//! Python-side decision loader (read-only).
//!
//! Reads the production tables for exactly ONE `(account_id, UTC day)` and
//! turns them into [`DecisionRecord`]s so they can be diffed against the Rust
//! journal (see [`super::load_journal`]).
//!
//! SCOPE (AGENTS.md hard rule). None of `signals`, `trades` or `order_history`
//! carries an `account_id`, so scope is derived through the rows that do:
//!
//! * `signals` / `trades` → `positions.account_id`, **and** the reported
//!   `bot_id`'s own `bots.account_id` (two independent FKs, no consistency
//!   constraint — the same hole T-rust-state-loaders closed; a position whose
//!   bot belongs to another account loads for neither).
//! * `order_history` → `bots.account_id` (its own `bot_id`), plus the
//!   `position_id` end when that FK is present and non-NULL.
//! * `exits` → `positions.account_id` plus the owning bot's account.
//!
//! Every join is an INNER JOIN against `trading.bots`, so a NULL `bot_id`,
//! NULL `position_id`, NULL `account_id` or a missing bot row drops the row
//! (fail closed) rather than leaking it. NULL `product_id` / NULL payload
//! columns are dropped in Rust for the same reason — a record is never
//! constructed from a row whose identity or bucket cannot be resolved.
//!
//! READ-ONLY BY DESIGN: plain `SELECT`s, one transaction-free set of
//! statements, no `INSERT`/`UPDATE`/`DELETE`, no advisory locks, no writes.
//! The module is unwired (no caller), so merging changes no runtime
//! behaviour.

use chrono::{NaiveDate, NaiveDateTime};
use serde_json::Value;
use sqlx::PgPool;

use super::{DecisionCategory, DecisionRecord, DiffError};

fn opt_text(v: Option<String>) -> Value {
    v.map(Value::String).unwrap_or(Value::Null)
}

fn opt_num(v: Option<f64>) -> Value {
    v.map(Value::from).unwrap_or(Value::Null)
}

fn opt_int(v: Option<i32>) -> Value {
    v.map(Value::from).unwrap_or(Value::Null)
}

fn db_err(e: impl std::fmt::Display) -> DiffError {
    DiffError::Database(e.to_string())
}

/// Half-open UTC window `[day 00:00:00, day+1 00:00:00)`.
fn day_window(day: NaiveDate) -> Result<(NaiveDateTime, NaiveDateTime), DiffError> {
    let start = day
        .and_hms_opt(0, 0, 0)
        .ok_or_else(|| DiffError::Database(format!("invalid day {day}")))?;
    let end = day
        .succ_opt()
        .and_then(|next| next.and_hms_opt(0, 0, 0))
        .ok_or_else(|| DiffError::Database(format!("no next day after {day}")))?;
    Ok((start, end))
}

/// Read the four Python decision families for exactly `(account_id, day)`.
///
/// Records come back in ascending source-row id order within each category;
/// the differ groups and sorts them itself, so callers may pass the result
/// straight to [`super::diff_day`].
pub async fn load_python_day(
    db: &PgPool,
    account_id: i32,
    day: NaiveDate,
) -> Result<Vec<DecisionRecord>, DiffError> {
    let (start, end) = day_window(day)?;
    let mut out = Vec::new();
    out.extend(load_signals(db, account_id, day, start, end).await?);
    out.extend(load_sizing(db, account_id, day, start, end).await?);
    out.extend(load_order_intents(db, account_id, day, start, end).await?);
    out.extend(load_exits(db, account_id, day, start, end).await?);
    Ok(out)
}

#[derive(Debug, sqlx::FromRow)]
struct SignalRow {
    timestamp: Option<NaiveDateTime>,
    signal_type: Option<String>,
    action_taken: Option<String>,
    reason: Option<String>,
    price: Option<f64>,
    product_id: Option<String>,
    bot_id: Option<i32>,
}

async fn load_signals(
    db: &PgPool,
    account_id: i32,
    day: NaiveDate,
    start: NaiveDateTime,
    end: NaiveDateTime,
) -> Result<Vec<DecisionRecord>, DiffError> {
    let rows = sqlx::query_as::<_, SignalRow>(
        "SELECT s.\"timestamp\", s.signal_type, s.action_taken, s.reason, s.price, \
                p.product_id, b.id AS bot_id \
         FROM trading.signals AS s \
         JOIN trading.positions AS p ON p.id = s.position_id \
         JOIN trading.bots AS b ON b.id = p.bot_id \
         WHERE p.account_id = $1 \
           AND b.account_id = $1 \
           AND s.\"timestamp\" >= $2 AND s.\"timestamp\" < $3 \
         ORDER BY s.id ASC",
    )
    .bind(account_id)
    .bind(start)
    .bind(end)
    .fetch_all(db)
    .await
    .map_err(db_err)?;

    let mut out = Vec::with_capacity(rows.len());
    for r in rows {
        // Fail closed on anything the record cannot represent.
        let (Some(ts), Some(bot_id), Some(product_id)) = (r.timestamp, r.bot_id, r.product_id)
        else {
            continue;
        };
        out.push(DecisionRecord {
            day,
            account_id,
            bot_id,
            product_id,
            category: DecisionCategory::Signal,
            timestamp: ts,
            payload: serde_json::json!({
                "signal_type": opt_text(r.signal_type),
                "action_taken": opt_text(r.action_taken),
                "reason": opt_text(r.reason),
                "price": opt_num(r.price),
            }),
        });
    }
    Ok(out)
}

#[derive(Debug, sqlx::FromRow)]
struct SizingRow {
    timestamp: Option<NaiveDateTime>,
    side: Option<String>,
    quote_amount: Option<f64>,
    base_amount: Option<f64>,
    price: Option<f64>,
    trade_type: Option<String>,
    dca_levels: Option<i32>,
    trigger_reason: Option<String>,
    product_id: Option<String>,
    bot_id: Option<i32>,
}

async fn load_sizing(
    db: &PgPool,
    account_id: i32,
    day: NaiveDate,
    start: NaiveDateTime,
    end: NaiveDateTime,
) -> Result<Vec<DecisionRecord>, DiffError> {
    let rows = sqlx::query_as::<_, SizingRow>(
        "SELECT t.\"timestamp\", t.side, t.quote_amount, t.base_amount, t.price, \
                t.trade_type, t.dca_levels, t.trigger_reason, \
                p.product_id, b.id AS bot_id \
         FROM trading.trades AS t \
         JOIN trading.positions AS p ON p.id = t.position_id \
         JOIN trading.bots AS b ON b.id = p.bot_id \
         WHERE p.account_id = $1 \
           AND b.account_id = $1 \
           AND t.\"timestamp\" >= $2 AND t.\"timestamp\" < $3 \
         ORDER BY t.id ASC",
    )
    .bind(account_id)
    .bind(start)
    .bind(end)
    .fetch_all(db)
    .await
    .map_err(db_err)?;

    let mut out = Vec::with_capacity(rows.len());
    for r in rows {
        let (Some(ts), Some(bot_id), Some(product_id)) = (r.timestamp, r.bot_id, r.product_id)
        else {
            continue;
        };
        out.push(DecisionRecord {
            day,
            account_id,
            bot_id,
            product_id,
            category: DecisionCategory::Sizing,
            timestamp: ts,
            payload: serde_json::json!({
                "side": opt_text(r.side),
                "quote_amount": opt_num(r.quote_amount),
                "base_amount": opt_num(r.base_amount),
                "price": opt_num(r.price),
                "trade_type": opt_text(r.trade_type),
                "dca_levels": opt_int(r.dca_levels),
                "trigger_reason": opt_text(r.trigger_reason),
            }),
        });
    }
    Ok(out)
}

#[derive(Debug, sqlx::FromRow)]
struct OrderIntentRow {
    timestamp: Option<NaiveDateTime>,
    side: Option<String>,
    order_type: Option<String>,
    trade_type: Option<String>,
    quote_amount: Option<f64>,
    base_amount: Option<f64>,
    price: Option<f64>,
    status: Option<String>,
    product_id: Option<String>,
    bot_id: Option<i32>,
}

async fn load_order_intents(
    db: &PgPool,
    account_id: i32,
    day: NaiveDate,
    start: NaiveDateTime,
    end: NaiveDateTime,
) -> Result<Vec<DecisionRecord>, DiffError> {
    let rows = sqlx::query_as::<_, OrderIntentRow>(
        "SELECT oh.\"timestamp\", oh.side, oh.order_type, oh.trade_type, \
                oh.quote_amount, oh.base_amount, oh.price, oh.status, \
                oh.product_id, b.id AS bot_id \
         FROM trading.order_history AS oh \
         JOIN trading.bots AS b ON b.id = oh.bot_id \
         LEFT JOIN trading.positions AS p ON p.id = oh.position_id \
         WHERE b.account_id = $1 \
           AND (oh.position_id IS NULL OR p.account_id = $1) \
           AND oh.\"timestamp\" >= $2 AND oh.\"timestamp\" < $3 \
         ORDER BY oh.id ASC",
    )
    .bind(account_id)
    .bind(start)
    .bind(end)
    .fetch_all(db)
    .await
    .map_err(db_err)?;

    let mut out = Vec::with_capacity(rows.len());
    for r in rows {
        let (Some(ts), Some(bot_id), Some(product_id)) = (r.timestamp, r.bot_id, r.product_id)
        else {
            continue;
        };
        out.push(DecisionRecord {
            day,
            account_id,
            bot_id,
            product_id,
            category: DecisionCategory::OrderIntent,
            timestamp: ts,
            payload: serde_json::json!({
                "side": opt_text(r.side),
                "order_type": opt_text(r.order_type),
                "trade_type": opt_text(r.trade_type),
                "quote_amount": opt_num(r.quote_amount),
                "base_amount": opt_num(r.base_amount),
                "price": opt_num(r.price),
                "status": opt_text(r.status),
            }),
        });
    }
    Ok(out)
}

#[derive(Debug, sqlx::FromRow)]
struct ExitRow {
    closed_at: Option<NaiveDateTime>,
    status: Option<String>,
    direction: Option<String>,
    exit_reason: Option<String>,
    exit_source: Option<String>,
    exit_trigger_reason: Option<String>,
    profit_quote: Option<f64>,
    product_id: Option<String>,
    bot_id: Option<i32>,
}

async fn load_exits(
    db: &PgPool,
    account_id: i32,
    day: NaiveDate,
    start: NaiveDateTime,
    end: NaiveDateTime,
) -> Result<Vec<DecisionRecord>, DiffError> {
    let rows = sqlx::query_as::<_, ExitRow>(
        "SELECT p.closed_at, p.status, p.direction, p.exit_reason, p.exit_source, \
                p.exit_trigger_reason, p.profit_quote, p.product_id, b.id AS bot_id \
         FROM trading.positions AS p \
         JOIN trading.bots AS b ON b.id = p.bot_id \
         WHERE p.account_id = $1 \
           AND b.account_id = $1 \
           AND p.closed_at >= $2 AND p.closed_at < $3 \
         ORDER BY p.id ASC",
    )
    .bind(account_id)
    .bind(start)
    .bind(end)
    .fetch_all(db)
    .await
    .map_err(db_err)?;

    let mut out = Vec::with_capacity(rows.len());
    for r in rows {
        let (Some(ts), Some(bot_id), Some(product_id)) = (r.closed_at, r.bot_id, r.product_id)
        else {
            continue;
        };
        out.push(DecisionRecord {
            day,
            account_id,
            bot_id,
            product_id,
            category: DecisionCategory::Exit,
            timestamp: ts,
            payload: serde_json::json!({
                "status": opt_text(r.status),
                "direction": opt_text(r.direction),
                "exit_reason": opt_text(r.exit_reason),
                "exit_source": opt_text(r.exit_source),
                "exit_trigger_reason": opt_text(r.exit_trigger_reason),
                "profit_quote": opt_num(r.profit_quote),
            }),
        });
    }
    Ok(out)
}
