//! Route table. Every route here must also be listed in
//! parity/route_ledger.json as ported, with a differential scenario.

use axum::Router;
use axum::http::{HeaderName, HeaderValue};
use axum::middleware;

use crate::AppState;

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
pub mod donations;
pub mod friends;
pub mod game_history;
pub mod invitations;
pub mod mfa;
pub mod news;
pub(crate) mod news_static;
pub mod order_history;
pub mod perps;
pub mod positions;
pub mod reports;
pub mod settings;
pub mod sources;
pub mod system;
pub mod telegram;
pub mod templates;
pub mod tournaments;
pub mod users;

pub fn router() -> Router<AppState> {
    Router::new()
        .merge(system::router())
        .merge(accounts::router())
        .merge(ai::router())
        .merge(admin::router())
        .merge(analytics::router())
        .merge(auth::router())
        .merge(auth_ext::router())
        .merge(alert_rules::router())
        .merge(automation::router())
        .merge(blacklist::router())
        .merge(chat::router())
        .merge(friends::router())
        .merge(bots::router())
        .merge(perps::router())
        .merge(positions::router())
        .merge(donations::router())
        .merge(game_history::router())
        .merge(invitations::router())
        .merge(mfa::router())
        .merge(news::router())
        .merge(order_history::router())
        .merge(reports::router())
        .merge(settings::router())
        .merge(sources::router())
        .merge(telegram::router())
        .merge(users::router())
        .merge(templates::router())
        .merge(tournaments::router())
        .fallback(unrouted)
        .method_not_allowed_fallback(method_not_allowed)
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
async fn unrouted() -> axum::response::Response {
    unrouted_response(axum::http::StatusCode::NOT_FOUND, "Not Found")
}

/// Starlette's 405 for a known path with an unsupported method.
async fn method_not_allowed() -> axum::response::Response {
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

/// main.py SecurityHeadersMiddleware + ServerTimingMiddleware. Also feeds
/// performance_metrics.py's server timing rings. Fidelity note: Python keys
/// samples by route TEMPLATE (`request.scope["route"].path`); an axum outer
/// middleware runs before routing, so only the raw path is visible here.
/// Keys are process-local on both sides (parity asserts shape, never keys).
async fn security_headers(
    req: axum::extract::Request,
    next: middleware::Next,
) -> axum::response::Response {
    let started = std::time::Instant::now();
    let method = req.method().clone();
    let path = req.uri().path().to_string();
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
    crate::performance::shared().record_server(method.as_str(), &path, dur);
    resp
}
