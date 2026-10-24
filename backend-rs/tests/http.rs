use std::collections::HashMap;
use std::path::PathBuf;
use std::sync::Arc;

use async_trait::async_trait;
use axum::body::Body;
use axum::http::{Request, StatusCode};
use http_body_util::BodyExt;
use sha2::Digest;
use tower::ServiceExt;
use zenith::brand::{BrandAssets, BrandObjectError, BrandObjectStore};
use zenith::config::Settings;
use zenith::performance::ResourcePlan;
use zenith::version::GitVersion;
use zenith::{AppState, app, pytime};

fn state() -> AppState {
    state_with_brand_assets(Arc::new(BrandAssets::local(PathBuf::from("."))))
}

fn state_with_brand_assets(brand_assets: Arc<BrandAssets>) -> AppState {
    let mut settings = Settings::from_env();
    settings.process_role = "web".into();
    AppState {
        settings: Arc::new(settings),
        db: sqlx::postgres::PgPoolOptions::new()
            .connect_lazy("postgresql://nobody@127.0.0.1:1/none")
            .unwrap(),
        brand: Arc::new(serde_json::json!({})),
        brand_assets,
        version: Arc::new(GitVersion::new(PathBuf::from("."))),
        started_at: pytime::utcnow(),
        resource_plan: Arc::new(ResourcePlan::compute(25, "web")),
        mailer: Arc::new(zenith::email::NullMailer),
    }
}

struct MemoryBrandStore(HashMap<String, Vec<u8>>);

#[async_trait]
impl BrandObjectStore for MemoryBrandStore {
    async fn get(&self, key: &str) -> Result<Vec<u8>, BrandObjectError> {
        self.0.get(key).cloned().ok_or(BrandObjectError::NotFound)
    }
}

struct UnavailableBrandStore;

#[async_trait]
impl BrandObjectStore for UnavailableBrandStore {
    async fn get(&self, _key: &str) -> Result<Vec<u8>, BrandObjectError> {
        Err(BrandObjectError::Unavailable(anyhow::anyhow!(
            "S3 unavailable"
        )))
    }
}

fn s3_brand_assets() -> Arc<BrandAssets> {
    Arc::new(BrandAssets::with_object_store(
        PathBuf::from("."),
        "brand".into(),
        Arc::new(MemoryBrandStore(HashMap::from([(
            "brand/images/hero.jpg".into(),
            b"s3 brand image".to_vec(),
        )]))),
    ))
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

#[tokio::test]
async fn brand_image_serves_private_store_asset_with_cache_validator() {
    let response = app(state_with_brand_assets(s3_brand_assets()))
        .oneshot(
            Request::get("/api/brand/images/hero.jpg")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::OK);
    assert_eq!(response.headers()["content-type"], "image/jpeg");
    assert_eq!(response.headers()["cache-control"], "private, max-age=300");
    let etag = response.headers()["etag"].to_str().unwrap().to_string();
    let expected_etag = format!("\"{:x}\"", sha2::Sha256::digest(b"s3 brand image"));
    assert_eq!(etag, expected_etag);
    let body = response.into_body().collect().await.unwrap().to_bytes();
    assert_eq!(&body[..], b"s3 brand image");

    let not_modified = app(state_with_brand_assets(s3_brand_assets()))
        .oneshot(
            Request::get("/api/brand/images/hero.jpg")
                .header("if-none-match", etag)
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(not_modified.status(), StatusCode::NOT_MODIFIED);
    assert!(
        not_modified
            .into_body()
            .collect()
            .await
            .unwrap()
            .to_bytes()
            .is_empty()
    );
}

#[tokio::test]
async fn brand_image_rejects_traversal_and_returns_404_for_missing_assets() {
    let invalid = app(state_with_brand_assets(s3_brand_assets()))
        .oneshot(
            Request::get("/api/brand/images/%2e%2e%2fsecret.png")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(invalid.status(), StatusCode::BAD_REQUEST);

    let double_dot = app(state_with_brand_assets(s3_brand_assets()))
        .oneshot(
            Request::get("/api/brand/images/x..y")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(double_dot.status(), StatusCode::BAD_REQUEST);

    let missing = app(state_with_brand_assets(s3_brand_assets()))
        .oneshot(
            Request::get("/api/brand/images/missing.png")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(missing.status(), StatusCode::NOT_FOUND);

    for filename in ["notes.txt", ".jpg"] {
        let unsupported = app(state_with_brand_assets(s3_brand_assets()))
            .oneshot(
                Request::get(format!("/api/brand/images/{filename}"))
                    .body(Body::empty())
                    .unwrap(),
            )
            .await
            .unwrap();
        assert_eq!(unsupported.status(), StatusCode::NOT_FOUND, "{filename}");
    }
}

#[tokio::test]
async fn brand_image_allows_python_compatible_unusual_safe_filenames() {
    for filename in ["logo%20space.png", "caf%C3%A9.png"] {
        let response = app(state_with_brand_assets(s3_brand_assets()))
            .oneshot(
                Request::get(format!("/api/brand/images/{filename}"))
                    .body(Body::empty())
                    .unwrap(),
            )
            .await
            .unwrap();
        assert_eq!(response.status(), StatusCode::NOT_FOUND, "{filename}");
    }
}

#[tokio::test]
async fn brand_image_maps_storage_failure_to_503() {
    let brand_assets = Arc::new(BrandAssets::with_object_store(
        PathBuf::from("."),
        "brand".into(),
        Arc::new(UnavailableBrandStore),
    ));
    let response = app(state_with_brand_assets(brand_assets))
        .oneshot(
            Request::get("/api/brand/images/hero.jpg")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();

    assert_eq!(response.status(), StatusCode::SERVICE_UNAVAILABLE);
}
