//! HTTP-level tests for `POST /api/bots/so-condition-preview`.
//!
//! The route is pure compute (no auth, no DB), so tests run against a lazy
//! pool; exactness against Python lives in `parity/test_so_preview_ro.py`
//! and in the `python_verified_vectors` unit test.

use std::sync::Arc;

use axum::body::Body;
use axum::http::{Request, StatusCode};
use http_body_util::BodyExt;
use serde_json::{Value, json};
use tower::ServiceExt;
use zenith::brand::BrandAssets;
use zenith::config::Settings;
use zenith::performance::ResourcePlan;
use zenith::version::GitVersion;
use zenith::{AppState, app, pytime};

fn state() -> AppState {
    let root = std::path::PathBuf::from(".");
    let mut settings = Settings::from_env();
    settings.process_role = "web".into();
    AppState {
        settings: Arc::new(settings),
        db: sqlx::postgres::PgPoolOptions::new()
            .connect_lazy("postgresql://nobody@127.0.0.1:1/none")
            .unwrap(),
        brand: Arc::new(serde_json::json!({})),
        brand_assets: Arc::new(BrandAssets::local(root.clone())),
        version: Arc::new(GitVersion::new(root)),
        started_at: pytime::utcnow(),
        resource_plan: Arc::new(ResourcePlan::compute(25, "web")),
        mailer: Arc::new(zenith::email::NullMailer),
    }
}

async fn post(body: Value) -> (StatusCode, Value) {
    let req = Request::builder()
        .method("POST")
        .uri("/api/bots/so-condition-preview")
        .header("content-type", "application/json")
        .body(Body::from(serde_json::to_vec(&body).unwrap()))
        .unwrap();
    let resp = app(state()).oneshot(req).await.unwrap();
    let status = resp.status();
    let bytes = resp.into_body().collect().await.unwrap().to_bytes();
    let parsed: Value = serde_json::from_slice(&bytes).unwrap_or(Value::Null);
    (status, parsed)
}

#[tokio::test]
async fn preview_renders_orders_verbatim() {
    let (status, body) = post(json!({
        "strategy_config": {
            "max_safety_orders": 2,
            "grace_safety_orders": 1,
            "safety_order_conditions": [
                {"type": "RSI", "operator": "<", "value": 30, "timeframe": "ONE_HOUR"}
            ],
        },
        "product_ids": ["BTC-USD"],
    }))
    .await;
    assert_eq!(status, StatusCode::OK);
    let orders = body["orders"].as_array().unwrap();
    assert_eq!(orders.len(), 3);
    assert_eq!(orders[0]["fills"][0]["label"], "RSI < 30 @ ONE_HOUR");
    assert_eq!(orders[2]["source"], "grace");
}

#[tokio::test]
async fn preview_rejects_bad_counts_with_named_400() {
    let (status, body) = post(json!({"strategy_config": {"max_safety_orders": "abc"}})).await;
    assert_eq!(status, StatusCode::BAD_REQUEST);
    assert_eq!(
        body["detail"],
        "[SO_PREVIEW_INVALID_CONFIG] max_safety_orders and grace_safety_orders must be integers"
    );
    let (status, _) = post(json!({"strategy_config": {"grace_safety_orders": -2}})).await;
    assert_eq!(status, StatusCode::BAD_REQUEST);
}

#[tokio::test]
async fn preview_requires_strategy_config_object() {
    let (status, _) = post(json!({"product_ids": []})).await;
    assert_eq!(status, StatusCode::UNPROCESSABLE_ENTITY);
    let (status, _) = post(json!({"strategy_config": [1, 2]})).await;
    assert_eq!(status, StatusCode::UNPROCESSABLE_ENTITY);
}
