//! HTTP-level tests for `GET /api/accounts/{id}/portfolio` against a
//! throwaway PostgreSQL cluster (production schema) and seeded users,
//! accounts, and on-disk portfolio caches.
//!
//! Live paths need network, so they are covered by parity (`offline` = both
//! sides 500) and the live smoke; these tests pin auth, scoping, validation,
//! the shared-cache shape, and the delegate fallback wiring.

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

const SECRET: &str = "account-portfolio-test-secret";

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
        // Every test starts with the default upstream; the delegate test
        // overrides it after acquiring this same lock.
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
    exec(pool, "INSERT INTO auth.users (id, email, hashed_password, is_active) VALUES (7, 'ap@example.com', 'x', true), (8, 'other@example.com', 'x', true)").await;
    exec(pool, "INSERT INTO trading.accounts (id, user_id, name, type, is_active, exchange, paper_balances) VALUES (10, 7, 'main', 'cex', true, 'coinbase', NULL), (11, 8, 'other', 'cex', true, 'coinbase', NULL), (12, 7, 'dexed', 'dex', true, NULL, NULL)").await;
}

fn write_cache(root: &std::path::Path, account_id: i64, payload: &Value) {
    let dir = root.join("backend").join(".portfolio_cache");
    std::fs::create_dir_all(&dir).unwrap();
    std::fs::write(
        dir.join(format!("acct_{account_id}.json")),
        serde_json::to_string(payload).unwrap(),
    )
    .unwrap();
}

fn cached_body() -> Value {
    json!({
        "total_usd_value": 1000.0,
        "total_btc_value": 0.01,
        "btc_usd_price": 100000.0,
        "holdings": [],
        "holdings_count": 0,
        "balance_breakdown": {"btc": {}, "usd": {}, "usdc": {}},
        "pnl": {"today": {}, "all_time": {}},
        "account_id": 10,
        "account_name": "main",
        "account_type": "cex",
        "is_dex": false,
    })
}

#[tokio::test]
async fn cached_response_served_verbatim() {
    let root = tempfile::tempdir().unwrap();
    let _guard = lock_env(root.path()).await;
    let pg = start_postgres().await;
    seed(&pg.pool).await;
    let mut payload = cached_body();
    payload["_saved_at"] = json!("2100-01-01T00:00:00");
    write_cache(root.path(), 10, &payload);
    let t = token(7);
    let (status, body) = get(
        state(pg.pool.clone(), root.path()),
        "/api/accounts/10/portfolio",
        Some(&t),
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(body, cached_body());
    // include_details=false serves the same cached payload (mirrors Python:
    // the cache key ignores the flag).
    let (status, slim) = get(
        state(pg.pool.clone(), root.path()),
        "/api/accounts/10/portfolio?include_details=false",
        Some(&t),
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(slim, cached_body());
}

#[tokio::test]
async fn auth_and_validation() {
    let root = tempfile::tempdir().unwrap();
    let _guard = lock_env(root.path()).await;
    let pg = start_postgres().await;
    seed(&pg.pool).await;
    let (status, _) = get(
        state(pg.pool.clone(), root.path()),
        "/api/accounts/10/portfolio",
        None,
    )
    .await;
    assert_eq!(status, StatusCode::UNAUTHORIZED);
    let (status, body) = get(
        state(pg.pool.clone(), root.path()),
        "/api/accounts/999/portfolio",
        Some(&token(7)),
    )
    .await;
    assert_eq!(status, StatusCode::NOT_FOUND);
    assert_eq!(body, json!({"detail": "Not found"}));
    let (status, _) = get(
        state(pg.pool.clone(), root.path()),
        "/api/accounts/11/portfolio",
        Some(&token(7)),
    )
    .await;
    assert_eq!(status, StatusCode::NOT_FOUND);
    for path in [
        "/api/accounts/x/portfolio",
        "/api/accounts/10/portfolio?force_fresh=yes-please",
        "/api/accounts/10/portfolio?include_details=2",
    ] {
        let (status, body) = get(state(pg.pool.clone(), root.path()), path, Some(&token(7))).await;
        assert_eq!(status, StatusCode::UNPROCESSABLE_ENTITY, "{path}");
        assert!(body["detail"].is_array(), "{path}");
    }
}

#[tokio::test]
async fn missing_credentials_is_503() {
    let root = tempfile::tempdir().unwrap();
    let _guard = lock_env(root.path()).await;
    let pg = start_postgres().await;
    seed(&pg.pool).await;
    let (status, body) = get(
        state(pg.pool.clone(), root.path()),
        "/api/accounts/10/portfolio?force_fresh=true",
        Some(&token(7)),
    )
    .await;
    assert_eq!(status, StatusCode::SERVICE_UNAVAILABLE);
    assert_eq!(
        body,
        json!({"detail": "Coinbase account missing API credentials. Please update in Settings."})
    );
}

#[tokio::test]
async fn unsupported_account_delegates() {
    let root = tempfile::tempdir().unwrap();
    let _guard = lock_env(root.path()).await;
    let port = tokio::net::TcpListener::bind("127.0.0.1:0")
        .await
        .unwrap()
        .local_addr()
        .unwrap()
        .port();
    unsafe {
        std::env::set_var("ZENITH_PY_UPSTREAM", format!("http://127.0.0.1:{port}"));
    }
    let pg = start_postgres().await;
    seed(&pg.pool).await;
    let (status, _) = get(
        state(pg.pool.clone(), root.path()),
        "/api/accounts/12/portfolio",
        Some(&token(7)),
    )
    .await;
    assert_eq!(status, StatusCode::BAD_GATEWAY);
}
