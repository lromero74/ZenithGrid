//! Tests for the delegate-to-Python helper against a live loopback stub.
//!
//! The stub records what it received (method, raw path+query, allow-listed
//! headers, body, the loop-guard header) and answers from per-test
//! programming. Each test owns a global env lock because
//! `ZENITH_PY_UPSTREAM*` are process-global.

use std::collections::HashMap;
use std::convert::Infallible;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use axum::Router;
use axum::body::Bytes;
use axum::extract::State;
use axum::http::{HeaderMap, Method, StatusCode};
use axum::response::{IntoResponse, Response};
use axum::routing::any;

#[derive(Clone, Default)]
struct Stub {
    seen: Arc<Mutex<Vec<Seen>>>,
    delay_secs: u64,
    status: u16,
}

#[derive(Debug)]
struct Seen {
    method: String,
    uri: String,
    headers: HashMap<String, String>,
    body: Vec<u8>,
}

async fn stub_handler(
    State(stub): State<Stub>,
    method: Method,
    uri: axum::http::Uri,
    headers: HeaderMap,
    body: Bytes,
) -> Result<Response, Infallible> {
    if stub.delay_secs > 0 {
        tokio::time::sleep(Duration::from_secs(stub.delay_secs)).await;
    }
    let mut kept = HashMap::new();
    for k in [
        "authorization",
        "cookie",
        "content-type",
        "accept",
        "x-forwarded-for",
        "cf-connecting-ip",
        "x-zenith-delegated",
        "x-should-not-forward",
    ] {
        if let Some(v) = headers.get(k) {
            kept.insert(k.to_string(), v.to_str().unwrap_or("?").to_string());
        }
    }
    stub.seen.lock().unwrap().push(Seen {
        method: method.to_string(),
        uri: uri.to_string(),
        headers: kept,
        body: body.to_vec(),
    });
    let status = StatusCode::from_u16(stub.status).unwrap_or(StatusCode::OK);
    let mut resp = Response::builder().status(status);
    resp = resp.header("content-type", "application/x-echo");
    resp = resp.header("x-stub-marker", "yes");
    Ok(resp.body(axum::body::Body::from(body)).unwrap())
}

fn stub_app(stub: Stub) -> Router {
    Router::new()
        .route("/echo", any(stub_handler))
        .with_state(stub)
}

struct LiveStub {
    port: u16,
    seen: Arc<Mutex<Vec<Seen>>>,
}

async fn start_stub(delay_secs: u64, status: u16) -> LiveStub {
    let seen = Arc::new(Mutex::new(Vec::new()));
    let stub = Stub {
        seen: seen.clone(),
        delay_secs,
        status,
    };
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let port = listener.local_addr().unwrap().port();
    tokio::spawn(async move {
        axum::serve(listener, stub_app(stub)).await.unwrap();
    });
    // Wait until the stub accepts (its own readiness, not the unit under test).
    for _ in 0..100 {
        if tokio::net::TcpStream::connect(("127.0.0.1", port))
            .await
            .is_ok()
        {
            break;
        }
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
    LiveStub { port, seen }
}

static ENV_LOCK: tokio::sync::Mutex<()> = tokio::sync::Mutex::const_new(());
static CRYPTO_ONCE: std::sync::Once = std::sync::Once::new();

async fn lock_env(base: &str, timeout_secs: Option<&str>) -> tokio::sync::MutexGuard<'static, ()> {
    let guard = ENV_LOCK.lock().await;
    // reqwest is built with rustls-no-provider (like the binary): install
    // the ring provider once per test process, as main.rs does.
    CRYPTO_ONCE.call_once(|| {
        let _ = rustls::crypto::ring::default_provider().install_default();
    });
    unsafe {
        std::env::set_var("ZENITH_PY_UPSTREAM", base);
        match timeout_secs {
            Some(t) => std::env::set_var("ZENITH_PY_UPSTREAM_TIMEOUT_SECS", t),
            None => std::env::remove_var("ZENITH_PY_UPSTREAM_TIMEOUT_SECS"),
        }
    }
    guard
}

async fn call(
    method: &str,
    path: &str,
    headers: &[(&str, &str)],
    body: &[u8],
) -> (StatusCode, HeaderMap, Vec<u8>) {
    let mut req = axum::http::Request::builder()
        .method(method)
        .uri(format!("http://test{path}"));
    for (k, v) in headers {
        req = req.header(*k, *v);
    }
    let req = req.body(Bytes::copy_from_slice(body)).unwrap();
    let (parts, _) = req.into_parts();
    // Exercise the helper exactly as a route handler would.
    let path_query = parts
        .uri
        .path_and_query()
        .map(|pq| pq.as_str().to_string())
        .unwrap_or_default();
    let resp = zenith::delegate::delegate_to_python(
        &parts.method,
        &path_query,
        &parts.headers,
        Bytes::copy_from_slice(body),
    )
    .await;
    match resp {
        Ok(r) => {
            let (p, b) = r.into_parts();
            let bytes = axum::body::to_bytes(b, usize::MAX).await.unwrap().to_vec();
            (p.status, p.headers, bytes)
        }
        Err(e) => {
            // ApiError -> response, mirroring how a route handler surfaces it.
            let r = e.into_response();
            let (p, b) = r.into_parts();
            let bytes = axum::body::to_bytes(b, usize::MAX).await.unwrap().to_vec();
            (p.status, p.headers, bytes)
        }
    }
}

#[tokio::test]
async fn verbatim_round_trip() {
    let stub = start_stub(0, 201).await;
    let _guard = lock_env(&format!("http://127.0.0.1:{}", stub.port), None).await;
    let (status, headers, body) = call(
        "POST",
        "/echo?flag=1&flag=2",
        &[
            ("authorization", "Bearer tok"),
            ("cookie", "a=b"),
            ("content-type", "application/json"),
            ("x-forwarded-for", "9.9.9.9"),
            ("cf-connecting-ip", "8.8.8.8"),
            ("x-should-not-forward", "nope"),
        ],
        br#"{"hello":"world"}"#,
    )
    .await;
    assert_eq!(status, StatusCode::from_u16(201).unwrap());
    assert_eq!(body, br#"{"hello":"world"}"#);
    // Python's headers pass through verbatim.
    assert_eq!(headers["content-type"], "application/x-echo");
    assert_eq!(headers["x-stub-marker"], "yes");
    // The stub saw the exact method/path/query/body, the allow-listed
    // headers plus the loop guard — but not the unlisted header.
    let seen = stub.seen.lock().unwrap();
    assert_eq!(seen.len(), 1, "one upstream hit, got {seen:?}");
    let s = &seen[0];
    assert_eq!(s.method, "POST");
    assert_eq!(s.uri, "/echo?flag=1&flag=2");
    assert_eq!(s.body, br#"{"hello":"world"}"#);
    assert_eq!(
        s.headers.get("authorization").map(String::as_str),
        Some("Bearer tok")
    );
    assert_eq!(s.headers.get("cookie").map(String::as_str), Some("a=b"));
    assert_eq!(
        s.headers.get("x-forwarded-for").map(String::as_str),
        Some("9.9.9.9")
    );
    assert_eq!(
        s.headers.get("cf-connecting-ip").map(String::as_str),
        Some("8.8.8.8")
    );
    assert_eq!(
        s.headers.get("x-zenith-delegated").map(String::as_str),
        Some("1")
    );
    assert!(
        !s.headers.contains_key("x-should-not-forward"),
        "{:?}",
        s.headers
    );
}

#[tokio::test]
async fn loop_guard_refuses_without_touching_upstream() {
    let stub = start_stub(0, 200).await;
    let _guard = lock_env(&format!("http://127.0.0.1:{}", stub.port), None).await;
    let (status, _, _) = call("GET", "/echo", &[("x-zenith-delegated", "1")], b"").await;
    assert_eq!(status, StatusCode::INTERNAL_SERVER_ERROR);
    assert!(
        stub.seen.lock().unwrap().is_empty(),
        "must not call upstream"
    );
}

#[tokio::test]
async fn timeout_is_a_502_not_a_hang() {
    let stub = start_stub(30, 200).await;
    let _guard = lock_env(&format!("http://127.0.0.1:{}", stub.port), Some("1")).await;
    let start = std::time::Instant::now();
    let (status, _, _) = call("GET", "/echo", &[], b"").await;
    assert_eq!(status, StatusCode::BAD_GATEWAY);
    assert!(
        start.elapsed() < Duration::from_secs(10),
        "must fail fast on timeout"
    );
}

#[tokio::test]
async fn unreachable_upstream_is_a_502() {
    // A port nothing listens on (picked then released).
    let port = tokio::net::TcpListener::bind("127.0.0.1:0")
        .await
        .unwrap()
        .local_addr()
        .unwrap()
        .port();
    let _guard = lock_env(&format!("http://127.0.0.1:{port}"), Some("2")).await;
    let (status, _, _) = call("GET", "/echo", &[], b"").await;
    assert_eq!(status, StatusCode::BAD_GATEWAY);
}
