//! Journal append path for the shadow decision runner
//! (T-rust-shadow-decision-runner): the runner writes its own journal file,
//! which `load_journal` reads back. No database involved.

use std::cmp;
use std::io::{self, Write};

use chrono::NaiveDate;
use zenith::shadow_diff::journal::{
    AppendTarget, acquire_journal_lock, append_buffer, append_records, load_journal,
};
use zenith::shadow_diff::{DecisionCategory, DecisionRecord};

fn record(account_id: i32, category: DecisionCategory, seq: i64) -> DecisionRecord {
    DecisionRecord {
        day: NaiveDate::from_ymd_opt(2026, 10, 27).unwrap(),
        account_id,
        bot_id: 11,
        product_id: "ETH-BTC".to_string(),
        category,
        timestamp: chrono::NaiveDateTime::new(
            NaiveDate::from_ymd_opt(2026, 10, 27).unwrap(),
            chrono::NaiveTime::from_hms_opt(0, 0, seq as u32).unwrap(),
        ),
        payload: {
            let mut map = serde_json::Map::new();
            map.insert("seq".to_string(), serde_json::Value::from(seq));
            serde_json::Value::Object(map)
        },
    }
}

fn journal_path(tag: &str) -> std::path::PathBuf {
    std::env::temp_dir().join(format!(
        "zenith-shadow-journal-{}-{}.jsonl",
        std::process::id(),
        tag
    ))
}

#[test]
fn appended_records_round_trip_through_load_journal() {
    let path = journal_path("roundtrip");
    let _ = std::fs::remove_file(&path);
    let records = vec![
        record(7, DecisionCategory::Signal, 1),
        record(7, DecisionCategory::Sizing, 2),
        record(7, DecisionCategory::OrderIntent, 3),
    ];
    append_records(&path, &records).expect("append");
    let loaded =
        load_journal(&path, 7, NaiveDate::from_ymd_opt(2026, 10, 27).unwrap()).expect("load back");
    assert_eq!(loaded, records);
    let _ = std::fs::remove_file(&path);
}

#[test]
fn append_is_atomic_per_account_cycle() {
    // A second append lands as whole lines: the journal stays parseable and
    // the record count is exact (no torn partial lines).
    let path = journal_path("atomic");
    let _ = std::fs::remove_file(&path);
    append_records(&path, &[record(8, DecisionCategory::Signal, 1)]).expect("first");
    append_records(&path, &[record(8, DecisionCategory::Exit, 2)]).expect("second");
    let loaded =
        load_journal(&path, 8, NaiveDate::from_ymd_opt(2026, 10, 27).unwrap()).expect("load back");
    assert_eq!(loaded.len(), 2);
    let _ = std::fs::remove_file(&path);
}

#[test]
fn held_lock_refuses_a_second_writer() {
    let path = journal_path("lock");
    let _ = std::fs::remove_file(&path);
    let _held = acquire_journal_lock(&path).expect("first lock");
    let denied = append_records(&path, &[record(9, DecisionCategory::Signal, 1)]);
    assert!(denied.is_err(), "second writer must refuse while locked");
    drop(_held);
    append_records(&path, &[record(9, DecisionCategory::Signal, 1)]).expect("after release");
    let _ = std::fs::remove_file(&path);
    let _ = std::fs::remove_file(path.with_extension("jsonl.lock"));
}

/// A writer that accepts only `budget` more bytes, then fails: simulates a
/// torn `write_all` (e.g. ENOSPC mid-cycle, as in codex's fault-injection
/// probe that left 12 bytes with no newline).
struct FailAfter {
    content: Vec<u8>,
    budget: usize,
}

impl Write for FailAfter {
    fn write(&mut self, buf: &[u8]) -> io::Result<usize> {
        if self.budget == 0 {
            return Err(io::Error::other("injected fault"));
        }
        let n = cmp::min(buf.len(), self.budget);
        self.content.extend_from_slice(&buf[..n]);
        self.budget -= n;
        if n < buf.len() {
            return Err(io::Error::other("injected fault"));
        }
        Ok(n)
    }
    fn flush(&mut self) -> io::Result<()> {
        Ok(())
    }
}

impl AppendTarget for FailAfter {
    fn pre_len(&mut self) -> io::Result<u64> {
        Ok(self.content.len() as u64)
    }
    fn rollback(&mut self, len: u64) -> io::Result<()> {
        self.content.truncate(len as usize);
        Ok(())
    }
    fn finish(&mut self) -> io::Result<()> {
        Ok(())
    }
}

#[test]
fn partial_write_rolls_back_to_pre_cycle_length() {
    // Pre-existing valid content, then a cycle that tears 8 bytes in.
    let mut target = FailAfter {
        content: b"OLD\n".to_vec(),
        budget: 8,
    };
    let err = append_buffer(&mut target, b"NEW-CYCLE-DATA-THAT-TEARS").unwrap_err();
    assert_eq!(err.kind(), io::ErrorKind::Other);
    assert_eq!(target.content, b"OLD\n", "torn tail must be rolled back");
}

/// Rollback itself can fail (`set_len` is not guaranteed): then the error
/// must say the journal is invalid and must be rebuilt — never silently
/// keep the original write error as if the file were intact.
#[test]
fn failed_rollback_marks_journal_invalid() {
    struct NoRollback {
        content: Vec<u8>,
        budget: usize,
    }
    impl Write for NoRollback {
        fn write(&mut self, buf: &[u8]) -> io::Result<usize> {
            let n = cmp::min(buf.len(), self.budget);
            self.content.extend_from_slice(&buf[..n]);
            self.budget -= n;
            if n < buf.len() {
                return Err(io::Error::other("injected write fault"));
            }
            Ok(n)
        }
        fn flush(&mut self) -> io::Result<()> {
            Ok(())
        }
    }
    impl AppendTarget for NoRollback {
        fn pre_len(&mut self) -> io::Result<u64> {
            Ok(self.content.len() as u64)
        }
        fn rollback(&mut self, _len: u64) -> io::Result<()> {
            Err(io::Error::other("injected rollback fault"))
        }
        fn finish(&mut self) -> io::Result<()> {
            Ok(())
        }
    }
    let mut target = NoRollback {
        content: b"OLD\n".to_vec(),
        budget: 8,
    };
    let err = append_buffer(&mut target, b"NEW-CYCLE-DATA-THAT-TEARS").unwrap_err();
    let message = err.to_string();
    assert!(
        message.contains("rollback") && message.contains("INVALID"),
        "rollback failure must invalidate the journal, got: {message}"
    );
}

/// A failing durability barrier (`finish`/fsync) must roll the journal
/// back to its pre-cycle length: the cycle reports failure, so a retry
/// must not find — and duplicate — bytes the runner believes were never
/// stored. An `Err` return with the bytes left in place would let a retry
/// append the same cycle twice.
#[test]
fn failed_finish_rolls_back_to_pre_cycle_length() {
    // Writes succeed, `finish` fails: the cycle must vanish, not linger.
    struct FinishFails {
        content: Vec<u8>,
    }
    impl Write for FinishFails {
        fn write(&mut self, buf: &[u8]) -> io::Result<usize> {
            self.content.extend_from_slice(buf);
            Ok(buf.len())
        }
        fn flush(&mut self) -> io::Result<()> {
            Ok(())
        }
    }
    impl AppendTarget for FinishFails {
        fn pre_len(&mut self) -> io::Result<u64> {
            Ok(self.content.len() as u64)
        }
        fn rollback(&mut self, len: u64) -> io::Result<()> {
            self.content.truncate(len as usize);
            Ok(())
        }
        fn finish(&mut self) -> io::Result<()> {
            Err(io::Error::other("injected fsync fault"))
        }
    }
    let mut target = FinishFails {
        content: b"OLD\n".to_vec(),
    };
    let err = append_buffer(&mut target, b"NEW\n").unwrap_err();
    assert_eq!(err.kind(), io::ErrorKind::Other);
    assert_eq!(
        target.content, b"OLD\n",
        "failed finish must roll back the unwritten cycle"
    );
}

/// A failing `finish` combined with a failing rollback must invalidate
/// the journal, not discard the rollback error: this is the finish-path
/// twin of the write-path `failed_rollback_marks_journal_invalid`.
#[test]
fn failed_finish_and_failed_rollback_marks_journal_invalid() {
    // Same shape as the `NoRollback` write-path mock, but `finish`
    // fails instead of `write`: both recovery layers are down.
    struct FinishAndRollbackFail {
        content: Vec<u8>,
    }
    impl Write for FinishAndRollbackFail {
        fn write(&mut self, buf: &[u8]) -> io::Result<usize> {
            self.content.extend_from_slice(buf);
            Ok(buf.len())
        }
        fn flush(&mut self) -> io::Result<()> {
            Ok(())
        }
    }
    impl AppendTarget for FinishAndRollbackFail {
        fn pre_len(&mut self) -> io::Result<u64> {
            Ok(self.content.len() as u64)
        }
        fn rollback(&mut self, _len: u64) -> io::Result<()> {
            Err(io::Error::other("injected rollback fault"))
        }
        fn finish(&mut self) -> io::Result<()> {
            Err(io::Error::other("injected fsync fault"))
        }
    }
    let mut target = FinishAndRollbackFail {
        content: b"OLD\n".to_vec(),
    };
    let err = append_buffer(&mut target, b"NEW\n").unwrap_err();
    let message = err.to_string();
    assert!(
        message.contains("rollback") && message.contains("INVALID"),
        "finish+rollback failure must invalidate the journal, got: {message}"
    );
}

/// A failing durability barrier (`finish`/fsync) fails the cycle loudly
/// instead of reporting a durable append that never reached disk.
#[test]
fn failed_finish_fails_the_cycle() {
    struct NoFinish {
        content: Vec<u8>,
    }
    impl Write for NoFinish {
        fn write(&mut self, buf: &[u8]) -> io::Result<usize> {
            self.content.extend_from_slice(buf);
            Ok(buf.len())
        }
        fn flush(&mut self) -> io::Result<()> {
            Ok(())
        }
    }
    impl AppendTarget for NoFinish {
        fn pre_len(&mut self) -> io::Result<u64> {
            Ok(self.content.len() as u64)
        }
        fn rollback(&mut self, len: u64) -> io::Result<()> {
            self.content.truncate(len as usize);
            Ok(())
        }
        fn finish(&mut self) -> io::Result<()> {
            Err(io::Error::other("injected fsync fault"))
        }
    }
    let mut target = NoFinish { content: vec![] };
    let err = append_buffer(&mut target, b"NEW\n").unwrap_err();
    assert_eq!(err.kind(), io::ErrorKind::Other, "{err:?}");
}

#[test]
fn successful_write_keeps_everything() {
    let mut target = FailAfter {
        content: b"OLD\n".to_vec(),
        budget: 1_000_000,
    };
    append_buffer(&mut target, b"NEW\n").expect("clean write");
    assert_eq!(target.content, b"OLD\nNEW\n");
}

#[test]
fn lock_file_is_removed_after_append() {
    let path = journal_path("cleanup");
    let _ = std::fs::remove_file(&path);
    append_records(&path, &[record(7, DecisionCategory::Signal, 1)]).expect("append");
    assert!(
        !path.with_extension("jsonl.lock").exists(),
        "stale lock file must not remain"
    );
    let _ = std::fs::remove_file(&path);
}
