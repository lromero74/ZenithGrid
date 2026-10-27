//! The pure differ: no I/O, deterministic, strict.

use std::collections::{BTreeMap, BTreeSet};

use chrono::NaiveDate;
use serde::Serialize;

use super::{DecisionCategory, DecisionRecord, DiffError};

/// Classification summary for one category of one (account, day).
#[derive(Debug, Clone, Default, PartialEq, Serialize)]
pub struct CategoryDiff {
    /// Paired records whose payloads are exactly equal.
    pub matched: usize,
    /// Paired records whose payloads differ (both full records kept).
    pub mismatches: Vec<RecordMismatch>,
    /// Python records with no Rust counterpart (tail beyond the pairing).
    pub python_only: Vec<DecisionRecord>,
    /// Rust records with no Python counterpart (tail beyond the pairing).
    pub rust_only: Vec<DecisionRecord>,
}

/// One positional pair whose payloads disagree.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct RecordMismatch {
    pub bot_id: i32,
    pub product_id: String,
    /// Position within the paired (timestamp-ordered) sequence of the group.
    pub index: usize,
    pub python: DecisionRecord,
    pub rust: DecisionRecord,
}

/// Daily, account-scoped diff report. Serializes to JSON as-is.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct DiffReport {
    pub account_id: i32,
    pub day: NaiveDate,
    /// All four categories, always present (zeroed when empty).
    pub categories: BTreeMap<DecisionCategory, CategoryDiff>,
}

impl DiffReport {
    pub fn category(&self, c: DecisionCategory) -> Option<&CategoryDiff> {
        self.categories.get(&c)
    }

    pub fn total_mismatches(&self) -> usize {
        self.categories.values().map(|c| c.mismatches.len()).sum()
    }
}

/// Diff two already-scoped record sets for one `(account_id, day)`.
///
/// * Refuses (`Err`) any record whose `account_id` or `day` differs from the
///   requested scope — cross-scope input is an error, never a filter.
/// * Records with explicit `snapshot_source` provenance are observational,
///   not parity samples, and are excluded from pairing. Scope/day validation
///   still applies to them before exclusion. Unmarked legacy records remain
///   eligible for comparison.
/// * Groups by `(category, bot_id, product_id)`, sorts each side by
///   `timestamp` (stable, so equal timestamps keep input order), pairs
///   positionally and classifies by **exact** payload equality.
/// * Unpaired tail records become `python_only` / `rust_only`.
pub fn diff_day(
    account_id: i32,
    day: NaiveDate,
    python: &[DecisionRecord],
    rust: &[DecisionRecord],
) -> Result<DiffReport, DiffError> {
    for record in python.iter().chain(rust.iter()) {
        if record.account_id != account_id {
            return Err(DiffError::OutOfScopeRecord {
                expected_account: account_id,
                got_account: record.account_id,
            });
        }
        if record.day != day {
            return Err(DiffError::WrongDay {
                expected_day: day,
                got_day: record.day,
            });
        }
    }

    let mut categories: BTreeMap<DecisionCategory, CategoryDiff> = DecisionCategory::ALL
        .into_iter()
        .map(|c| (c, CategoryDiff::default()))
        .collect();

    type GroupKey = (DecisionCategory, i32, String);
    let key_of = |r: &DecisionRecord| (r.category, r.bot_id, r.product_id.clone());

    let mut py_groups: BTreeMap<GroupKey, Vec<&DecisionRecord>> = BTreeMap::new();
    for r in python
        .iter()
        .filter(|record| record.payload.get("snapshot_source").is_none())
    {
        py_groups.entry(key_of(r)).or_default().push(r);
    }
    let mut rs_groups: BTreeMap<GroupKey, Vec<&DecisionRecord>> = BTreeMap::new();
    for r in rust
        .iter()
        .filter(|record| record.payload.get("snapshot_source").is_none())
    {
        rs_groups.entry(key_of(r)).or_default().push(r);
    }

    let keys: BTreeSet<GroupKey> = py_groups.keys().chain(rs_groups.keys()).cloned().collect();

    for key in keys {
        let mut left = py_groups.remove(&key).unwrap_or_default();
        let mut right = rs_groups.remove(&key).unwrap_or_default();
        left.sort_by_key(|r| r.timestamp);
        right.sort_by_key(|r| r.timestamp);

        let (category, bot_id, product_id) = key;
        let slot = categories
            .get_mut(&category)
            .expect("all categories present");

        for (index, (p, s)) in left.iter().zip(right.iter()).enumerate() {
            if p.payload == s.payload {
                slot.matched += 1;
            } else {
                slot.mismatches.push(RecordMismatch {
                    bot_id,
                    product_id: product_id.clone(),
                    index,
                    python: (*p).clone(),
                    rust: (*s).clone(),
                });
            }
        }
        slot.python_only
            .extend(left.iter().skip(right.len()).map(|r| (*r).clone()));
        slot.rust_only
            .extend(right.iter().skip(left.len()).map(|r| (*r).clone()));
    }

    Ok(DiffReport {
        account_id,
        day,
        categories,
    })
}
