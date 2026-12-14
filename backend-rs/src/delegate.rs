//! Delegate-to-Python helper: for accounts (or whole legs) Rust cannot serve,
//! forward the exact request to the Python backend and return its response
//! verbatim. Nginx routes per route, never per account, so a Rust route that
//! refuses DEX/non-Coinbase accounts would regress them the moment the route
//! flips: instead those requests are proxied to Python, which serves them
//! today. Python honors nothing new.
//!
//! Contract:
//! - The caller passes the request method, the raw path plus query string,
//!   the incoming headers, and the already-collected body bytes. Bodies pass
//!   through untouched (never parsed as JSON), so binary and streaming
//!   payloads survive.
//! - Forwarded request headers are an allowlist: `authorization`, `cookie`,
//!   `content-type`, `accept`, `x-forwarded-for`, `cf-connecting-ip`. A
//!   loop-guard header is added outgoing; a request already carrying it is
//!   refused outright (a delegated route must never re-delegate).
//! - The response returns Python's status and body verbatim. Response headers
//!   pass through except hop-by-hop framing (`connection`, `transfer-encoding`
//!   and friends), which the local stack owns.
//! - Upstream base URL comes from `ZENITH_PY_UPSTREAM` (default
//!   `http://127.0.0.1:8100`); per-request timeout from
//!   `ZENITH_PY_UPSTREAM_TIMEOUT_SECS` (default 60: the frontend gives up
//!   after 45 s, so a stricter limit would 502 a response Python is still
//!   about to deliver). Transport and timeout failures are 502, never a
//!   silent fallback.

use std::sync::LazyLock;
use std::time::Duration;

use axum::body::Bytes;
use axum::http::{HeaderMap, HeaderValue, Method, StatusCode};
use axum::response::Response;

use crate::error::{ApiError, ApiResult};

/// Outgoing (and refused inbound) loop-guard header: proves a request did
/// not arrive here from ourselves.
pub const LOOP_GUARD_HEADER: &str = "x-zenith-delegated";
const LOOP_GUARD_VALUE: &str = "1";
const DEFAULT_UPSTREAM: &str = "http://127.0.0.1:8100";
const DEFAULT_TIMEOUT_SECS: u64 = 60;

/// Request headers forwarded to Python (plus the loop guard, set by us).
const FORWARD_HEADERS: [&str; 6] = [
    "authorization",
    "cookie",
    "content-type",
    "accept",
    "x-forwarded-for",
    "cf-connecting-ip",
];

/// Response headers owned by the local HTTP stack, never proxied back.
const HOP_HEADERS: [&str; 7] = [
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
];

fn upstream_base() -> String {
    std::env::var("ZENITH_PY_UPSTREAM").unwrap_or_else(|_| DEFAULT_UPSTREAM.to_string())
}

fn upstream_timeout() -> Duration {
    timeout_from(
        std::env::var("ZENITH_PY_UPSTREAM_TIMEOUT_SECS")
            .ok()
            .as_deref(),
    )
}

/// Resolve the per-request timeout from the raw override value. Unset or
/// unparsable values fall back to the default. Pure so tests need not mutate
/// the process environment.
fn timeout_from(raw: Option<&str>) -> Duration {
    raw.and_then(|s| s.parse::<u64>().ok())
        .map(Duration::from_secs)
        .unwrap_or(Duration::from_secs(DEFAULT_TIMEOUT_SECS))
}

static CLIENT: LazyLock<Result<reqwest::Client, String>> = LazyLock::new(|| {
    reqwest::Client::builder()
        // No client-level timeout: each delegation applies the (possibly
        // test-overridden) per-request timeout instead.
        .redirect(reqwest::redirect::Policy::none())
        .build()
        .map_err(|e| e.to_string())
});

/// Forward one request to the Python backend and return its response
/// verbatim. Fails closed: looped requests, unreachable upstreams and
/// timeouts are errors, never an empty success.
pub async fn delegate_to_python(
    method: &Method,
    path_and_query: &str,
    headers: &HeaderMap,
    body: Bytes,
) -> ApiResult<Response> {
    if headers.contains_key(LOOP_GUARD_HEADER) {
        return Err(ApiError::internal(
            "refusing to re-delegate a request that already carries the loop-guard header",
        ));
    }
    let url = format!(
        "{}{}",
        upstream_base().trim_end_matches('/'),
        path_and_query
    );
    let client = CLIENT.as_ref().map_err(|e| ApiError::internal(e.clone()))?;
    let mut out = client.request(method.clone(), url);
    for name in FORWARD_HEADERS {
        if let Some(value) = headers.get(name) {
            out = out.header(name, value.clone());
        }
    }
    out = out.header(
        LOOP_GUARD_HEADER,
        HeaderValue::from_static(LOOP_GUARD_VALUE),
    );
    let resp = out
        .body(body.to_vec())
        .timeout(upstream_timeout())
        .send()
        .await
        .map_err(|e| {
            ApiError::new(
                StatusCode::BAD_GATEWAY,
                format!("python backend unreachable: {e}"),
            )
        })?;
    let status = resp.status();
    let mut builder = Response::builder().status(status);
    for (name, value) in resp.headers().iter() {
        if HOP_HEADERS
            .iter()
            .any(|h| name.as_str().eq_ignore_ascii_case(h))
        {
            continue;
        }
        builder = builder.header(name, value.clone());
    }
    let bytes = resp.bytes().await.map_err(|e| {
        ApiError::new(
            StatusCode::BAD_GATEWAY,
            format!("python backend body unreadable: {e}"),
        )
    })?;
    builder
        .body(axum::body::Body::from(bytes))
        .map_err(|e| ApiError::internal(e.to_string()))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn unset_override_uses_the_default_timeout() {
        assert_eq!(timeout_from(None), Duration::from_secs(60));
        assert_eq!(
            timeout_from(None),
            Duration::from_secs(DEFAULT_TIMEOUT_SECS)
        );
    }

    #[test]
    fn override_replaces_the_default_timeout() {
        assert_eq!(timeout_from(Some("5")), Duration::from_secs(5));
    }

    #[test]
    fn unparsable_override_falls_back_to_the_default_timeout() {
        assert_eq!(timeout_from(Some("soon")), Duration::from_secs(60));
        assert_eq!(timeout_from(Some("")), Duration::from_secs(60));
        assert_eq!(timeout_from(Some("-3")), Duration::from_secs(60));
    }
}
