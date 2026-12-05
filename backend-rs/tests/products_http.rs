//! HTTP-level tests for `GET /api/products` against a throwaway PostgreSQL
//! cluster and a seeded global product catalog (no network: the catalog
//! cache is pre-seeded, so no test can reach the exchange).
//!
//! Covers auth, rule-12 scoping (second same-user account OK, stranger and
//! unknown accounts 404), the paper/missing-credentials fallback to the
//! system catalog, the 501 for backends with no Rust client, and the exact
//! shaped response (filter + sort + display-name fallback).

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
use zenith::pytime;
use zenith::version::GitVersion;
use zenith::{AppState, app};

const SECRET: &str = "products-route-test-secret";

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

async fn seed(pool: &sqlx::PgPool) {
    exec(pool, "INSERT INTO auth.users (id, email, hashed_password, is_active) VALUES (7, 'owner@example.com', 'x', true), (8, 'stranger@example.com', 'x', true)").await;
    exec(pool, "INSERT INTO trading.accounts (id, user_id, name, type, is_active, exchange, is_paper_trading) VALUES (10, 7, 'main', 'cex', true, 'coinbase', false), (12, 7, 'second', 'cex', true, 'coinbase', false), (13, 7, 'paper', 'cex', true, 'coinbase', true), (14, 7, 'bybit-acct', 'cex', true, 'bybit', false), (11, 8, 'other', 'cex', true, 'coinbase', false)").await;
}

/// Recorded catalog mixing Coinbase-style and Bybit-style rows, offline
/// and non-tradeable rows, and missing/invalid fields.
fn catalog() -> Value {
    json!([
        {"product_id": "ETH-USD", "status": "online", "base_currency_id": "ETH", "quote_currency_id": "USD", "display_name": "ETH/USD"},
        {"product_id": "BTC-USD", "status": "online", "base_currency_id": "BTC", "quote_currency_id": "USD"},
        {"product_id": "SOL-USDT", "status": "online", "base_currency_id": "SOL", "quote_currency_id": "USDT", "display_name": "SOL/USDT"},
        {"product_id": "AVAX-ETH", "status": "Trading", "base_currency": "AVAX", "quote_currency": "ETH"},
        {"product_id": "DOGE-BTC", "status": "Trading", "base_currency": "DOGE", "quote_currency": "BTC", "display_name": ""},
        {"product_id": "XRP-USD", "status": "offline", "base_currency_id": "XRP", "quote_currency_id": "USD"},
        {"product_id": "LTC-EUR", "status": "online", "base_currency_id": "LTC", "quote_currency_id": "EUR"},
        {"product_id": "MALFORMED", "status": "online"},
        {"status": "online"}
    ])
}

fn expected_shaped() -> Value {
    json!([
        {"product_id": "BTC-USD", "base_currency": "BTC", "quote_currency": "USD", "display_name": "BTC-USD"},
        {"product_id": "ETH-USD", "base_currency": "ETH", "quote_currency": "USD", "display_name": "ETH/USD"},
        {"product_id": "SOL-USDT", "base_currency": "SOL", "quote_currency": "USDT", "display_name": "SOL/USDT"},
        {"product_id": "AVAX-ETH", "base_currency": "AVAX", "quote_currency": "ETH", "display_name": "AVAX-ETH"},
        {"product_id": "DOGE-BTC", "base_currency": "DOGE", "quote_currency": "BTC", "display_name": ""}
    ])
}

fn seed_catalog() {
    zenith::portfolio_cache::global().set_body(
        &zenith::portfolio_cache::products_key(),
        Value::Array(catalog().as_array().unwrap().clone()),
        std::time::Duration::from_secs(3600),
    );
}

fn clear_catalog() {
    zenith::portfolio_cache::global().delete(&zenith::portfolio_cache::products_key());
}

#[tokio::test]
async fn auth_required() {
    let root = tempfile::tempdir().unwrap();
    let _guard = lock_env(root.path()).await;
    let pg = start_postgres().await;
    seed(&pg.pool).await;
    let (status, _) = get(state(pg.pool.clone(), root.path()), "/api/products", None).await;
    assert_eq!(status, StatusCode::UNAUTHORIZED);
}

#[tokio::test]
async fn system_leg_serves_seeded_catalog_shaped() {
    let root = tempfile::tempdir().unwrap();
    let _guard = lock_env(root.path()).await;
    let pg = start_postgres().await;
    seed(&pg.pool).await;
    seed_catalog();
    let (status, body) = get(
        state(pg.pool.clone(), root.path()),
        "/api/products",
        Some(&token(7)),
    )
    .await;
    clear_catalog();
    assert_eq!(status, StatusCode::OK);
    assert_eq!(
        body,
        json!({"products": expected_shaped(), "count": 5}),
        "{body}"
    );
}

#[tokio::test]
async fn account_leg_uses_own_scope_and_fallback() {
    let root = tempfile::tempdir().unwrap();
    let _guard = lock_env(root.path()).await;
    let pg = start_postgres().await;
    seed(&pg.pool).await;
    seed_catalog();
    // Own second account: same shaped catalog, no bleed (each request is
    // scoped to its own account_id; the catalog itself is global).
    for account_id in [10, 12] {
        let (status, body) = get(
            state(pg.pool.clone(), root.path()),
            &format!("/api/products?account_id={account_id}"),
            Some(&token(7)),
        )
        .await;
        assert_eq!(status, StatusCode::OK, "{account_id}");
        assert_eq!(body["count"], 5, "{account_id}");
    }
    // Paper account: no signed client exists, falls back to the system
    // catalog exactly like Python's falsy-client branch.
    let (status, body) = get(
        state(pg.pool.clone(), root.path()),
        "/api/products?account_id=13",
        Some(&token(7)),
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(body["count"], 5);
    // Stranger's account and unknown accounts: 404, never evaluated.
    for (user, account) in [(7, 11), (8, 10), (7, 9999)] {
        let (status, _) = get(
            state(pg.pool.clone(), root.path()),
            &format!("/api/products?account_id={account}"),
            Some(&token(user)),
        )
        .await;
        assert_eq!(status, StatusCode::NOT_FOUND, "user={user} acct={account}");
    }
    clear_catalog();
}

#[tokio::test]
async fn unsupported_exchange_delegates_to_python() {
    // A real but unrunnable backend (Bybit here) is delegated verbatim to
    // Python instead of serving another exchange's catalog. Offline the
    // upstream is unreachable (502): the point is the route delegates
    // instead of deciding locally.
    let root = tempfile::tempdir().unwrap();
    let _guard = lock_env(root.path()).await;
    let pg = start_postgres().await;
    seed(&pg.pool).await;
    seed_catalog();
    let (status, body) = get(
        state(pg.pool.clone(), root.path()),
        "/api/products?account_id=14",
        Some(&token(7)),
    )
    .await;
    clear_catalog();
    assert_eq!(status, StatusCode::BAD_GATEWAY);
    assert!(
        body.to_string().contains("python backend unreachable"),
        "{body}"
    );
}

fn seed_coins_catalog() {
    use zenith::portfolio_cache;
    portfolio_cache::global().set_body(
        &portfolio_cache::products_key(),
        serde_json::json!([
            {"product_id": "ETH-USD", "status": "online", "base_currency_id": "ETH", "quote_currency_id": "USD"},
            {"product_id": "ETH-BTC", "status": "online", "base_currency_id": "ETH", "quote_currency_id": "BTC"},
            {"product_id": "BTC-USD", "status": "online", "base_currency_id": "BTC", "quote_currency_id": "USD"},
            {"product_id": "BTC-BTC", "status": "online", "base_currency_id": "BTC", "quote_currency_id": "BTC"},
            {"product_id": "SOL-USDT", "status": "Trading", "base_currency_id": "SOL", "quote_currency_id": "USDT"},
            {"product_id": "XRP-USD", "status": "offline", "base_currency_id": "XRP", "quote_currency_id": "USD"}
        ]),
        std::time::Duration::from_secs(3600),
    );
    portfolio_cache::global().delete(&portfolio_cache::coins_key());
}

fn clear_coins() {
    use zenith::portfolio_cache;
    portfolio_cache::global().delete(&portfolio_cache::products_key());
    portfolio_cache::global().delete(&portfolio_cache::coins_key());
}

#[tokio::test]
async fn coins_needs_no_auth_and_shapes_catalog() {
    let root = tempfile::tempdir().unwrap();
    let _guard = lock_env(root.path()).await;
    let pg = start_postgres().await;
    seed(&pg.pool).await;
    seed_coins_catalog();
    let (status, body) = get(state(pg.pool.clone(), root.path()), "/api/coins", None).await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(
        body,
        serde_json::json!({
            "coins": [
                {"symbol": "BTC", "markets": ["USD"], "product_ids": ["BTC-USD"]},
                {"symbol": "ETH", "markets": ["USD", "BTC"], "product_ids": ["ETH-USD", "ETH-BTC"]}
            ],
            "count": 2
        }),
        "{body}"
    );
    // Second call serves the cached result: drop the catalog and confirm
    // the shaped output survives without any upstream fetch.
    use zenith::portfolio_cache;
    portfolio_cache::global().delete(&portfolio_cache::products_key());
    let (status, cached) = get(state(pg.pool.clone(), root.path()), "/api/coins", None).await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(cached, body);
    clear_coins();
}

#[tokio::test]
async fn bad_account_id_is_422() {
    let root = tempfile::tempdir().unwrap();
    let _guard = lock_env(root.path()).await;
    let pg = start_postgres().await;
    seed(&pg.pool).await;
    let (status, _) = get(
        state(pg.pool.clone(), root.path()),
        "/api/products?account_id=abc",
        Some(&token(7)),
    )
    .await;
    assert_eq!(status, StatusCode::UNPROCESSABLE_ENTITY);
}
