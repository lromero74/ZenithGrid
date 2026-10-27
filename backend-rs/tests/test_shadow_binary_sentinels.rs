//! Subprocess sentinels for the `zenith_shadow` binary
//! (T-rust-shadow-decision-runner): production refusal, scope refusal, and
//! the no-Redis proof. The child carries its own environment on the
//! `Command` — the parent test process never mutates its own env — and the
//! refusal paths exit before any database connection, so no test database
//! is needed and no Redis is ever consulted.

use std::process::{Command, Output};

fn shadow_binary() -> Command {
    Command::new(env!("CARGO_BIN_EXE_zenith_shadow"))
}

fn run(mut cmd: Command) -> Output {
    cmd.output().expect("spawn zenith_shadow")
}

/// `ENVIRONMENT=production` refuses with exit 2 and names the fence, even
/// with no `DATABASE_URL` at all: the guard runs before any connection.
#[test]
fn binary_refuses_production_before_connecting() {
    let mut cmd = shadow_binary();
    cmd.arg("7").env("ENVIRONMENT", "production");
    cmd.env_remove("DATABASE_URL");
    let out = run(cmd);
    assert_eq!(out.status.code(), Some(2), "stdout: {}", show(&out));
    let stderr = String::from_utf8_lossy(&out.stderr);
    assert!(
        stderr.contains("NonDevelopmentEnvironment"),
        "must name the fence: {stderr}"
    );
}

/// An account outside 7/8/9 refuses with exit 2 without a database: the
/// allowlist runs before any connection, and no `DATABASE_URL` is required.
#[test]
fn binary_refuses_out_of_scope_account_without_database() {
    let mut cmd = shadow_binary();
    cmd.arg("1").env("ENVIRONMENT", "development");
    cmd.env_remove("DATABASE_URL");
    let out = run(cmd);
    assert_eq!(out.status.code(), Some(2), "stdout: {}", show(&out));
    let stderr = String::from_utf8_lossy(&out.stderr);
    assert!(
        stderr.contains("OutOfScopeAccount(1)"),
        "must name the refusal: {stderr}"
    );
}

/// A missing `ENVIRONMENT` refuses: the guard is an allowlist, and an
/// unset environment proves nothing about where the database lives.
#[test]
fn binary_refuses_missing_environment() {
    let mut cmd = shadow_binary();
    cmd.arg("7").arg("shadow.jsonl");
    cmd.env_remove("ENVIRONMENT");
    cmd.env_remove("DATABASE_URL");
    let out = run(cmd);
    assert_eq!(out.status.code(), Some(2), "stdout: {}", show(&out));
}

/// `staging` is not a development value: anything outside the allowlist
/// refuses, even though it is not production either.
#[test]
fn binary_refuses_staging_environment() {
    let mut cmd = shadow_binary();
    cmd.arg("7").arg("shadow.jsonl");
    cmd.env("ENVIRONMENT", "staging");
    cmd.env_remove("DATABASE_URL");
    let out = run(cmd);
    assert_eq!(out.status.code(), Some(2), "stdout: {}", show(&out));
}

/// Whitespace padding does not smuggle `production` past the fence: the
/// value is trimmed before the allowlist check.
#[test]
fn binary_refuses_whitespace_padded_production() {
    let mut cmd = shadow_binary();
    cmd.arg("7").arg("shadow.jsonl");
    cmd.env("ENVIRONMENT", " production ");
    cmd.env_remove("DATABASE_URL");
    let out = run(cmd);
    assert_eq!(out.status.code(), Some(2), "stdout: {}", show(&out));
}

/// A bogus `REDIS_URL` changes nothing: the runner never consults Redis
/// (no lease, no stream, no telemetry read), so refusal is identical.
#[test]
fn binary_ignores_bogus_redis_url() {
    let mut cmd = shadow_binary();
    cmd.arg("2")
        .env("ENVIRONMENT", "development")
        .env("REDIS_URL", "redis://127.0.0.1:9/bogus");
    cmd.env_remove("DATABASE_URL");
    let out = run(cmd);
    assert_eq!(out.status.code(), Some(2), "stdout: {}", show(&out));
    let stderr = String::from_utf8_lossy(&out.stderr);
    assert!(
        stderr.contains("OutOfScopeAccount(2)"),
        "must refuse on scope, not on Redis: {stderr}"
    );
}

fn show(out: &Output) -> String {
    format!(
        "status={:?} stdout={:?} stderr={:?}",
        out.status.code(),
        String::from_utf8_lossy(&out.stdout),
        String::from_utf8_lossy(&out.stderr),
    )
}
