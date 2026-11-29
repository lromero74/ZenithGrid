//! HTTP-level tests for `PUT /api/positions/soft-block-config` against a
//! throwaway PostgreSQL cluster (production schema). Auth uses a real JWT
//! minted with the test settings' secret. Shape and write semantics are also
//! proven by `parity/test_softblock_put.py`.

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

const SECRET: &str = "softblock-test-secret";

/// `ZENITH_REPO_ROOT` is process-global; the whole body of every test runs
/// under this lock. The guard also installs the rustls provider once (as
/// `main.rs` does). Async mutex: the guard is held across awaits by design.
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

async fn put(state: AppState, path: &str, token: Option<&str>, body: Value) -> (StatusCode, Value) {
    let mut req = Request::builder()
        .method("PUT")
        .uri(path)
        .header("content-type", "application/json");
    if let Some(t) = token {
        req = req.header("authorization", format!("Bearer {t}"));
    }
    let resp = app(state)
        .oneshot(
            req.body(Body::from(serde_json::to_vec(&body).unwrap()))
                .unwrap(),
        )
        .await
        .unwrap();
    let status = resp.status();
    let bytes = resp.into_body().collect().await.unwrap().to_bytes();
    let parsed: Value = serde_json::from_slice(&bytes).unwrap_or(Value::Null);
    (status, parsed)
}

async fn exec(pool: &sqlx::PgPool, sql: &str) {
    sqlx::query(sql).execute(pool).await.unwrap();
}

async fn seed(pool: &sqlx::PgPool) {
    exec(pool, "INSERT INTO auth.users (id, email, hashed_password, is_active) VALUES (7, 'sb@example.com', 'x', true), (8, 'mgr@example.com', 'x', true), (9, 'out@example.com', 'x', true)").await;
    exec(
        pool,
        "INSERT INTO trading.accounts (id, user_id, name, type) VALUES (10, 7, 'main', 'coinbase')",
    )
    .await;
    exec(pool, "INSERT INTO auth.account_memberships (id, account_id, user_id, role, joined_at) VALUES (1, 10, 8, 'manager', now())").await;
}

#[tokio::test]
async fn put_upserts_and_echoes() {
    let root = tempfile::tempdir().unwrap();
    let _guard = lock_env(root.path()).await;
    let pg = start_postgres().await;
    seed(&pg.pool).await;
    let t = token(7);
    let url = "/api/positions/soft-block-config?account_id=10";
    let (status, body) = put(
        state(pg.pool.clone(), root.path()),
        url,
        Some(&t),
        json!({"enabled": true, "n": 3}),
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(body, json!({"account_id": 10, "enabled": true, "n": 3}));
    let row: (bool, i32) =
        sqlx::query_as("SELECT enabled, n FROM trading.soft_block_config WHERE account_id = 10")
            .fetch_one(&pg.pool)
            .await
            .unwrap();
    assert_eq!(row, (true, 3));
    // No-op rewrite leaves updated_at alone.
    let before: (Option<chrono::NaiveDateTime>,) =
        sqlx::query_as("SELECT updated_at FROM trading.soft_block_config WHERE account_id = 10")
            .fetch_one(&pg.pool)
            .await
            .unwrap();
    let (status, body) = put(
        state(pg.pool.clone(), root.path()),
        url,
        Some(&t),
        json!({"enabled": true, "n": 3}),
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(body, json!({"account_id": 10, "enabled": true, "n": 3}));
    let after: (Option<chrono::NaiveDateTime>,) =
        sqlx::query_as("SELECT updated_at FROM trading.soft_block_config WHERE account_id = 10")
            .fetch_one(&pg.pool)
            .await
            .unwrap();
    assert_eq!(before, after);
    // Empty body means all defaults: disabled, n 0.
    let (status, body) = put(
        state(pg.pool.clone(), root.path()),
        url,
        Some(&t),
        json!({}),
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(body, json!({"account_id": 10, "enabled": false, "n": 0}));
}

#[tokio::test]
async fn put_auth_check_precedes_value_validation() {
    // NO-GO fix (T-rust-softblock-put): Python checks manager scope (403)
    // BEFORE the n<0 validation (422). An outsider sending n=-1 gets 403.
    let root = tempfile::tempdir().unwrap();
    let _guard = lock_env(root.path()).await;
    let pg = start_postgres().await;
    seed(&pg.pool).await;
    let (status, _) = put(
        state(pg.pool.clone(), root.path()),
        "/api/positions/soft-block-config?account_id=10",
        Some(&token(9)),
        json!({"enabled": true, "n": -1}),
    )
    .await;
    assert_eq!(status, StatusCode::FORBIDDEN);
}

#[tokio::test]
async fn put_manager_member_allowed_outsider_forbidden() {
    let root = tempfile::tempdir().unwrap();
    let _guard = lock_env(root.path()).await;
    let pg = start_postgres().await;
    seed(&pg.pool).await;
    // Manager member (user 8) may write.
    let (status, body) = put(
        state(pg.pool.clone(), root.path()),
        "/api/positions/soft-block-config?account_id=10",
        Some(&token(8)),
        json!({"enabled": true, "n": 1}),
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(body, json!({"account_id": 10, "enabled": true, "n": 1}));
    // Outsider (user 9) gets 403, not 404.
    let (status, _) = put(
        state(pg.pool.clone(), root.path()),
        "/api/positions/soft-block-config?account_id=10",
        Some(&token(9)),
        json!({"enabled": true, "n": 1}),
    )
    .await;
    assert_eq!(status, StatusCode::FORBIDDEN);
    // Missing account.
    let (status, _) = put(
        state(pg.pool.clone(), root.path()),
        "/api/positions/soft-block-config?account_id=999",
        Some(&token(7)),
        json!({"enabled": true, "n": 1}),
    )
    .await;
    assert_eq!(status, StatusCode::FORBIDDEN);
    // Negative n is a 422 with the exact message.
    let (status, body) = put(
        state(pg.pool.clone(), root.path()),
        "/api/positions/soft-block-config?account_id=10",
        Some(&token(7)),
        json!({"enabled": true, "n": -1}),
    )
    .await;
    assert_eq!(status, StatusCode::UNPROCESSABLE_ENTITY);
    assert_eq!(body["detail"], "n must be >= 0");
    // Missing account_id and bad body are 422s; no token is a 401.
    let (status, _) = put(
        state(pg.pool.clone(), root.path()),
        "/api/positions/soft-block-config",
        Some(&token(7)),
        json!({"enabled": true, "n": 1}),
    )
    .await;
    assert_eq!(status, StatusCode::UNPROCESSABLE_ENTITY);
    // "yes" is lax-true on both sides (200); a list is a bool_type 422.
    let (status, _) = put(
        state(pg.pool.clone(), root.path()),
        "/api/positions/soft-block-config?account_id=10",
        Some(&token(7)),
        json!({"enabled": true, "n": [1]}),
    )
    .await;
    assert_eq!(status, StatusCode::UNPROCESSABLE_ENTITY);
    let (status, _) = put(
        state(pg.pool.clone(), root.path()),
        "/api/positions/soft-block-config?account_id=10",
        None,
        json!({"enabled": true, "n": 1}),
    )
    .await;
    assert_eq!(status, StatusCode::UNAUTHORIZED);
}
