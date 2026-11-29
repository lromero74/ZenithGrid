//! HTTP-level test for `GET /api/accounts/{id}/bots` product_ids ordering:
//! junction rows arrive in product_id order (ORDER BY in the SQL).
//! Python reads undefined heap order, so the live smoke compares
//! product_ids unordered for this route; this pins Rust's explicit order.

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

const SECRET: &str = "account-bots-order-test-secret";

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

async fn exec(pool: &sqlx::PgPool, sql: &str) {
    sqlx::query(sql).execute(pool).await.unwrap();
}

#[tokio::test]
async fn junction_order_follows_configured_order() {
    let root = tempfile::tempdir().unwrap();
    let _guard = lock_env(root.path()).await;
    let pg = start_postgres().await;
    exec(&pg.pool, "INSERT INTO auth.users (id, email, hashed_password, is_active) VALUES (7, 'o@example.com', 'x', true)").await;
    exec(&pg.pool, "INSERT INTO trading.accounts (id, user_id, name, type, is_active, exchange) VALUES (10, 7, 'main', 'cex', true, 'coinbase')").await;
    // Junction rows are inserted in non-alphabetical order; the response
    // follows the SQL ORDER BY product_id (deterministic and explicit),
    // while Python reads undefined heap order — the live smoke compares
    // product_ids unordered for this route.
    exec(&pg.pool, "INSERT INTO trading.bots (id, account_id, exchange_type, product_id, product_ids) VALUES (1, 10, 'cex', 'ETH-BTC', '[\"ETH-BTC\", \"SOL-BTC\", \"DOGE-BTC\"]')").await;
    exec(&pg.pool, "INSERT INTO trading.bot_products (id, bot_id, product_id) VALUES (1, 1, 'DOGE-BTC'), (2, 1, 'SOL-BTC'), (3, 1, 'ETH-BTC')").await;
    let t = token(7);
    let req = Request::builder()
        .method("GET")
        .uri("/api/accounts/10/bots")
        .header("authorization", format!("Bearer {t}"));
    let resp = app(state(pg.pool.clone(), root.path()))
        .oneshot(req.body(Body::empty()).unwrap())
        .await
        .unwrap();
    assert_eq!(resp.status(), StatusCode::OK);
    let bytes = resp.into_body().collect().await.unwrap().to_bytes();
    let body: Value = serde_json::from_slice(&bytes).unwrap();
    let bots = body["bots"].as_array().unwrap();
    assert_eq!(bots.len(), 1);
    assert_eq!(
        bots[0]["product_ids"],
        json!(["DOGE-BTC", "ETH-BTC", "SOL-BTC"])
    );
}
