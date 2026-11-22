//! Port of `app/middleware/public_rate_limit.py::PublicEndpointRateLimiter`.
//!
//! Per-client-IP sliding window (120 requests / 60 s) over the public path
//! prefixes below, applied as a layer over the whole router so every public
//! route, including already-ported version/brand/product-precision and the
//! market price reads that hit Coinbase on a cache miss, is bounded the same
//! way Python bounds them. Client IP comes from `routes::mfa::client_ip`
//! (mirror of `app.utils.client_ip`: `CF-Connecting-IP`, then the rightmost
//! non-loopback `X-Forwarded-For` hop, then the socket peer). Process-local,
//! like Python's module-level dict.
//!
//! Memory is bounded: entries idle for more than `STALE_SECONDS` are pruned
//! (Python's `prune_stale`, run by its cleanup job; here at most once per
//! `PRUNE_INTERVAL_SECONDS` from the request path). The clock is an explicit
//! argument so tests never sleep.

use std::collections::HashMap;
use std::net::SocketAddr;
use std::sync::{LazyLock, Mutex};
use std::time::{SystemTime, UNIX_EPOCH};

use axum::extract::{ConnectInfo, Request};
use axum::middleware::Next;
use axum::response::{IntoResponse, Response};

use crate::error::ApiError;

pub const MAX_REQUESTS: usize = 120;
pub const WINDOW_SECONDS: f64 = 60.0;
pub const STALE_SECONDS: f64 = 120.0;
const PRUNE_INTERVAL_SECONDS: f64 = 60.0;
const MESSAGE: &str = "Too many requests. Please slow down.";

const PUBLIC_PREFIXES: [&str; 10] = [
    "/api/ticker/",
    "/api/prices/",
    "/api/candles",
    "/api/coins",
    "/api/market/btc-usd-price",
    "/api/market/eth-usd-price",
    "/api/product-precision/",
    "/api/version",
    "/api/brand",
    "/api/telegram/webhook",
];
/// Served from disk cache; never limited.
const COIN_ICON_PREFIX: &str = "/api/coin-icons/";

/// True when `path` is subject to the limiter.
pub fn is_limited_path(path: &str) -> bool {
    !path.starts_with(COIN_ICON_PREFIX) && PUBLIC_PREFIXES.iter().any(|p| path.starts_with(p))
}

#[derive(Default)]
pub struct PublicRateLimiter {
    inner: Mutex<Inner>,
}

#[derive(Default)]
struct Inner {
    ip_timestamps: HashMap<String, Vec<f64>>,
    last_prune: f64,
}

impl PublicRateLimiter {
    /// Record a request from `ip` at `now` (unix seconds); false = over the
    /// limit (the request is then NOT recorded, like Python).
    pub fn allow(&self, ip: &str, now: f64) -> bool {
        let mut inner = self.inner.lock().expect("public rate limiter");
        if now - inner.last_prune >= PRUNE_INTERVAL_SECONDS {
            inner.last_prune = now;
            prune(&mut inner.ip_timestamps, now);
        }
        let cutoff = now - WINDOW_SECONDS;
        let ts = inner.ip_timestamps.entry(ip.to_string()).or_default();
        ts.retain(|t| *t > cutoff);
        if ts.len() >= MAX_REQUESTS {
            return false;
        }
        ts.push(now);
        true
    }

    /// Number of tracked IPs (tests / diagnostics).
    pub fn tracked_ips(&self) -> usize {
        self.inner
            .lock()
            .expect("public rate limiter")
            .ip_timestamps
            .len()
    }

    /// Drop stale entries now; returns how many were removed.
    pub fn prune_stale(&self, now: f64) -> usize {
        prune(
            &mut self
                .inner
                .lock()
                .expect("public rate limiter")
                .ip_timestamps,
            now,
        )
    }
}

fn prune(map: &mut HashMap<String, Vec<f64>>, now: f64) -> usize {
    let before = map.len();
    map.retain(|_, ts| {
        ts.iter()
            .cloned()
            .fold(None, |m: Option<f64>, t| Some(m.map_or(t, |m| m.max(t))))
            .is_some_and(|newest| now - newest <= STALE_SECONDS)
    });
    before - map.len()
}

static LIMITER: LazyLock<PublicRateLimiter> = LazyLock::new(PublicRateLimiter::default);

fn now_secs() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

/// The 429 Python's middleware answers with: `{"detail": ...}` plus
/// `Retry-After: 60`.
pub fn too_many_requests() -> Response {
    ApiError::rate_limited(MESSAGE, WINDOW_SECONDS as u64).into_response()
}

/// axum middleware (`from_fn`): limit public paths per client IP.
pub async fn layer(req: Request, next: Next) -> Response {
    if !is_limited_path(req.uri().path()) {
        return next.run(req).await;
    }
    let peer = req
        .extensions()
        .get::<ConnectInfo<SocketAddr>>()
        .map(|c| c.0);
    let ip = crate::routes::mfa::client_ip(req.headers(), peer);
    if !LIMITER.allow(&ip, now_secs()) {
        return too_many_requests();
    }
    next.run(req).await
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn allows_120_then_429_on_the_121st_within_the_window() {
        let l = PublicRateLimiter::default();
        for i in 0..MAX_REQUESTS {
            assert!(l.allow("1.1.1.1", 1000.0 + i as f64 * 0.1), "request {i}");
        }
        assert!(!l.allow("1.1.1.1", 1012.0));
        // A refused request is not recorded: still limited, no drift.
        assert!(!l.allow("1.1.1.1", 1012.5));
    }

    #[test]
    fn other_ips_are_independent() {
        let l = PublicRateLimiter::default();
        for _ in 0..MAX_REQUESTS {
            assert!(l.allow("1.1.1.1", 1000.0));
        }
        assert!(!l.allow("1.1.1.1", 1000.0));
        assert!(l.allow("2.2.2.2", 1000.0));
    }

    #[test]
    fn window_expiry_resets_the_count() {
        let l = PublicRateLimiter::default();
        for _ in 0..MAX_REQUESTS {
            assert!(l.allow("1.1.1.1", 1000.0));
        }
        assert!(!l.allow("1.1.1.1", 1059.9));
        // Strictly older than the 60 s window (t > cutoff) is forgotten.
        assert!(l.allow("1.1.1.1", 1060.0));
    }

    #[test]
    fn path_matching_mirrors_python_prefixes_and_exclusion() {
        for p in [
            "/api/ticker/BTC-USD",
            "/api/prices/batch",
            "/api/candles",
            "/api/coins",
            "/api/coinsX",
            "/api/market/btc-usd-price",
            "/api/market/eth-usd-price",
            "/api/product-precision/BTC-USD",
            "/api/version",
            "/api/brand",
            "/api/brand/images/logo.png",
            "/api/telegram/webhook",
        ] {
            assert!(is_limited_path(p), "{p} must be limited");
        }
        for p in [
            "/api/coin-icons/BTC",
            "/api/ticker",
            "/api/market/other",
            "/api/accounts",
            "/api/health",
            "/",
        ] {
            assert!(!is_limited_path(p), "{p} must not be limited");
        }
    }

    #[test]
    fn stale_entries_are_pruned_and_memory_is_bounded() {
        let l = PublicRateLimiter::default();
        for i in 0..50 {
            assert!(l.allow(&format!("10.0.0.{i}"), 1000.0));
        }
        assert_eq!(l.tracked_ips(), 50);
        // Not stale yet (<=120 s idle).
        assert_eq!(l.prune_stale(1120.0), 0);
        assert_eq!(l.prune_stale(1120.1), 50);
        assert_eq!(l.tracked_ips(), 0);
        // Opportunistic prune on the request path, no cleanup job needed.
        for i in 0..50 {
            l.allow(&format!("10.1.0.{i}"), 2000.0);
        }
        assert!(l.allow("9.9.9.9", 2200.0));
        assert_eq!(l.tracked_ips(), 1);
    }

    #[test]
    fn too_many_requests_matches_python_body_and_retry_after() {
        let r = too_many_requests();
        assert_eq!(r.status(), axum::http::StatusCode::TOO_MANY_REQUESTS);
        assert_eq!(r.headers()["retry-after"], "60");
    }

    #[tokio::test]
    async fn layer_limits_public_paths_per_forwarded_ip_only() {
        use axum::Router;
        use axum::body::Body;
        use axum::http::Request;
        use axum::routing::get;
        use tower::ServiceExt;

        let app = Router::new()
            .route("/api/version", get(|| async { "ok" }))
            .route("/api/accounts", get(|| async { "ok" }))
            .layer(axum::middleware::from_fn(layer));
        let call = |path: &'static str, ip: &'static str| {
            let app = app.clone();
            async move {
                app.oneshot(
                    Request::get(path)
                        .header("cf-connecting-ip", ip)
                        .body(Body::empty())
                        .unwrap(),
                )
                .await
                .unwrap()
            }
        };
        for _ in 0..MAX_REQUESTS {
            assert_eq!(call("/api/version", "203.0.113.50").await.status(), 200);
        }
        let blocked = call("/api/version", "203.0.113.50").await;
        assert_eq!(blocked.status(), 429);
        assert_eq!(blocked.headers()["retry-after"], "60");
        let body = axum::body::to_bytes(blocked.into_body(), 1024)
            .await
            .unwrap();
        assert_eq!(
            &body[..],
            br#"{"detail":"Too many requests. Please slow down."}"#
        );
        // Same IP, non-public path: never limited. Other IP: independent.
        assert_eq!(call("/api/accounts", "203.0.113.50").await.status(), 200);
        assert_eq!(call("/api/version", "203.0.113.51").await.status(), 200);
    }
}
