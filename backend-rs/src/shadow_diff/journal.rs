//! Rust-side decision journal loader (JSONL, schema v1).
//!
//! The journal is written by the (later, separate) Rust shadow runner: one
//! [`DecisionRecord`](super::DecisionRecord) per line. This loader only
//! reads: it validates **every** line (a corrupt line anywhere is an error —
//! fail closed, never a silent skip) and then selects the requested
//! `(account_id, day)` scope, so a journal covering many accounts and days
//! can never bleed into one account's diff.

use std::io::Write;
use std::path::{Path, PathBuf};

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
        let record: DecisionRecord =
            serde_json::from_str(line).map_err(|e| DiffError::JournalLine {
                line: line_no,
                message: e.to_string(),
            })?;
        if record.account_id == account_id && record.day == day {
            records.push(record);
        }
    }
    Ok(records)
}

/// Why a journal append was refused or failed.
#[derive(Debug)]
pub enum JournalWriteError {
    /// Another runner holds the journal lock.
    Locked(PathBuf),
    /// Serialization or file I/O failed.
    Io(std::io::Error),
}

impl std::fmt::Display for JournalWriteError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            JournalWriteError::Locked(path) => {
                write!(f, "journal locked by another runner: {}", path.display())
            }
            JournalWriteError::Io(e) => write!(f, "journal write failed: {e}"),
        }
    }
}

impl std::error::Error for JournalWriteError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            JournalWriteError::Locked(_) => None,
            JournalWriteError::Io(e) => Some(e),
        }
    }
}

/// Lock-file path for a journal: `<journal>.jsonl.lock`.
pub fn lock_path(journal_path: &Path) -> PathBuf {
    journal_path.with_extension("jsonl.lock")
}

/// An acquired journal lock. Dropping removes the lock file.
pub struct JournalLock {
    lock_path: PathBuf,
}

impl Drop for JournalLock {
    fn drop(&mut self) {
        let _ = std::fs::remove_file(&self.lock_path);
    }
}

/// Acquire the journal lock with `O_EXCL`: a second concurrent manual run
/// refuses instead of interleaving lines. A crashed run leaves its lock file
/// behind; remove it manually after verifying no runner is active.
pub fn acquire_journal_lock(journal_path: &Path) -> Result<JournalLock, JournalWriteError> {
    let lock_path = lock_path(journal_path);
    match std::fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(&lock_path)
    {
        Ok(_) => Ok(JournalLock { lock_path }),
        Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => {
            Err(JournalWriteError::Locked(lock_path))
        }
        Err(e) => Err(JournalWriteError::Io(e)),
    }
}

/// Write destination for one account cycle's buffer: a real journal file in
/// production, a failing mock in tests (a partial `write_all` must roll the
/// journal back instead of leaving a torn line `load_journal` would reject).
pub trait AppendTarget: Write {
    /// Length the journal must be rolled back to if the cycle fails.
    fn pre_len(&mut self) -> std::io::Result<u64>;
    /// Best-effort rollback to a pre-cycle length after a write error.
    fn rollback(&mut self, len: u64) -> std::io::Result<()>;
    /// Durability barrier after a complete cycle.
    fn finish(&mut self) -> std::io::Result<()>;
}

impl AppendTarget for std::fs::File {
    fn pre_len(&mut self) -> std::io::Result<u64> {
        Ok(self.metadata()?.len())
    }
    fn rollback(&mut self, len: u64) -> std::io::Result<()> {
        self.set_len(len)
    }
    fn finish(&mut self) -> std::io::Result<()> {
        self.sync_all()
    }
}

/// Append one account cycle's buffer, atomically from the caller's view:
/// success means the whole cycle is durable; any `Err` return means the
/// file is exactly as it was before the cycle, so a retry can re-append
/// without duplicating. A write error rolls back to the pre-cycle length;
/// a durability-barrier (`finish`) failure rolls back too, because bytes
/// the runner believes were never stored must not linger for a retry to
/// duplicate. Rollback is best-effort (`set_len` is not guaranteed): if
/// it fails, the returned error says the journal is INVALID and it must
/// be rebuilt (delete + rerun the cycles), never used as evidence.
/// A process crash mid-write is outside this function's reach, so
/// `load_journal` keeps rejecting any corrupt line.
pub fn append_buffer<T: AppendTarget>(target: &mut T, buf: &[u8]) -> std::io::Result<()> {
    let pre_len = target.pre_len()?;
    match target.write_all(buf) {
        Ok(()) => match target.finish() {
            Ok(()) => Ok(()),
            Err(finish_err) => rollback_or_invalid(target, pre_len, finish_err),
        },
        Err(write_err) => rollback_or_invalid(target, pre_len, write_err),
    }
}

/// Roll the journal back after a failed cycle step. Success carries the
/// original error with the file restored; a failed rollback invalidates
/// the journal instead of returning as if it were intact.
fn rollback_or_invalid<T: AppendTarget>(
    target: &mut T,
    pre_len: u64,
    step_err: std::io::Error,
) -> std::io::Result<()> {
    match target.rollback(pre_len) {
        Ok(()) => Err(step_err),
        Err(rollback_err) => Err(std::io::Error::other(format!(
            "journal cycle failed ({step_err}); rollback to {pre_len} bytes \
             also failed ({rollback_err}): journal INVALID, rebuild required, \
             never use as evidence"
        ))),
    }
}

/// Append one account cycle's records as whole JSON lines with a single
/// `write_all` + `fsync`, under the journal lock.
pub fn append_records(
    journal_path: &Path,
    records: &[DecisionRecord],
) -> Result<(), JournalWriteError> {
    let _lock = acquire_journal_lock(journal_path)?;
    let mut buf = String::new();
    for record in records {
        buf.push_str(
            &serde_json::to_string(record)
                .map_err(|e| JournalWriteError::Io(std::io::Error::other(e)))?,
        );
        buf.push('\n');
    }
    let mut file = std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(journal_path)
        .map_err(JournalWriteError::Io)?;
    append_buffer(&mut file, buf.as_bytes()).map_err(JournalWriteError::Io)?;
    Ok(())
}
