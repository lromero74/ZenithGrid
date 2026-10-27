//! Read-only persisted candle-history reader, tested against a throwaway
//! PostgreSQL cluster (initdb/pg_ctl on PATH, brew install postgresql@16).
//! Market data is account-independent: no test here involves account_id.

mod common;

use std::collections::BTreeMap;
use std::str::FromStr;

use rust_decimal::Decimal;
use sqlx::PgPool;
use sqlx::postgres::PgPoolOptions;
use zenith::stream::candle_history_reader::{
    CandleHistoryReadError, DEFAULT_HISTORY_EXCHANGE, history_window_limit, load_history_windows,
};

use common::{PgServer, start_postgres};

const T0: i64 = 1_700_000_040; // aligned to ONE_MINUTE (60s)
const BTC: &str = "BTC-USD";
const MINUTE: &str = "ONE_MINUTE";

async fn setup(pg: &PgServer) -> PgPool {
    let admin = PgPool::connect(&pg.url()).await.unwrap();
    sqlx::query("CREATE DATABASE candle_test")
        .execute(&admin)
        .await
        .unwrap();
    admin.close().await;
    let db = PgPool::connect(&pg.url_for("candle_test")).await.unwrap();
    // Mirrors the Python model trading.StreamCandleHistory (migration 108).
    sqlx::raw_sql(
        "CREATE SCHEMA trading;
         CREATE TABLE trading.stream_candle_history (
             exchange text NOT NULL DEFAULT 'coinbase',
             product_id text NOT NULL,
             timeframe text NOT NULL,
             start bigint NOT NULL,
             open numeric NOT NULL,
             high numeric NOT NULL,
             low numeric NOT NULL,
             close numeric NOT NULL,
             volume numeric NOT NULL,
             trade_count integer NOT NULL DEFAULT 0,
             is_synthetic boolean NOT NULL DEFAULT false,
             synthetic_count integer NOT NULL DEFAULT 0,
             synthetic_total integer NOT NULL DEFAULT 0,
             updated_at timestamp,
             PRIMARY KEY (exchange, product_id, timeframe, start)
         );",
    )
    .execute(&db)
    .await
    .unwrap();
    db
}

/// Inserts one row. OHLC are given as text so the test controls exact numerics.
async fn insert(
    db: &PgPool,
    exchange: &str,
    product: &str,
    timeframe: &str,
    start: i64,
    ohlc: [&str; 4],
    synthetic: (bool, i32, i32),
) {
    sqlx::query(
        "INSERT INTO trading.stream_candle_history \
         (exchange, product_id, timeframe, start, open, high, low, close, volume, \
          trade_count, is_synthetic, synthetic_count, synthetic_total) \
         VALUES ($1, $2, $3, $4, $5::numeric, $6::numeric, $7::numeric, $8::numeric, \
                 '10'::numeric, 1, $9, $10, $11)",
    )
    .bind(exchange)
    .bind(product)
    .bind(timeframe)
    .bind(start)
    .bind(ohlc[0])
    .bind(ohlc[1])
    .bind(ohlc[2])
    .bind(ohlc[3])
    .bind(synthetic.0)
    .bind(synthetic.1)
    .bind(synthetic.2)
    .execute(db)
    .await
    .unwrap();
}

async fn insert_good(db: &PgPool, exchange: &str, product: &str, index: i64) {
    let start = T0 + index * 60;
    insert(
        db,
        exchange,
        product,
        MINUTE,
        start,
        ["100", "101", "99", "100.5"],
        (false, 0, 0),
    )
    .await;
}

fn lookbacks(product: &str, timeframe: &str, lookback: i64) -> BTreeMap<(String, String), i64> {
    BTreeMap::from([((product.to_string(), timeframe.to_string()), lookback)])
}

fn starts(window: &zenith::stream::candle_history_reader::SeriesWindow) -> Vec<i64> {
    window.candles.iter().map(|c| c.start).collect()
}

#[tokio::test]
async fn window_is_newest_lookback_plus_forming_candle_oldest_first() {
    let pg = start_postgres();
    let db = setup(&pg).await;
    for i in 0..10 {
        insert_good(&db, DEFAULT_HISTORY_EXCHANGE, BTC, i).await;
    }

    // lookback 3 -> limit 4: the newest four rows, returned oldest first.
    let windows = load_history_windows(
        &db,
        &lookbacks(BTC, MINUTE, 3),
        DEFAULT_HISTORY_EXCHANGE,
        None,
    )
    .await
    .unwrap();
    let window = &windows[&(BTC.to_string(), MINUTE.to_string())];
    assert_eq!(
        starts(window),
        vec![T0 + 6 * 60, T0 + 7 * 60, T0 + 8 * 60, T0 + 9 * 60]
    );
    assert_eq!(window.rejected, 0);
}

#[tokio::test]
async fn reads_are_scoped_to_exchange_and_series() {
    let pg = start_postgres();
    let db = setup(&pg).await;
    insert_good(&db, "coinbase", BTC, 0).await;
    insert_good(&db, "coinbase", BTC, 1).await;
    insert_good(&db, "kraken", BTC, 2).await; // other venue, same product
    insert_good(&db, "coinbase", "ETH-USD", 3).await; // other product

    let windows = load_history_windows(&db, &lookbacks(BTC, MINUTE, 50), "coinbase", None)
        .await
        .unwrap();
    let window = &windows[&(BTC.to_string(), MINUTE.to_string())];
    assert_eq!(starts(window), vec![T0, T0 + 60]);
    assert_eq!(window.rejected, 0);
}

#[tokio::test]
async fn corrupt_stored_rows_are_rejected_and_counted_not_resumed() {
    let pg = start_postgres();
    let db = setup(&pg).await;
    for i in 0..3 {
        insert_good(&db, DEFAULT_HISTORY_EXCHANGE, BTC, i).await;
    }
    // Misaligned start (not on a 60s boundary).
    insert(
        &db,
        DEFAULT_HISTORY_EXCHANGE,
        BTC,
        MINUTE,
        T0 + 3 * 60 + 30,
        ["100", "101", "99", "100"],
        (false, 0, 0),
    )
    .await;
    // Inconsistent OHLC: high below close.
    insert(
        &db,
        DEFAULT_HISTORY_EXCHANGE,
        BTC,
        MINUTE,
        T0 + 4 * 60,
        ["100", "100", "99", "100.5"],
        (false, 0, 0),
    )
    .await;
    // Non-positive price.
    insert(
        &db,
        DEFAULT_HISTORY_EXCHANGE,
        BTC,
        MINUTE,
        T0 + 5 * 60,
        ["0", "1", "0", "0.5"],
        (false, 0, 0),
    )
    .await;

    let windows = load_history_windows(
        &db,
        &lookbacks(BTC, MINUTE, 50),
        DEFAULT_HISTORY_EXCHANGE,
        None,
    )
    .await
    .unwrap();
    let window = &windows[&(BTC.to_string(), MINUTE.to_string())];
    assert_eq!(starts(window), vec![T0, T0 + 60, T0 + 120]);
    assert_eq!(window.rejected, 3);
    assert_eq!(
        window.rejected_starts,
        vec![T0 + 5 * 60, T0 + 4 * 60, T0 + 3 * 60 + 30]
    );
}

#[tokio::test]
async fn future_and_absurdly_old_rows_are_rejected_when_now_is_given() {
    let pg = start_postgres();
    let db = setup(&pg).await;
    // Good rows T0..T0+300; now sits just after the newest close.
    for i in 0..6 {
        insert_good(&db, DEFAULT_HISTORY_EXCHANGE, BTC, i).await;
    }
    insert_good(&db, DEFAULT_HISTORY_EXCHANGE, BTC, 100).await; // future
    insert_good(&db, DEFAULT_HISTORY_EXCHANGE, BTC, -1000).await; // ancient
    let now = T0 + 5 * 60 + 10;

    // lookback 50 -> limit 51 covers every row; floor = now - (2*50+8)*60.
    let windows = load_history_windows(
        &db,
        &lookbacks(BTC, MINUTE, 50),
        DEFAULT_HISTORY_EXCHANGE,
        Some(now),
    )
    .await
    .unwrap();
    let window = &windows[&(BTC.to_string(), MINUTE.to_string())];
    assert_eq!(
        starts(window),
        (0..6).map(|i| T0 + i * 60).collect::<Vec<_>>()
    );
    assert_eq!(window.rejected, 2);
}

#[tokio::test]
async fn synthetic_flag_counts_and_exact_decimals_survive_the_round_trip() {
    let pg = start_postgres();
    let db = setup(&pg).await;
    insert(
        &db,
        DEFAULT_HISTORY_EXCHANGE,
        BTC,
        MINUTE,
        T0,
        ["0.00000123", "0.00000123", "0.00000123", "0.00000123"],
        (true, 2, 3),
    )
    .await;

    let windows = load_history_windows(
        &db,
        &lookbacks(BTC, MINUTE, 5),
        DEFAULT_HISTORY_EXCHANGE,
        None,
    )
    .await
    .unwrap();
    let candle = &windows[&(BTC.to_string(), MINUTE.to_string())].candles[0];
    let exact = Decimal::from_str("0.00000123").unwrap();
    assert_eq!(candle.open, exact);
    assert_eq!(candle.volume, Decimal::from_str("10").unwrap());
    assert!(candle.synthetic);
    assert_eq!((candle.synthetic_count, candle.synthetic_total), (2, 3));
}

#[tokio::test]
async fn missing_series_maps_to_an_empty_window() {
    let pg = start_postgres();
    let db = setup(&pg).await;

    let windows = load_history_windows(
        &db,
        &lookbacks(BTC, MINUTE, 5),
        DEFAULT_HISTORY_EXCHANGE,
        None,
    )
    .await
    .unwrap();
    let window = &windows[&(BTC.to_string(), MINUTE.to_string())];
    assert!(window.candles.is_empty());
    assert_eq!(window.rejected, 0);
}

#[test]
fn window_limit_is_lookback_plus_one_and_rejects_non_positive() {
    assert_eq!(history_window_limit(5).unwrap(), 6);
    assert!(matches!(
        history_window_limit(0),
        Err(CandleHistoryReadError::InvalidLookback(0))
    ));
    assert!(matches!(
        history_window_limit(-3),
        Err(CandleHistoryReadError::InvalidLookback(-3))
    ));
}

#[tokio::test]
async fn invalid_requirements_fail_before_any_database_access() {
    // connect_lazy: any attempt to reach this database would fail the test.
    let db = PgPoolOptions::new()
        .connect_lazy("postgresql://nobody@127.0.0.1:1/none")
        .unwrap();

    let bad_lookback = load_history_windows(
        &db,
        &lookbacks(BTC, MINUTE, 0),
        DEFAULT_HISTORY_EXCHANGE,
        None,
    )
    .await;
    assert!(matches!(
        bad_lookback,
        Err(CandleHistoryReadError::InvalidLookback(0))
    ));

    let bad_timeframe = load_history_windows(
        &db,
        &lookbacks(BTC, "FORTY_SECOND", 5),
        DEFAULT_HISTORY_EXCHANGE,
        None,
    )
    .await;
    assert!(matches!(
        bad_timeframe,
        Err(CandleHistoryReadError::UnknownTimeframe(_))
    ));

    let no_exchange = load_history_windows(&db, &lookbacks(BTC, MINUTE, 5), "", None).await;
    assert!(matches!(
        no_exchange,
        Err(CandleHistoryReadError::InvalidExchange)
    ));
}

/// Regression (Sonnet NO-GO #6404): the ancient floor uses lookback+1, as Python does.
/// Floor = now - (2*51 + 8) * 60 = T0 - 6290 for lookback 50.
#[tokio::test]
async fn ancient_floor_uses_window_limit_like_python() {
    let pg = start_postgres();
    let db = setup(&pg).await;
    insert_good(&db, DEFAULT_HISTORY_EXCHANGE, BTC, 0).await;
    insert_good(&db, DEFAULT_HISTORY_EXCHANGE, BTC, -104).await; // T0-6240: inside floor
    insert_good(&db, DEFAULT_HISTORY_EXCHANGE, BTC, -105).await; // T0-6300: below floor
    let now = T0 + 5 * 60 + 10;

    let windows = load_history_windows(
        &db,
        &lookbacks(BTC, MINUTE, 50),
        DEFAULT_HISTORY_EXCHANGE,
        Some(now),
    )
    .await
    .unwrap();
    let window = &windows[&(BTC.to_string(), MINUTE.to_string())];
    assert_eq!(starts(window), vec![T0 - 104 * 60, T0]);
    assert_eq!(window.rejected, 1);
}
