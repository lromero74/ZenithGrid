//! HTTP-level tests for `GET /api/account/portfolio` (user-level aggregate)
//! against a throwaway PostgreSQL cluster (production schema) and seeded
//! users, accounts, positions, bots, and on-disk caches.
//!
//! Live paths need network, so they are covered by parity (`offline` = both
//! sides 503 on keyless accounts) and the live smoke; these tests pin auth,
//! validation, the empty scope, the owned-only rule, the user-keyed cache,
//! and the merge of per-account cached parts with an owned breakdown.

mod pg;

use std::sync::Arc;

use axum::body::Body;
use axum::http::{Request, StatusCode};
use http_body_util::BodyExt;
use pg::start_postgres;
use serde_json::{Value, json};
use tower::ServiceExt;
use zenith::brand::BrandAssets;
use zenith::config::Settings;
use zenith::performance::ResourcePlan;
use zenith::version::GitVersion;
use zenith::{AppState, app, pytime};

const SECRET: &str = "account-portfolio-agg-test-secret";

/// `ZENITH_REPO_ROOT` (and the upstream override) are process-global; the
/// whole body of every test runs under this lock. The guard also installs
/// the rustls provider once (as `main.rs` does).
static ENV_LOCK: tokio::sync::Mutex<()> = tokio::sync::Mutex::const_new(());
static CRYPTO_ONCE: std::sync::Once = std::sync::Once::new();

async fn lock_env(root: &std::path::Path) -> tokio::sync::MutexGuard<'static, ()> {
    let guard = ENV_LOCK.lock().await;
    CRYPTO_ONCE.call_once(|| {
        let _ = rustls::crypto::ring::default_provider().install_default();
    });
    unsafe {
        std::env::set_var("JWT_SECRET_KEY", SECRET);
        std::env::set_var("ZENITH_REPO_ROOT", root);
        std::env::remove_var("ZENITH_PY_UPSTREAM");
    }
    guard
}

fn state(pool: sqlx::PgPool, repo_root: &std::path::Path) -> AppState {
    let mut settings = Settings::from_env();
    settings.process_role = "web".into();
    AppState {
        settings: Arc::new(settings),
        db: pool,
        brand: Arc::new(serde_json::json!({})),
        brand_assets: Arc::new(BrandAssets::local(repo_root.to_path_buf())),
        version: Arc::new(GitVersion::new(repo_root.to_path_buf())),
        started_at: pytime::utcnow(),
        resource_plan: Arc::new(ResourcePlan::compute(25, "web")),
        mailer: Arc::new(zenith::email::NullMailer),
    }
}

fn token(user_id: i64) -> String {
    let exp = chrono::Utc::now().timestamp() + 3600;
    let claims = json!({"type": "access", "sub": user_id.to_string(), "exp": exp});
    jsonwebtoken::encode(
        &jsonwebtoken::Header::default(),
        &claims,
        &jsonwebtoken::EncodingKey::from_secret(SECRET.as_bytes()),
    )
    .unwrap()
}

async fn get(state: AppState, path: &str, token: Option<&str>) -> (StatusCode, Value) {
    let mut req = Request::builder().method("GET").uri(path);
    if let Some(t) = token {
        req = req.header("authorization", format!("Bearer {t}"));
    }
    let resp = app(state)
        .oneshot(req.body(Body::empty()).unwrap())
        .await
        .unwrap();
    let status = resp.status();
    let bytes = resp.into_body().collect().await.unwrap().to_bytes();
    let body: Value = serde_json::from_slice(&bytes).unwrap_or(Value::Null);
    (status, body)
}

async fn exec(pool: &sqlx::PgPool, sql: &str) {
    sqlx::query(sql).execute(pool).await.unwrap();
}

async fn seed_users(pool: &sqlx::PgPool) {
    exec(pool, "INSERT INTO auth.users (id, email, hashed_password, is_active) VALUES (7, 'agg@example.com', 'x', true), (8, 'empty@example.com', 'x', true), (9, 'guest@example.com', 'x', true)").await;
}

fn write_acct_cache(root: &std::path::Path, account_id: i64, payload: &Value) {
    let dir = root.join("backend").join(".portfolio_cache");
    std::fs::create_dir_all(&dir).unwrap();
    let mut stamped = payload.clone();
    stamped["_saved_at"] = json!("2100-01-01T00:00:00");
    std::fs::write(
        dir.join(format!("acct_{account_id}.json")),
        serde_json::to_string(&stamped).unwrap(),
    )
    .unwrap();
}

#[tokio::test]
async fn auth_and_bad_flag() {
    let root = tempfile::tempdir().unwrap();
    let _guard = lock_env(root.path()).await;
    let pg = start_postgres().await;
    seed_users(&pg.pool).await;
    let (status, _) = get(
        state(pg.pool.clone(), root.path()),
        "/api/account/portfolio",
        None,
    )
    .await;
    assert_eq!(status, StatusCode::UNAUTHORIZED);
    let (status, body) = get(
        state(pg.pool.clone(), root.path()),
        "/api/account/portfolio?force_fresh=yes-please",
        Some(&token(7)),
    )
    .await;
    assert_eq!(status, StatusCode::UNPROCESSABLE_ENTITY);
    assert!(body["detail"].is_array());
}

#[tokio::test]
async fn empty_scope_when_nothing_held() {
    let root = tempfile::tempdir().unwrap();
    let _guard = lock_env(root.path()).await;
    let pg = start_postgres().await;
    seed_users(&pg.pool).await;
    // User 8 owns no accounts at all.
    let (status, body) = get(
        state(pg.pool.clone(), root.path()),
        "/api/account/portfolio",
        Some(&token(8)),
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(
        body,
        json!({
            "holdings": [],
            "holdings_count": 0,
            "total_usd_value": 0,
            "total_btc_value": 0,
            "btc_usd_price": 0,
            "is_paper_trading": true,
            "scope": "empty",
            "account_ids": [],
        })
    );
}

#[tokio::test]
async fn shared_membership_is_not_merged() {
    let root = tempfile::tempdir().unwrap();
    let _guard = lock_env(root.path()).await;
    let pg = start_postgres().await;
    seed_users(&pg.pool).await;
    // Account 12 belongs to user 8 (live CEX, no keys); user 9 holds an
    // active shadow membership on it but owns nothing.
    exec(&pg.pool, "INSERT INTO trading.accounts (id, user_id, name, type, is_active, exchange) VALUES (12, 8, 'theirs', 'cex', true, 'coinbase')").await;
    exec(&pg.pool, "INSERT INTO auth.account_memberships (id, account_id, user_id, role, invited_by_user_id, joined_at, expires_at) VALUES (1, 12, 9, 'shadow', 8, '2026-01-01T00:00:00', NULL)").await;
    // A merge of the shared account would 503 (no credentials); the empty
    // scope proves shared accounts stay out of personal wealth.
    let (status, body) = get(
        state(pg.pool.clone(), root.path()),
        "/api/account/portfolio",
        Some(&token(9)),
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(body["scope"], "empty");
    assert_eq!(body["account_ids"], json!([]));
}

fn part10() -> Value {
    json!({
        "account_id": 10,
        "total_usd_value": 230000.0,
        "total_btc_value": 2.3,
        "btc_usd_price": 100000.0,
        "holdings": [
            {"asset": "BTC", "total_balance": 2.0, "available": 2.0,
             "in_positions": 0.0, "hold": 0.0, "current_price_usd": 100000.0,
             "usd_value": 200000.0, "btc_value": 2.0,
             "unrealized_pnl_usd": 0.0},
            {"asset": "ETH", "total_balance": 10.0, "available": 6.0,
             "in_positions": 4.0, "hold": 4.0, "current_price_usd": 3000.0,
             "usd_value": 30000.0, "btc_value": 0.3,
             "unrealized_pnl_usd": 0.0},
        ],
        "pnl": {"today": {"usd": 5.0, "btc": 0.0, "usdc": 0.0},
                "all_time": {"usd": 95.0, "btc": 0.0, "usdc": 0.0}},
        "account_name": "main",
        "account_type": "cex",
        "is_dex": false,
    })
}

fn part11() -> Value {
    json!({
        "account_id": 11,
        "total_usd_value": 50000.0,
        "total_btc_value": 0.5,
        "btc_usd_price": 100000.0,
        "holdings": [
            {"asset": "ETH", "total_balance": 5.0, "available": 5.0,
             "in_positions": 0.0, "hold": 0.0, "current_price_usd": 3000.0,
             "usd_value": 15000.0, "btc_value": 0.15,
             "unrealized_pnl_usd": 0.0},
            {"asset": "SOL", "total_balance": 100.0, "available": 100.0,
             "in_positions": 0.0, "hold": 0.0, "current_price_usd": 350.0,
             "usd_value": 35000.0, "btc_value": 0.35,
             "unrealized_pnl_usd": 100.0},
        ],
        "pnl": {"today": {"usd": 1.0, "btc": 2.0, "usdc": 3.0},
                "all_time": {"usd": 10.0, "btc": 20.0, "usdc": 30.0}},
        "account_name": "second",
        "account_type": "cex",
        "is_dex": false,
    })
}

#[tokio::test]
async fn merge_from_per_account_caches_with_owned_breakdown() {
    let root = tempfile::tempdir().unwrap();
    let _guard = lock_env(root.path()).await;
    let pg = start_postgres().await;
    seed_users(&pg.pool).await;
    // User 7 owns two live CEX accounts (keyless, so only cached parts
    // can satisfy them offline) plus one open position and one bot.
    exec(&pg.pool, "INSERT INTO trading.accounts (id, user_id, name, type, is_active, exchange) VALUES (10, 7, 'main', 'cex', true, 'coinbase'), (11, 7, 'second', 'cex', true, 'coinbase')").await;
    exec(&pg.pool, "INSERT INTO trading.positions (id, account_id, status, direction, product_id, total_base_acquired, total_quote_spent, exchange_type) VALUES (1, 10, 'open', 'long', 'ETH-USD', 4.0, 12000.0, 'coinbase')").await;
    exec(&pg.pool, "INSERT INTO trading.bots (id, account_id, exchange_type, reserved_btc_balance, reserved_usd_balance) VALUES (1, 10, 'coinbase', 1.0, 100.0)").await;
    write_acct_cache(root.path(), 10, &part10());
    write_acct_cache(root.path(), 11, &part11());
    let (status, body) = get(
        state(pg.pool.clone(), root.path()),
        "/api/account/portfolio",
        Some(&token(7)),
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(body["total_usd_value"], 280000.0);
    assert_eq!(body["total_btc_value"], 2.8);
    assert_eq!(body["holdings_count"], 3);
    assert_eq!(body["scope"], "owned_accounts");
    // The owned-accounts row order is unordered (same query Python runs),
    // so ids are compared as a set; merge input order is pinned by the
    // unit test instead.
    let mut aids: Vec<i64> = body["account_ids"]
        .as_array()
        .unwrap()
        .iter()
        .map(|v| v.as_i64().unwrap())
        .collect();
    aids.sort_unstable();
    assert_eq!(aids, vec![10, 11]);
    assert_eq!(body["is_paper_trading"], false);
    let assets: Vec<&str> = body["holdings"]
        .as_array()
        .unwrap()
        .iter()
        .map(|h| h["asset"].as_str().unwrap())
        .collect();
    assert_eq!(assets, vec!["BTC", "ETH", "SOL"]);
    assert_eq!(
        body["pnl"]["today"],
        json!({"usd": 6.0, "btc": 2.0, "usdc": 3.0})
    );
    // Owned breakdown: 4 ETH in position at $3000, $100 reserved.
    assert_eq!(
        body["balance_breakdown"]["usd"]["in_open_positions"],
        12000.0
    );
    assert_eq!(body["balance_breakdown"]["usd"]["total"], 12000.0);
    assert_eq!(body["balance_breakdown"]["btc"]["free"], 1.0);
    // Second GET is served from the user cache written by the first: prove
    // it by deleting the per-account caches first.
    std::fs::remove_file(
        root.path()
            .join("backend")
            .join(".portfolio_cache")
            .join("acct_10.json"),
    )
    .unwrap();
    std::fs::remove_file(
        root.path()
            .join("backend")
            .join(".portfolio_cache")
            .join("acct_11.json"),
    )
    .unwrap();
    let (status, again) = get(
        state(pg.pool.clone(), root.path()),
        "/api/account/portfolio",
        Some(&token(7)),
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(again, body);
}
