//! HTTP-level tests for `GET /api/blacklist/collapse-risk` against a
//! throwaway PostgreSQL cluster (production schema) and a seeded
//! `system.settings` payload row. Auth uses a real JWT minted with the test
//! settings' secret. Missing/malformed/stale payload paths are pinned by
//! unit tests in `routes::blacklist`; parity lives in
//! `parity/test_collapse_risk_ro.py`.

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

const SECRET: &str = "collapse-risk-test-secret";

/// `ZENITH_REPO_ROOT` is process-global; the whole body of every test runs
/// under this lock. The guard also installs the rustls provider once (as
/// `main.rs` does), since metric `resolve` builds a real reqwest client.
/// Async mutex: the guard is held across awaits by design (serializes the
/// env-dependent tests in this binary).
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

async fn call(state: AppState, path: &str, token: Option<&str>) -> (StatusCode, Value) {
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

fn fresh_payload(computed_at: &str) -> String {
    serde_json::json!({
        "computed_at": computed_at,
        "coins": {
            "btc": {"score": 7, "signals": ["s1"], "reasons": ["r1"]},
            "eth": {"score": 2, "signals": [], "reasons": []},
            "bad": {"score": "high", "signals": [], "reasons": []},
        }
    })
    .to_string()
}

#[tokio::test]
async fn collapse_risk_serves_row_with_exact_shape() {
    let root = tempfile::tempdir().unwrap();
    let _guard = lock_env(root.path()).await;
    let pg = start_postgres().await;
    exec(
        &pg.pool,
        "INSERT INTO auth.users (id, email, hashed_password, is_active) VALUES (7, 'cr@example.com', 'x', true)",
    )
    .await;
    let computed_at = (chrono::Utc::now() - chrono::Duration::hours(1)).to_rfc3339();
    let sql = format!(
        "INSERT INTO system.settings (id, key, value, value_type) VALUES (201, 'coin_collapse_risk', '{}', 'json')",
        fresh_payload(&computed_at).replace('\'', "''")
    );
    exec(&pg.pool, &sql).await;
    let t = token(7);
    let (status, body) = call(
        state(pg.pool.clone(), root.path()),
        "/api/blacklist/collapse-risk",
        Some(&t),
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(
        body,
        json!({
            "block_score": 5,
            "coins": {
                "BTC": {"score": 7, "signals": ["s1"], "reasons": ["r1"], "blocking": true},
                "ETH": {"score": 2, "signals": [], "reasons": [], "blocking": false},
            }
        })
    );
}

#[tokio::test]
async fn collapse_risk_missing_row_yields_empty_coins() {
    let root = tempfile::tempdir().unwrap();
    let _guard = lock_env(root.path()).await;
    let pg = start_postgres().await;
    exec(
        &pg.pool,
        "INSERT INTO auth.users (id, email, hashed_password, is_active) VALUES (7, 'cr@example.com', 'x', true)",
    )
    .await;
    let t = token(7);
    let (status, body) = call(
        state(pg.pool.clone(), root.path()),
        "/api/blacklist/collapse-risk",
        Some(&t),
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(body, json!({"block_score": 5, "coins": {}}));
}

#[tokio::test]
async fn collapse_risk_requires_auth() {
    let root = tempfile::tempdir().unwrap();
    let _guard = lock_env(root.path()).await;
    let pg = start_postgres().await;
    let (status, _) = call(
        state(pg.pool.clone(), root.path()),
        "/api/blacklist/collapse-risk",
        None,
    )
    .await;
    assert_eq!(status, StatusCode::UNAUTHORIZED);
}
