//! HTTP-level tests for `GET /api/seasonality` and
//! `GET /api/seasonality/check-bot` against a throwaway PostgreSQL cluster
//! (production schema) and seeded metric caches.
//!
//! Auth uses a real JWT minted with the test settings' secret, so the full
//! extractor path (`CurrentUser`, revoked-token and user lookups) runs. Math
//! is pinned by unit tests in `routes::seasonality` plus live differential
//! parity in `parity/test_seasonality_ro.py`.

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

const SECRET: &str = "seasonality-test-secret";

/// `ZENITH_REPO_ROOT` is process-global and each test uses its own temp
/// root, so the whole body of every test runs under this lock. The lock
/// guard also installs the rustls provider once (as `main.rs` does), since
/// metric `resolve` builds a real reqwest client.
static ENV_LOCK: tokio::sync::Mutex<()> = tokio::sync::Mutex::const_new(());
static CRYPTO_ONCE: std::sync::Once = std::sync::Once::new();

async fn lock_env() -> tokio::sync::MutexGuard<'static, ()> {
    let guard = ENV_LOCK.lock().await;
    CRYPTO_ONCE.call_once(|| {
        let _ = rustls::crypto::ring::default_provider().install_default();
    });
    guard
}

fn state(pool: sqlx::PgPool, repo_root: &std::path::Path) -> AppState {
    // Same value on every call: parallel tests in this binary agree.
    // (`Settings::var` uppercases names: JWT_SECRET_KEY, not lowercase.)
    unsafe {
        std::env::set_var("JWT_SECRET_KEY", SECRET);
        std::env::set_var("ZENITH_REPO_ROOT", repo_root);
    }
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

async fn call(
    state: AppState,
    method: &str,
    path: &str,
    token: Option<&str>,
) -> (StatusCode, Value) {
    let mut req = Request::builder().method(method).uri(path);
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

fn write_cache(root: &std::path::Path, name: &str, payload: Value) {
    std::fs::write(root.join(name), serde_json::to_string(&payload).unwrap()).unwrap();
}

/// Seed user + fresh metric caches. `cached_at` is now, so `resolve` serves
/// the files without touching the network.
async fn seed(pool: &sqlx::PgPool, root: &std::path::Path, fear_greed: i64) {
    exec(
        pool,
        "INSERT INTO auth.users (id, email, hashed_password, is_active) VALUES (7, 'seas@example.com', 'x', true)",
    )
    .await;
    let now = chrono::Utc::now().to_rfc3339_opts(chrono::SecondsFormat::Secs, true);
    write_cache(
        root,
        "fear_greed_cache.json",
        json!({"data": {"value": fear_greed, "value_classification": "X", "timestamp": "1", "time_until_update": null}, "cached_at": now, "cache_expires_at": now}),
    );
    write_cache(
        root,
        "ath_cache.json",
        json!({"current_price": 50000.0, "ath": 100000.0, "ath_date": "2025-01-01", "days_since_ath": 400, "drawdown_pct": -50.0, "recovery_pct": 50.0, "cached_at": now}),
    );
    write_cache(
        root,
        "btc_dominance_cache.json",
        json!({"btc_dominance": 60.0, "eth_dominance": 10.0, "others_dominance": 30.0, "total_market_cap": 1.0, "cached_at": now}),
    );
}

#[tokio::test]
async fn seasonality_disabled_reports_allowed() {
    let _guard = lock_env().await;
    let pg = start_postgres().await;
    let root = tempfile::tempdir().unwrap();
    seed(&pg.pool, root.path(), 20).await;
    let st = state(pg.pool.clone(), root.path());
    let t = token(7);
    let (status, body) = call(st, "GET", "/api/seasonality", Some(&t)).await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(body["enabled"], false);
    assert!(body["btc_bots_allowed"].as_bool().unwrap());
    assert!(body["usd_bots_allowed"].as_bool().unwrap());
    for key in [
        "season",
        "season_name",
        "subtitle",
        "description",
        "progress",
        "confidence",
        "signals",
        "mode",
        "threshold_crossed",
        "halving_days",
        "cycle_position",
    ] {
        assert!(body.get(key).is_some(), "missing key {key}");
    }
    assert_eq!(body["last_transition"], Value::Null);
    assert!(body["signals"].as_array().unwrap().len() <= 4);

    let (status, body) = call(
        state(pg.pool.clone(), root.path()),
        "GET",
        "/api/seasonality/check-bot?bot_type=btc",
        Some(&t),
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(body, json!({"allowed": true, "reason": null}));
}

#[tokio::test]
async fn seasonality_enabled_reads_settings_and_blocks() {
    let _guard = lock_env().await;
    let pg = start_postgres().await;
    let root = tempfile::tempdir().unwrap();
    seed(&pg.pool, root.path(), 20).await;
    exec(
        &pg.pool,
        "INSERT INTO system.settings (id, key, value, value_type) VALUES (1, 'seasonality_enabled', 'true', 'bool'), (2, 'seasonality_last_transition', '2026-01-01T00:00:00', 'string')",
    )
    .await;
    let t = token(7);
    let (status, body) = call(
        state(pg.pool.clone(), root.path()),
        "GET",
        "/api/seasonality",
        Some(&t),
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(body["enabled"], true);
    assert_eq!(body["last_transition"], "2026-01-01T00:00:00");
    // Allowed flags mirror the reported mode (Python forces both true only
    // when disabled). Read the mode back so this holds across mode flips.
    let mode = body["mode"].as_str().unwrap().to_string();
    assert!(mode == "risk_on" || mode == "risk_off");
    assert_eq!(body["btc_bots_allowed"], json!(mode == "risk_on"));
    assert_eq!(body["usd_bots_allowed"], json!(mode == "risk_off"));
    // check-bot agrees with the same mode; block reasons name the dashed
    // mode and the season, exactly like Python.
    let season = body["season_name"].as_str().unwrap().to_string();
    let progress = body["progress"].as_f64().unwrap();
    let dashed = mode.replace('_', "-");

    let (status, btc) = call(
        state(pg.pool.clone(), root.path()),
        "GET",
        "/api/seasonality/check-bot?bot_type=btc",
        Some(&t),
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(btc["allowed"], json!(mode == "risk_on"));
    if mode == "risk_off" {
        let reason = btc["reason"].as_str().unwrap();
        assert!(reason.contains("BTC bots are blocked"));
        assert!(reason.contains(&dashed));
        assert!(reason.contains(&season));
        assert!(reason.contains(&format!("{progress:.0}%")));
    }

    let (status, usd) = call(
        state(pg.pool.clone(), root.path()),
        "GET",
        "/api/seasonality/check-bot?bot_type=usd",
        Some(&t),
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(usd["allowed"], json!(mode == "risk_off"));
    if mode == "risk_on" {
        assert!(
            usd["reason"]
                .as_str()
                .unwrap()
                .contains("USD bots are blocked")
        );
    }

    let (status, body) = call(
        state(pg.pool.clone(), root.path()),
        "GET",
        "/api/seasonality/check-bot?bot_type=eth",
        Some(&t),
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(body, json!({"allowed": true, "reason": null}));
}

#[tokio::test]
async fn seasonality_requires_auth() {
    let _guard = lock_env().await;
    let pg = start_postgres().await;
    let root = tempfile::tempdir().unwrap();
    seed(&pg.pool, root.path(), 50).await;
    let (status, _) = call(
        state(pg.pool.clone(), root.path()),
        "GET",
        "/api/seasonality",
        None,
    )
    .await;
    assert_eq!(status, StatusCode::UNAUTHORIZED);
    let (status, _) = call(
        state(pg.pool.clone(), root.path()),
        "GET",
        "/api/seasonality/check-bot?bot_type=btc",
        None,
    )
    .await;
    assert_eq!(status, StatusCode::UNAUTHORIZED);
}

#[tokio::test]
async fn check_bot_missing_param_is_fastapi_422() {
    // Live-smoke regression (rust-0.9.62 rollback): axum's `Query` extractor
    // answered a missing `bot_type` with a plain-text 400; Python answers
    // FastAPI's 422 `missing` shape. The handler now uses the shared
    // query helpers, verified identical against the Python app.
    let _guard = lock_env().await;
    let pg = start_postgres().await;
    let root = tempfile::tempdir().unwrap();
    seed(&pg.pool, root.path(), 50).await;
    let t = token(7);
    let (status, body) = call(
        state(pg.pool.clone(), root.path()),
        "GET",
        "/api/seasonality/check-bot",
        Some(&t),
    )
    .await;
    assert_eq!(status, StatusCode::UNPROCESSABLE_ENTITY);
    assert_eq!(
        body,
        json!({"detail": [{"type": "missing", "loc": ["query", "bot_type"], "msg": "Field required", "input": null}]})
    );
    // Duplicate params: last wins on both sides (verified against FastAPI).
    let (status, dup_body) = call(
        state(pg.pool.clone(), root.path()),
        "GET",
        "/api/seasonality/check-bot?bot_type=eth&bot_type=usd",
        Some(&t),
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    let (status, single_body) = call(
        state(pg.pool.clone(), root.path()),
        "GET",
        "/api/seasonality/check-bot?bot_type=usd",
        Some(&t),
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(dup_body, single_body);
    // Empty value is a valid (unknown-type) string: allowed.
    let (status, body) = call(
        state(pg.pool.clone(), root.path()),
        "GET",
        "/api/seasonality/check-bot?bot_type=",
        Some(&t),
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(body, json!({"allowed": true, "reason": null}));
}
