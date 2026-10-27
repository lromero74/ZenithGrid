//! `zenith_shadow`: one read-only shadow decision cycle for a paper account.
//!
//! Usage: `zenith_shadow <account_id> [journal_path]`
//!
//! Reads only the dev-snapshot database named by `DATABASE_URL` and appends
//! observation records to the journal. Refuses (exit 2) when
//! `ENVIRONMENT=production`, when the account is outside the paper
//! allowlist, or when the account row is missing or not flagged paper.
//! Never touches Redis, never takes the trading lease, never executes.

use std::path::PathBuf;

fn usage() -> ! {
    eprintln!("usage: zenith_shadow <account_id> [journal_path]");
    std::process::exit(2);
}

#[tokio::main]
async fn main() {
    let mut args = std::env::args().skip(1);
    let account_id: i32 = match args.next() {
        Some(raw) => raw.parse().unwrap_or_else(|_| usage()),
        None => usage(),
    };
    let journal_path: PathBuf = args.next().map(PathBuf::from).unwrap_or_else(|| {
        std::env::var("ZENITH_SHADOW_JOURNAL")
            .map(PathBuf::from)
            .unwrap_or_else(|_| PathBuf::from("shadow-journal.jsonl"))
    });
    if args.next().is_some() {
        usage();
    }

    // Guards run before any connection: refusal must not touch the network.
    if let Err(reason) = zenith::shadow_runner::require_development() {
        eprintln!("zenith_shadow refused: {reason:?}");
        std::process::exit(2);
    }
    if let Err(reason) = zenith::shadow_runner::validate_account_scope(account_id) {
        eprintln!("zenith_shadow refused: {reason:?}");
        std::process::exit(2);
    }

    let db_url = std::env::var("DATABASE_URL").unwrap_or_else(|_| {
        eprintln!("zenith_shadow: DATABASE_URL is not set (dev-snapshot database required)");
        std::process::exit(1);
    });
    let options = zenith::db::connect_options(&db_url).unwrap_or_else(|e| {
        eprintln!("zenith_shadow: invalid DATABASE_URL: {e}");
        std::process::exit(1);
    });
    let pool = sqlx::PgPool::connect_with(options)
        .await
        .unwrap_or_else(|e| {
            eprintln!("zenith_shadow: cannot connect to dev-snapshot database: {e}");
            std::process::exit(1);
        });

    match zenith::shadow_runner::run_shadow_snapshot(&pool, account_id, &journal_path).await {
        Ok(emitted) => {
            println!("shadow cycle complete: account={account_id} records={emitted}");
        }
        Err(zenith::shadow_runner::ShadowRunError::Refused(reason)) => {
            eprintln!("zenith_shadow refused: {reason:?}");
            std::process::exit(2);
        }
        Err(e) => {
            eprintln!("zenith_shadow failed: {e}");
            std::process::exit(1);
        }
    }
}
