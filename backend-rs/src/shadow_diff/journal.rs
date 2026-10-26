//! Rust-side decision journal loader (JSONL, schema v1).
//!
//! The journal is written by the (later, separate) Rust shadow runner: one
//! [`DecisionRecord`](super::DecisionRecord) per line. This loader only
//! reads: it validates **every** line (a corrupt line anywhere is an error —
//! fail closed, never a silent skip) and then selects the requested
//! `(account_id, day)` scope, so a journal covering many accounts and days
//! can never bleed into one account's diff.

use std::path::Path;

use chrono::NaiveDate;

use super::{DecisionRecord, DiffError};

/// Read `path` and return the records for exactly `(account_id, day)`.
pub fn load_journal(
    path: &Path,
    account_id: i32,
    day: NaiveDate,
) -> Result<Vec<DecisionRecord>, DiffError> {
    let text = std::fs::read_to_string(path)
        .map_err(|e| DiffError::Io(format!("{}: {e}", path.display())))?;
    let mut records = Vec::new();
    for (idx, line) in text.lines().enumerate() {
        let line_no = idx + 1;
        if line.trim().is_empty() {
            continue;
        }
        // Parse (and therefore validate) BEFORE scope-filtering: corruption
        // in someone else's lines is still corruption.
        let record: DecisionRecord = serde_json::from_str(line).map_err(|e| {
            DiffError::JournalLine {
                line: line_no,
                message: e.to_string(),
            }
        })?;
        if record.account_id == account_id && record.day == day {
            records.push(record);
        }
    }
    Ok(records)
}
