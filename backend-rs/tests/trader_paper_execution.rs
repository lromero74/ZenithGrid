//! Tests for the Rust paper execution slice (T-rust-paper-exec).
//!
//! The module is declared in `lib.rs` (`pub mod trader_paper_execution;`) and
//! imported as `zenith::trader_paper_execution::*`; nothing calls it yet, so
//! this slice adds no execution path. Pure tests always run. DB tests run only
//! when `ZENITH_PAPER_EXEC_TEST_DATABASE_URL` points at a throwaway PostgreSQL
//! database that already has `parity/schema.sql` loaded; otherwise each DB test
//! prints SKIPPED and returns, and that is reported as such. With
//! `ZENITH_REQUIRE_PG_TESTS=1` a missing URL fails instead of skipping;
//! verify gates for this crate must set it.

use std::collections::BTreeMap;
use std::sync::atomic::{AtomicI32, Ordering};

use chrono::NaiveDate;
use sqlx::PgPool;
use zenith::engine::position_state::accumulate_close_totals;
use zenith::engine::strategy::types::Position;
use zenith::trader_paper_execution::*;

fn ts() -> chrono::NaiveDateTime {
    NaiveDate::from_ymd_opt(2026, 10, 25)
        .unwrap()
        .and_hms_opt(12, 0, 0)
        .unwrap()
}

/// Fail-closed gate mode: when `ZENITH_REQUIRE_PG_TESTS` is set, a missing
/// test database is a hard failure instead of a skip. Verify gates for this
/// crate must set it so a misconfigured gate cannot go green on skips.
fn pg_tests_required() -> bool {
    std::env::var("ZENITH_REQUIRE_PG_TESTS").is_ok()
}

/// Returns a pool, or None (and prints SKIPPED) when no test DB is configured.
/// With `ZENITH_REQUIRE_PG_TESTS` set, a missing URL panics instead of
/// skipping so the gate fails loudly.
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

/// Each DB test owns a distinct id block so parallel tests never share rows.
static NEXT_BLOCK: AtomicI32 = AtomicI32::new(0);

/// First id block for this process, distinct from any other concurrently
/// running test process.
///
/// Within one process `NEXT_BLOCK` alone keeps tests apart, but two runs
/// (for example a forgotten orphan plus a fresh one) would otherwise reuse the
/// exact same ids and race each other into duplicate keys. The window is
/// derived from pid + sub-second time and leaves ~100k ids for this run.
/// Reruns therefore do not clean each other's rows; that is fine for the
/// throwaway database this suite requires, and it is the price of never
/// colliding with another run.
static BLOCK_BASE: std::sync::OnceLock<i32> = std::sync::OnceLock::new();

fn block_base() -> i32 {
    *BLOCK_BASE.get_or_init(|| {
        let nanos = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|delta| delta.subsec_nanos())
            .unwrap_or(0);
        let seed = u64::from(std::process::id())
            .wrapping_mul(1_000_003)
            .wrapping_add(u64::from(nanos));
        100_000_000 + ((seed % 900) as i32) * 100_000
    })
}

struct Fixture {
    account_id: i32,
    other_account_id: i32,
    position_id: i32,
    other_position_id: i32,
}

/// Seed a target paper account (user A) and a second account with an open
/// position. `same_user` puts the second account under user A too; otherwise
/// it belongs to user B. `product`/`quote` name the traded pair and the
/// balance currency that pays for it (BTC-quoted by default).
async fn seed_with(
    pool: &PgPool,
    paper: bool,
    quote_bal: f64,
    base_bal: f64,
    same_user: bool,
) -> Fixture {
    seed_with_product(
        pool, paper, quote_bal, base_bal, same_user, "ETH-BTC", "BTC",
    )
    .await
}

#[allow(clippy::too_many_arguments)]
async fn seed_with_product(
    pool: &PgPool,
    paper: bool,
    quote_bal: f64,
    base_bal: f64,
    same_user: bool,
    product: &str,
    quote: &str,
) -> Fixture {
    let block = block_base() + NEXT_BLOCK.fetch_add(10, Ordering::SeqCst);
    let fixture = Fixture {
        account_id: block,
        other_account_id: block + 1,
        position_id: block + 2,
        other_position_id: block + 3,
    };
    let user_a = block + 5;
    let user_b = if same_user { user_a } else { block + 6 };
    // Ids are deterministic per process, so clear any rows a previous run left behind.
    let accounts = [fixture.account_id, fixture.other_account_id];
    let positions = [fixture.position_id, fixture.other_position_id];
    sqlx::query("DELETE FROM trading.trades WHERE position_id = ANY($1)")
        .bind(positions.to_vec())
        .execute(pool)
        .await
        .expect("clear trades");
    sqlx::query("DELETE FROM trading.positions WHERE id = ANY($1)")
        .bind(positions.to_vec())
        .execute(pool)
        .await
        .expect("clear positions");
    sqlx::query("DELETE FROM trading.accounts WHERE id = ANY($1)")
        .bind(accounts.to_vec())
        .execute(pool)
        .await
        .expect("clear accounts");
    let users = if user_a == user_b {
        vec![user_a]
    } else {
        vec![user_a, user_b]
    };
    sqlx::query("DELETE FROM auth.users WHERE id = ANY($1)")
        .bind(users.clone())
        .execute(pool)
        .await
        .expect("clear users");
    for user_id in &users {
        sqlx::query(
            "INSERT INTO auth.users (id, email, hashed_password) VALUES ($1, $2, 'test-only')",
        )
        .bind(user_id)
        .bind(format!("paper-test-{user_id}@example.invalid"))
        .execute(pool)
        .await
        .expect("insert user");
    }
    let balances = format!(r#"{{"{quote}": {quote_bal}, "ETH": {base_bal}}}"#);
    let rows = [
        (fixture.account_id, user_a, paper, balances.clone()),
        (fixture.other_account_id, user_b, true, "{}".to_string()),
    ];
    for (id, user_id, is_paper, bal) in rows {
        sqlx::query(
            "INSERT INTO trading.accounts (id, user_id, name, type, is_active, is_paper_trading, paper_balances) \
             VALUES ($1, $2, $3, 'paper', true, $4, $5)",
        )
        .bind(id)
        .bind(user_id)
        .bind(format!("paper-test-{id}"))
        .bind(is_paper)
        .bind(bal)
        .execute(pool)
        .await
        .expect("insert account");
    }
    // Open long position on the target account: 2 ETH held, 0.1 quote spent.
    sqlx::query(
        "INSERT INTO trading.positions (id, account_id, user_id, exchange_type, product_id, status, direction, \
         total_quote_spent, total_base_acquired, average_buy_price, total_quote_received, profit_quote) \
         VALUES ($1, $2, $3, 'coinbase', $4, 'open', 'long', 0.1, 2.0, 0.05, 0.0, 0.0)",
    )
    .bind(fixture.position_id)
    .bind(fixture.account_id)
    .bind(user_a)
    .bind(product)
    .execute(pool)
    .await
    .expect("insert position");
    // Open position on the other account, same product: must never be reached via the target account.
    sqlx::query(
        "INSERT INTO trading.positions (id, account_id, user_id, exchange_type, product_id, status, direction, \
         total_quote_spent, total_base_acquired, average_buy_price, total_quote_received, profit_quote) \
         VALUES ($1, $2, $3, 'coinbase', $4, 'open', 'long', 0.0, 0.0, 0.0, 0.0, 0.0)",
    )
    .bind(fixture.other_position_id)
    .bind(fixture.other_account_id)
    .bind(user_b)
    .bind(product)
    .execute(pool)
    .await
    .expect("insert other position");
    fixture
}

async fn seed(pool: &PgPool, paper: bool, quote_bal: f64, base_bal: f64) -> Fixture {
    seed_with(pool, paper, quote_bal, base_bal, false).await
}

async fn balances_of(pool: &PgPool, account_id: i32) -> BTreeMap<String, f64> {
    let raw: String =
        sqlx::query_scalar("SELECT paper_balances FROM trading.accounts WHERE id = $1")
            .bind(account_id)
            .fetch_one(pool)
            .await
            .expect("read balances");
    parse_paper_balances(&raw).expect("balances parse")
}

async fn trade_count(pool: &PgPool, position_id: i32) -> i64 {
    sqlx::query_scalar("SELECT count(*) FROM trading.trades WHERE position_id = $1")
        .bind(position_id)
        .fetch_one(pool)
        .await
        .expect("count trades")
}

async fn position_row(pool: &PgPool, position_id: i32) -> (String, f64, f64, f64, f64) {
    sqlx::query_as(
        "SELECT status, total_quote_spent, total_base_acquired, total_quote_received, profit_quote \
         FROM trading.positions WHERE id = $1",
    )
    .bind(position_id)
    .fetch_one(pool)
    .await
    .expect("read position")
}

fn buy(f: &Fixture, client_order_id: &str, base: f64, price: f64) -> PaperBuyRequest {
    PaperBuyRequest {
        account_id: f.account_id,
        position_id: f.position_id,
        product_id: "ETH-BTC".into(),
        client_order_id: client_order_id.into(),
        base_size: base,
        fill_price: price,
        executed_at: ts(),
        trade_type: "base_order".into(),
    }
}

fn tp_sell(f: &Fixture, client_order_id: &str, price: f64) -> PaperTakeProfitSellRequest {
    tp_sell_product(f, client_order_id, price, "ETH-BTC")
}

fn tp_sell_product(
    f: &Fixture,
    client_order_id: &str,
    price: f64,
    product: &str,
) -> PaperTakeProfitSellRequest {
    PaperTakeProfitSellRequest {
        account_id: f.account_id,
        position_id: f.position_id,
        product_id: product.into(),
        client_order_id: client_order_id.into(),
        fill_price: price,
        executed_at: ts(),
        trade_type: "take_profit".into(),
    }
}

/// `profit_usd` as stored (NULL reads as None), matching Python's
/// `position.profit_usd` which is left unset when the BTC/USD conversion fails.
async fn profit_usd_of(pool: &PgPool, position_id: i32) -> Option<f64> {
    sqlx::query_scalar("SELECT profit_usd FROM trading.positions WHERE id = $1")
        .bind(position_id)
        .fetch_one(pool)
        .await
        .expect("read profit_usd")
}

fn approx(a: f64, b: f64) -> bool {
    (a - b).abs() < 1e-9
}

// ---------- pure helpers (always run) ----------

#[test]
fn split_product_accepts_base_quote_pair() {
    let (base, quote) = split_product("ETH-BTC").unwrap();
    assert_eq!((base.as_str(), quote.as_str()), ("ETH", "BTC"));
}

#[test]
fn split_product_rejects_malformed_pairs() {
    for bad in ["ETHBTC", "ETH-BTC-USD", "-BTC", "ETH-", ""] {
        assert!(split_product(bad).is_err(), "{bad} should be rejected");
    }
}

#[test]
fn client_order_id_accepts_bounded_ascii() {
    assert!(validate_client_order_id("paper-abc_123").is_ok());
    assert!(validate_client_order_id(&"a".repeat(CLIENT_ORDER_ID_MAX_LEN)).is_ok());
}

#[test]
fn client_order_id_rejects_empty_long_or_unsafe() {
    assert!(validate_client_order_id("").is_err());
    assert!(validate_client_order_id(&"a".repeat(CLIENT_ORDER_ID_MAX_LEN + 1)).is_err());
    assert!(validate_client_order_id("bad id").is_err());
    assert!(validate_client_order_id("bad'; --").is_err());
}

#[test]
fn balances_round_trip_through_json_object() {
    let parsed = parse_paper_balances(r#"{"BTC": 1.5, "ETH": 0.25}"#).unwrap();
    assert!(approx(parsed["BTC"], 1.5));
    assert!(approx(parsed["ETH"], 0.25));
    let rendered = render_paper_balances(&parsed).unwrap();
    assert_eq!(parse_paper_balances(&rendered).unwrap(), parsed);
}

/// Hidden probe for pg_tests_require_flag_is_fail_closed: executed only as a
/// child process with a controlled environment (see below). Returns
/// immediately in normal suite runs.
#[test]
fn pg_tests_required_child_probe() {
    let mode = std::env::var("ZENITH_PG_TESTS_PROBE").unwrap_or_default();
    if mode.is_empty() {
        return;
    }
    if mode == "flag" {
        std::process::exit(i32::from(!pg_tests_required()));
    }
    // mode == "pool": the parent clears the database URL, so reaching the
    // skip path (exit 42) proves optional mode while a fail-closed panic
    // (exit 7) proves required mode. The panic is caught so the child
    // reports a stable code instead of relying on the runtime panic code.
    let rt = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
        .expect("probe runtime");
    let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
        rt.block_on(async { test_pool("probe").await })
    }));
    match result {
        Err(_) => std::process::exit(7),
        Ok(None) => std::process::exit(42),
        Ok(Some(_)) => std::process::exit(3),
    }
}

/// The fail-closed gate flag is process-global: asserting it here by
/// mutating our own environment would race parallel tests reading it through
/// test_pool. Instead each case runs in a child process with its own
/// environment; the parent environment is never touched.
#[test]
fn pg_tests_require_flag_is_fail_closed() {
    fn run_probe(mode: &str, require: bool) -> std::process::Output {
        let exe = std::env::current_exe().expect("test executable");
        let mut cmd = std::process::Command::new(&exe);
        cmd.arg("--exact")
            .arg("pg_tests_required_child_probe")
            .env("ZENITH_PG_TESTS_PROBE", mode)
            // The probe must never touch a database; clearing the URL in the
            // child proves the missing-URL path instead of connecting anywhere.
            .env_remove("ZENITH_PAPER_EXEC_TEST_DATABASE_URL");
        if require {
            cmd.env("ZENITH_REQUIRE_PG_TESTS", "1");
        } else {
            cmd.env_remove("ZENITH_REQUIRE_PG_TESTS");
        }
        // Captured, not inherited: child harness noise stays out of this log
        // and is shown only when an assertion below fails.
        cmd.output().expect("spawn probe")
    }
    fn child_log(out: &std::process::Output) -> String {
        format!(
            "status={} stdout={} stderr={}",
            out.status,
            String::from_utf8_lossy(&out.stdout),
            String::from_utf8_lossy(&out.stderr)
        )
    }
    let flag_set = run_probe("flag", true);
    assert!(flag_set.status.success(), "flag set must report required");
    let flag_unset = run_probe("flag", false);
    assert!(
        !flag_unset.status.success(),
        "flag unset must report optional"
    );
    let pool_skip = run_probe("pool", false);
    assert_eq!(
        pool_skip.status.code(),
        Some(42),
        "optional missing-URL must skip, not fail ({})",
        child_log(&pool_skip)
    );
    let pool_fail = run_probe("pool", true);
    assert_eq!(
        pool_fail.status.code(),
        Some(7),
        "required missing-URL must fail closed, not skip ({})",
        child_log(&pool_fail)
    );
}

#[test]
fn balances_reject_non_object_json() {
    assert!(matches!(
        parse_paper_balances("[1,2]"),
        Err(PaperExecError::CorruptBalances(_))
    ));
    assert!(matches!(
        parse_paper_balances("not json"),
        Err(PaperExecError::CorruptBalances(_))
    ));
}

#[test]
fn render_refuses_non_finite_balance_instead_of_writing_null() {
    let mut balances = BTreeMap::new();
    balances.insert("BTC".to_string(), f64::INFINITY);
    assert!(matches!(
        render_paper_balances(&balances),
        Err(PaperExecError::NonFiniteBalance { currency }) if currency == "BTC"
    ));
    balances.insert("BTC".to_string(), f64::NAN);
    assert!(render_paper_balances(&balances).is_err());
}

#[tokio::test]
async fn buy_rejects_non_positive_size_or_price_before_any_db_work() {
    // A lazily-connected pool to an unreachable address proves no DB call happens.
    let pool = PgPool::connect_lazy("postgres://nobody@127.0.0.1:1/none").unwrap();
    let mut request = buy(
        &Fixture {
            account_id: 1,
            other_account_id: 2,
            position_id: 3,
            other_position_id: 4,
        },
        "cid-1",
        0.0,
        0.05,
    );
    assert!(matches!(
        execute_paper_buy(&pool, &request).await,
        Err(PaperExecError::InvalidRequest(_))
    ));
    request.base_size = 1.0;
    request.fill_price = -1.0;
    assert!(matches!(
        execute_paper_buy(&pool, &request).await,
        Err(PaperExecError::InvalidRequest(_))
    ));
}

// ---------- DB behaviour (needs ZENITH_PAPER_EXEC_TEST_DATABASE_URL) ----------

#[tokio::test]
async fn buy_debits_quote_credits_base_and_writes_trade_and_position_atomically() {
    let Some(pool) = test_pool("buy_debits_quote").await else {
        return;
    };
    let f = seed(&pool, true, 1.0, 0.0).await;
    let fill = execute_paper_buy(&pool, &buy(&f, "cid-buy-happy", 0.5, 0.05))
        .await
        .unwrap();

    assert!(!fill.replayed);
    assert_eq!(fill.side, "buy");
    assert!(approx(fill.base_amount, 0.5));
    assert!(approx(fill.quote_amount, 0.025));

    let balances = balances_of(&pool, f.account_id).await;
    assert!(approx(balances["BTC"], 1.0 - 0.025));
    assert!(approx(balances["ETH"], 0.5));

    let (status, spent, held, _, _) = position_row(&pool, f.position_id).await;
    assert_eq!(status, "open");
    assert!(approx(spent, 0.1 + 0.025));
    assert!(approx(held, 2.5));
    assert_eq!(trade_count(&pool, f.position_id).await, 1);
}

#[tokio::test]
async fn buy_rejects_non_paper_account_without_any_write() {
    let Some(pool) = test_pool("buy_rejects_non_paper").await else {
        return;
    };
    let f = seed(&pool, false, 1.0, 0.0).await;
    let result = execute_paper_buy(&pool, &buy(&f, "cid-not-paper", 0.5, 0.05)).await;
    assert!(matches!(result, Err(PaperExecError::NotPaperAccount(id)) if id == f.account_id));
    assert!(approx(balances_of(&pool, f.account_id).await["BTC"], 1.0));
    assert_eq!(trade_count(&pool, f.position_id).await, 0);
}

#[tokio::test]
async fn buy_rejects_unknown_account() {
    let Some(pool) = test_pool("buy_unknown_account").await else {
        return;
    };
    let f = seed(&pool, true, 1.0, 0.0).await;
    let mut request = buy(&f, "cid-unknown", 0.5, 0.05);
    request.account_id = 2_000_000_000;
    assert!(matches!(
        execute_paper_buy(&pool, &request).await,
        Err(PaperExecError::AccountNotFound(2_000_000_000))
    ));
}

#[tokio::test]
async fn buy_refuses_position_owned_by_another_user_with_no_writes() {
    let Some(pool) = test_pool("buy_cross_user").await else {
        return;
    };
    let f = seed(&pool, true, 1.0, 0.0).await;
    let mut request = buy(&f, "cid-cross-user", 0.5, 0.05);
    request.position_id = f.other_position_id;
    let result = execute_paper_buy(&pool, &request).await;
    assert!(
        matches!(result, Err(PaperExecError::PositionNotFound { .. })),
        "got {result:?}"
    );
    assert!(approx(balances_of(&pool, f.account_id).await["BTC"], 1.0));
    let other = balances_of(&pool, f.other_account_id).await;
    assert!(approx(other.get("BTC").copied().unwrap_or(0.0), 0.0));
    assert_eq!(trade_count(&pool, f.other_position_id).await, 0);
}

#[tokio::test]
async fn buy_refuses_same_users_other_account_position_with_no_writes() {
    let Some(pool) = test_pool("buy_same_user").await else {
        return;
    };
    let f = seed_with(&pool, true, 1.0, 0.0, true).await;
    let mut request = buy(&f, "cid-same-user", 0.5, 0.05);
    request.position_id = f.other_position_id;
    let result = execute_paper_buy(&pool, &request).await;
    assert!(
        matches!(result, Err(PaperExecError::PositionNotFound { .. })),
        "got {result:?}"
    );
    assert!(approx(balances_of(&pool, f.account_id).await["BTC"], 1.0));
    assert_eq!(trade_count(&pool, f.other_position_id).await, 0);
}

#[tokio::test]
async fn buy_insufficient_quote_rolls_back_every_write() {
    let Some(pool) = test_pool("buy_insufficient").await else {
        return;
    };
    let f = seed(&pool, true, 0.01, 0.0).await;
    let result = execute_paper_buy(&pool, &buy(&f, "cid-poor", 0.5, 0.05)).await;
    assert!(
        matches!(result, Err(PaperExecError::InsufficientBalance { .. })),
        "got {result:?}"
    );
    assert!(approx(balances_of(&pool, f.account_id).await["BTC"], 0.01));
    let (_, spent, held, _, _) = position_row(&pool, f.position_id).await;
    assert!(approx(spent, 0.1) && approx(held, 2.0));
    assert_eq!(trade_count(&pool, f.position_id).await, 0);
}

#[tokio::test]
async fn buy_overflowing_quote_is_refused_with_no_writes() {
    let Some(pool) = test_pool("buy_overflow").await else {
        return;
    };
    let f = seed(&pool, true, 1.0, 0.0).await;
    // 1e308 * 10 overflows to infinity; that must never reach the balance row.
    let result = execute_paper_buy(&pool, &buy(&f, "cid-overflow", 1e308, 10.0)).await;
    assert!(
        matches!(result, Err(PaperExecError::InvalidRequest(_))),
        "got {result:?}"
    );
    assert!(approx(balances_of(&pool, f.account_id).await["BTC"], 1.0));
    assert_eq!(trade_count(&pool, f.position_id).await, 0);
}

#[tokio::test]
async fn buy_underflowing_quote_to_zero_is_refused_with_no_writes() {
    let Some(pool) = test_pool("buy_underflow").await else {
        return;
    };
    let f = seed(&pool, true, 1.0, 0.0).await;
    // 1e-200 * 1e-200 underflows to 0.0; a zero-cost buy must not book free base.
    let result = execute_paper_buy(&pool, &buy(&f, "cid-underflow", 1e-200, 1e-200)).await;
    assert!(
        matches!(result, Err(PaperExecError::InvalidRequest(_))),
        "got {result:?}"
    );
    assert!(approx(balances_of(&pool, f.account_id).await["BTC"], 1.0));
    assert!(approx(
        balances_of(&pool, f.account_id)
            .await
            .get("ETH")
            .copied()
            .unwrap_or(0.0),
        0.0
    ));
    assert_eq!(trade_count(&pool, f.position_id).await, 0);
}

#[tokio::test]
async fn buy_on_closed_position_is_rejected() {
    let Some(pool) = test_pool("buy_closed_position").await else {
        return;
    };
    let f = seed(&pool, true, 1.0, 0.0).await;
    sqlx::query("UPDATE trading.positions SET status = 'closed' WHERE id = $1")
        .bind(f.position_id)
        .execute(&pool)
        .await
        .unwrap();
    let result = execute_paper_buy(&pool, &buy(&f, "cid-closed", 0.5, 0.05)).await;
    assert!(
        matches!(result, Err(PaperExecError::PositionNotOpen { .. })),
        "got {result:?}"
    );
}

#[tokio::test]
async fn buy_on_short_position_is_refused_with_no_writes() {
    let Some(pool) = test_pool("buy_short").await else {
        return;
    };
    let f = seed(&pool, true, 1.0, 0.0).await;
    sqlx::query("UPDATE trading.positions SET direction = 'short' WHERE id = $1")
        .bind(f.position_id)
        .execute(&pool)
        .await
        .unwrap();
    let result = execute_paper_buy(&pool, &buy(&f, "cid-short", 0.5, 0.05)).await;
    assert!(
        matches!(result, Err(PaperExecError::InvalidRequest(_))),
        "got {result:?}"
    );
    assert!(approx(balances_of(&pool, f.account_id).await["BTC"], 1.0));
    assert_eq!(trade_count(&pool, f.position_id).await, 0);
}

#[tokio::test]
async fn buy_replay_with_same_client_order_id_does_not_double_debit() {
    let Some(pool) = test_pool("buy_replay").await else {
        return;
    };
    let f = seed(&pool, true, 1.0, 0.0).await;
    let first = execute_paper_buy(&pool, &buy(&f, "cid-replay", 0.5, 0.05))
        .await
        .unwrap();
    let second = execute_paper_buy(&pool, &buy(&f, "cid-replay", 0.5, 0.05))
        .await
        .unwrap();

    assert!(!first.replayed);
    assert!(second.replayed);
    assert_eq!(second.trade_id, first.trade_id);
    assert!(approx(
        balances_of(&pool, f.account_id).await["BTC"],
        1.0 - 0.025
    ));
    assert_eq!(trade_count(&pool, f.position_id).await, 1);
}

#[tokio::test]
async fn buy_replay_with_different_size_is_a_conflict() {
    let Some(pool) = test_pool("buy_replay_conflict").await else {
        return;
    };
    let f = seed(&pool, true, 1.0, 0.0).await;
    execute_paper_buy(&pool, &buy(&f, "cid-conflict", 0.5, 0.05))
        .await
        .unwrap();
    let result = execute_paper_buy(&pool, &buy(&f, "cid-conflict", 0.7, 0.05)).await;
    assert!(
        matches!(result, Err(PaperExecError::ReplayConflict { .. })),
        "got {result:?}"
    );
    assert!(approx(
        balances_of(&pool, f.account_id).await["BTC"],
        1.0 - 0.025
    ));
    assert_eq!(trade_count(&pool, f.position_id).await, 1);
}

#[tokio::test]
async fn buy_replay_with_different_product_is_a_conflict() {
    let Some(pool) = test_pool("buy_replay_product").await else {
        return;
    };
    let f = seed(&pool, true, 1.0, 0.0).await;
    execute_paper_buy(&pool, &buy(&f, "cid-product", 0.5, 0.05))
        .await
        .unwrap();
    let mut other_product = buy(&f, "cid-product", 0.5, 0.05);
    other_product.product_id = "ETH-USD".into();
    let result = execute_paper_buy(&pool, &other_product).await;
    assert!(
        matches!(result, Err(PaperExecError::ReplayConflict { .. })),
        "got {result:?}"
    );
    assert_eq!(trade_count(&pool, f.position_id).await, 1);
}

#[tokio::test]
async fn concurrent_duplicate_buys_book_exactly_once() {
    let Some(pool) = test_pool("buy_concurrent").await else {
        return;
    };
    let f = seed(&pool, true, 1.0, 0.0).await;
    let a = buy(&f, "cid-race", 0.5, 0.05);
    let b = a.clone();
    let (p1, p2) = (pool.clone(), pool.clone());
    let (r1, r2) = tokio::join!(
        async move { execute_paper_buy(&p1, &a).await },
        async move { execute_paper_buy(&p2, &b).await },
    );
    let (r1, r2) = (r1.unwrap(), r2.unwrap());
    assert_ne!(
        r1.replayed, r2.replayed,
        "exactly one of the two must be the original booking"
    );
    assert_eq!(r1.trade_id, r2.trade_id);
    assert!(approx(
        balances_of(&pool, f.account_id).await["BTC"],
        1.0 - 0.025
    ));
    assert_eq!(trade_count(&pool, f.position_id).await, 1);
}

#[tokio::test]
async fn injected_failure_after_position_write_rolls_back_position_and_balances() {
    let Some(pool) = test_pool("buy_injected_rollback").await else {
        return;
    };
    let f = seed(&pool, true, 1.0, 0.0).await;
    // Mark only this account so the failure trigger cannot touch other tests.
    sqlx::query("UPDATE trading.accounts SET name = 'inject-fail' WHERE id = $1")
        .bind(f.account_id)
        .execute(&pool)
        .await
        .unwrap();
    sqlx::query(
        "CREATE OR REPLACE FUNCTION trading.paper_exec_test_inject_failure() RETURNS trigger \
         LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'injected failure'; END $$",
    )
    .execute(&pool)
    .await
    .unwrap();
    sqlx::query("DROP TRIGGER IF EXISTS paper_exec_test_inject ON trading.accounts")
        .execute(&pool)
        .await
        .unwrap();
    sqlx::query(
        "CREATE TRIGGER paper_exec_test_inject BEFORE UPDATE ON trading.accounts FOR EACH ROW \
         WHEN (NEW.name = 'inject-fail') EXECUTE FUNCTION trading.paper_exec_test_inject_failure()",
    )
    .execute(&pool)
    .await
    .unwrap();

    // The balance write happens last, after the position UPDATE and trade INSERT,
    // so this failure proves those earlier writes roll back with it.
    let result = execute_paper_buy(&pool, &buy(&f, "cid-injected", 0.5, 0.05)).await;

    sqlx::query("DROP TRIGGER IF EXISTS paper_exec_test_inject ON trading.accounts")
        .execute(&pool)
        .await
        .unwrap();
    assert!(
        matches!(result, Err(PaperExecError::Database(_))),
        "got {result:?}"
    );
    assert!(approx(balances_of(&pool, f.account_id).await["BTC"], 1.0));
    let (_, spent, held, _, _) = position_row(&pool, f.position_id).await;
    assert!(
        approx(spent, 0.1) && approx(held, 2.0),
        "position UPDATE must roll back"
    );
    assert_eq!(
        trade_count(&pool, f.position_id).await,
        0,
        "trade INSERT must roll back"
    );
}

#[tokio::test]
async fn take_profit_sell_closes_position_credits_quote_and_records_profit() {
    let Some(pool) = test_pool("tp_sell_close").await else {
        return;
    };
    let f = seed(&pool, true, 0.0, 2.0).await;
    let fill = execute_paper_take_profit_sell(&pool, &tp_sell(&f, "cid-tp", 0.08))
        .await
        .unwrap();

    assert!(!fill.replayed);
    assert_eq!(fill.side, "sell");
    assert!(approx(fill.base_amount, 2.0));
    assert!(approx(fill.quote_amount, 0.16));

    let balances = balances_of(&pool, f.account_id).await;
    assert!(approx(balances["ETH"], 0.0));
    assert!(approx(balances["BTC"], 0.16));

    let (status, _, held, received, profit) = position_row(&pool, f.position_id).await;
    assert_eq!(status, "closed");
    assert!(
        approx(held, 2.0),
        "held base is preserved on the closed row (full close)"
    );
    assert!(approx(received, 0.16));
    assert!(approx(profit, 0.16 - 0.1));
    assert_eq!(trade_count(&pool, f.position_id).await, 1);
}

#[tokio::test]
async fn take_profit_sell_percentage_matches_lifetime_formula_for_plain_close() {
    let Some(pool) = test_pool("tp_sell_pct").await else {
        return;
    };
    let f = seed(&pool, true, 0.0, 2.0).await;
    execute_paper_take_profit_sell(&pool, &tp_sell(&f, "cid-tp-pct", 0.08))
        .await
        .unwrap();
    let pct: f64 =
        sqlx::query_scalar("SELECT profit_percentage FROM trading.positions WHERE id = $1")
            .bind(f.position_id)
            .fetch_one(&pool)
            .await
            .unwrap();
    // Python lifetime formula with zero priors: profit / (received - exit_fees - profit) * 100
    // = 0.06 / (0.16 - 0 - 0.06) * 100 = 0.06 / 0.10 * 100 = 60.
    assert!(approx(pct, 60.0), "got {pct}");
}

#[tokio::test]
async fn take_profit_sell_on_closed_position_is_rejected() {
    let Some(pool) = test_pool("tp_sell_closed").await else {
        return;
    };
    let f = seed(&pool, true, 0.0, 2.0).await;
    execute_paper_take_profit_sell(&pool, &tp_sell(&f, "cid-tp-first", 0.08))
        .await
        .unwrap();
    let result = execute_paper_take_profit_sell(&pool, &tp_sell(&f, "cid-tp-second", 0.09)).await;
    assert!(
        matches!(result, Err(PaperExecError::PositionNotOpen { .. })),
        "got {result:?}"
    );
    assert!(approx(balances_of(&pool, f.account_id).await["BTC"], 0.16));
}

#[tokio::test]
async fn take_profit_sell_replay_returns_stored_fill_without_second_credit() {
    let Some(pool) = test_pool("tp_sell_replay").await else {
        return;
    };
    let f = seed(&pool, true, 0.0, 2.0).await;
    let first = execute_paper_take_profit_sell(&pool, &tp_sell(&f, "cid-tp-replay", 0.08))
        .await
        .unwrap();
    let second = execute_paper_take_profit_sell(&pool, &tp_sell(&f, "cid-tp-replay", 0.08))
        .await
        .unwrap();
    assert!(second.replayed);
    assert_eq!(second.trade_id, first.trade_id);
    assert!(approx(balances_of(&pool, f.account_id).await["BTC"], 0.16));
    assert_eq!(trade_count(&pool, f.position_id).await, 1);
}

#[tokio::test]
async fn take_profit_sell_replay_with_different_product_is_a_conflict() {
    let Some(pool) = test_pool("tp_sell_replay_product").await else {
        return;
    };
    let f = seed(&pool, true, 0.0, 2.0).await;
    execute_paper_take_profit_sell(&pool, &tp_sell(&f, "cid-tp-prod", 0.08))
        .await
        .unwrap();
    let mut other_product = tp_sell(&f, "cid-tp-prod", 0.08);
    other_product.product_id = "ETH-USD".into();
    let result = execute_paper_take_profit_sell(&pool, &other_product).await;
    assert!(
        matches!(result, Err(PaperExecError::ReplayConflict { .. })),
        "got {result:?}"
    );
}

#[tokio::test]
async fn take_profit_sell_with_no_held_base_is_rejected() {
    let Some(pool) = test_pool("tp_sell_no_base").await else {
        return;
    };
    let f = seed(&pool, true, 0.0, 0.0).await;
    sqlx::query("UPDATE trading.positions SET total_base_acquired = 0 WHERE id = $1")
        .bind(f.position_id)
        .execute(&pool)
        .await
        .unwrap();
    let result = execute_paper_take_profit_sell(&pool, &tp_sell(&f, "cid-tp-empty", 0.08)).await;
    assert!(
        matches!(result, Err(PaperExecError::InvalidRequest(_))),
        "got {result:?}"
    );
    assert_eq!(trade_count(&pool, f.position_id).await, 0);
}

#[tokio::test]
async fn take_profit_sell_on_position_with_prior_receipts_is_refused() {
    let Some(pool) = test_pool("tp_sell_prior_receipts").await else {
        return;
    };
    let f = seed(&pool, true, 0.0, 2.0).await;
    sqlx::query("UPDATE trading.positions SET total_quote_received = 0.01, profit_quote = 0.005 WHERE id = $1")
        .bind(f.position_id)
        .execute(&pool)
        .await
        .unwrap();
    let result = execute_paper_take_profit_sell(&pool, &tp_sell(&f, "cid-tp-prior", 0.08)).await;
    assert!(
        matches!(result, Err(PaperExecError::InvalidRequest(_))),
        "got {result:?}"
    );
    assert!(approx(balances_of(&pool, f.account_id).await["ETH"], 2.0));
    assert_eq!(trade_count(&pool, f.position_id).await, 0);
}

#[tokio::test]
async fn take_profit_sell_on_short_position_is_refused_with_no_writes() {
    let Some(pool) = test_pool("tp_sell_short").await else {
        return;
    };
    let f = seed(&pool, true, 0.0, 2.0).await;
    sqlx::query("UPDATE trading.positions SET direction = 'short' WHERE id = $1")
        .bind(f.position_id)
        .execute(&pool)
        .await
        .unwrap();
    let result = execute_paper_take_profit_sell(&pool, &tp_sell(&f, "cid-tp-short", 0.08)).await;
    assert!(
        matches!(result, Err(PaperExecError::InvalidRequest(_))),
        "got {result:?}"
    );
    assert!(approx(balances_of(&pool, f.account_id).await["ETH"], 2.0));
    assert_eq!(trade_count(&pool, f.position_id).await, 0);
}

#[tokio::test]
async fn take_profit_sell_balance_overflow_is_refused_with_no_writes() {
    let Some(pool) = test_pool("tp_sell_balance_overflow").await else {
        return;
    };
    // Quote balance f64::MAX plus 8e307 of proceeds (finite) overflows the balance sum to infinity.
    let f = seed(&pool, true, f64::MAX, 2.0).await;
    let result =
        execute_paper_take_profit_sell(&pool, &tp_sell(&f, "cid-tp-overflow", 4e307)).await;
    assert!(
        matches!(result, Err(PaperExecError::NonFiniteBalance { .. })),
        "got {result:?}"
    );
    assert!(approx(balances_of(&pool, f.account_id).await["ETH"], 2.0));
    let (status, _, _, _, _) = position_row(&pool, f.position_id).await;
    assert_eq!(status, "open");
    assert_eq!(trade_count(&pool, f.position_id).await, 0);
}

#[tokio::test]
async fn buy_on_future_product_type_is_refused_with_no_writes() {
    let Some(pool) = test_pool("buy_future_product").await else {
        return;
    };
    let f = seed(&pool, true, 1.0, 0.0).await;
    sqlx::query("UPDATE trading.positions SET product_type = 'future' WHERE id = $1")
        .bind(f.position_id)
        .execute(&pool)
        .await
        .unwrap();
    let result = execute_paper_buy(&pool, &buy(&f, "cid-perp-buy", 0.5, 0.05)).await;
    assert!(
        matches!(result, Err(PaperExecError::InvalidRequest(_))),
        "got {result:?}"
    );
    assert!(approx(balances_of(&pool, f.account_id).await["BTC"], 1.0));
    assert_eq!(trade_count(&pool, f.position_id).await, 0);
}

#[tokio::test]
async fn take_profit_sell_on_future_product_type_is_refused_with_no_writes() {
    let Some(pool) = test_pool("tp_sell_future_product").await else {
        return;
    };
    let f = seed(&pool, true, 0.0, 2.0).await;
    sqlx::query("UPDATE trading.positions SET product_type = 'future' WHERE id = $1")
        .bind(f.position_id)
        .execute(&pool)
        .await
        .unwrap();
    let result = execute_paper_take_profit_sell(&pool, &tp_sell(&f, "cid-perp-sell", 0.08)).await;
    assert!(
        matches!(result, Err(PaperExecError::InvalidRequest(_))),
        "got {result:?}"
    );
    assert!(approx(balances_of(&pool, f.account_id).await["ETH"], 2.0));
    let (status, _, _, _, _) = position_row(&pool, f.position_id).await;
    assert_eq!(status, "open");
    assert_eq!(trade_count(&pool, f.position_id).await, 0);
}

#[tokio::test]
async fn null_product_type_is_treated_as_spot_like_python() {
    let Some(pool) = test_pool("null_product_type").await else {
        return;
    };
    let f = seed(&pool, true, 1.0, 0.0).await;
    sqlx::query("UPDATE trading.positions SET product_type = NULL WHERE id = $1")
        .bind(f.position_id)
        .execute(&pool)
        .await
        .unwrap();
    let fill = execute_paper_buy(&pool, &buy(&f, "cid-null-type", 0.5, 0.05))
        .await
        .unwrap();
    assert!(!fill.replayed);
    assert!(approx(balances_of(&pool, f.account_id).await["ETH"], 0.5));
}

#[tokio::test]
async fn take_profit_sell_percentage_overflow_is_refused_with_no_writes() {
    let Some(pool) = test_pool("tp_sell_pct_overflow").await else {
        return;
    };
    let f = seed(&pool, true, 0.0, 2.0).await;
    // proceeds = 2.0 * 5e306 = 1e307 is finite, but profit / 0.1 * 100 overflows to infinity.
    let result = execute_paper_take_profit_sell(&pool, &tp_sell(&f, "cid-tp-pct-inf", 5e306)).await;
    assert!(
        matches!(result, Err(PaperExecError::InvalidRequest(_))),
        "got {result:?}"
    );
    assert!(approx(balances_of(&pool, f.account_id).await["ETH"], 2.0));
    assert!(approx(
        balances_of(&pool, f.account_id)
            .await
            .get("BTC")
            .copied()
            .unwrap_or(0.0),
        0.0
    ));
    let (status, _, _, received, profit) = position_row(&pool, f.position_id).await;
    assert_eq!(status, "open");
    assert!(approx(received, 0.0) && approx(profit, 0.0));
    assert_eq!(trade_count(&pool, f.position_id).await, 0);
}

// ---------- recorded Python fixtures for the close totals (always run) ----------

/// Values recorded by RUNNING Python, not hand-derived. Recorded 2026-10-26
/// from `origin/main` with
/// `backend/venv/bin/python`:
///
/// ```text
/// from app.services.pnl_service import calculate_realized_spot_profit
/// from app.trading_engine.sell_bookkeeping import _accumulate_close_totals
/// profit, pct = calculate_realized_spot_profit(spent, received, 0.0, 0.0)
/// _accumulate_close_totals(position, received, profit, profit_percentage=pct)
/// ```
///
/// i.e. the full-close branch of `sell_bookkeeping`. Tuples are
/// `(total_quote_spent, quote_received, stored total_quote_received,
/// stored profit_quote, stored profit_percentage)`. All four vectors are
/// no-prior plain full closes, so Python (and this port) stores the step
/// percentage, not the reconstructed basis.
/// (T-canonical-pnl-both-backends: the (1, 1e22) and (3, 1e16) vectors used
/// to pin the cancelled reconstruction 0.0 / 2.5e17; they now pin the step
/// values 1e24 / 3.333e17.)
const PYTHON_FULL_CLOSE_FIXTURES: [(f64, f64, f64, f64, f64); 4] = [
    // plain profit
    (100.0, 160.0, 160.0, 60.0, 60.0),
    // fractional cost basis
    (0.1, 0.16, 0.16, 0.06, 60.0),
    // large magnitude: step percentage stored, not the cancelled 0.0
    (1.0, 1e22, 1e22, 1e22, 1e24),
    // near-cancellation: stored percentage IS the step percentage
    (
        3.0,
        1e16,
        1e16,
        9_999_999_999_999_996.0,
        3.333_333_333_333_332e17,
    ),
];

#[test]
fn python_recorded_full_close_fixtures_match_stored_totals() {
    for (spent, received, want_received, want_profit, want_pct) in PYTHON_FULL_CLOSE_FIXTURES {
        let step_profit = received - spent; // calculate_realized_spot_profit(spent, received, 0, 0)
        let step_percentage = step_profit / spent * 100.0;
        let totals = accumulate_close_totals(
            &Position {
                total_quote_spent: Some(spent),
                total_quote_received: Some(0.0),
                profit_quote: Some(0.0),
                entry_fees_quote: Some(0.0),
                exit_fees_quote: Some(0.0),
                ..Position::default()
            },
            received,
            step_profit,
            Some(step_percentage),
        );
        assert_eq!(
            totals.total_quote_received, want_received,
            "total_quote_received for spent={spent} received={received}"
        );
        assert_eq!(
            totals.profit_quote, want_profit,
            "profit_quote for spent={spent} received={received}"
        );
        assert_eq!(
            totals.profit_percentage, want_pct,
            "stored profit_percentage for spent={spent} received={received}"
        );
    }
}

/// The former cancellation vector: the stored basis used to reconstruct to 0
/// by cancellation while the step percentage was 1e24, and Rust stored the
/// same 0.0 Python stored. Since T-canonical-pnl-both-backends the no-prior
/// plain full close stores the step percentage in both backends, so stored
/// and step agree at 1e24.
/// (T-canonical-pnl-both-backends: this test asserted the old divergence;
/// it now pins the agreement.)
#[test]
fn python_recorded_cancellation_vector_matches_step_percentage() {
    let (spent, received) = (1.0, 1e22);
    let step_profit = received - spent;
    let step_percentage = step_profit / spent * 100.0;
    let totals = accumulate_close_totals(
        &Position {
            total_quote_spent: Some(spent),
            total_quote_received: Some(0.0),
            profit_quote: Some(0.0),
            entry_fees_quote: Some(0.0),
            exit_fees_quote: Some(0.0),
            ..Position::default()
        },
        received,
        step_profit,
        Some(step_percentage),
    );
    assert_eq!(
        step_percentage, 1e24,
        "Python step percentage for this vector"
    );
    assert_eq!(totals.profit_percentage, 1e24, "Python stored percentage");
    assert_eq!(totals.profit_percentage, step_percentage);
}

// ---------- account scoping of the position writes ----------

/// Hard rule: the position writes carry an `account_id` predicate of their own,
/// so a mismatched account touches nothing even if a caller skipped the lock.
#[tokio::test]
async fn position_writes_are_account_scoped_and_refuse_foreign_rows() {
    let Some(pool) = test_pool("scoped_writes").await else {
        return;
    };
    let f = seed(&pool, true, 0.0, 2.0).await;
    let mut tx = pool.begin().await.unwrap();
    let wrong = f.other_account_id;
    let buy_rows = apply_buy_totals(&mut tx, wrong, f.position_id, 9.0, 9.0, 1.0)
        .await
        .expect("update runs");
    let close_rows = apply_close_totals(
        &mut tx,
        wrong,
        f.position_id,
        ts(),
        1.0,
        9.0,
        9.0,
        9.0,
        Some(9.0),
    )
    .await
    .expect("update runs");
    tx.rollback().await.unwrap();
    assert_eq!(buy_rows, 0, "foreign account must not update the position");
    assert_eq!(close_rows, 0, "foreign account must not close the position");
    let (status, spent, base, received, profit) = position_row(&pool, f.position_id).await;
    assert_eq!(status, "open");
    assert!(approx(spent, 0.1));
    assert!(approx(base, 2.0));
    assert!(approx(received, 0.0) && approx(profit, 0.0));
}

// ---------- profit_usd parity ----------

/// Python writes `profit_usd = profit_quote` for a non-BTC quote.
#[tokio::test]
async fn close_writes_profit_usd_for_non_btc_quote() {
    let Some(pool) = test_pool("profit_usd_usd_quote").await else {
        return;
    };
    let f = seed_with_product(&pool, true, 0.0, 2.0, false, "ETH-USD", "USD").await;
    let fill =
        execute_paper_take_profit_sell(&pool, &tp_sell_product(&f, "cid-usd-tp", 0.08, "ETH-USD"))
            .await
            .expect("close");
    assert!(!fill.replayed);
    let (status, _, _, received, profit) = position_row(&pool, f.position_id).await;
    assert_eq!(status, "closed");
    assert!(approx(received, 0.16));
    assert!(approx(profit, 0.06));
    let profit_usd = profit_usd_of(&pool, f.position_id).await;
    assert_eq!(profit_usd, Some(profit), "profit_usd mirrors profit_quote");
}

/// A BTC-quoted close has no BTC/USD price here, so it mirrors Python's
/// failed-conversion branch: the close still books, `profit_usd` stays unset.
#[tokio::test]
async fn btc_quoted_close_leaves_profit_usd_unset_like_pythons_failed_conversion() {
    let Some(pool) = test_pool("profit_usd_btc_quote").await else {
        return;
    };
    let f = seed(&pool, true, 0.0, 2.0).await;
    execute_paper_take_profit_sell(&pool, &tp_sell(&f, "cid-btc-tp", 0.08))
        .await
        .expect("close");
    let (status, _, _, _, profit) = position_row(&pool, f.position_id).await;
    assert_eq!(status, "closed");
    assert!(approx(profit, 0.06));
    assert_eq!(profit_usd_of(&pool, f.position_id).await, None);
}

/// Regression for the stored-value rule: Python's failed BTC conversion skips
/// the `position.profit_usd = ...` assignment, so a stored value survives the
/// close untouched. Writing NULL here would erase it (codex finding on 2b).
#[tokio::test]
async fn btc_quoted_close_preserves_a_stored_profit_usd() {
    let Some(pool) = test_pool("profit_usd_btc_quote_preserve").await else {
        return;
    };
    let f = seed(&pool, true, 0.0, 2.0).await;
    sqlx::query("UPDATE trading.positions SET profit_usd = 12.5 WHERE id = $1")
        .bind(f.position_id)
        .execute(&pool)
        .await
        .expect("seed stored profit_usd");
    execute_paper_take_profit_sell(&pool, &tp_sell(&f, "cid-btc-tp-keep", 0.08))
        .await
        .expect("close");
    let (status, _, _, _, profit) = position_row(&pool, f.position_id).await;
    assert_eq!(status, "closed");
    assert!(approx(profit, 0.06));
    assert_eq!(
        profit_usd_of(&pool, f.position_id).await,
        Some(12.5),
        "failed BTC/USD conversion must not erase a stored profit_usd"
    );
}

/// Python accumulates `profit_usd` (`position.profit_usd = (stored or 0) + step`),
/// so a non-BTC close adds to the stored value instead of overwriting it.
#[tokio::test]
async fn non_btc_close_accumulates_onto_a_stored_profit_usd() {
    let Some(pool) = test_pool("profit_usd_usd_quote_sum").await else {
        return;
    };
    let f = seed_with_product(&pool, true, 0.0, 2.0, false, "ETH-USD", "USD").await;
    sqlx::query("UPDATE trading.positions SET profit_usd = 12.5 WHERE id = $1")
        .bind(f.position_id)
        .execute(&pool)
        .await
        .expect("seed stored profit_usd");
    execute_paper_take_profit_sell(
        &pool,
        &tp_sell_product(&f, "cid-usd-tp-sum", 0.08, "ETH-USD"),
    )
    .await
    .expect("close");
    let (status, _, _, _, profit) = position_row(&pool, f.position_id).await;
    assert_eq!(status, "closed");
    assert!(approx(profit, 0.06));
    let stored = profit_usd_of(&pool, f.position_id)
        .await
        .expect("profit_usd written");
    assert!(
        approx(stored, 12.56),
        "profit_usd must be stored + step, got {stored}"
    );
}

/// The stored + step sum can overflow to +inf even when every other derived
/// value is finite (spent 1e308, proceeds 1.5e308, prior 1.7e308). Postgres
/// float8 would store +inf, so the derived USD value gets the same finiteness
/// guard as every other derived amount, and the whole close rolls back.
///
/// Deliberate, documented divergence: Python would store `+inf` here (its only
/// guard is the arithmetic itself). This primitive's stated posture is to
/// refuse nonsense rather than persist it, consistent with the step-percentage
/// and balance overflow refusals above.
#[tokio::test]
async fn non_btc_close_refuses_a_profit_usd_sum_that_overflows() {
    let Some(pool) = test_pool("profit_usd_sum_overflow").await else {
        return;
    };
    let f = seed_with_product(&pool, true, 0.0, 2.0, false, "ETH-USD", "USD").await;
    sqlx::query(
        "UPDATE trading.positions SET total_quote_spent = 1e308, profit_usd = 1.7e308 WHERE id = $1",
    )
    .bind(f.position_id)
    .execute(&pool)
    .await
    .expect("seed large cost basis and stored profit_usd");
    // proceeds = 2.0 * 7.5e307 = 1.5e308: finite, as are the step profit,
    // percentage and lifetime totals. Only stored + step (1.7e308 + 5e307)
    // overflows.
    let result = execute_paper_take_profit_sell(
        &pool,
        &tp_sell_product(&f, "cid-usd-inf", 7.5e307, "ETH-USD"),
    )
    .await;
    assert!(
        matches!(result, Err(PaperExecError::InvalidRequest(_))),
        "got {result:?}"
    );
    let (status, _, _, received, profit) = position_row(&pool, f.position_id).await;
    assert_eq!(status, "open");
    assert!(approx(received, 0.0) && approx(profit, 0.0));
    assert_eq!(profit_usd_of(&pool, f.position_id).await, Some(1.7e308));
    assert!(approx(balances_of(&pool, f.account_id).await["ETH"], 2.0));
    assert_eq!(trade_count(&pool, f.position_id).await, 0);
}

#[tokio::test]
async fn buy_replay_is_scoped_to_the_requesting_account() {
    let Some(pool) = test_pool("buy_replay_account_scope").await else {
        return;
    };
    let f = seed(&pool, true, 1.0, 0.0).await;
    execute_paper_buy(&pool, &buy(&f, "cid-replay-acct", 0.5, 0.05))
        .await
        .unwrap();
    // Same client order id on the OTHER account (unfunded): it must be judged
    // on its own balance, never replayed from the first account's trade.
    // (Without the account scope in find_replay this resolves to the other
    // account's fill and returns ReplayConflict instead of the funds error.)
    let mut cross = buy(&f, "cid-replay-acct", 0.5, 0.05);
    cross.account_id = f.other_account_id;
    cross.position_id = f.other_position_id;
    let result = execute_paper_buy(&pool, &cross).await;
    assert!(
        matches!(result, Err(PaperExecError::InsufficientBalance { .. })),
        "got {result:?}"
    );
    assert_eq!(trade_count(&pool, f.other_position_id).await, 0);
}

#[tokio::test]
async fn buy_replay_with_same_id_on_other_position_is_a_conflict() {
    let Some(pool) = test_pool("buy_replay_position").await else {
        return;
    };
    let f = seed(&pool, true, 1.0, 0.0).await;
    // A second open position on the same account, same product.
    let p2 = f.other_position_id + 4;
    let user_a: i32 = sqlx::query_scalar("SELECT user_id FROM trading.accounts WHERE id = $1")
        .bind(f.account_id)
        .fetch_one(&pool)
        .await
        .expect("read owner");
    for stmt in [
        "DELETE FROM trading.trades WHERE position_id = $1",
        "DELETE FROM trading.positions WHERE id = $1",
    ] {
        sqlx::query(stmt)
            .bind(p2)
            .execute(&pool)
            .await
            .expect("clear second position slot");
    }
    sqlx::query(
        "INSERT INTO trading.positions (id, account_id, user_id, exchange_type, product_id, status, direction, \
         total_quote_spent, total_base_acquired, average_buy_price, total_quote_received, profit_quote) \
         VALUES ($1, $2, $3, 'coinbase', 'ETH-BTC', 'open', 'long', 0.0, 0.0, 0.0, 0.0, 0.0)",
    )
    .bind(p2)
    .bind(f.account_id)
    .bind(user_a)
    .execute(&pool)
    .await
    .expect("insert second position");
    execute_paper_buy(&pool, &buy(&f, "cid-replay-pos", 0.5, 0.05))
        .await
        .unwrap();
    // Same id, same account, same product and size, but a different position:
    // only the position_id check in replayed_fill refuses this.
    let mut other = buy(&f, "cid-replay-pos", 0.5, 0.05);
    other.position_id = p2;
    let result = execute_paper_buy(&pool, &other).await;
    assert!(
        matches!(result, Err(PaperExecError::ReplayConflict { .. })),
        "got {result:?}"
    );
    assert_eq!(trade_count(&pool, p2).await, 0);
}

#[tokio::test]
async fn sell_reusing_a_buy_client_order_id_is_a_conflict() {
    let Some(pool) = test_pool("sell_replay_side").await else {
        return;
    };
    let f = seed(&pool, true, 1.0, 0.0).await;
    execute_paper_buy(&pool, &buy(&f, "cid-xside", 0.5, 0.05))
        .await
        .unwrap();
    // Same position and product, but a take-profit sell reusing the buy's id.
    // A sell replay carries base_amount None, so the side equality in
    // replayed_fill is the only guard that refuses this.
    let result = execute_paper_take_profit_sell(&pool, &tp_sell(&f, "cid-xside", 0.08)).await;
    assert!(
        matches!(result, Err(PaperExecError::ReplayConflict { .. })),
        "got {result:?}"
    );
    assert_eq!(trade_count(&pool, f.position_id).await, 1);
}

#[tokio::test]
async fn account_row_lock_serializes_concurrent_writers() {
    let Some(pool) = test_pool("buy_row_lock").await else {
        return;
    };
    let f = seed(&pool, true, 1.0, 0.0).await;
    // A dedicated pool with room for holder + two buyers: the shared
    // test_pool uses sqlx defaults and must not be assumed to allow three
    // concurrent transactions.
    let url = std::env::var("ZENITH_PAPER_EXEC_TEST_DATABASE_URL").expect("test DB url");
    let pool5 = sqlx::postgres::PgPoolOptions::new()
        .max_connections(5)
        .connect_with(zenith::db::connect_options(&url).expect("options"))
        .await
        .expect("dedicated pool");
    // A second open position on the same account so the second buyer takes a
    // different position lock: the only thing that can still serialize the
    // two writers is the account row lock.
    let p2 = f.other_position_id + 4;
    let user_a: i32 = sqlx::query_scalar("SELECT user_id FROM trading.accounts WHERE id = $1")
        .bind(f.account_id)
        .fetch_one(&pool)
        .await
        .expect("read owner");
    for stmt in [
        "DELETE FROM trading.trades WHERE position_id = $1",
        "DELETE FROM trading.positions WHERE id = $1",
    ] {
        sqlx::query(stmt)
            .bind(p2)
            .execute(&pool)
            .await
            .expect("clear second position slot");
    }
    sqlx::query(
        "INSERT INTO trading.positions (id, account_id, user_id, exchange_type, product_id, status, direction, \
         total_quote_spent, total_base_acquired, average_buy_price, total_quote_received, profit_quote) \
         VALUES ($1, $2, $3, 'coinbase', 'ETH-BTC', 'open', 'long', 0.0, 0.0, 0.0, 0.0, 0.0)",
    )
    .bind(p2)
    .bind(f.account_id)
    .bind(user_a)
    .execute(&pool)
    .await
    .expect("insert second position");
    // Park the first buyer inside its transaction on the position lock: it
    // already holds the account row lock (correct code) or nothing (mutated).
    let mut holder = pool5.begin().await.expect("begin holder tx");
    sqlx::query("SELECT status FROM trading.positions WHERE id = $1 FOR UPDATE")
        .bind(f.position_id)
        .fetch_one(&mut *holder)
        .await
        .expect("hold position row lock");
    let p1 = pool5.clone();
    let first = buy(&f, "cid-lock-1", 0.5, 0.05);
    let h1 = tokio::spawn(async move { execute_paper_buy(&p1, &first).await });
    // Wait until the first buyer holds the account row lock: poll with
    // NOWAIT, which fails with 55P03 exactly while the lock is held. No
    // sleeps, no guessing. (Without FOR UPDATE this never fires.)
    let start = std::time::Instant::now();
    let probe_pool = pool5.clone();
    let locked = loop {
        // Probe in its own short transaction: a successful NOWAIT probe takes
        // the row lock, so it must roll back at once or the probe itself
        // would block the buyer forever.
        let mut probe = probe_pool.begin().await.expect("probe tx");
        // Bound the probe statement: NOWAIT skips row locks but still queues
        // behind relation locks (e.g. a concurrent DDL test's DROP TRIGGER),
        // which would hang the gate instead of failing the test.
        sqlx::query("SET LOCAL lock_timeout = '500ms'")
            .execute(&mut *probe)
            .await
            .expect("set probe lock_timeout");
        let attempt = sqlx::query(
            "SELECT paper_balances FROM trading.accounts WHERE id = $1 FOR UPDATE NOWAIT",
        )
        .bind(f.account_id)
        .fetch_optional(&mut *probe)
        .await;
        drop(probe);
        if let Err(e) = attempt {
            // Only a ROW lock conflict proves the first buyer holds the
            // account row: a lock_timeout (relation queue) or deadlock must
            // NOT count as evidence, or a missing FOR UPDATE could pass.
            // SQLSTATE is 55P03 in both row and timeout cases, so tell them
            // apart by the server message.
            let msg = match &e {
                sqlx::Error::Database(d) => d.message().to_string(),
                _ => String::new(),
            };
            if msg.contains("lock on row") {
                break true;
            }
            if start.elapsed() > std::time::Duration::from_secs(10) {
                panic!("probe never saw the account row lock: {e}");
            }
        }
        if start.elapsed() > std::time::Duration::from_secs(10) {
            break false;
        }
        tokio::time::sleep(std::time::Duration::from_millis(10)).await;
    };
    assert!(
        locked,
        "first buyer never took the account row lock (FOR UPDATE missing?)"
    );
    // A second buyer on the other position must now block on the account
    // row: without FOR UPDATE it sails through and finishes in milliseconds.
    // The handle is only borrowed so the task survives the timeout.
    let mut second = buy(&f, "cid-lock-2", 0.5, 0.05);
    second.position_id = p2;
    let p3 = pool5.clone();
    let mut h2 = tokio::spawn(async move { execute_paper_buy(&p3, &second).await });
    let blocked = tokio::time::timeout(std::time::Duration::from_secs(3), &mut h2).await;
    assert!(
        blocked.is_err(),
        "second buyer proceeded while the first held the account row"
    );
    drop(holder);
    // Bounded joins: no mutant may hang the gate past these windows.
    let r1 = tokio::time::timeout(std::time::Duration::from_secs(15), h1)
        .await
        .expect("first buyer finishes")
        .expect("join first")
        .expect("first buy succeeds");
    let r2 = tokio::time::timeout(std::time::Duration::from_secs(15), h2)
        .await
        .expect("second buyer finishes")
        .expect("join second")
        .expect("second buy succeeds");
    assert!(!r1.replayed && !r2.replayed);
    assert_ne!(r1.trade_id, r2.trade_id);
    assert!(approx(
        balances_of(&pool, f.account_id).await["BTC"],
        1.0 - 0.025 - 0.025
    ));
    assert_eq!(trade_count(&pool, f.position_id).await, 1);
    assert_eq!(trade_count(&pool, p2).await, 1);
}
