//! Shadow parity diff harness — pure differ + Rust decision-journal loader
//! (T-rust-shadow-diff-harness; docs/RUST_MIGRATION_PLAN.md "Prove engine
//! shadow parity": daily, account-scoped diffs for signals, sizing, exits and
//! order intent).
//!
//! READ-ONLY: this harness classifies already-produced decision records; it
//! writes nothing, places no orders, and is unwired (no caller). The Python
//! side is loaded from the DB in `shadow_diff_python.rs`; here the records
//! are built directly and from the Rust JSONL journal schema v1.

use serde_json::{Value, json};
use zenith::shadow_diff::{
    CategoryDiff, DecisionCategory, DecisionRecord, DiffError, diff_day, load_journal,
};

use chrono::{NaiveDate, NaiveDateTime};

fn rec(
    day: &str,
    account: i32,
    bot: i32,
    product: &str,
    category: DecisionCategory,
    ts: &str,
    payload: Value,
) -> DecisionRecord {
    DecisionRecord {
        day: NaiveDate::parse_from_str(day, "%Y-%m-%d").unwrap(),
        account_id: account,
        bot_id: bot,
        product_id: product.to_string(),
        category,
        timestamp: NaiveDateTime::parse_from_str(ts, "%Y-%m-%d %H:%M:%S").unwrap(),
        payload,
    }
}

fn day() -> NaiveDate {
    NaiveDate::parse_from_str("2026-10-26", "%Y-%m-%d").unwrap()
}

fn signal(
    day: &str,
    account: i32,
    bot: i32,
    product: &str,
    ts: &str,
    action: &str,
) -> DecisionRecord {
    rec(
        day,
        account,
        bot,
        product,
        DecisionCategory::Signal,
        ts,
        json!({"action": action, "price": 2500.5}),
    )
}

fn cat(report: &zenith::shadow_diff::DiffReport, c: DecisionCategory) -> &CategoryDiff {
    report
        .category(c)
        .expect("every category is always reported")
}

// ── classification ──────────────────────────────────────────────────────────

#[test]
fn identical_records_classify_as_matched() {
    let py = vec![signal(
        "2026-10-26",
        10,
        100,
        "ETH-USD",
        "2026-10-26 12:00:00",
        "buy",
    )];
    let rs = vec![signal(
        "2026-10-26",
        10,
        100,
        "ETH-USD",
        "2026-10-26 12:00:00",
        "buy",
    )];

    let report = diff_day(10, day(), &py, &rs).expect("in-scope diff");
    let signals = cat(&report, DecisionCategory::Signal);
    assert_eq!(signals.matched, 1);
    assert!(signals.mismatches.is_empty());
    assert!(signals.python_only.is_empty());
    assert!(signals.rust_only.is_empty());
    assert_eq!(report.total_mismatches(), 0);
}

#[test]
fn payload_difference_classifies_as_mismatch_carrying_both_records() {
    let py = vec![signal(
        "2026-10-26",
        10,
        100,
        "ETH-USD",
        "2026-10-26 12:00:00",
        "buy",
    )];
    let rs = vec![signal(
        "2026-10-26",
        10,
        100,
        "ETH-USD",
        "2026-10-26 12:00:00",
        "hold",
    )];

    let report = diff_day(10, day(), &py, &rs).expect("in-scope diff");
    let signals = cat(&report, DecisionCategory::Signal);
    assert_eq!(signals.matched, 0);
    assert_eq!(signals.mismatches.len(), 1);
    let m = &signals.mismatches[0];
    assert_eq!(m.index, 0, "positional index within the paired sequence");
    assert_eq!(m.bot_id, 100);
    assert_eq!(m.product_id, "ETH-USD");
    // The harness never rounds or judges: both exact records are reported.
    assert_eq!(m.python.payload["action"], json!("buy"));
    assert_eq!(m.rust.payload["action"], json!("hold"));
    assert_eq!(report.total_mismatches(), 1);
}

#[test]
fn exact_payload_equality_is_strict_even_for_numeric_text_forms() {
    // 2500.5 vs 2500.50 are the same value but different JSON text forms;
    // classification is strict equality — the report shows both, it never
    // rounds or normalizes.
    let a = rec(
        "2026-10-26",
        10,
        100,
        "ETH-USD",
        DecisionCategory::Sizing,
        "2026-10-26 12:00:00",
        json!({"quote_amount": 2500.5}),
    );
    let b = rec(
        "2026-10-26",
        10,
        100,
        "ETH-USD",
        DecisionCategory::Sizing,
        "2026-10-26 12:00:00",
        json!({"quote_amount": "2500.50"}),
    );
    let report = diff_day(
        10,
        day(),
        std::slice::from_ref(&a),
        std::slice::from_ref(&b),
    )
    .expect("in-scope diff");
    let sizing = cat(&report, DecisionCategory::Sizing);
    assert_eq!(
        sizing.mismatches.len(),
        1,
        "different JSON text must not silently match"
    );
}

#[test]
fn length_mismatch_yields_only_sides_for_the_unpaired_tail() {
    let base = |ts: &str, action: &str| signal("2026-10-26", 10, 100, "ETH-USD", ts, action);
    // Python ahead: 2 records vs 1 -> first pair matches, tail is python_only.
    let report = diff_day(
        10,
        day(),
        &[
            base("2026-10-26 12:00:00", "buy"),
            base("2026-10-26 13:00:00", "sell"),
        ],
        &[base("2026-10-26 12:00:00", "buy")],
    )
    .expect("in-scope diff");
    let signals = cat(&report, DecisionCategory::Signal);
    assert_eq!(signals.matched, 1);
    assert_eq!(signals.python_only.len(), 1);
    assert_eq!(signals.python_only[0].payload["action"], json!("sell"));

    // Rust ahead: tail is rust_only.
    let report = diff_day(
        10,
        day(),
        &[base("2026-10-26 12:00:00", "buy")],
        &[
            base("2026-10-26 12:00:00", "buy"),
            base("2026-10-26 13:00:00", "buy"),
        ],
    )
    .expect("in-scope diff");
    let signals = cat(&report, DecisionCategory::Signal);
    assert_eq!(signals.matched, 1);
    assert_eq!(signals.rust_only.len(), 1);
    assert_eq!(
        signals.rust_only[0].timestamp.to_string(),
        "2026-10-26 13:00:00"
    );
}

#[test]
fn categories_are_summarized_independently() {
    let py = vec![
        signal(
            "2026-10-26",
            10,
            100,
            "ETH-USD",
            "2026-10-26 12:00:00",
            "buy",
        ),
        rec(
            "2026-10-26",
            10,
            100,
            "ETH-USD",
            DecisionCategory::Sizing,
            "2026-10-26 12:00:01",
            json!({"quote_amount": 50.0}),
        ),
    ];
    let rs = vec![
        signal(
            "2026-10-26",
            10,
            100,
            "ETH-USD",
            "2026-10-26 12:00:00",
            "buy",
        ),
        rec(
            "2026-10-26",
            10,
            100,
            "ETH-USD",
            DecisionCategory::Sizing,
            "2026-10-26 12:00:01",
            json!({"quote_amount": 51.0}),
        ),
    ];

    let report = diff_day(10, day(), &py, &rs).expect("in-scope diff");
    assert_eq!(cat(&report, DecisionCategory::Signal).matched, 1);
    assert_eq!(cat(&report, DecisionCategory::Sizing).mismatches.len(), 1);
    // All four categories are always present, zeroed where there is no data.
    for c in [
        DecisionCategory::Signal,
        DecisionCategory::Sizing,
        DecisionCategory::Exit,
        DecisionCategory::OrderIntent,
    ] {
        let d = cat(&report, c);
        assert_eq!(
            d.matched + d.mismatches.len() + d.python_only.len() + d.rust_only.len() > 0,
            py.iter().any(|r| r.category == c) || rs.iter().any(|r| r.category == c)
        );
    }
}

#[test]
fn groups_are_keyed_by_bot_and_product() {
    // Same product, different bots: must NOT pair across bots.
    let py = vec![signal(
        "2026-10-26",
        10,
        100,
        "ETH-USD",
        "2026-10-26 12:00:00",
        "buy",
    )];
    let rs = vec![signal(
        "2026-10-26",
        10,
        101,
        "ETH-USD",
        "2026-10-26 12:00:00",
        "buy",
    )];
    let report = diff_day(10, day(), &py, &rs).expect("in-scope diff");
    let signals = cat(&report, DecisionCategory::Signal);
    assert_eq!(signals.matched, 0);
    assert_eq!(signals.python_only.len(), 1);
    assert_eq!(signals.rust_only.len(), 1);

    // Same bot, different product: also never pairs.
    let rs = vec![signal(
        "2026-10-26",
        10,
        100,
        "BTC-USD",
        "2026-10-26 12:00:00",
        "buy",
    )];
    let report = diff_day(10, day(), &py, &rs).expect("in-scope diff");
    let signals = cat(&report, DecisionCategory::Signal);
    assert_eq!(signals.matched, 0);
    assert_eq!(signals.python_only.len(), 1);
    assert_eq!(signals.rust_only.len(), 1);
}

#[test]
fn records_pair_in_timestamp_order_regardless_of_input_order() {
    // Rust side arrives out of order (journal append order); pairing must
    // still be chronological, not positional-by-input.
    let py = vec![
        signal(
            "2026-10-26",
            10,
            100,
            "ETH-USD",
            "2026-10-26 12:00:00",
            "buy",
        ),
        signal(
            "2026-10-26",
            10,
            100,
            "ETH-USD",
            "2026-10-26 13:00:00",
            "sell",
        ),
    ];
    let rs = vec![
        signal(
            "2026-10-26",
            10,
            100,
            "ETH-USD",
            "2026-10-26 13:00:00",
            "sell",
        ),
        signal(
            "2026-10-26",
            10,
            100,
            "ETH-USD",
            "2026-10-26 12:00:00",
            "buy",
        ),
    ];
    let report = diff_day(10, day(), &py, &rs).expect("in-scope diff");
    let signals = cat(&report, DecisionCategory::Signal);
    assert_eq!(
        signals.matched, 2,
        "reversed input order must still pair chronologically"
    );
    assert!(signals.mismatches.is_empty());
}

// ── scope enforcement (hard rule) ───────────────────────────────────────────

#[test]
fn diff_day_rejects_a_record_from_another_account() {
    let py = vec![signal(
        "2026-10-26",
        10,
        100,
        "ETH-USD",
        "2026-10-26 12:00:00",
        "buy",
    )];
    let rs = vec![signal(
        "2026-10-26",
        20,
        200,
        "ETH-USD",
        "2026-10-26 12:00:00",
        "buy",
    )];

    let err = diff_day(10, day(), &py, &rs).expect_err("cross-account input must be refused");
    match err {
        DiffError::OutOfScopeRecord {
            expected_account,
            got_account,
        } => {
            assert_eq!(expected_account, 10);
            assert_eq!(got_account, 20);
        }
        other => panic!("wrong error: {other:?}"),
    }
}

#[test]
fn diff_day_rejects_a_record_from_another_day() {
    let py = vec![signal(
        "2026-10-26",
        10,
        100,
        "ETH-USD",
        "2026-10-26 12:00:00",
        "buy",
    )];
    let rs = vec![signal(
        "2026-10-27",
        10,
        100,
        "ETH-USD",
        "2026-10-27 12:00:00",
        "buy",
    )];

    let err = diff_day(10, day(), &py, &rs).expect_err("cross-day input must be refused");
    match err {
        DiffError::WrongDay {
            expected_day,
            got_day,
        } => {
            assert_eq!(expected_day, day());
            assert_eq!(got_day.to_string(), "2026-10-27");
        }
        other => panic!("wrong error: {other:?}"),
    }
}

#[test]
fn empty_sides_report_zero_counts_not_an_error() {
    let report = diff_day(10, day(), &[], &[]).expect("empty diff is fine");
    assert_eq!(report.account_id, 10);
    assert_eq!(report.day, day());
    assert_eq!(report.total_mismatches(), 0);
    for c in [
        DecisionCategory::Signal,
        DecisionCategory::Sizing,
        DecisionCategory::Exit,
        DecisionCategory::OrderIntent,
    ] {
        assert_eq!(cat(&report, c).matched, 0);
    }

    // One-sided empty: everything lands in python_only.
    let py = vec![signal(
        "2026-10-26",
        10,
        100,
        "ETH-USD",
        "2026-10-26 12:00:00",
        "buy",
    )];
    let report = diff_day(10, day(), &py, &[]).expect("empty rust side is fine");
    assert_eq!(cat(&report, DecisionCategory::Signal).python_only.len(), 1);
}

#[test]
fn report_serializes_to_json() {
    let py = vec![signal(
        "2026-10-26",
        10,
        100,
        "ETH-USD",
        "2026-10-26 12:00:00",
        "buy",
    )];
    let rs = vec![signal(
        "2026-10-26",
        10,
        100,
        "ETH-USD",
        "2026-10-26 12:00:00",
        "hold",
    )];
    let report = diff_day(10, day(), &py, &rs).expect("in-scope diff");
    let value = serde_json::to_value(&report).expect("report serializes");
    assert_eq!(value["account_id"], json!(10));
    assert_eq!(value["day"], json!("2026-10-26"));
    assert_eq!(
        value["categories"]["signal"]["mismatches"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
}

// ── Rust decision journal (JSONL, schema v1) ────────────────────────────────

fn write_journal(lines: &[&str]) -> tempfile::TempDir {
    let dir = tempfile::tempdir().expect("tempdir");
    let mut body = String::new();
    for l in lines {
        body.push_str(l);
        body.push('\n');
    }
    std::fs::write(dir.path().join("journal.jsonl"), body).expect("write journal");
    dir
}

#[test]
fn journal_roundtrip_preserves_records_exactly() {
    let original = signal(
        "2026-10-26",
        10,
        100,
        "ETH-USD",
        "2026-10-26 12:00:00",
        "buy",
    );
    let line = serde_json::to_string(&original).expect("serialize");
    let dir = write_journal(&[&line]);

    let loaded = load_journal(&dir.path().join("journal.jsonl"), 10, day()).expect("journal loads");
    assert_eq!(
        loaded,
        vec![original],
        "schema v1 roundtrip must be lossless"
    );
}

#[test]
fn journal_loader_selects_only_the_requested_account_and_day() {
    let own = signal(
        "2026-10-26",
        10,
        100,
        "ETH-USD",
        "2026-10-26 12:00:00",
        "buy",
    );
    let other_account = signal(
        "2026-10-26",
        20,
        200,
        "ETH-USD",
        "2026-10-26 12:00:00",
        "buy",
    );
    let other_day = signal(
        "2026-10-27",
        10,
        100,
        "ETH-USD",
        "2026-10-27 12:00:00",
        "buy",
    );
    let lines: Vec<String> = [own, other_account, other_day]
        .iter()
        .map(|r| serde_json::to_string(r).unwrap())
        .collect();
    let refs: Vec<&str> = lines.iter().map(|s| s.as_str()).collect();
    let dir = write_journal(&refs);

    let loaded = load_journal(&dir.path().join("journal.jsonl"), 10, day()).expect("journal loads");
    assert_eq!(
        loaded.len(),
        1,
        "only the requested scope may load: {loaded:?}"
    );
    assert_eq!(loaded[0].account_id, 10);
    assert_eq!(loaded[0].day, day());
}

#[test]
fn journal_loader_fails_closed_on_a_malformed_line() {
    let good = serde_json::to_string(&signal(
        "2026-10-26",
        10,
        100,
        "ETH-USD",
        "2026-10-26 12:00:00",
        "buy",
    ))
    .unwrap();
    let dir = write_journal(&[&good, "{\"day\": \"not-a-date\"}", &good]);

    let err = load_journal(&dir.path().join("journal.jsonl"), 10, day())
        .expect_err("malformed line must not be silently skipped");
    match err {
        DiffError::JournalLine { line, .. } => assert_eq!(line, 2, "1-based line number"),
        other => panic!("wrong error: {other:?}"),
    }
}

#[test]
fn journal_loader_reports_a_missing_file_as_an_io_error() {
    let dir = tempfile::tempdir().expect("tempdir");
    let err = load_journal(&dir.path().join("nope.jsonl"), 10, day())
        .expect_err("missing journal must error");
    assert!(
        matches!(err, DiffError::Io(_)),
        "expected Io error, got {err:?}"
    );
}

#[test]
fn neutral_journal_record_does_not_consume_a_real_parity_counterpart() {
    let python = signal(
        "2026-10-26",
        10,
        100,
        "ETH-USD",
        "2026-10-26 12:00:01",
        "hold",
    );
    let neutral = rec(
        "2026-10-26",
        10,
        100,
        "ETH-USD",
        DecisionCategory::Signal,
        "2026-10-26 12:00:00",
        json!({
            "observation": "open_position",
            "snapshot_source": "neutral_position_baseline",
            "decision": {"action": "sell"}
        }),
    );
    let rust_parity = signal(
        "2026-10-26",
        10,
        100,
        "ETH-USD",
        "2026-10-26 12:00:02",
        "hold",
    );
    let lines = [neutral, rust_parity]
        .iter()
        .map(|record| serde_json::to_string(record).expect("serialize journal record"))
        .collect::<Vec<_>>();
    let refs = lines.iter().map(String::as_str).collect::<Vec<_>>();
    let dir = write_journal(&refs);
    let loaded =
        load_journal(&dir.path().join("journal.jsonl"), 10, day()).expect("journal records load");

    let report = diff_day(10, day(), &[python], &loaded).expect("parity diff");
    let signals = cat(&report, DecisionCategory::Signal);
    assert_eq!(signals.matched, 1);
    assert!(signals.mismatches.is_empty());
    assert!(signals.python_only.is_empty());
    assert!(signals.rust_only.is_empty());
}
