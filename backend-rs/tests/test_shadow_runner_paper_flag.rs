//! Tests for the shadow decision runner slice 2 (T-rust-shadow-decision-runner):
//! the `is_paper_trading` proof and the decision-flow composition.
//!
//! The query test is pure and always runs. DB tests run only when
//! `ZENITH_PAPER_EXEC_TEST_DATABASE_URL` points at a throwaway PostgreSQL
//! database that already has `parity/schema.sql` loaded (same cluster the
//! paper-exec tests use); otherwise each DB test prints SKIPPED and returns.
//! With `ZENITH_REQUIRE_PG_TESTS=1` a missing URL fails instead of skipping.

use std::sync::atomic::{AtomicI32, Ordering};

use sqlx::PgPool;
use zenith::shadow_runner::{RunnerRefusal, ShadowRunError, run_shadow_snapshot};
use zenith::trader_state_loaders::{PAPER_FLAG_QUERY, load_paper_flag};

/// The flag query must name exactly the columns it needs. `SELECT *` would
/// silently sweep in `api_private_key`, wallet material, RPC credentials,
/// and any secret column a later migration adds.
#[test]
fn paper_flag_query_names_no_secret_columns() {
    let lower = PAPER_FLAG_QUERY.to_lowercase();
    assert!(
        lower.contains("is_paper_trading"),
        "flag query must select is_paper_trading: {PAPER_FLAG_QUERY}"
    );
    for forbidden in [
        "select *",
        "*",
        "api_key_name",
        "api_private_key",
        "wallet_private_key",
        "wallet_address",
        "rpc_url",
        "paper_balances",
    ] {
        assert!(
            !lower.contains(forbidden),
            "flag query must not touch {forbidden}: {PAPER_FLAG_QUERY}"
        );
    }
    assert!(
        lower.contains("where id = $1"),
        "flag query must filter one account: {PAPER_FLAG_QUERY}"
    );
}

/// `run_shadow_snapshot` refuses a non-paper allowlisted account before
/// reading any state: the paper-flag proof is load-bearing, not advisory.
#[test]
fn snapshot_refusal_names_not_paper_account() {
    let err = ShadowRunError::Refused(RunnerRefusal::NotPaperAccount(7));
    assert_eq!(format!("{err}"), "shadow run refused: NotPaperAccount(7)");
}

fn pg_tests_required() -> bool {
    std::env::var("ZENITH_REQUIRE_PG_TESTS").is_ok()
}

async fn test_pool(test_name: &str) -> Option<PgPool> {
    let Ok(url) = std::env::var("ZENITH_PAPER_EXEC_TEST_DATABASE_URL") else {
        if pg_tests_required() {
            panic!(
                "{test_name}: ZENITH_PAPER_EXEC_TEST_DATABASE_URL not set \
                 (ZENITH_REQUIRE_PG_TESTS=1 fail-closed)"
            );
        }
        eprintln!("SKIPPED {test_name}: ZENITH_PAPER_EXEC_TEST_DATABASE_URL not set");
        return None;
    };
    let options = zenith::db::connect_options(&url).expect("valid test database url");
    Some(
        PgPool::connect_with(options)
            .await
            .expect("connect to test database"),
    )
}

/// Each DB test owns distinct ids so parallel tests never share rows.
static NEXT_ID: AtomicI32 = AtomicI32::new(910_000);

async fn seed_account(pool: &PgPool, id: i32, is_paper: Option<bool>) {
    sqlx::query(
        "INSERT INTO trading.accounts (id, name, type, is_active, is_paper_trading) \
         VALUES ($1, $2, 'paper', true, $3) \
         ON CONFLICT (id) DO UPDATE SET is_paper_trading = EXCLUDED.is_paper_trading",
    )
    .bind(id)
    .bind(format!("shadow-flag-test-{id}"))
    .bind(is_paper)
    .execute(pool)
    .await
    .expect("insert account");
}

async fn drop_accounts(pool: &PgPool, ids: &[i32]) {
    sqlx::query("DELETE FROM trading.accounts WHERE id = ANY($1)")
        .bind(ids)
        .execute(pool)
        .await
        .expect("delete accounts");
}

#[tokio::test]
async fn load_paper_flag_true_false_null_and_missing() {
    let Some(pool) = test_pool("load_paper_flag_true_false_null_and_missing").await else {
        return;
    };
    let base = NEXT_ID.fetch_add(10, Ordering::SeqCst);
    let (paper, live, null_flag) = (base, base + 1, base + 2);
    let missing = base + 3;
    seed_account(&pool, paper, Some(true)).await;
    seed_account(&pool, live, Some(false)).await;
    seed_account(&pool, null_flag, None).await;

    assert!(load_paper_flag(&pool, paper).await.expect("read paper"));
    assert!(!load_paper_flag(&pool, live).await.expect("read live"));
    // NULL is not proof of paper: fail closed.
    assert!(!load_paper_flag(&pool, null_flag).await.expect("read null"));
    // Unknown accounts are not paper either.
    assert!(!load_paper_flag(&pool, missing).await.expect("read missing"));

    drop_accounts(&pool, &[paper, live, null_flag]).await;
}

#[tokio::test]
async fn load_paper_flag_is_account_scoped() {
    let Some(pool) = test_pool("load_paper_flag_is_account_scoped").await else {
        return;
    };
    let base = NEXT_ID.fetch_add(10, Ordering::SeqCst);
    let (account_a, account_b) = (base, base + 1);
    seed_account(&pool, account_a, Some(true)).await;
    seed_account(&pool, account_b, Some(false)).await;

    // Same user shape, adjacent ids: each account reads only its own flag.
    assert!(load_paper_flag(&pool, account_a).await.expect("read A"));
    assert!(!load_paper_flag(&pool, account_b).await.expect("read B"));

    drop_accounts(&pool, &[account_a, account_b]).await;
}

#[tokio::test]
async fn run_shadow_snapshot_emits_one_signal_per_attributed_position() {
    let Some(pool) =
        test_pool("run_shadow_snapshot_emits_one_signal_per_attributed_position").await
    else {
        return;
    };
    // An allowlisted account id (7/8/9) flagged paper, with two open
    // positions: one attributed to a bot, one orphaned. Account 7 is a
    // fixed allowlist member, so position ids (not the account id) carry
    // the per-test uniqueness.
    let pos_base = NEXT_ID.fetch_add(100, Ordering::SeqCst);
    sqlx::query(
        "INSERT INTO trading.accounts (id, name, type, is_active, is_paper_trading) \
         VALUES (7, 'shadow-decision-test', 'paper', true, true) \
         ON CONFLICT (id) DO UPDATE SET is_paper_trading = true",
    )
    .execute(&pool)
    .await
    .expect("ensure paper account 7");
    sqlx::query(
        "INSERT INTO trading.bots (id, account_id, exchange_type, name) \
         VALUES (4242, 7, 'coinbase', 'shadow-decision-test') \
         ON CONFLICT (id) DO NOTHING",
    )
    .execute(&pool)
    .await
    .expect("ensure bot 4242");
    sqlx::query("DELETE FROM trading.positions WHERE id = ANY($1)")
        .bind(vec![pos_base, pos_base + 1])
        .execute(&pool)
        .await
        .expect("clear stale positions");
    for (id, bot) in [(pos_base, Some(4242)), (pos_base + 1, None)] {
        sqlx::query(
            "INSERT INTO trading.positions (id, bot_id, account_id, exchange_type, product_id, \
             status, direction) VALUES ($1, $2, 7, 'coinbase', 'ETH-USD', 'open', 'long')",
        )
        .bind(id)
        .bind(bot)
        .execute(&pool)
        .await
        .expect("insert position");
    }

    let dir = tempfile::tempdir().expect("tempdir");
    let journal = dir.path().join("shadow.jsonl");
    let emitted = run_shadow_snapshot(&pool, 7, &journal)
        .await
        .expect("shadow snapshot succeeds");

    // Only the bot-attributed position becomes a record; the orphan is
    // skipped because a DecisionRecord must name a bot.
    assert_eq!(emitted, 1);
    let today = chrono::Utc::now().date_naive();
    let records =
        zenith::shadow_diff::journal::load_journal(&journal, 7, today).expect("reload journal");
    assert_eq!(records.len(), 1);
    assert_eq!(records[0].account_id, 7);
    assert_eq!(records[0].bot_id, 4242);
    assert_eq!(records[0].product_id, "ETH-USD");

    sqlx::query("DELETE FROM trading.positions WHERE id = ANY($1)")
        .bind(vec![pos_base, pos_base + 1])
        .execute(&pool)
        .await
        .expect("delete positions");
    sqlx::query("DELETE FROM trading.bots WHERE id = 4242")
        .execute(&pool)
        .await
        .expect("delete bot");
}

#[tokio::test]
async fn run_shadow_snapshot_refuses_non_paper_allowlisted_account() {
    let Some(pool) = test_pool("run_shadow_snapshot_refuses_non_paper_allowlisted_account").await
    else {
        return;
    };
    // Account 8 is allowlisted but flagged live here: the paper-flag proof
    // must refuse even though scope and environment pass.
    sqlx::query(
        "INSERT INTO trading.accounts (id, name, type, is_active, is_paper_trading) \
         VALUES (8, 'shadow-decision-live', 'paper', true, false) \
         ON CONFLICT (id) DO UPDATE SET is_paper_trading = false",
    )
    .execute(&pool)
    .await
    .expect("ensure live account 8");

    let dir = tempfile::tempdir().expect("tempdir");
    let journal = dir.path().join("shadow.jsonl");
    let err = run_shadow_snapshot(&pool, 8, &journal)
        .await
        .expect_err("live-flagged account must refuse");
    assert!(
        matches!(
            err,
            ShadowRunError::Refused(RunnerRefusal::NotPaperAccount(8))
        ),
        "unexpected error: {err:?}"
    );
    assert!(!journal.exists(), "refusal must not create a journal");
}
