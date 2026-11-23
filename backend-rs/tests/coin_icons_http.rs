//! HTTP-level checks for `GET /api/coin-icons/{symbol}` against a throwaway
//! repo root: cache hits only, so nothing here can reach the network.

use std::path::Path;
use std::sync::Arc;

use axum::body::Body;
use axum::http::{Request, StatusCode};
use http_body_util::BodyExt;
use tower::ServiceExt;
use zenith::brand::BrandAssets;
use zenith::config::Settings;
use zenith::performance::ResourcePlan;
use zenith::version::GitVersion;
use zenith::{AppState, app, pytime};

fn state(repo_root: &Path) -> AppState {
    let mut settings = Settings::from_env();
    settings.process_role = "web".into();
    AppState {
        settings: Arc::new(settings),
        db: sqlx::postgres::PgPoolOptions::new()
            .connect_lazy("postgresql://nobody@127.0.0.1:1/none")
            .unwrap(),
        brand: Arc::new(serde_json::json!({})),
        brand_assets: Arc::new(BrandAssets::local(repo_root.to_path_buf())),
        version: Arc::new(GitVersion::new(repo_root.to_path_buf())),
        started_at: pytime::utcnow(),
        resource_plan: Arc::new(ResourcePlan::compute(25, "web")),
        mailer: Arc::new(zenith::email::NullMailer),
    }
}

fn seeded_root() -> tempfile::TempDir {
    let root = tempfile::tempdir().unwrap();
    let cache = root.path().join("backend").join("coin_icons_cache");
    std::fs::create_dir_all(&cache).unwrap();
    std::fs::write(cache.join("btc.png"), b"\x89PNG-fake").unwrap();
    std::fs::write(cache.join("xyz.svg"), b"<svg/>").unwrap();
    root
}

async fn call(
    root: &Path,
    method: &str,
    path: &str,
    headers: &[(&str, &str)],
) -> (StatusCode, axum::http::HeaderMap, Vec<u8>) {
    let mut req = Request::builder().method(method).uri(path);
    for (k, v) in headers {
        req = req.header(*k, *v);
    }
    let resp = app(state(root))
        .oneshot(req.body(Body::empty()).unwrap())
        .await
        .unwrap();
    let (parts, body) = resp.into_parts();
    let bytes = body.collect().await.unwrap().to_bytes().to_vec();
    (parts.status, parts.headers, bytes)
}

#[tokio::test]
async fn cached_png_is_served_with_file_response_headers() {
    let root = seeded_root();
    let (status, h, body) = call(root.path(), "GET", "/api/coin-icons/BTC", &[]).await;
    assert_eq!(status, 200);
    assert_eq!(body, b"\x89PNG-fake");
    assert_eq!(h["content-type"], "image/png");
    assert_eq!(h["cache-control"], "public, max-age=86400");
    assert_eq!(h["accept-ranges"], "bytes");
    assert_eq!(h["content-length"], "9");
    assert!(h.contains_key("etag") && h.contains_key("last-modified"));
    assert_eq!(h["x-content-type-options"], "nosniff");
}

#[tokio::test]
async fn cached_svg_is_served_and_trailing_newline_symbol_maps_to_same_file() {
    let root = seeded_root();
    let (status, h, body) = call(root.path(), "GET", "/api/coin-icons/XYZ%0A", &[]).await;
    assert_eq!(status, 200);
    assert_eq!(body, b"<svg/>");
    assert_eq!(h["content-type"], "image/svg+xml");
}

#[tokio::test]
async fn range_request_gets_partial_content() {
    let root = seeded_root();
    let (status, h, body) = call(
        root.path(),
        "GET",
        "/api/coin-icons/btc",
        &[("range", "bytes=1-3")],
    )
    .await;
    assert_eq!(status, 206);
    assert_eq!(body, b"PNG");
    assert_eq!(h["content-range"], "bytes 1-3/9");
}

#[tokio::test]
async fn invalid_symbols_are_400_and_never_create_files() {
    let root = seeded_root();
    let before = std::fs::read_dir(root.path().join("backend/coin_icons_cache"))
        .unwrap()
        .count();
    for bad in [
        "..", "b..c", "%20ab", "ab%20", "%C3%A9", "%FF", "a%00b", "%0A", "a%5Cb",
    ] {
        let (status, _, body) =
            call(root.path(), "GET", &format!("/api/coin-icons/{bad}"), &[]).await;
        assert_eq!(status, 400, "{bad}");
        assert_eq!(body, br#"{"detail":"Invalid symbol"}"#, "{bad}");
    }
    let after = std::fs::read_dir(root.path().join("backend/coin_icons_cache"))
        .unwrap()
        .count();
    assert_eq!(before, after);
    assert!(!root.path().join("backend/etc").exists());
}

#[tokio::test]
async fn encoded_slash_and_empty_symbol_are_route_misses() {
    let root = seeded_root();
    for p in [
        "/api/coin-icons/a%2Fb",
        "/api/coin-icons/a%2fb",
        "/api/coin-icons/",
    ] {
        let (status, _, body) = call(root.path(), "GET", p, &[]).await;
        assert_eq!(status, 404, "{p}");
        assert_eq!(body, br#"{"detail":"Not Found"}"#, "{p}");
    }
}

#[tokio::test]
async fn only_get_is_allowed() {
    let root = seeded_root();
    for m in ["HEAD", "POST", "PUT", "DELETE"] {
        let (status, _, _) = call(root.path(), m, "/api/coin-icons/BTC", &[]).await;
        assert_eq!(status, 405, "{m}");
    }
}

#[tokio::test]
async fn coin_icons_are_exempt_from_the_public_rate_limit() {
    let root = seeded_root();
    for _ in 0..130 {
        let (status, _, _) = call(root.path(), "GET", "/api/coin-icons/BTC", &[]).await;
        assert_eq!(status, 200);
    }
}
