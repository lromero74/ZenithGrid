//! Route table. Every route here must also be listed in
//! parity/route_ledger.json as ported, with a differential scenario.

use axum::Router;
use axum::http::{HeaderName, HeaderValue};
use axum::middleware;

use crate::AppState;

pub mod account_portfolio;
pub mod accounts;
pub mod admin;
pub mod ai;
pub mod alert_rules;
pub mod analytics;
pub mod auth;
pub mod auth_ext;
pub mod automation;
pub mod blacklist;
pub mod bots;
pub mod chat;
pub mod coin_icons;
pub mod donations;
pub mod dust_sweep;
pub mod friends;
pub mod game_history;
pub mod invitations;
pub mod market_data;
pub mod mfa;
pub mod news;
pub(crate) mod news_static;
pub mod ops_meta;
pub mod order_history;
pub mod perps;
pub mod positions;
pub mod reports;
pub mod seasonality;
pub mod settings;
pub mod so_preview;
pub mod sources;
pub mod system;
pub mod telegram;
pub mod templates;
pub mod tournaments;
pub mod untradable;
pub mod users;

pub fn router() -> Router<AppState> {
    Router::new()
        .merge(system::router())
        .merge(ops_meta::router())
        .merge(accounts::router())
        .merge(account_portfolio::router())
        .merge(ai::router())
        .merge(admin::router())
        .merge(analytics::router())
        .merge(auth::router())
        .merge(auth_ext::router())
        .merge(alert_rules::router())
        .merge(automation::router())
        .merge(blacklist::router())
        .merge(chat::router())
        .merge(coin_icons::router())
        .merge(friends::router())
        .merge(bots::router())
        .merge(perps::router())
        .merge(positions::router())
        .merge(donations::router())
        .merge(game_history::router())
        .merge(invitations::router())
        .merge(market_data::router())
        .merge(mfa::router())
        .merge(news::router())
        .merge(order_history::router())
        .merge(reports::router())
        .merge(seasonality::router())
        .merge(settings::router())
        .merge(so_preview::router())
        .merge(sources::router())
        .merge(telegram::router())
        .merge(users::router())
        .merge(templates::router())
        .merge(tournaments::router())
        .merge(untradable::router())
        .fallback(unrouted)
        .method_not_allowed_fallback(method_not_allowed)
        // Inner (runs after routing): records server timings keyed by the
        // matched route template. Outer layers run before routing and only
        // ever see the raw path.
        .route_layer(middleware::from_fn(server_timing))
        .layer(middleware::from_fn(security_headers))
        // main.py GZipMiddleware(minimum_size=1000): gzip bodies >= 1000 bytes
        // when the client accepts it.
        .layer(
            tower_http::compression::CompressionLayer::new()
                .gzip(true)
                .no_br()
                .no_deflate()
                .no_zstd()
                .compress_when(tower_http::compression::predicate::SizeAbove::new(999)),
        )
}

/// Header marking a request the Rust backend has no route for. The parity
/// ledger probes with it to learn which Python routes are ported; nginx never
/// forwards unported prefixes here in production.
pub const UNROUTED_HEADER: &str = "x-zenith-unrouted";

fn unrouted_response(status: axum::http::StatusCode, detail: &str) -> axum::response::Response {
    use axum::response::IntoResponse;
    let mut resp = (status, axum::Json(serde_json::json!({ "detail": detail }))).into_response();
    resp.headers_mut().insert(
        HeaderName::from_static(UNROUTED_HEADER),
        HeaderValue::from_static("1"),
    );
    resp
}

/// Starlette's 404 for an unknown path.
pub(crate) async fn unrouted() -> axum::response::Response {
    unrouted_response(axum::http::StatusCode::NOT_FOUND, "Not Found")
}

/// Starlette's 405 for a known path with an unsupported method.
pub(crate) async fn method_not_allowed() -> axum::response::Response {
    unrouted_response(
        axum::http::StatusCode::METHOD_NOT_ALLOWED,
        "Method Not Allowed",
    )
}

const SECURITY_HEADERS: [(&str, &str); 3] = [
    ("x-content-type-options", "nosniff"),
    ("x-frame-options", "DENY"),
    ("referrer-policy", "strict-origin-when-cross-origin"),
];

/// main.py SecurityHeadersMiddleware + ServerTimingMiddleware response
/// headers. Outer layer: headers for every response, plus the one ring
/// recording the inner route_layer cannot make — fallback 404/405s, which
/// never reach it in axum 0.8. Those carry [`UNROUTED_HEADER`] and are keyed
/// under Python's constant "/unmatched" bucket with the real duration, so
/// scans stay visible without growing the key set.
async fn security_headers(
    req: axum::extract::Request,
    next: middleware::Next,
) -> axum::response::Response {
    let started = std::time::Instant::now();
    let method = req.method().clone();
    let mut resp = next.run(req).await;
    let headers = resp.headers_mut();
    for (k, v) in SECURITY_HEADERS {
        headers.insert(HeaderName::from_static(k), HeaderValue::from_static(v));
    }
    // Lets deploy verification (and humans) see which backend answered.
    headers.insert(
        HeaderName::from_static("x-zenith-backend"),
        HeaderValue::from_static("rust"),
    );
    let dur = started.elapsed().as_secs_f64() * 1000.0;
    if let Ok(v) = HeaderValue::from_str(&format!("app;dur={dur:.1}")) {
        headers.insert(HeaderName::from_static("server-timing"), v);
    }
    if headers
        .get(HeaderName::from_static(UNROUTED_HEADER))
        .is_some_and(|v| v == "1")
    {
        crate::performance::shared().record_server(method.as_str(), "/unmatched", dur);
    }
    resp
}

/// Feeds performance_metrics.py's server timing rings. Inner route_layer:
/// runs after routing, so the matched route TEMPLATE is visible via
/// MatchedPath — exactly Python's `request.scope["route"].path` keying.
/// Unmatched requests share one constant "/unmatched" bucket (Python's
/// "/unmatched"), so scans of distinct paths cannot grow the key set.
/// Keys are process-local on both sides (parity asserts shape, never keys).
async fn server_timing(
    req: axum::extract::Request,
    next: middleware::Next,
) -> axum::response::Response {
    use axum::extract::MatchedPath;

    let started = std::time::Instant::now();
    let method = req.method().clone();
    let template = req
        .extensions()
        .get::<MatchedPath>()
        .map(|matched| matched.as_str().to_string())
        .unwrap_or_else(|| "/unmatched".to_string());
    let resp = next.run(req).await;
    let dur = started.elapsed().as_secs_f64() * 1000.0;
    crate::performance::shared().record_server(method.as_str(), &template, dur);
    resp
}

#[cfg(test)]
mod tests {
    use axum::body::Body;
    use axum::http::Request;
    use tower::ServiceExt;

    use super::*;

    /// B1 (C-042): server timing rings must be keyed by the matched route
    /// TEMPLATE (like Python's `route.path`), never by the raw URL, so
    /// scans of distinct ids/paths cannot grow the key set without bound.
    /// Unmatched requests land in one constant "/unmatched" bucket.
    #[tokio::test]
    async fn server_timing_keys_use_route_template() {
        crate::performance::shared().clear();
        let app = Router::new()
            .route(
                "/__b1_positions/{id}",
                axum::routing::get(|| async { "ok" }),
            )
            .fallback(unrouted)
            .route_layer(middleware::from_fn(server_timing))
            .layer(middleware::from_fn(security_headers));
        for id in ["123", "456"] {
            let resp = app
                .clone()
                .oneshot(
                    Request::get(format!("/__b1_positions/{id}"))
                        .body(Body::empty())
                        .unwrap(),
                )
                .await
                .unwrap();
            assert_eq!(resp.status(), axum::http::StatusCode::OK);
        }
        // A scan of distinct ids is one template key, never raw-id keys.
        let server = crate::performance::shared().snapshot()["server"]
            .as_object()
            .unwrap()
            .clone();
        assert_eq!(server["GET /__b1_positions/{id}"]["count"], 2);
        assert!(server.keys().all(|k| !k.contains("/__b1_positions/123")));
        assert!(server.keys().all(|k| !k.contains("/__b1_positions/456")));

        // 10,000 distinct unmatched paths (one 8 KB) collapse to one bucket
        // and can never create a long key.
        let garbage_token = "zzb1garbage";
        for i in 0..10_000 {
            let path = if i == 0 {
                format!("/__b1_nope_{}/{garbage_token}", "y".repeat(8192))
            } else {
                format!("/__b1_nope_{i}/{garbage_token}")
            };
            let resp = app
                .clone()
                .oneshot(Request::get(path).body(Body::empty()).unwrap())
                .await
                .unwrap();
            assert_eq!(resp.status(), axum::http::StatusCode::NOT_FOUND);
        }
        let server = crate::performance::shared().snapshot()["server"]
            .as_object()
            .unwrap()
            .clone();
        assert!(
            server.keys().all(|k| !k.contains(garbage_token)),
            "raw unmatched path became a ring key"
        );
        assert!(server.keys().all(|k| k.len() < 256), "overlong ring key");
        // Exactly two keys total for this test: the matched template and
        // the single "/unmatched" bucket holding all 10,000 scans.
        let b1_keys: Vec<&String> = server.keys().filter(|k| k.contains("__b1_")).collect();
        assert_eq!(b1_keys.len(), 1, "b1 keys: {b1_keys:?}");
        // All 10,000 scans landed in the one bucket (ring saturates at 500
        // samples; the key count is what must stay bounded).
        assert_eq!(server["GET /unmatched"]["count"], 500);

        // C-044: a client-sent x-zenith-unrouted header must not steer the
        // bucket — bucketing reads only the response header our own
        // fallback handlers set. (The response header itself stays
        // client-visible: it is the load-bearing ledger probe mechanism,
        // asserted by tests/http.rs and parity/test_ledger.py.)
        let spoofed = app
            .clone()
            .oneshot(
                Request::get("/__b1_positions/789")
                    .header(UNROUTED_HEADER, "1")
                    .body(Body::empty())
                    .unwrap(),
            )
            .await
            .unwrap();
        assert_eq!(spoofed.status(), axum::http::StatusCode::OK);
        let server = crate::performance::shared().snapshot()["server"]
            .as_object()
            .unwrap()
            .clone();
        assert_eq!(server["GET /__b1_positions/{id}"]["count"], 3);
        let keys: std::collections::BTreeSet<&String> = server.keys().collect();
        assert_eq!(
            keys,
            std::collections::BTreeSet::from([
                &"GET /__b1_positions/{id}".to_string(),
                &"GET /unmatched".to_string(),
            ]),
            "spoofed header created or moved a key"
        );
    }
}
