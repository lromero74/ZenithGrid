//! Guards for the read-only shadow decision runner
//! (T-rust-shadow-decision-runner): paper-account scoping and the
//! development-environment fence. Pure decision functions; the thin
//! environment reader is covered by subprocess tests of the real binary,
//! never by mutating the test process's environment.

/// Paper demo accounts the runner may evaluate. Anything else refuses.
pub const PAPER_ACCOUNTS: [i32; 3] = [7, 8, 9];

/// Why the runner refused to proceed.
#[derive(Debug, Clone, PartialEq)]
pub enum RunnerRefusal {
    /// The account is outside the paper allowlist (includes live accounts).
    OutOfScopeAccount(i32),
    /// `ENVIRONMENT` is missing or not in the development allowlist
    /// (`development`/`dev`/`test` after trim + case-fold). Carries the
    /// trimmed value, or `None` when unset or blank: anything the runner
    /// cannot prove is a dev value refuses, production included.
    NonDevelopmentEnvironment(Option<String>),
    /// The account row is missing or not flagged `is_paper_trading`.
    /// Fail closed: the runner only evaluates accounts it can prove are paper.
    NotPaperAccount(i32),
}

/// The runner evaluates only paper demo accounts 7/8/9.
pub fn validate_account_scope(account_id: i32) -> Result<(), RunnerRefusal> {
    if PAPER_ACCOUNTS.contains(&account_id) {
        Ok(())
    } else {
        Err(RunnerRefusal::OutOfScopeAccount(account_id))
    }
}

/// Pure core of [`require_development`]: an explicit allowlist that must
/// accept exactly `development`, `dev`, or `test` (after trim +
/// ASCII case-fold). Everything else — missing, blank, `staging`,
/// `production` (however padded or cased), and anything unknown —
/// refuses before any connection is made.
pub fn require_development_from(environment: Option<&str>) -> Result<(), RunnerRefusal> {
    let normalized = environment
        .map(str::trim)
        .filter(|name| !name.is_empty())
        .map(|name| name.to_ascii_lowercase());
    match normalized.as_deref() {
        Some("development" | "dev" | "test") => Ok(()),
        other => Err(RunnerRefusal::NonDevelopmentEnvironment(
            other.map(str::to_string),
        )),
    }
}

/// Refuse anything outside the development allowlist before connecting
/// anywhere: the runner only ever runs against a dev snapshot.
pub fn require_development() -> Result<(), RunnerRefusal> {
    require_development_from(std::env::var("ENVIRONMENT").ok().as_deref())
}

/// Build the runner's database pool: every connection starts with
/// `default_transaction_read_only=on` (a `-c` startup flag, so it holds
/// for every pooled connection before any query runs). Any write through
/// this pool errors at the database instead of landing; the runner only
/// ever reads, so enforcement costs it nothing.
pub async fn connect_shadow_db(database_url: &str) -> Result<sqlx::PgPool, sqlx::Error> {
    let options = crate::db::connect_options(database_url)
        .map_err(|e| sqlx::Error::Configuration(e.into()))?
        .options([("default_transaction_read_only", "on")]);
    sqlx::PgPool::connect_with(options).await
}

/// Why one shadow cycle failed. Refusals are the expected stop path, never
/// silent drops: the caller reports them and exits non-zero.
#[derive(Debug)]
pub enum ShadowRunError {
    /// A guard refused the run before any state was read.
    Refused(RunnerRefusal),
    /// The dev-snapshot database could not be read.
    Db(sqlx::Error),
    /// The journal append failed (lock held, serialization, or I/O).
    Journal(crate::shadow_diff::journal::JournalWriteError),
}

impl std::fmt::Display for ShadowRunError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            ShadowRunError::Refused(r) => write!(f, "shadow run refused: {r:?}"),
            ShadowRunError::Db(e) => write!(f, "shadow run database read failed: {e}"),
            ShadowRunError::Journal(e) => write!(f, "shadow run journal append failed: {e}"),
        }
    }
}

impl std::error::Error for ShadowRunError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            ShadowRunError::Refused(_) => None,
            ShadowRunError::Db(e) => Some(e),
            ShadowRunError::Journal(e) => Some(e),
        }
    }
}

/// One read-only shadow cycle for `account_id`.
///
/// Order is the contract: environment fence, account allowlist, paper-flag
/// proof, and only then state reads. Nothing is connected, read, or written
/// before the guards pass. Each open position with an attributed bot becomes
/// one `Signal` observation record appended to `journal_path`; positions
/// without a bot or product are skipped (a `DecisionRecord` names both).
/// Returns the number of records appended.
pub async fn run_shadow_snapshot(
    db: &sqlx::PgPool,
    account_id: i32,
    journal_path: &std::path::Path,
) -> Result<usize, ShadowRunError> {
    require_development().map_err(ShadowRunError::Refused)?;
    validate_account_scope(account_id).map_err(ShadowRunError::Refused)?;
    if !crate::trader_state_loaders::load_paper_flag(db, account_id)
        .await
        .map_err(ShadowRunError::Db)?
    {
        return Err(ShadowRunError::Refused(RunnerRefusal::NotPaperAccount(
            account_id,
        )));
    }
    let positions = crate::trader_state_loaders::load_open_positions(db, account_id)
        .await
        .map_err(ShadowRunError::Db)?;
    let now = chrono::Utc::now().naive_utc();
    let records: Vec<crate::shadow_diff::DecisionRecord> = positions
        .iter()
        .filter_map(|p| {
            let (bot_id, product_id) = match (p.bot_id, p.product_id.as_deref()) {
                (Some(bot), Some(product)) => (bot, product),
                _ => return None,
            };
            Some(crate::shadow_diff::DecisionRecord {
                day: now.date(),
                account_id,
                bot_id,
                product_id: product_id.to_string(),
                category: crate::shadow_diff::DecisionCategory::Signal,
                timestamp: now,
                payload: serde_json::json!({
                    "observation": "open_position",
                    "position_id": p.id,
                    "direction": p.direction,
                    "exchange_type": p.exchange_type,
                }),
            })
        })
        .collect();
    crate::shadow_diff::journal::append_records(journal_path, &records)
        .map_err(ShadowRunError::Journal)?;
    Ok(records.len())
}
