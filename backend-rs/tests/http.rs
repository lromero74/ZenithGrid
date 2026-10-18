use std::path::PathBuf;
use std::sync::Arc;

use axum::body::Body;
use axum::http::{Request, StatusCode};
use http_body_util::BodyExt;
use tower::ServiceExt;
use zenith::config::Settings;
use zenith::performance::ResourcePlan;
use zenith::version::GitVersion;
use zenith::{AppState, app, pytime};

fn state() -> AppState {
    let mut settings = Settings::from_env();
    settings.process_role = "web".into();
    AppState {
        settings: Arc::new(settings),
        db: sqlx::postgres::PgPoolOptions::new()
            .connect_lazy("postgresql://nobody@127.0.0.1:1/none")
            .unwrap(),
        brand: Arc::new(serde_json::json!({})),
        version: Arc::new(GitVersion::new(PathBuf::from("."))),
        started_at: pytime::utcnow(),
        resource_plan: Arc::new(ResourcePlan::compute(25, "web")),
        mailer: Arc::new(zenith::email::NullMailer),
    }
}

#[tokio::test]
async fn health_reports_role_and_marks_backend() {
    let resp = app(state())
        .oneshot(Request::get("/api/health").body(Body::empty()).unwrap())
        .await
        .unwrap();
    assert_eq!(resp.status(), StatusCode::OK);
    assert_eq!(resp.headers()["x-zenith-backend"], "rust");
    assert_eq!(resp.headers()["x-frame-options"], "DENY");
    let body: serde_json::Value =
        serde_json::from_slice(&resp.into_body().collect().await.unwrap().to_bytes()).unwrap();
    assert_eq!(body["status"], "ok");
    assert_eq!(body["process_role"], "web");
}

#[tokio::test]
async fn unknown_route_is_starlette_404_and_marked_unrouted() {
    let resp = app(state())
        .oneshot(Request::get("/api/nope").body(Body::empty()).unwrap())
        .await
        .unwrap();
    assert_eq!(resp.status(), StatusCode::NOT_FOUND);
    assert_eq!(resp.headers()["x-zenith-unrouted"], "1");
    let body = resp.into_body().collect().await.unwrap().to_bytes();
    assert_eq!(&body[..], br#"{"detail":"Not Found"}"#);
}

#[tokio::test]
async fn wrong_method_is_405() {
    let resp = app(state())
        .oneshot(Request::post("/api/health").body(Body::empty()).unwrap())
        .await
        .unwrap();
    assert_eq!(resp.status(), StatusCode::METHOD_NOT_ALLOWED);
    assert_eq!(resp.headers()["x-zenith-unrouted"], "1");
}

#[tokio::test]
async fn large_json_is_gzipped_like_python_gzip_middleware() {
    // /api/brand with a padded brand exceeds 1000 bytes; Python's GZipMiddleware
    // (minimum_size=1000) gzips such responses when the client accepts gzip.
    let mut st = state();
    st.brand = Arc::new(serde_json::json!({"shortName": "x".repeat(2000)}));
    let big = app(st.clone())
        .oneshot(
            Request::get("/api/brand")
                .header("accept-encoding", "gzip")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(
        big.headers()
            .get("content-encoding")
            .map(|v| v.to_str().unwrap()),
        Some("gzip")
    );

    // Small responses stay uncompressed.
    let small = app(state())
        .oneshot(
            Request::get("/api/health")
                .header("accept-encoding", "gzip")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert!(small.headers().get("content-encoding").is_none());
}
