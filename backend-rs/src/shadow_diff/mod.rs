//! Account-scoped daily diff of Python vs Rust trading decisions
//! (T-rust-shadow-diff-harness; docs/RUST_MIGRATION_PLAN.md "Prove engine
//! shadow parity": *run Rust decisions alongside Python on all eligible
//! accounts and produce daily, account-scoped diffs for signals, sizing,
//! exits, and order intent*).
//!
//! READ-ONLY BY DESIGN: this module only classifies decision records that
//! already exist. It never writes to the database, never talks to an
//! exchange, and is unwired — no route and no binary calls it yet, so
//! merging changes no runtime behaviour. Wiring the shadow runner that
//! *writes* the Rust journal is a separate, later step.
//!
//! Sources:
//! * Python — `load_python_day` reads the production tables for exactly one
//!   `(account_id, day)`; every query joins `account_id` (none of
//!   `signals` / `trades` / `order_history` carries the column itself) and
//!   NULL-scope rows drop out through the inner joins (fail closed).
//! * Rust — `load_journal` reads a JSONL decision journal (schema v1 = this
//!   `DecisionRecord`, one record per line) and selects the requested
//!   `(account_id, day)`; a malformed line is an error, never a silent skip.
//!
//! Comparison semantics (see `diff`): records pair per
//! `(category, bot_id, product_id)` in timestamp order and classify as
//! matched / mismatch / python_only / rust_only by **exact** payload
//! equality — no epsilon, no rounding; a mismatch carries both full records
//! so the caller can judge. `diff_day` refuses inputs outside the requested
//! account or day (cross-scope input is an error, not a filter).

pub mod diff;
pub mod journal;
pub mod python;

pub use diff::{CategoryDiff, DiffReport, RecordMismatch, diff_day};
pub use journal::load_journal;
pub use python::load_python_day;

use chrono::{NaiveDate, NaiveDateTime};
use serde::{Deserialize, Serialize};
use serde_json::Value;

/// The four decision families the plan requires daily diffs for.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum DecisionCategory {
    Signal,
    Sizing,
    Exit,
    OrderIntent,
}

impl DecisionCategory {
    /// All four, in stable report order. Every report carries every
    /// category (zeroed when a day has no records for it).
    pub const ALL: [DecisionCategory; 4] = [
        DecisionCategory::Signal,
        DecisionCategory::Sizing,
        DecisionCategory::Exit,
        DecisionCategory::OrderIntent,
    ];
}

/// One decision produced by one engine for one account on one UTC day.
///
/// `account_id` is mandatory (AGENTS.md hard rule: every per-account fact is
/// scoped by `account_id`); records without a resolvable account cannot be
/// constructed by the loaders at all.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct DecisionRecord {
    /// UTC calendar day this decision belongs to (the "daily" bucket).
    pub day: NaiveDate,
    pub account_id: i32,
    pub bot_id: i32,
    pub product_id: String,
    pub category: DecisionCategory,
    /// UTC time of the decision; ordering within a comparison group.
    pub timestamp: NaiveDateTime,
    /// Category-specific decision fields (action, amounts, exit reason…).
    pub payload: Value,
}

/// Fail-closed errors: nothing is ever dropped or guessed silently.
#[derive(Debug, PartialEq)]
pub enum DiffError {
    /// `diff_day` was handed a record for an account other than the one
    /// being diffed (the cross-account hard rule applied to inputs).
    OutOfScopeRecord {
        expected_account: i32,
        got_account: i32,
    },
    /// `diff_day` was handed a record from a different UTC day.
    WrongDay {
        expected_day: NaiveDate,
        got_day: NaiveDate,
    },
    /// Journal line `line` (1-based) failed to parse.
    JournalLine { line: usize, message: String },
    /// Journal file could not be read.
    Io(String),
    /// Read-only Python-side query failed.
    Database(String),
}

impl std::fmt::Display for DiffError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            DiffError::OutOfScopeRecord {
                expected_account,
                got_account,
            } => write!(
                f,
                "cross-scope record: expected account {expected_account}, got {got_account}"
            ),
            DiffError::WrongDay {
                expected_day,
                got_day,
            } => write!(
                f,
                "wrong-day record: expected {expected_day}, got {got_day}"
            ),
            DiffError::JournalLine { line, message } => {
                write!(f, "journal line {line}: {message}")
            }
            DiffError::Io(msg) => write!(f, "journal io: {msg}"),
            DiffError::Database(msg) => write!(f, "python loader: {msg}"),
        }
    }
}

impl std::error::Error for DiffError {}
