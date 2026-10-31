//! Tests for the shadow decision runner slice 2 (T-rust-shadow-decision-runner):
//! the `is_paper_trading` proof and the decision-flow composition.
//!
//! The query test is pure and always runs. DB tests run only when
//! `ZENITH_PAPER_EXEC_TEST_DATABASE_URL` points at a throwaway PostgreSQL
//! database that already has `parity/schema.sql` loaded (same cluster the
//! paper-exec tests use); otherwise each DB test prints SKIPPED and returns.
//! With `ZENITH_REQUIRE_PG_TESTS=1` a missing URL fails instead of skipping.
//! DB tests that exercise `run_shadow_snapshot` additionally require
//! `ENVIRONMENT=development` in the gate invocation: the runner refuses an
//! unset environment by design, and the refusal branches themselves are
//! proven hermetically by the subprocess sentinels (explicit child env, no
//! parent mutation) rather than by mutating this process's environment.

use std::sync::atomic::{AtomicI32, Ordering};

use sqlx::PgPool;
use zenith::shadow_runner::{
    RunnerRefusal, ShadowRunError, connect_shadow_db, run_shadow_snapshot,
};
use zenith::trader_runtime::RuntimeDecisionError;
use zenith::trader_state_loaders::{PAPER_FLAG_QUERY, load_paper_flag};

static SHADOW_ACCOUNT_FIXTURE_LOCK: tokio::sync::Mutex<()> = tokio::sync::Mutex::const_new(());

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

/// Each DB test owns distinct ids so parallel tests never share rows. The
/// base is randomized per process (pid-derived): a previous failed run
/// leaves rows behind, and a fixed base would collide with them on rerun
/// while parallel tests in this binary carve nondeterministic offsets.
fn id_block(size: i32) -> i32 {
    static OFFSET: AtomicI32 = AtomicI32::new(0);
    let base = 910_000 + ((std::process::id() % 400) as i32) * 200_000;
    base + OFFSET.fetch_add(size, Ordering::SeqCst)
}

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
    let base = id_block(10);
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
    let base = id_block(10);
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
    let _account_guard = SHADOW_ACCOUNT_FIXTURE_LOCK.lock().await;
    let Some(pool) =
        test_pool("run_shadow_snapshot_emits_one_signal_per_attributed_position").await
    else {
        return;
    };
    // An allowlisted account id (7/8/9) flagged paper, with two attributed
    // pairs and one orphaned position. Account 7 is fixed by the allowlist;
    // per-test bot and position ids are unique to avoid parallel collisions.
    let ids = id_block(100);
    let (bot_id, pos_base) = (ids, ids + 1);
    sqlx::query(
        "INSERT INTO trading.accounts (id, name, type, is_active, is_paper_trading) \
         VALUES (7, 'shadow-decision-test', 'paper', true, true) \
         ON CONFLICT (id) DO UPDATE SET is_paper_trading = true",
    )
    .execute(&pool)
    .await
    .expect("ensure paper account 7");
    sqlx::query(
        "INSERT INTO trading.bots (id, account_id, exchange_type, name, strategy_type, \
         strategy_config, product_id, product_ids, is_active) \
         VALUES ($1, 7, 'shadow-captured-main', 'shadow-decision-test', 'indicator_based', \
         '{}'::json, 'ETH-USD', '[\"ETH-USD\", \"BTC-USD\"]'::json, true) \
         ON CONFLICT (id) DO UPDATE SET account_id = EXCLUDED.account_id, \
         strategy_type = EXCLUDED.strategy_type, strategy_config = EXCLUDED.strategy_config, \
         product_id = EXCLUDED.product_id, product_ids = EXCLUDED.product_ids, \
         is_active = EXCLUDED.is_active",
    )
    .bind(bot_id)
    .execute(&pool)
    .await
    .expect("ensure scoped bot");
    sqlx::query("DELETE FROM trading.positions WHERE id = ANY($1)")
        .bind(vec![pos_base, pos_base + 1, pos_base + 2])
        .execute(&pool)
        .await
        .expect("clear stale positions");
    for (id, bot, product, frozen_config, high) in [
        (
            pos_base,
            Some(bot_id),
            "ETH-USD",
            Some(
                r#"{"trailing_stop_loss":true,"trailing_stop_deviation":15,"take_profit_mode":"fixed","take_profit_percentage":10}"#,
            ),
            120.0,
        ),
        (pos_base + 1, Some(bot_id), "BTC-USD", None, 100.0),
        (pos_base + 2, None, "SOL-USD", None, 100.0),
    ] {
        sqlx::query(
            "INSERT INTO trading.positions (id, bot_id, account_id, exchange_type, product_id, \
             status, direction, entry_price, average_buy_price, total_quote_spent, \
             total_base_acquired, strategy_config_snapshot, highest_price_since_entry) \
             VALUES ($1, $2, 7, 'shadow-captured-main', $3, 'open', 'long', 100, 100, 100, 1, $4::json, $5)",
        )
        .bind(id)
        .bind(bot)
        .bind(product)
        .bind(frozen_config)
        .bind(high)
        .execute(&pool)
        .await
        .expect("insert position");
    }

    // Use a recent fully closed candle whose close differs from the entry
    // marks. ETH's close is above its trailing-stop threshold; the persisted
    // entry mark is below it, so the decision proves which price was supplied.
    let now = chrono::Utc::now().timestamp();
    let current_minute = now - now.rem_euclid(60);
    // current_minute-120 closes 60-119 seconds ago, proving the intended
    // freshness interval accepts a real, recently closed mark.
    let candle_start = current_minute - 120;
    for (product, close) in [("ETH-USD", "105"), ("BTC-USD", "100")] {
        sqlx::query(
            "INSERT INTO trading.stream_candle_history \
             (exchange, product_id, timeframe, start, open, high, low, close, volume, trade_count, \
              is_synthetic, synthetic_count, synthetic_total) \
             VALUES ('shadow-captured-main', $1, 'ONE_MINUTE', $2, $3::numeric, $3::numeric, \
                     $3::numeric, $3::numeric, 1, 1, false, 0, 0) \
             ON CONFLICT (exchange, product_id, timeframe, start) DO UPDATE SET \
                 open = EXCLUDED.open, high = EXCLUDED.high, low = EXCLUDED.low, \
                 close = EXCLUDED.close, volume = EXCLUDED.volume, trade_count = EXCLUDED.trade_count",
        )
        .bind(product)
        .bind(candle_start)
        .bind(close)
        .execute(&pool)
        .await
        .expect("insert fresh captured candle");
    }
    // A same-product decoy on another venue carries a deliberately different
    // close. Selection must stay scoped to the open position's exchange.
    sqlx::query(
        "INSERT INTO trading.stream_candle_history \
         (exchange, product_id, timeframe, start, open, high, low, close, volume, trade_count, \
          is_synthetic, synthetic_count, synthetic_total) \
         VALUES ('shadow-other-exchange', 'ETH-USD', 'ONE_MINUTE', $1, 999, 999, 999, 999, 1, 1, false, 0, 0) \
         ON CONFLICT (exchange, product_id, timeframe, start) DO UPDATE SET close = 999",
    )
    .bind(candle_start)
    .execute(&pool)
    .await
    .expect("insert other-exchange decoy candle");
    // A newer row is deliberately present for the current, still-forming
    // minute. The runner must select the preceding closed candle instead.
    sqlx::query(
        "INSERT INTO trading.stream_candle_history \
         (exchange, product_id, timeframe, start, open, high, low, close, volume, trade_count, \
          is_synthetic, synthetic_count, synthetic_total) \
         VALUES ('shadow-captured-main', 'ETH-USD', 'ONE_MINUTE', $1, 130, 130, 130, 130, 1, 1, false, 0, 0) \
         ON CONFLICT (exchange, product_id, timeframe, start) DO UPDATE SET close = 130",
    )
    .bind(current_minute)
    .execute(&pool)
    .await
    .expect("insert newer forming candle");

    let dir = tempfile::tempdir().expect("tempdir");
    let journal = dir.path().join("shadow.jsonl");
    let emitted = run_shadow_snapshot(&pool, 7, &journal)
        .await
        .expect("shadow snapshot succeeds");

    // Both scoped bot/product pairs run through the decision core; the orphan
    // is skipped because a DecisionRecord must name a bot.
    assert_eq!(emitted, 2);
    let today = chrono::Utc::now().date_naive();
    let records =
        zenith::shadow_diff::journal::load_journal(&journal, 7, today).expect("reload journal");
    assert_eq!(records.len(), 2);
    assert!(records.iter().all(|record| record.account_id == 7));
    assert!(records.iter().all(|record| record.bot_id == bot_id));
    assert_eq!(
        records
            .iter()
            .map(|record| record.product_id.as_str())
            .collect::<Vec<_>>(),
        ["BTC-USD", "ETH-USD"]
    );
    assert!(
        records
            .iter()
            .all(|record| record.category == zenith::shadow_diff::DecisionCategory::Signal)
    );
    let action_for = |product: &str| {
        records
            .iter()
            .find(|record| record.product_id == product)
            .expect("record for pair")
            .payload["decision"]["action"]
            .as_str()
            .expect("serialized decision action")
    };
    assert_eq!(
        action_for("ETH-USD"),
        "hold",
        "ETH frame decision payload: {:?}",
        records
            .iter()
            .find(|record| record.product_id == "ETH-USD")
            .unwrap()
            .payload
    );
    assert_eq!(action_for("BTC-USD"), "hold");
    let eth_record = records
        .iter()
        .find(|record| record.product_id == "ETH-USD")
        .expect("ETH record");
    assert_eq!(
        eth_record.payload["snapshot_source"],
        "captured_closed_candle"
    );
    assert_eq!(
        eth_record.payload["market_frame"]["timeframe"],
        "ONE_MINUTE"
    );
    assert_eq!(eth_record.payload["market_frame"]["start"], candle_start);
    assert_eq!(eth_record.payload["market_frame"]["close"], 105.0);
    assert_eq!(
        eth_record.payload["market_frame"]["exchange"],
        "shadow-captured-main"
    );

    sqlx::query("DELETE FROM trading.positions WHERE id = ANY($1)")
        .bind(vec![pos_base, pos_base + 1, pos_base + 2])
        .execute(&pool)
        .await
        .expect("delete positions");
    sqlx::query("DELETE FROM trading.bots WHERE id = $1")
        .bind(bot_id)
        .execute(&pool)
        .await
        .expect("delete bot");
    sqlx::query(
        "DELETE FROM trading.stream_candle_history \
             WHERE (exchange = 'shadow-captured-main' OR exchange = 'shadow-other-exchange') \
               AND timeframe = 'ONE_MINUTE' AND start = ANY($1) AND product_id = ANY($2)",
    )
    .bind(vec![candle_start, current_minute])
    .bind(vec!["ETH-USD", "BTC-USD"])
    .execute(&pool)
    .await
    .expect("delete test candles");
}

/// One scoped paper pair must publish the Python-derived indicator frame.
/// The latest supplied history candle is CLOSED; the existing calculator
/// contract treats that final supplied row as in-progress, so RSI ends at the
/// second-newest closed candle. This deliberately pins the one-bar lag.
#[tokio::test]
async fn run_shadow_snapshot_emits_python_parity_indicator_frame_for_one_paper_pair() {
    let _account_guard = SHADOW_ACCOUNT_FIXTURE_LOCK.lock().await;
    let Some(pool) =
        test_pool("run_shadow_snapshot_emits_python_parity_indicator_frame_for_one_paper_pair")
            .await
    else {
        return;
    };
    let fixture: serde_json::Value = serde_json::from_str(include_str!(
        "../../parity/golden/shadow_indicator_signal.json"
    ))
    .expect("Python-generated shadow indicator fixture");
    let source: serde_json::Value =
        serde_json::from_str(include_str!("../../parity/golden/strategy_helpers.json"))
            .expect("Python candle source fixture");
    let ids = id_block(10);
    let (bot_id, position_id) = (ids, ids + 1);
    sqlx::query(
        "DELETE FROM trading.positions p USING trading.bots b \
         WHERE p.bot_id = b.id AND b.name = 'shadow-indicator-fixture'",
    )
    .execute(&pool)
    .await
    .expect("clear interrupted indicator fixture positions");
    sqlx::query("DELETE FROM trading.bots WHERE name = 'shadow-indicator-fixture'")
        .execute(&pool)
        .await
        .expect("clear interrupted indicator fixture bot");
    sqlx::query(
        "DELETE FROM trading.stream_candle_history \
         WHERE (exchange = 'shadow-indicator-main' OR exchange = 'shadow-indicator-decoy') \
           AND product_id = 'BTC-USD' AND timeframe IN ('ONE_MINUTE', 'FIFTEEN_MINUTE')",
    )
    .execute(&pool)
    .await
    .expect("clear interrupted indicator fixture candles");
    sqlx::query(
        "INSERT INTO trading.accounts (id, name, type, is_active, is_paper_trading) \
         VALUES (7, 'shadow-indicator-fixture', 'paper', true, true) \
         ON CONFLICT (id) DO UPDATE SET is_paper_trading = true",
    )
    .execute(&pool)
    .await
    .expect("ensure paper account 7");
    sqlx::query(
        "INSERT INTO trading.bots (id, account_id, exchange_type, name, strategy_type, \
         strategy_config, product_id, product_ids, is_active) \
         VALUES ($1, 7, 'shadow-indicator-main', 'shadow-indicator-fixture', \
                 'indicator_based', '{}'::json, 'BTC-USD', '[\"BTC-USD\"]'::json, true)",
    )
    .bind(bot_id)
    .execute(&pool)
    .await
    .expect("insert indicator bot");
    sqlx::query(
        "INSERT INTO trading.positions (id, bot_id, account_id, exchange_type, product_id, \
         status, direction, entry_price, average_buy_price, total_quote_spent, \
         total_base_acquired, strategy_config_snapshot) \
         VALUES ($1, $2, 7, 'shadow-indicator-main', 'BTC-USD', 'open', 'long', 9, 9, 9, 1, $3::json)",
    )
    .bind(position_id)
    .bind(bot_id)
    .bind(fixture["config"].to_string())
    .execute(&pool)
    .await
    .expect("insert open indicator position");

    let now = chrono::Utc::now().timestamp();
    let current_minute = now - now.rem_euclid(60);
    let current_fifteen_minute = now - now.rem_euclid(900);
    let latest_closed_minute = current_minute - 60;
    let latest_closed_fifteen = current_fifteen_minute - 900;
    sqlx::query(
        "INSERT INTO trading.stream_candle_history \
         (exchange, product_id, timeframe, start, open, high, low, close, volume, trade_count, \
          is_synthetic, synthetic_count, synthetic_total) \
         VALUES ('shadow-indicator-main', 'BTC-USD', 'ONE_MINUTE', $1, 10.4, 10.6, 10.3, $2::numeric, 10, 2, false, 0, 0)",
    )
    .bind(latest_closed_minute)
    .bind(fixture["expected"]["live_price"].as_f64().expect("Python live price").to_string())
    .execute(&pool)
    .await
    .expect("insert fresh one-minute mark");

    let source_candles = source["traditional"][14]["candles_by_timeframe"]["FIFTEEN_MINUTE"]
        .as_array()
        .expect("fixture candle list");
    assert_eq!(source_candles.len(), 40, "oracle window size is pinned");
    for (index, candle) in source_candles.iter().enumerate() {
        let start = latest_closed_fifteen - ((source_candles.len() - index - 1) as i64 * 900);
        sqlx::query(
            "INSERT INTO trading.stream_candle_history \
             (exchange, product_id, timeframe, start, open, high, low, close, volume, trade_count, \
              is_synthetic, synthetic_count, synthetic_total) \
             VALUES ('shadow-indicator-main', 'BTC-USD', 'FIFTEEN_MINUTE', $1, $2::numeric, \
                     $3::numeric, $4::numeric, $5::numeric, $6::numeric, 1, false, 0, 0)",
        )
        .bind(start)
        .bind(candle["open"].as_f64().expect("open").to_string())
        .bind(candle["high"].as_f64().expect("high").to_string())
        .bind(candle["low"].as_f64().expect("low").to_string())
        .bind(candle["close"].as_f64().expect("close").to_string())
        .bind(candle["volume"].as_f64().expect("volume").to_string())
        .execute(&pool)
        .await
        .expect("insert Python oracle history");
    }
    // The history reader can return the current forming bar and a future row.
    // Neither belongs in the closed-only oracle window, even though both are
    // on the correct product and exchange.
    for (start, close) in [
        (current_fifteen_minute, 999.0),
        (current_fifteen_minute + 900, 888.0),
    ] {
        sqlx::query(
            "INSERT INTO trading.stream_candle_history \
             (exchange, product_id, timeframe, start, open, high, low, close, volume, trade_count, \
              is_synthetic, synthetic_count, synthetic_total) \
             VALUES ('shadow-indicator-main', 'BTC-USD', 'FIFTEEN_MINUTE', $1, $2, $2, $2, $2, 999, 1, false, 0, 0)",
        )
        .bind(start)
        .bind(close)
        .execute(&pool)
        .await
        .expect("insert same-exchange forming/future decoy");
    }
    // Same pair, other venue, newer start and a close that would radically
    // alter RSI if the history query lost its exchange scope.
    sqlx::query(
        "INSERT INTO trading.stream_candle_history \
         (exchange, product_id, timeframe, start, open, high, low, close, volume, trade_count, \
          is_synthetic, synthetic_count, synthetic_total) \
         VALUES ('shadow-indicator-decoy', 'BTC-USD', 'FIFTEEN_MINUTE', $1, 999, 999, 999, 999, 999, 1, false, 0, 0)",
    )
    .bind(current_fifteen_minute)
    .execute(&pool)
    .await
    .expect("insert other-exchange RSI decoy");

    let decoy_window = zenith::stream::candle_history_reader::load_history_windows(
        &pool,
        &std::collections::BTreeMap::from([(
            ("BTC-USD".to_string(), "FIFTEEN_MINUTE".to_string()),
            42,
        )]),
        "shadow-indicator-main",
        Some(now),
    )
    .await
    .expect("read the indicator fixture window");
    let loaded_starts = &decoy_window[&("BTC-USD".to_string(), "FIFTEEN_MINUTE".to_string())]
        .candles
        .iter()
        .map(|candle| candle.start)
        .collect::<Vec<_>>();
    assert!(loaded_starts.contains(&current_fifteen_minute));
    assert!(loaded_starts.contains(&(current_fifteen_minute + 900)));

    let dir = tempfile::tempdir().expect("tempdir");
    let journal = dir.path().join("shadow.jsonl");
    let emitted = run_shadow_snapshot(&pool, 7, &journal)
        .await
        .expect("captured indicator frame evaluates");
    assert_eq!(emitted, 1);
    let records =
        zenith::shadow_diff::journal::load_journal(&journal, 7, chrono::Utc::now().date_naive())
            .expect("reload indicator journal");
    assert_eq!(records.len(), 1);
    let record = &records[0];
    let expected = &fixture["expected"]["indicators"];
    assert_eq!(
        record.payload["indicator_frame"]["input_candle_count"], 40,
        "forming and future rows must not enter the closed-only indicator input"
    );
    for key in [
        "FIFTEEN_MINUTE_rsi_14",
        "prev_FIFTEEN_MINUTE_rsi_14",
        "FIFTEEN_MINUTE_price",
        "FIFTEEN_MINUTE_volume",
    ] {
        let actual = record.payload["indicator_frame"]["indicators"][key]
            .as_f64()
            .unwrap_or_else(|| panic!("missing indicator {key}: {}", record.payload));
        let python = expected[key].as_f64().expect("Python fixture value");
        assert!(
            (actual - python).abs() <= 1e-12,
            "{key}: Rust {actual:.16} != Python {python:.16}"
        );
    }
    assert_eq!(
        record.payload["indicator_frame"]["last_supplied_candle_treated_as_in_progress"], true,
        "latest closed input must stay excluded from indicator history"
    );
    assert_eq!(
        record.payload["indicator_frame"]["indicator_cutoff_start"],
        latest_closed_fifteen - 900
    );
    assert_eq!(
        record.payload["indicator_frame"]["take_profit_signal"],
        fixture["expected"]["take_profit_signal"]
    );
    assert_eq!(
        record.payload["market_frame"]["exchange"],
        "shadow-indicator-main"
    );
    assert_eq!(
        record.payload["indicator_frame"]["history_exchange"],
        "shadow-indicator-main"
    );
    assert_eq!(
        record.payload["market_frame"]["close"].as_f64(),
        fixture["expected"]["live_price"].as_f64(),
        "the Python oracle's live price is the captured one-minute mark"
    );

    sqlx::query("DELETE FROM trading.positions WHERE id = $1")
        .bind(position_id)
        .execute(&pool)
        .await
        .expect("delete indicator position");
    sqlx::query("DELETE FROM trading.bots WHERE id = $1")
        .bind(bot_id)
        .execute(&pool)
        .await
        .expect("delete indicator bot");
    sqlx::query(
        "DELETE FROM trading.stream_candle_history \
         WHERE (exchange = 'shadow-indicator-main' OR exchange = 'shadow-indicator-decoy') \
           AND product_id = 'BTC-USD' AND timeframe IN ('ONE_MINUTE', 'FIFTEEN_MINUTE')",
    )
    .execute(&pool)
    .await
    .expect("delete indicator fixture candles");
}

/// Missing and stale captured frames fail the whole buffered cycle. A valid
/// pair comes first so this also proves it cannot append a partial cycle.
#[tokio::test]
async fn run_shadow_snapshot_refuses_missing_or_stale_candle_without_partial_journal() {
    let _account_guard = SHADOW_ACCOUNT_FIXTURE_LOCK.lock().await;
    let Some(pool) =
        test_pool("run_shadow_snapshot_refuses_missing_or_stale_candle_without_partial_journal")
            .await
    else {
        return;
    };
    // Prior interrupted runs may leave open paper positions in the shared
    // account. The runner evaluates every account position, so remove only
    // this fixture's named bots before seeding this process's unique ids.
    sqlx::query(
        "DELETE FROM trading.positions p USING trading.bots b \
         WHERE p.bot_id = b.id AND b.name = 'shadow-captured-frame-test'",
    )
    .execute(&pool)
    .await
    .expect("clear positions from interrupted captured-frame test");
    sqlx::query("DELETE FROM trading.bots WHERE name = 'shadow-captured-frame-test'")
        .execute(&pool)
        .await
        .expect("clear bots from interrupted captured-frame test");
    let now = chrono::Utc::now().naive_utc();
    let current_minute = now.and_utc().timestamp() - now.and_utc().timestamp().rem_euclid(60);
    let fresh_start = current_minute - 60;
    let stale_start = current_minute - 10 * 60;
    let boundary_stale_start = current_minute - 300;
    let older_closed_start = current_minute - 2 * 60;
    let invalid_newer_closed_start = current_minute - 60;
    for (case_index, case) in [
        "missing",
        "stale",
        "stale_240",
        "invalid_zero",
        "invalid_nan",
        "other_exchange",
    ]
    .into_iter()
    .enumerate()
    {
        let ids = id_block(100);
        let bot_id = ids;
        let valid_position = ids + 1;
        let invalid_position = ids + 2;
        let valid_product = format!("GOOD{case_index}-USD");
        let invalid_product = format!("{}-USD", case.replace('_', "-")).to_uppercase();
        sqlx::query(
            "DELETE FROM trading.stream_candle_history \
             WHERE (exchange = 'coinbase' OR exchange = 'shadow-other-exchange') \
               AND timeframe = 'ONE_MINUTE' AND product_id = ANY($1)",
        )
        .bind(vec![&valid_product, &invalid_product])
        .execute(&pool)
        .await
        .expect("clear prior test candles");
        sqlx::query("DELETE FROM trading.positions WHERE id = ANY($1)")
            .bind(vec![valid_position, invalid_position])
            .execute(&pool)
            .await
            .expect("clear stale positions");
        sqlx::query("DELETE FROM trading.bots WHERE id = $1")
            .bind(bot_id)
            .execute(&pool)
            .await
            .expect("clear stale bot");
        sqlx::query(
            "INSERT INTO trading.accounts (id, name, type, is_active, is_paper_trading) \
             VALUES (9, 'shadow-captured-frame-test', 'paper', true, true) \
             ON CONFLICT (id) DO UPDATE SET is_paper_trading = true",
        )
        .execute(&pool)
        .await
        .expect("ensure paper account 9");
        sqlx::query(
            "INSERT INTO trading.bots (id, account_id, exchange_type, name, strategy_type, \
             strategy_config, product_id, product_ids, is_active) \
             VALUES ($1, 9, 'coinbase', 'shadow-captured-frame-test', 'indicator_based', \
             '{}'::json, $2, $3::json, true)",
        )
        .bind(bot_id)
        .bind(&valid_product)
        .bind(serde_json::json!([valid_product, invalid_product]).to_string())
        .execute(&pool)
        .await
        .expect("insert scoped bot");
        sqlx::query(
            "INSERT INTO trading.positions (id, bot_id, account_id, exchange_type, product_id, \
             status, direction, opened_at, entry_price, average_buy_price, total_quote_spent, \
             total_base_acquired) \
             VALUES ($1, $3, 9, 'coinbase', $4, 'open', 'long', $5, 100, 100, 100, 1), \
                    ($2, $3, 9, 'coinbase', $6, 'open', 'long', $7, 100, 100, 100, 1)",
        )
        .bind(valid_position)
        .bind(invalid_position)
        .bind(bot_id)
        .bind(&valid_product)
        .bind(now)
        .bind(&invalid_product)
        .bind(now - chrono::Duration::minutes(1))
        .execute(&pool)
        .await
        .expect("insert valid then incomplete-frame positions");
        sqlx::query(
            "INSERT INTO trading.stream_candle_history \
             (exchange, product_id, timeframe, start, open, high, low, close, volume, \
              trade_count, is_synthetic, synthetic_count, synthetic_total) \
             VALUES ('coinbase', $1, 'ONE_MINUTE', $2, 110, 110, 110, 110, 1, 1, false, 0, 0) \
             ON CONFLICT (exchange, product_id, timeframe, start) DO UPDATE SET close = 110",
        )
        .bind(&valid_product)
        .bind(fresh_start)
        .execute(&pool)
        .await
        .expect("insert valid fresh candle");
        if case == "stale" || case == "stale_240" {
            let stale_case_start = if case == "stale_240" {
                boundary_stale_start
            } else {
                stale_start
            };
            sqlx::query(
                "INSERT INTO trading.stream_candle_history \
                 (exchange, product_id, timeframe, start, open, high, low, close, volume, \
                  trade_count, is_synthetic, synthetic_count, synthetic_total) \
                 VALUES ('coinbase', $1, 'ONE_MINUTE', $2, 100, 100, 100, 100, 1, 1, false, 0, 0) \
                 ON CONFLICT (exchange, product_id, timeframe, start) DO UPDATE SET close = 100",
            )
            .bind(&invalid_product)
            .bind(stale_case_start)
            .execute(&pool)
            .await
            .expect("insert stale candle");
        }
        if case == "invalid_zero" || case == "invalid_nan" {
            sqlx::query(
                "INSERT INTO trading.stream_candle_history \
                 (exchange, product_id, timeframe, start, open, high, low, close, volume, \
                  trade_count, is_synthetic, synthetic_count, synthetic_total) \
                 VALUES ('coinbase', $1, 'ONE_MINUTE', $2, 100, 100, 100, 100, 1, 1, false, 0, 0), \
                        ('coinbase', $1, 'ONE_MINUTE', $3, 100, 100, 100, $4::numeric, 1, 1, false, 0, 0)",
            )
            .bind(&invalid_product)
            .bind(older_closed_start)
            .bind(invalid_newer_closed_start)
            .bind(if case == "invalid_zero" { "0" } else { "NaN" })
            .execute(&pool)
            .await
            .expect("insert older valid and newer invalid closed candles");
        }
        if case == "other_exchange" {
            sqlx::query(
                "INSERT INTO trading.stream_candle_history \
                 (exchange, product_id, timeframe, start, open, high, low, close, volume, \
                  trade_count, is_synthetic, synthetic_count, synthetic_total) \
                 VALUES ('shadow-other-exchange', $1, 'ONE_MINUTE', $2, 100, 100, 100, 100, 1, 1, false, 0, 0)",
            )
            .bind(&invalid_product)
            .bind(fresh_start)
            .execute(&pool)
            .await
            .expect("insert only other-exchange candle");
        }
        let loaded_ids = zenith::trader_state_loaders::load_open_positions(&pool, 9)
            .await
            .expect("load fixture positions")
            .into_iter()
            .filter(|position| position.bot_id == Some(bot_id))
            .map(|position| position.id)
            .collect::<Vec<_>>();
        assert_eq!(loaded_ids, [valid_position, invalid_position]);

        let dir = tempfile::tempdir().expect("tempdir");
        let journal = dir.path().join("shadow.jsonl");
        let existing_record = zenith::shadow_diff::DecisionRecord {
            day: now.date(),
            account_id: 9,
            bot_id,
            product_id: "EXISTING-USD".into(),
            category: zenith::shadow_diff::DecisionCategory::Signal,
            timestamp: now,
            payload: serde_json::json!({"action": "existing"}),
        };
        let mut existing_bytes =
            serde_json::to_vec(&existing_record).expect("serialize existing record");
        existing_bytes.push(b'\n');
        std::fs::write(&journal, &existing_bytes).expect("seed existing journal");
        let error = match run_shadow_snapshot(&pool, 9, &journal).await {
            Err(error) => error,
            Ok(emitted) => panic!(
                "{case}: invalid frame unexpectedly allowed a complete cycle ({emitted} records)"
            ),
        };
        if case == "invalid_nan" {
            // rust_decimal cannot decode PostgreSQL numeric NaN as a finite
            // candle, so the history read itself must fail closed.
            assert!(
                matches!(error, ShadowRunError::CandleHistory(_)),
                "{case}: NaN must fail the history read closed: {error}"
            );
        } else {
            assert!(
                matches!(
                    error,
                    ShadowRunError::Decision(RuntimeDecisionError::Configuration(_))
                ),
                "{case}: unexpected runner error: {error}"
            );
        }
        if case == "invalid_zero" {
            assert!(
                error
                    .to_string()
                    .contains("newer closed ONE_MINUTE candle was rejected"),
                "{case}: expected fail-closed rejection of the newest candle, got {error}"
            );
        } else if case != "invalid_nan" {
            assert!(
                error
                    .to_string()
                    .contains("no fresh closed ONE_MINUTE candle"),
                "{case}: expected the captured-frame refusal, got {error}"
            );
        }
        assert_eq!(
            std::fs::read(&journal).expect("read prior journal"),
            existing_bytes,
            "{case}: failure must preserve the journal byte-for-byte"
        );

        sqlx::query("DELETE FROM trading.positions WHERE id = ANY($1)")
            .bind(vec![valid_position, invalid_position])
            .execute(&pool)
            .await
            .expect("delete test positions");
        sqlx::query("DELETE FROM trading.bots WHERE id = $1")
            .bind(bot_id)
            .execute(&pool)
            .await
            .expect("delete test bot");
        sqlx::query(
            "DELETE FROM trading.stream_candle_history \
             WHERE (exchange = 'coinbase' OR exchange = 'shadow-other-exchange') \
               AND timeframe = 'ONE_MINUTE' AND product_id = ANY($1) AND start = ANY($2)",
        )
        .bind(vec![&valid_product, &invalid_product])
        .bind(vec![
            fresh_start,
            stale_start,
            boundary_stale_start,
            older_closed_start,
            invalid_newer_closed_start,
        ])
        .execute(&pool)
        .await
        .expect("delete test candles");
    }
}

/// The runner must propagate the core's duplicate-position refusal without
/// emitting a partial journal cycle.
#[tokio::test]
async fn run_shadow_snapshot_fails_closed_on_duplicate_pair_positions() {
    let _account_guard = SHADOW_ACCOUNT_FIXTURE_LOCK.lock().await;
    let Some(pool) =
        test_pool("run_shadow_snapshot_fails_closed_on_duplicate_pair_positions").await
    else {
        return;
    };
    let ids = id_block(100);
    let (bot_id, first_position, second_position) = (ids, ids + 1, ids + 2);
    sqlx::query("DELETE FROM trading.positions WHERE id = ANY($1)")
        .bind(vec![first_position, second_position])
        .execute(&pool)
        .await
        .expect("clear stale duplicate positions");
    sqlx::query("DELETE FROM trading.bots WHERE id = $1")
        .bind(bot_id)
        .execute(&pool)
        .await
        .expect("clear stale bot");
    sqlx::query(
        "INSERT INTO trading.accounts (id, name, type, is_active, is_paper_trading) \
         VALUES (7, 'shadow-duplicate-test', 'paper', true, true) \
         ON CONFLICT (id) DO UPDATE SET is_paper_trading = true",
    )
    .execute(&pool)
    .await
    .expect("ensure paper account 7");
    sqlx::query(
        "INSERT INTO trading.bots (id, account_id, exchange_type, name, strategy_type, \
         strategy_config, product_id, is_active) \
         VALUES ($1, 7, 'shadow-captured-duplicate', 'shadow-duplicate-test', 'indicator_based', \
         '{}'::json, 'ETH-USD', true)",
    )
    .bind(bot_id)
    .execute(&pool)
    .await
    .expect("insert scoped bot");
    sqlx::query(
        "INSERT INTO trading.positions (id, bot_id, account_id, exchange_type, product_id, \
         status, direction, entry_price, average_buy_price, total_quote_spent, \
         total_base_acquired) \
         VALUES ($1, $3, 7, 'shadow-captured-duplicate', 'ETH-USD', 'open', 'long', 100, 100, 100, 1), \
                ($2, $3, 7, 'shadow-captured-duplicate', 'ETH-USD', 'open', 'long', 100, 100, 100, 1)",
    )
    .bind(first_position)
    .bind(second_position)
    .bind(bot_id)
    .execute(&pool)
    .await
    .expect("insert duplicate open positions");
    let candle_start = chrono::Utc::now().timestamp().div_euclid(60) * 60 - 60;
    sqlx::query(
        "INSERT INTO trading.stream_candle_history \
         (exchange, product_id, timeframe, start, open, high, low, close, volume, trade_count, \
          is_synthetic, synthetic_count, synthetic_total) \
         VALUES ('shadow-captured-duplicate', 'ETH-USD', 'ONE_MINUTE', $1, 100, 100, 100, 100, 1, 1, false, 0, 0)",
    )
    .bind(candle_start)
    .execute(&pool)
    .await
    .expect("insert current candle so duplicate scope is checked");

    let dir = tempfile::tempdir().expect("tempdir");
    let journal = dir.path().join("shadow.jsonl");
    let error = run_shadow_snapshot(&pool, 7, &journal)
        .await
        .expect_err("duplicate complete positions must be refused by the core");
    assert!(
        matches!(
            error,
            ShadowRunError::Decision(RuntimeDecisionError::Scope(_))
        ),
        "unexpected runner error: {error}"
    );
    assert!(
        !journal.exists(),
        "failed cycle must not append partial records"
    );

    sqlx::query("DELETE FROM trading.positions WHERE id = ANY($1)")
        .bind(vec![first_position, second_position])
        .execute(&pool)
        .await
        .expect("delete duplicate positions");
    sqlx::query("DELETE FROM trading.bots WHERE id = $1")
        .bind(bot_id)
        .execute(&pool)
        .await
        .expect("delete bot");
    sqlx::query(
        "DELETE FROM trading.stream_candle_history WHERE exchange = 'shadow-captured-duplicate' \
         AND product_id = 'ETH-USD' AND timeframe = 'ONE_MINUTE' AND start = $1",
    )
    .bind(candle_start)
    .execute(&pool)
    .await
    .expect("delete duplicate-test candle");
}

/// Position entry marks are irrelevant once a valid captured close exists.
#[tokio::test]
async fn captured_close_is_used_when_position_entry_marks_are_invalid() {
    let _account_guard = SHADOW_ACCOUNT_FIXTURE_LOCK.lock().await;
    let Some(pool) =
        test_pool("captured_close_is_used_when_position_entry_marks_are_invalid").await
    else {
        return;
    };
    let invalid_marks = [
        ("zero", 0.0),
        ("negative", -1.0),
        ("nan", f64::NAN),
        ("positive_infinity", f64::INFINITY),
        ("negative_infinity", f64::NEG_INFINITY),
    ];
    for (case, invalid_mark) in invalid_marks {
        let ids = id_block(100);
        let (bot_id, valid_position, invalid_position) = (ids, ids + 1, ids + 2);
        sqlx::query("DELETE FROM trading.positions WHERE id = ANY($1)")
            .bind(vec![valid_position, invalid_position])
            .execute(&pool)
            .await
            .expect("clear stale positions");
        sqlx::query("DELETE FROM trading.bots WHERE id = $1")
            .bind(bot_id)
            .execute(&pool)
            .await
            .expect("clear stale bot");
        sqlx::query(
            "INSERT INTO trading.accounts (id, name, type, is_active, is_paper_trading) \
             VALUES (7, 'shadow-invalid-mark-test', 'paper', true, true) \
             ON CONFLICT (id) DO UPDATE SET is_paper_trading = true",
        )
        .execute(&pool)
        .await
        .expect("ensure paper account 7");
        sqlx::query(
            "INSERT INTO trading.bots (id, account_id, exchange_type, name, strategy_type, \
             strategy_config, product_id, product_ids, is_active) \
             VALUES ($1, 7, 'shadow-invalid-mark', 'shadow-invalid-mark-test', 'indicator_based', \
             '{}'::json, 'ETH-USD', '[\"ETH-USD\", \"BAD-USD\"]'::json, true)",
        )
        .bind(bot_id)
        .execute(&pool)
        .await
        .expect("insert scoped bot");
        let valid_opened_at = chrono::Utc::now().naive_utc();
        let invalid_opened_at = valid_opened_at - chrono::Duration::minutes(1);
        sqlx::query(
            "INSERT INTO trading.positions (id, bot_id, account_id, exchange_type, product_id, \
             status, direction, opened_at, entry_price, average_buy_price, \
             short_average_sell_price, total_quote_spent, total_base_acquired) \
             VALUES ($1, $3, 7, 'shadow-invalid-mark', 'ETH-USD', 'open', 'long', $4, 100, 100, 100, 100, 1), \
                    ($2, $3, 7, 'shadow-invalid-mark', 'BAD-USD', 'open', 'long', $5, $6, 100, 100, 100, 1)",
        )
        .bind(valid_position)
        .bind(invalid_position)
        .bind(bot_id)
        .bind(valid_opened_at)
        .bind(invalid_opened_at)
        .bind(invalid_mark)
        .execute(&pool)
        .await
        .expect("insert valid then invalid-mark positions");
        let candle_start = chrono::Utc::now().timestamp().div_euclid(60) * 60 - 60;
        for (product, close) in [("ETH-USD", "105"), ("BAD-USD", "110")] {
            sqlx::query(
                "INSERT INTO trading.stream_candle_history \
                 (exchange, product_id, timeframe, start, open, high, low, close, volume, \
                  trade_count, is_synthetic, synthetic_count, synthetic_total) \
                 VALUES ('shadow-invalid-mark', $1, 'ONE_MINUTE', $2, $3::numeric, $3::numeric, \
                         $3::numeric, $3::numeric, 1, 1, false, 0, 0) \
                 ON CONFLICT (exchange, product_id, timeframe, start) DO UPDATE SET close = EXCLUDED.close",
            )
            .bind(product)
            .bind(candle_start)
            .bind(close)
            .execute(&pool)
            .await
            .expect("insert captured close for entry-mark regression");
        }
        let bot_positions = zenith::trader_state_loaders::load_open_positions(&pool, 7)
            .await
            .expect("load fixture positions")
            .into_iter()
            .filter(|position| position.bot_id == Some(bot_id))
            .map(|position| position.id)
            .collect::<Vec<_>>();
        assert_eq!(
            bot_positions,
            [valid_position, invalid_position],
            "case {case}: valid pair must be evaluated before the invalid-mark pair"
        );

        let dir = tempfile::tempdir().expect("tempdir");
        let journal = dir.path().join("shadow.jsonl");
        let existing_record = zenith::shadow_diff::DecisionRecord {
            day: chrono::Utc::now().date_naive(),
            account_id: 7,
            bot_id,
            product_id: "EXISTING-USD".into(),
            category: zenith::shadow_diff::DecisionCategory::Signal,
            timestamp: chrono::Utc::now().naive_utc(),
            payload: serde_json::json!({"action": "existing"}),
        };
        let mut existing_bytes =
            serde_json::to_vec(&existing_record).expect("serialize existing journal record");
        existing_bytes.push(b'\n');
        std::fs::write(&journal, &existing_bytes).expect("write existing journal");

        let emitted = run_shadow_snapshot(&pool, 7, &journal)
            .await
            .unwrap_or_else(|error| panic!("case {case}: captured frame should suffice: {error}"));
        assert_eq!(emitted, 2);
        let journal_bytes = std::fs::read(&journal).expect("read appended journal");
        assert!(journal_bytes.starts_with(&existing_bytes));
        let records = zenith::shadow_diff::journal::load_journal(
            &journal,
            7,
            chrono::Utc::now().date_naive(),
        )
        .expect("reload journal");
        let bad_record = records
            .iter()
            .find(|record| record.product_id == "BAD-USD")
            .expect("captured record for invalid entry marks");
        assert_eq!(
            bad_record.payload["snapshot_source"],
            "captured_closed_candle"
        );
        assert_eq!(bad_record.payload["market_frame"]["close"], 110.0);

        sqlx::query("DELETE FROM trading.positions WHERE id = ANY($1)")
            .bind(vec![valid_position, invalid_position])
            .execute(&pool)
            .await
            .expect("delete positions");
        sqlx::query("DELETE FROM trading.bots WHERE id = $1")
            .bind(bot_id)
            .execute(&pool)
            .await
            .expect("delete bot");
        sqlx::query(
            "DELETE FROM trading.stream_candle_history WHERE exchange = 'shadow-invalid-mark' \
             AND timeframe = 'ONE_MINUTE' AND product_id IN ('ETH-USD', 'BAD-USD') AND start = $1",
        )
        .bind(candle_start)
        .execute(&pool)
        .await
        .expect("delete captured test candles");
    }
}

/// The runner's pool is read-only by construction: any write through it
/// must fail at the database (SQLSTATE 25006), not land silently.
#[tokio::test]
async fn runner_pool_rejects_writes() {
    let Some(pool) = test_pool("runner_pool_rejects_writes").await else {
        return;
    };
    let url = std::env::var("ZENITH_PAPER_EXEC_TEST_DATABASE_URL")
        .expect("test_pool returned, so the URL is set");
    let ro = connect_shadow_db(&url)
        .await
        .expect("read-only pool connects");
    let err =
        sqlx::query("INSERT INTO trading.accounts (id, name, type) VALUES (-1, 'x', 'paper')")
            .execute(&ro)
            .await
            .expect_err("INSERT through the runner pool must fail");
    let db_err = err
        .as_database_error()
        .expect("write refusal must be a database error");
    assert_eq!(db_err.code().as_deref(), Some("25006"));
    drop(pool);
}

/// Enforcement must not break the runner's own reads: a full snapshot
/// cycle through the read-only pool still emits.
#[tokio::test]
async fn runner_pool_serves_runner_reads() {
    let _account_guard = SHADOW_ACCOUNT_FIXTURE_LOCK.lock().await;
    let Some(pool) = test_pool("runner_pool_serves_runner_reads").await else {
        return;
    };
    let url = std::env::var("ZENITH_PAPER_EXEC_TEST_DATABASE_URL")
        .expect("test_pool returned, so the URL is set");
    let base = id_block(100);
    sqlx::query(
        "INSERT INTO trading.accounts (id, name, type, is_active, is_paper_trading) \
         VALUES (9, 'shadow-ro-reads', 'paper', true, true) \
         ON CONFLICT (id) DO UPDATE SET is_paper_trading = true",
    )
    .execute(&pool)
    .await
    .expect("ensure paper account 9");
    sqlx::query(
        "INSERT INTO trading.bots (id, account_id, exchange_type, name, strategy_type, \
         strategy_config, product_id, is_active) \
         VALUES (4244, 9, 'shadow-captured-read', 'shadow-ro-reads', 'indicator_based', \
         '{}'::json, 'ETH-USD', true) \
         ON CONFLICT (id) DO UPDATE SET account_id = EXCLUDED.account_id, \
         strategy_type = EXCLUDED.strategy_type, strategy_config = EXCLUDED.strategy_config, \
         product_id = EXCLUDED.product_id, is_active = EXCLUDED.is_active",
    )
    .execute(&pool)
    .await
    .expect("ensure bot 4244");
    sqlx::query(
        "INSERT INTO trading.positions (id, bot_id, account_id, exchange_type, product_id, \
         status, direction, entry_price, average_buy_price, total_quote_spent, \
         total_base_acquired) \
         VALUES ($1, 4244, 9, 'shadow-captured-read', 'ETH-USD', 'open', 'long', 100, 100, 100, 1)",
    )
    .bind(base)
    .execute(&pool)
    .await
    .expect("insert position");
    let candle_start = chrono::Utc::now().timestamp().div_euclid(60) * 60 - 60;
    sqlx::query(
        "INSERT INTO trading.stream_candle_history \
         (exchange, product_id, timeframe, start, open, high, low, close, volume, trade_count, \
          is_synthetic, synthetic_count, synthetic_total) \
         VALUES ('shadow-captured-read', 'ETH-USD', 'ONE_MINUTE', $1, 105, 105, 105, 105, 1, 1, false, 0, 0)",
    )
    .bind(candle_start)
    .execute(&pool)
    .await
    .expect("insert current candle");

    let ro = connect_shadow_db(&url)
        .await
        .expect("read-only pool connects");
    let dir = tempfile::tempdir().expect("tempdir");
    let journal = dir.path().join("shadow.jsonl");
    let emitted = run_shadow_snapshot(&ro, 9, &journal)
        .await
        .expect("reads succeed through the read-only pool");
    assert_eq!(emitted, 1);

    sqlx::query("DELETE FROM trading.positions WHERE id = $1")
        .bind(base)
        .execute(&pool)
        .await
        .expect("delete position");
    sqlx::query("DELETE FROM trading.bots WHERE id = 4244")
        .execute(&pool)
        .await
        .expect("delete bot");
    sqlx::query(
        "DELETE FROM trading.stream_candle_history WHERE exchange = 'shadow-captured-read' \
         AND product_id = 'ETH-USD' AND timeframe = 'ONE_MINUTE' AND start = $1",
    )
    .bind(candle_start)
    .execute(&pool)
    .await
    .expect("delete read-test candle");
}

/// Eligible path never dials Redis: with guards passing and a sentinel
/// listener as REDIS_URL, the binary completes while nobody connects.
#[tokio::test]
async fn binary_never_dials_redis_on_eligible_path() {
    let _account_guard = SHADOW_ACCOUNT_FIXTURE_LOCK.lock().await;
    let Some(pool) = test_pool("binary_never_dials_redis_on_eligible_path").await else {
        return;
    };
    let url = std::env::var("ZENITH_PAPER_EXEC_TEST_DATABASE_URL")
        .expect("test_pool returned, so the URL is set");
    sqlx::query(
        "INSERT INTO trading.accounts (id, name, type, is_active, is_paper_trading) \
         VALUES (9, 'shadow-redis-proof', 'paper', true, true) \
         ON CONFLICT (id) DO UPDATE SET is_paper_trading = true",
    )
    .execute(&pool)
    .await
    .expect("ensure paper account 9");
    drop(pool);

    let listener =
        std::net::TcpListener::bind("127.0.0.1:0").expect("bind redis sentinel listener");
    listener
        .set_nonblocking(true)
        .expect("sentinel nonblocking");
    let port = listener.local_addr().expect("sentinel addr").port();
    let dir = tempfile::tempdir().expect("tempdir");
    let journal = dir.path().join("shadow.jsonl");

    let output = tokio::process::Command::new(env!("CARGO_BIN_EXE_zenith_shadow"))
        .arg("9")
        .arg(&journal)
        .env("ENVIRONMENT", "development")
        .env("DATABASE_URL", &url)
        .env("REDIS_URL", format!("redis://127.0.0.1:{port}"))
        .output()
        .await
        .expect("spawn zenith_shadow");
    assert_eq!(
        output.status.code(),
        Some(0),
        "eligible run must succeed: {}",
        String::from_utf8_lossy(&output.stderr)
    );
    assert!(
        listener.accept().is_err(),
        "sentinel listener must see no Redis connection"
    );
}

#[tokio::test]
async fn run_shadow_snapshot_refuses_non_paper_allowlisted_account() {
    let _account_guard = SHADOW_ACCOUNT_FIXTURE_LOCK.lock().await;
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
