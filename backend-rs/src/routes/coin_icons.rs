//! Port of app/routers/coin_icons_router.py: `GET /api/coin-icons/{symbol}`.
//!
//! Proxies CoinCap icons and caches them on disk so the browser never hits
//! CoinCap directly (CORS). Mirroring notes (checked against the Python
//! source and Starlette 1.7's `FileResponse`):
//! - Same cache directory and file names as Python: `<repo>/backend/
//!   coin_icons_cache/<symbol lower>.png` (a real icon) or `.svg` (the cached
//!   letter fallback), so the two backends share one cache. Python's
//!   `re.match(r'^[a-zA-Z0-9]+$', symbol)` is replicated exactly, including
//!   `$` also matching before ONE trailing newline; the file name is the
//!   lower-cased, stripped symbol, so only `[a-z0-9]` ever reaches a path.
//! - A cache hit is a `FileResponse`: `image/png` / `image/svg+xml`,
//!   `Cache-Control: public, max-age=86400`, `Accept-Ranges`, `Content-Length`,
//!   `Last-Modified`, an md5 `ETag` of `"{st_mtime}-{st_size}"` (Python float
//!   repr), and Starlette's Range / If-Range handling (single range,
//!   merged multipart ranges, 416 and 400 plain-text errors). A fresh fetch or
//!   fallback is a plain `Response` without those stat headers.
//! - Miss: refuse to grow past 5000 cache entries (compact SVG, nothing
//!   written), else GET `https://assets.coincap.io/assets/icons/<sym>@2x.png`
//!   (10 s per phase, redirects not followed, like httpx). 200 caches the PNG;
//!   anything else (including a failed PNG write) caches the letter SVG; a
//!   failed SVG write is Python's unhandled 500.
//! - `%2F` in the symbol is a route miss (404) as in Starlette, which decodes
//!   the path before routing. HEAD is a 405 (Python registers GET only).
//! - Public rate limiting never applies here (`public_rate_limit.rs`).

use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};
use std::sync::LazyLock;
use std::time::Duration;

use axum::Router;
use axum::extract::State;
use axum::http::{HeaderMap, HeaderValue, StatusCode, Uri, header};
use axum::response::{IntoResponse, Response};
use axum::routing::{MethodFilter, on};
use md5::{Digest, Md5};

use crate::AppState;
use crate::error::{ApiError, ApiResult};
use crate::pyfmt::py_repr_float;

pub const MAX_CACHED_ICONS: usize = 5000;
const COINCAP_URL: &str = "https://assets.coincap.io/assets/icons";
const PREFIX: &str = "/api/coin-icons/";
const CACHE_CONTROL: &str = "public, max-age=86400";
const TIMEOUT: Duration = Duration::from_secs(10);
/// Starlette `FileResponse.max_ranges`.
const MAX_RANGES: usize = 100;

pub fn router() -> Router<AppState> {
    Router::new().route(
        "/api/coin-icons/{symbol}",
        // axum would answer HEAD with the GET handler; Python registers GET
        // only, so HEAD is its 405.
        on(MethodFilter::GET, get_coin_icon).head(super::method_not_allowed),
    )
}

/// Outbound fetch seam: production is reqwest, tests record canned replies.
#[allow(async_fn_in_trait)]
pub trait IconTransport: Send + Sync {
    async fn get(&self, url: &str) -> Result<(u16, Vec<u8>), String>;
}

pub struct ReqwestIconTransport;

/// Built on first use (a cache hit never needs it). httpx(timeout=10):
/// per-phase timeouts, redirects not followed. A build failure is a failed
/// fetch, i.e. the letter fallback.
static CLIENT: LazyLock<Result<reqwest::Client, String>> = LazyLock::new(|| {
    reqwest::Client::builder()
        .redirect(reqwest::redirect::Policy::none())
        .connect_timeout(TIMEOUT)
        .read_timeout(TIMEOUT)
        .user_agent("ZenithGrid/1.0")
        .build()
        .map_err(|e| e.to_string())
});

impl IconTransport for ReqwestIconTransport {
    async fn get(&self, url: &str) -> Result<(u16, Vec<u8>), String> {
        let client = CLIENT.as_ref().map_err(Clone::clone)?;
        let resp = client.get(url).send().await.map_err(|e| e.to_string())?;
        let status = resp.status().as_u16();
        let body = resp.bytes().await.map_err(|e| e.to_string())?;
        Ok((status, body.to_vec()))
    }
}

#[derive(Debug, PartialEq)]
pub enum Icon {
    /// Served from the disk cache (Starlette `FileResponse` semantics).
    Cached { path: PathBuf, media: &'static str },
    /// Plain `Response` built in memory (fresh fetch, fallback, cache full).
    Inline { media: &'static str, body: Vec<u8> },
}

/// `re.match(r'^[a-zA-Z0-9]+$', symbol)`: `$` also matches before one
/// trailing newline.
pub fn symbol_is_valid(symbol: &str) -> bool {
    let core = symbol.strip_suffix('\n').unwrap_or(symbol);
    !core.is_empty() && core.bytes().all(|b| b.is_ascii_alphanumeric())
}

/// The `{symbol}` path parameter as Starlette sees it: percent-decoded (lossy
/// UTF-8, like uvicorn). `None` means no route matches (empty segment, or a
/// decoded `/`), which is a 404.
fn symbol_from_path(path: &str) -> Option<String> {
    let rest = path.strip_prefix(PREFIX)?;
    let decoded = percent_decode_lossy(rest);
    if decoded.is_empty() || decoded.contains('/') {
        return None;
    }
    Some(decoded)
}

fn percent_decode_lossy(s: &str) -> String {
    let b = s.as_bytes();
    let mut out = Vec::with_capacity(b.len());
    let mut i = 0;
    while i < b.len() {
        if b[i] == b'%'
            && i + 2 < b.len()
            && let (Some(h), Some(l)) = (hex(b[i + 1]), hex(b[i + 2]))
        {
            out.push(h * 16 + l);
            i += 3;
            continue;
        }
        out.push(b[i]);
        i += 1;
    }
    String::from_utf8_lossy(&out).into_owned()
}

fn hex(c: u8) -> Option<u8> {
    (c as char).to_digit(16).map(|d| d as u8)
}

/// The letter-in-a-circle SVG Python caches for unknown symbols.
fn fallback_svg(letter: char) -> String {
    format!(
        "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"64\" height=\"64\" viewBox=\"0 0 64 64\">\n        <circle cx=\"32\" cy=\"32\" r=\"30\" fill=\"#3b82f6\" opacity=\"0.2\"/>\n        <text x=\"32\" y=\"40\" font-family=\"sans-serif\" font-size=\"24\" font-weight=\"bold\"\n              fill=\"#3b82f6\" text-anchor=\"middle\">{letter}</text>\n    </svg>"
    )
}

/// The compact variant served (never cached) once the cache is full.
fn limit_svg(letter: char) -> String {
    format!(
        "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"64\" height=\"64\" viewBox=\"0 0 64 64\"><circle cx=\"32\" cy=\"32\" r=\"30\" fill=\"#3b82f6\" opacity=\"0.2\"/><text x=\"32\" y=\"40\" font-family=\"sans-serif\" font-size=\"24\" font-weight=\"bold\" fill=\"#3b82f6\" text-anchor=\"middle\">{letter}</text></svg>"
    )
}

fn exists(path: &Path) -> ApiResult<bool> {
    match std::fs::metadata(path) {
        Ok(_) => Ok(true),
        Err(e)
            if matches!(
                e.kind(),
                std::io::ErrorKind::NotFound | std::io::ErrorKind::NotADirectory
            ) =>
        {
            Ok(false)
        }
        // e.g. ENAMETOOLONG: Python's Path.exists() raises, an unhandled 500.
        Err(e) => Err(ApiError::internal(e)),
    }
}

/// Entries in the cache directory; Python treats any OSError as 0.
fn cached_count(dir: &Path) -> usize {
    let count = || -> std::io::Result<usize> {
        let mut n = 0;
        for entry in std::fs::read_dir(dir)? {
            entry?;
            n += 1;
        }
        Ok(n)
    };
    count().unwrap_or(0)
}

/// Write `bytes` to `<dir>/<name>` via a temp file in the same directory so a
/// concurrent reader never sees a partial icon. `name` is built from a
/// validated `[a-z0-9]+` symbol only.
fn write_cache_file(dir: &Path, name: &str, bytes: &[u8]) -> std::io::Result<()> {
    debug_assert!(!name.contains('/') && !name.contains('\\') && !name.starts_with('.'));
    std::fs::create_dir_all(dir)?;
    let tmp = dir.join(format!(".{name}.{}.tmp", uuid::Uuid::new_v4().simple()));
    let result = std::fs::write(&tmp, bytes).and_then(|()| std::fs::rename(&tmp, dir.join(name)));
    if result.is_err() {
        let _ = std::fs::remove_file(&tmp);
    }
    result
}

/// The router body, minus HTTP: validate, check the cache, enforce the size
/// guard, fetch through `transport`, fall back to the cached letter SVG.
pub async fn resolve_icon<T: IconTransport>(
    cache_dir: &Path,
    symbol: &str,
    transport: &T,
    max_cached: usize,
) -> ApiResult<Icon> {
    if !symbol_is_valid(symbol) {
        return Err(ApiError::bad_request("Invalid symbol"));
    }
    let lower = symbol.to_ascii_lowercase();
    let lower = lower.trim();
    let png_name = format!("{lower}.png");
    let svg_name = format!("{lower}.svg");

    let png = cache_dir.join(&png_name);
    if exists(&png)? {
        return Ok(Icon::Cached {
            path: png,
            media: "image/png",
        });
    }
    let svg = cache_dir.join(&svg_name);
    if exists(&svg)? {
        return Ok(Icon::Cached {
            path: svg,
            media: "image/svg+xml",
        });
    }

    let letter = symbol
        .chars()
        .next()
        .map_or('?', |c| c.to_ascii_uppercase());
    if cached_count(cache_dir) >= max_cached {
        return Ok(Icon::Inline {
            media: "image/svg+xml",
            body: limit_svg(letter).into_bytes(),
        });
    }

    let url = format!("{COINCAP_URL}/{lower}@2x.png");
    if let Ok((200, body)) = transport.get(&url).await {
        match write_cache_file(cache_dir, &png_name, &body) {
            Ok(()) => {
                return Ok(Icon::Inline {
                    media: "image/png",
                    body,
                });
            }
            // Python's write sits inside the try: a failed write falls through
            // to the letter fallback.
            Err(e) => tracing::debug!("coin icon {lower}: cache write failed: {e}"),
        }
    }

    let fallback = fallback_svg(letter).into_bytes();
    write_cache_file(cache_dir, &svg_name, &fallback).map_err(ApiError::internal)?;
    Ok(Icon::Inline {
        media: "image/svg+xml",
        body: fallback,
    })
}

// ---- Starlette FileResponse ------------------------------------------------

#[derive(Debug, Clone, Copy)]
pub struct FileStat {
    pub size: u64,
    pub mtime_secs: i64,
    pub mtime_nsec: u32,
}

impl FileStat {
    /// CPython's `st_mtime`: `sec + 1e-9 * nsec` in double arithmetic.
    fn mtime_f64(&self) -> f64 {
        self.mtime_secs as f64 + 1e-9 * f64::from(self.mtime_nsec)
    }

    /// `'"' + md5(f"{st_mtime}-{st_size}") + '"'`.
    fn etag(&self) -> String {
        let base = format!("{}-{}", py_repr_float(self.mtime_f64()), self.size);
        format!("\"{:x}\"", Md5::digest(base.as_bytes()))
    }

    /// `email.utils.formatdate(st_mtime, usegmt=True)`; the float goes through
    /// `datetime.fromtimestamp`, which rounds to the microsecond (half-even)
    /// and can carry into the next second.
    fn last_modified(&self) -> String {
        let t = self.mtime_f64();
        let mut whole = t.trunc();
        let us = ((t - whole) * 1e6).round_ties_even();
        if us >= 1e6 {
            whole += 1.0;
        }
        chrono::DateTime::from_timestamp(whole as i64, 0)
            .unwrap_or_default()
            .format("%a, %d %b %Y %H:%M:%S GMT")
            .to_string()
    }
}

#[derive(Debug, PartialEq)]
pub enum RangeError {
    Malformed(&'static str),
    NotSatisfiable(u64),
}

/// Python `int(str)` for ASCII input: optional sign, digits with single
/// underscores between them, surrounding whitespace ignored. Out-of-range
/// values saturate (Python ints are unbounded; only comparisons follow).
fn py_int(s: &str) -> Option<i128> {
    let t = s.trim();
    let (neg, rest) = match t.strip_prefix('-') {
        Some(r) => (true, r),
        None => (false, t.strip_prefix('+').unwrap_or(t)),
    };
    let valid = !rest.is_empty()
        && !rest.starts_with('_')
        && !rest.ends_with('_')
        && !rest.contains("__")
        && rest.bytes().all(|b| b.is_ascii_digit() || b == b'_');
    if !valid {
        return None;
    }
    let digits: String = rest.chars().filter(|c| *c != '_').collect();
    let v = digits.parse::<i128>().unwrap_or(i128::MAX);
    Some(if neg { -v } else { v })
}

/// Starlette `FileResponse._parse_ranges`.
fn parse_ranges(range: &str, size: i128) -> Vec<(i128, i128)> {
    let mut out = Vec::new();
    for part in range.split(',') {
        let part = part.trim();
        if part.is_empty() || part == "-" {
            continue;
        }
        let Some((start_s, end_s)) = part.split_once('-') else {
            continue;
        };
        let (start_s, end_s) = (start_s.trim(), end_s.trim());
        let start = if start_s.is_empty() {
            match py_int(end_s) {
                Some(n) => (size - n).max(0),
                None => continue,
            }
        } else {
            match py_int(start_s) {
                Some(n) => n,
                None => continue,
            }
        };
        let end = if !start_s.is_empty() && !end_s.is_empty() {
            match py_int(end_s) {
                Some(e) if e < size => e + 1,
                Some(_) => size,
                None => continue,
            }
        } else {
            size
        };
        out.push((start, end));
    }
    out
}

/// Starlette `FileResponse._parse_range_header`. `Ok(vec![])` means "ignore
/// the header and send the whole file" (too many ranges).
fn parse_range_header(header: &str, size: u64) -> Result<Vec<(u64, u64)>, RangeError> {
    let Some((units, range)) = header.split_once('=') else {
        return Err(RangeError::Malformed("Malformed range header."));
    };
    if units.trim().to_lowercase() != "bytes" {
        return Err(RangeError::Malformed("Only support bytes range"));
    }
    if range.matches(',').count() + 1 > MAX_RANGES {
        return Ok(vec![]);
    }
    let size_i = i128::from(size);
    let mut ranges = parse_ranges(range, size_i);
    if ranges.is_empty() {
        return Err(RangeError::Malformed(
            "Range header: range must be requested",
        ));
    }
    if ranges.iter().any(|&(s, _)| !(0 <= s && s < size_i)) {
        return Err(RangeError::NotSatisfiable(size));
    }
    if ranges.iter().any(|&(s, e)| s >= e) {
        return Err(RangeError::Malformed(
            "Range header: start must be less than end",
        ));
    }
    if ranges.len() > 1 {
        ranges.sort();
        let mut merged = vec![ranges[0]];
        for &(s, e) in &ranges[1..] {
            let last = merged.last_mut().expect("non-empty");
            if s <= last.1 {
                last.1 = last.1.max(e);
            } else {
                merged.push((s, e));
            }
        }
        ranges = merged;
    }
    Ok(ranges
        .into_iter()
        .map(|(s, e)| (s as u64, e as u64))
        .collect())
}

fn plain_text(
    status: StatusCode,
    body: &'static str,
    extra: Option<(&'static str, String)>,
) -> Response {
    let mut resp = (status, body).into_response();
    let h = resp.headers_mut();
    h.insert(
        header::CONTENT_TYPE,
        HeaderValue::from_static("text/plain; charset=utf-8"),
    );
    h.insert(header::CONTENT_LENGTH, HeaderValue::from(body.len()));
    if let Some((k, v)) = extra {
        h.insert(k, HeaderValue::from_str(&v).expect("ascii header"));
    }
    resp
}

/// Build the `FileResponse` for `body` (the file's bytes) with the Starlette
/// 1.7 header set and Range handling. `boundary` is only used for a
/// multi-range reply (Starlette draws a random 26-hex token).
pub fn file_response(
    media: &'static str,
    body: Vec<u8>,
    stat: &FileStat,
    range: Option<&str>,
    if_range: Option<&str>,
    boundary: &str,
) -> Response {
    let etag = stat.etag();
    let last_modified = stat.last_modified();
    let build =
        |status: StatusCode, content_type: &str, extra: Option<String>, payload: Vec<u8>| {
            let mut resp = (status, payload.clone()).into_response();
            let h = resp.headers_mut();
            let put = |h: &mut HeaderMap, k: &'static str, v: &str| {
                h.insert(k, HeaderValue::from_str(v).expect("ascii header"));
            };
            put(h, "content-type", content_type);
            put(h, "cache-control", CACHE_CONTROL);
            put(h, "accept-ranges", "bytes");
            put(h, "content-length", &payload.len().to_string());
            put(h, "last-modified", &last_modified);
            put(h, "etag", &etag);
            if let Some(cr) = extra {
                put(h, "content-range", &cr);
            }
            resp
        };

    let wanted = match (range, if_range) {
        (None, _) => None,
        (Some(_), Some(ir)) if ir != last_modified && ir != etag => None,
        (Some(r), _) => Some(r),
    };
    let ranges = match wanted.map(|r| parse_range_header(r, stat.size)) {
        None => vec![],
        Some(Ok(r)) => r,
        Some(Err(RangeError::Malformed(msg))) => {
            return plain_text(StatusCode::BAD_REQUEST, msg, None);
        }
        Some(Err(RangeError::NotSatisfiable(max))) => {
            return plain_text(
                StatusCode::RANGE_NOT_SATISFIABLE,
                "",
                Some(("content-range", format!("bytes */{max}"))),
            );
        }
    };
    let slice = |s: u64, e: u64| -> Vec<u8> {
        let (s, e) = ((s as usize).min(body.len()), (e as usize).min(body.len()));
        body[s..e].to_vec()
    };
    match ranges.as_slice() {
        [] => build(StatusCode::OK, media, None, body.clone()),
        [(s, e)] => build(
            StatusCode::PARTIAL_CONTENT,
            media,
            Some(format!("bytes {s}-{}/{}", e - 1, stat.size)),
            slice(*s, *e),
        ),
        many => {
            let mut out = Vec::new();
            for &(s, e) in many {
                out.extend_from_slice(
                    format!(
                        "--{boundary}\r\nContent-Type: {media}\r\nContent-Range: bytes {s}-{}/{}\r\n\r\n",
                        e - 1,
                        stat.size
                    )
                    .as_bytes(),
                );
                out.extend_from_slice(&slice(s, e));
                out.extend_from_slice(b"\r\n");
            }
            out.extend_from_slice(format!("--{boundary}--").as_bytes());
            build(
                StatusCode::PARTIAL_CONTENT,
                &format!("multipart/byteranges; boundary={boundary}"),
                None,
                out,
            )
        }
    }
}

// ---- HTTP handler ------------------------------------------------------------

/// Starlette decodes header bytes as latin-1.
fn latin1_header(headers: &HeaderMap, name: &str) -> Option<String> {
    headers
        .get(name)
        .map(|v| v.as_bytes().iter().map(|&b| char::from(b)).collect())
}

async fn serve_cached(path: &Path, media: &'static str, headers: &HeaderMap) -> Response {
    let read = || -> std::io::Result<(FileStat, Vec<u8>)> {
        let meta = std::fs::metadata(path)?;
        if !meta.is_file() {
            return Err(std::io::Error::other("not a file"));
        }
        let stat = FileStat {
            size: meta.len(),
            mtime_secs: meta.mtime(),
            mtime_nsec: meta.mtime_nsec() as u32,
        };
        Ok((stat, std::fs::read(path)?))
    };
    match read() {
        Ok((stat, body)) => {
            let boundary = &uuid::Uuid::new_v4().simple().to_string()[..26];
            file_response(
                media,
                body,
                &stat,
                latin1_header(headers, "range").as_deref(),
                latin1_header(headers, "if-range").as_deref(),
                boundary,
            )
        }
        Err(e) => ApiError::internal(e).into_response(),
    }
}

fn inline_response(media: &'static str, body: Vec<u8>) -> Response {
    let mut resp = (StatusCode::OK, body).into_response();
    let h = resp.headers_mut();
    h.insert(header::CONTENT_TYPE, HeaderValue::from_static(media));
    h.insert(
        header::CACHE_CONTROL,
        HeaderValue::from_static(CACHE_CONTROL),
    );
    resp
}

async fn get_coin_icon(State(st): State<AppState>, uri: Uri, headers: HeaderMap) -> Response {
    let Some(symbol) = symbol_from_path(uri.path()) else {
        return super::unrouted().await;
    };
    let dir = st
        .version
        .repo_root()
        .join("backend")
        .join("coin_icons_cache");
    match resolve_icon(&dir, &symbol, &ReqwestIconTransport, MAX_CACHED_ICONS).await {
        Err(e) => e.into_response(),
        Ok(Icon::Inline { media, body }) => inline_response(media, body),
        Ok(Icon::Cached { path, media }) => serve_cached(&path, media, &headers).await,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::VecDeque;
    use std::sync::Mutex;

    const BOUNDARY: &str = "b8c0023e9fdbeccf957f3de2b4";
    const SVG_B: &str = "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"64\" height=\"64\" viewBox=\"0 0 64 64\">\n        <circle cx=\"32\" cy=\"32\" r=\"30\" fill=\"#3b82f6\" opacity=\"0.2\"/>\n        <text x=\"32\" y=\"40\" font-family=\"sans-serif\" font-size=\"24\" font-weight=\"bold\"\n              fill=\"#3b82f6\" text-anchor=\"middle\">B</text>\n    </svg>";

    type Reply = Result<(u16, Vec<u8>), String>;

    /// Recorded transport: pops canned results, remembers every URL asked.
    #[derive(Default)]
    struct Recorded {
        replies: Mutex<VecDeque<Reply>>,
        urls: Mutex<Vec<String>>,
    }

    impl Recorded {
        fn with(reply: Reply) -> Self {
            let r = Self::default();
            r.replies.lock().unwrap().push_back(reply);
            r
        }
        fn urls(&self) -> Vec<String> {
            self.urls.lock().unwrap().clone()
        }
    }

    impl IconTransport for Recorded {
        async fn get(&self, url: &str) -> Result<(u16, Vec<u8>), String> {
            self.urls.lock().unwrap().push(url.to_string());
            self.replies
                .lock()
                .unwrap()
                .pop_front()
                .unwrap_or_else(|| Err("no canned reply".into()))
        }
    }

    fn stat(secs: i64, nsec: u32, size: u64) -> FileStat {
        FileStat {
            size,
            mtime_secs: secs,
            mtime_nsec: nsec,
        }
    }

    async fn body_of(resp: Response) -> (u16, axum::http::HeaderMap, Vec<u8>) {
        let (parts, body) = resp.into_parts();
        let bytes = axum::body::to_bytes(body, usize::MAX).await.unwrap();
        (parts.status.as_u16(), parts.headers, bytes.to_vec())
    }

    // ---- symbol validation (path-traversal safety, identical to Python) ----

    #[test]
    fn symbol_validation_accepts_alphanumerics() {
        for s in ["BTC", "eth", "A1", "0", "x9Z"] {
            assert!(symbol_is_valid(s), "{s}");
        }
    }

    #[test]
    fn symbol_validation_rejects_traversal_separators_and_non_ascii() {
        for s in [
            "",
            "..",
            "../etc/passwd",
            "a/b",
            "a\\b",
            "b..c",
            " ab",
            "ab ",
            "a b",
            "a.b",
            "a-b",
            "a_b",
            "\u{e9}",
            "\u{ff21}BC",
            "a\0b",
            "\n",
            "ab\n\n",
            "\nab",
            "a\r",
            "%2e%2e",
            "a%00",
        ] {
            assert!(!symbol_is_valid(s), "{s:?}");
        }
    }

    #[test]
    fn symbol_validation_allows_one_trailing_newline_like_python_dollar() {
        // re.match(r'^[a-zA-Z0-9]+$', "BTC\n") matches in Python.
        assert!(symbol_is_valid("BTC\n"));
    }

    #[test]
    fn symbol_from_path_is_a_route_miss_for_empty_or_slashed_segment() {
        assert_eq!(symbol_from_path("/api/coin-icons/BTC"), Some("BTC".into()));
        assert_eq!(symbol_from_path("/api/coin-icons/"), None);
        assert_eq!(symbol_from_path("/api/coin-icons/a%2Fb"), None);
        assert_eq!(symbol_from_path("/api/coin-icons/a%2fb"), None);
        assert_eq!(
            symbol_from_path("/api/coin-icons/BTC%0A"),
            Some("BTC\n".into())
        );
        // invalid UTF-8 decodes lossily (U+FFFD), which then fails validation.
        assert_eq!(
            symbol_from_path("/api/coin-icons/%FF"),
            Some("\u{fffd}".into())
        );
    }

    // ---- FileResponse headers (goldens computed with CPython 3.12 / Starlette 1.7) ----

    #[test]
    fn etag_and_last_modified_match_starlette_goldens() {
        let cases = [
            (
                1700000000,
                123456789,
                310,
                "3473d107e829ba884626e11bf4499ee5",
                "Tue, 14 Nov 2023 22:13:20 GMT",
            ),
            (
                1700000000,
                0,
                9,
                "cd71600229fe69d096b81d84aa88ce67",
                "Tue, 14 Nov 2023 22:13:20 GMT",
            ),
            // microsecond rounding carries into the displayed second
            (
                1795378389,
                999999600,
                5,
                "12f081764fb0cbb220bfdce2e2e12211",
                "Sun, 22 Nov 2026 20:13:10 GMT",
            ),
            (
                1795378389,
                500000,
                1234,
                "8459ab4c077200c5ed357eccc01413b9",
                "Sun, 22 Nov 2026 20:13:09 GMT",
            ),
        ];
        for (s, n, size, etag, lm) in cases {
            let st = stat(s, n, size);
            assert_eq!(st.etag(), format!("\"{etag}\""), "etag {s}.{n}");
            assert_eq!(st.last_modified(), lm, "last-modified {s}.{n}");
        }
    }

    #[tokio::test]
    async fn file_response_full_body_has_starlette_headers() {
        let st = stat(1700000000, 0, 9);
        let resp = file_response(
            "image/png",
            b"\x89PNG-fake".to_vec(),
            &st,
            None,
            None,
            BOUNDARY,
        );
        let (status, h, body) = body_of(resp).await;
        assert_eq!(status, 200);
        assert_eq!(body, b"\x89PNG-fake");
        assert_eq!(h["content-type"], "image/png");
        assert_eq!(h["cache-control"], "public, max-age=86400");
        assert_eq!(h["accept-ranges"], "bytes");
        assert_eq!(h["content-length"], "9");
        assert_eq!(h["last-modified"], "Tue, 14 Nov 2023 22:13:20 GMT");
        assert_eq!(h["etag"], "\"cd71600229fe69d096b81d84aa88ce67\"");
    }

    #[tokio::test]
    async fn single_range_is_206_with_content_range() {
        let st = stat(1700000000, 0, 310);
        let resp = file_response(
            "image/svg+xml",
            SVG_B.as_bytes().to_vec(),
            &st,
            Some("bytes=0-5"),
            None,
            BOUNDARY,
        );
        let (status, h, body) = body_of(resp).await;
        assert_eq!(status, 206);
        assert_eq!(body, b"<svg x");
        assert_eq!(h["content-range"], "bytes 0-5/310");
        assert_eq!(h["content-length"], "6");
    }

    #[tokio::test]
    async fn multi_range_matches_starlette_multipart_bytes() {
        let st = stat(1700000000, 0, 310);
        let resp = file_response(
            "image/svg+xml",
            SVG_B.as_bytes().to_vec(),
            &st,
            Some("bytes=0-5,10-12"),
            None,
            BOUNDARY,
        );
        let (status, h, body) = body_of(resp).await;
        assert_eq!(status, 206);
        let want = format!(
            "--{b}\r\nContent-Type: image/svg+xml\r\nContent-Range: bytes 0-5/310\r\n\r\n<svg x\r\n--{b}\r\nContent-Type: image/svg+xml\r\nContent-Range: bytes 10-12/310\r\n\r\n=\"h\r\n--{b}--",
            b = BOUNDARY
        );
        assert_eq!(String::from_utf8(body).unwrap(), want);
        assert_eq!(
            h["content-type"],
            format!("multipart/byteranges; boundary={BOUNDARY}")
        );
        assert_eq!(h["content-length"], "227");
    }

    #[test]
    fn range_parse_matches_starlette_rules() {
        let p = |h: &str| parse_range_header(h, 310);
        assert_eq!(p("bytes=0-5"), Ok(vec![(0, 6)]));
        assert_eq!(p("bytes=300-"), Ok(vec![(300, 310)]));
        assert_eq!(p("bytes=-10"), Ok(vec![(300, 310)]));
        assert_eq!(p("bytes=0-9999"), Ok(vec![(0, 310)]));
        // overlapping/adjacent ranges merge (sorted)
        assert_eq!(p("bytes=10-20,0-12"), Ok(vec![(0, 21)]));
        assert_eq!(p("bytes=0-1, 5-6"), Ok(vec![(0, 2), (5, 7)]));
        assert_eq!(p(" BYTES = 0-1"), Ok(vec![(0, 2)]));
        assert_eq!(
            p("items=1-2"),
            Err(RangeError::Malformed("Only support bytes range"))
        );
        assert_eq!(
            p("nonsense"),
            Err(RangeError::Malformed("Malformed range header."))
        );
        assert_eq!(
            p("bytes=abc"),
            Err(RangeError::Malformed(
                "Range header: range must be requested"
            ))
        );
        assert_eq!(
            p("bytes=-,,"),
            Err(RangeError::Malformed(
                "Range header: range must be requested"
            ))
        );
        assert_eq!(p("bytes=900-"), Err(RangeError::NotSatisfiable(310)));
        assert_eq!(
            p("bytes=5-3"),
            Err(RangeError::Malformed(
                "Range header: start must be less than end"
            ))
        );
        // python int() accepts underscores and a leading plus
        assert_eq!(p("bytes=+1_0-1_2"), Ok(vec![(10, 13)]));
        // more than 100 ranges is ignored (full body)
        let many = format!("bytes={}", vec!["0-1"; 101].join(","));
        assert_eq!(p(&many), Ok(vec![]));
    }

    #[tokio::test]
    async fn range_error_responses_are_plain_text_like_starlette() {
        let st = stat(1700000000, 0, 310);
        let body = SVG_B.as_bytes().to_vec();
        let r416 = file_response(
            "image/svg+xml",
            body.clone(),
            &st,
            Some("bytes=900-"),
            None,
            BOUNDARY,
        );
        let (s, h, b) = body_of(r416).await;
        assert_eq!((s, b.len()), (416, 0));
        assert_eq!(h["content-range"], "bytes */310");
        assert_eq!(h["content-type"], "text/plain; charset=utf-8");
        assert_eq!(h["content-length"], "0");
        let r400 = file_response(
            "image/svg+xml",
            body,
            &st,
            Some("items=1-2"),
            None,
            BOUNDARY,
        );
        let (s, h, b) = body_of(r400).await;
        assert_eq!(
            (s, b.as_slice()),
            (400, b"Only support bytes range".as_slice())
        );
        assert_eq!(h["content-type"], "text/plain; charset=utf-8");
        assert_eq!(h["content-length"], "24");
    }

    #[tokio::test]
    async fn if_range_mismatch_serves_the_full_file() {
        let st = stat(1700000000, 0, 310);
        let body = SVG_B.as_bytes().to_vec();
        let etag = st.etag();
        let full = file_response(
            "image/svg+xml",
            body.clone(),
            &st,
            Some("bytes=0-5"),
            Some("\"nope\""),
            BOUNDARY,
        );
        assert_eq!(body_of(full).await.0, 200);
        let ranged = file_response(
            "image/svg+xml",
            body.clone(),
            &st,
            Some("bytes=0-5"),
            Some(&etag),
            BOUNDARY,
        );
        assert_eq!(body_of(ranged).await.0, 206);
        let lm = st.last_modified();
        let ranged = file_response(
            "image/svg+xml",
            body,
            &st,
            Some("bytes=0-5"),
            Some(&lm),
            BOUNDARY,
        );
        assert_eq!(body_of(ranged).await.0, 206);
    }

    // ---- fallback bodies ----

    #[test]
    fn fallback_svg_matches_python_bytes() {
        assert_eq!(fallback_svg('B'), SVG_B);
    }

    #[test]
    fn limit_svg_is_the_compact_python_variant() {
        assert_eq!(
            limit_svg('X'),
            "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"64\" height=\"64\" viewBox=\"0 0 64 64\"><circle cx=\"32\" cy=\"32\" r=\"30\" fill=\"#3b82f6\" opacity=\"0.2\"/><text x=\"32\" y=\"40\" font-family=\"sans-serif\" font-size=\"24\" font-weight=\"bold\" fill=\"#3b82f6\" text-anchor=\"middle\">X</text></svg>"
        );
    }

    // ---- resolve_icon over the recorded transport ----

    fn names(dir: &Path) -> Vec<String> {
        let mut v: Vec<String> = std::fs::read_dir(dir)
            .unwrap()
            .map(|e| e.unwrap().file_name().into_string().unwrap())
            .collect();
        v.sort();
        v
    }

    #[tokio::test]
    async fn miss_then_200_caches_png_and_returns_it_inline() {
        let dir = tempfile::tempdir().unwrap();
        let t = Recorded::with(Ok((200, b"\x89PNG-fake".to_vec())));
        let icon = resolve_icon(dir.path(), "ETH", &t, MAX_CACHED_ICONS)
            .await
            .unwrap();
        assert_eq!(
            t.urls(),
            vec!["https://assets.coincap.io/assets/icons/eth@2x.png"]
        );
        assert_eq!(
            icon,
            Icon::Inline {
                media: "image/png",
                body: b"\x89PNG-fake".to_vec()
            }
        );
        assert_eq!(names(dir.path()), vec!["eth.png"]);
        assert_eq!(
            std::fs::read(dir.path().join("eth.png")).unwrap(),
            b"\x89PNG-fake"
        );
    }

    #[tokio::test]
    async fn trailing_newline_symbol_fetches_and_caches_the_stripped_name() {
        let dir = tempfile::tempdir().unwrap();
        let t = Recorded::with(Ok((404, vec![])));
        let icon = resolve_icon(dir.path(), "Xyz\n", &t, MAX_CACHED_ICONS)
            .await
            .unwrap();
        assert_eq!(
            t.urls(),
            vec!["https://assets.coincap.io/assets/icons/xyz@2x.png"]
        );
        assert_eq!(
            icon,
            Icon::Inline {
                media: "image/svg+xml",
                body: fallback_svg('X').into_bytes()
            }
        );
        assert_eq!(names(dir.path()), vec!["xyz.svg"]);
    }

    #[tokio::test]
    async fn non_200_or_transport_error_falls_back_to_cached_svg() {
        for reply in [
            Ok((500, vec![])),
            Ok((301, vec![])),
            Err("boom".to_string()),
        ] {
            let dir = tempfile::tempdir().unwrap();
            let t = Recorded::with(reply);
            let icon = resolve_icon(dir.path(), "btc", &t, MAX_CACHED_ICONS)
                .await
                .unwrap();
            assert_eq!(
                icon,
                Icon::Inline {
                    media: "image/svg+xml",
                    body: SVG_B.as_bytes().to_vec()
                }
            );
            assert_eq!(names(dir.path()), vec!["btc.svg"]);
            assert_eq!(
                std::fs::read_to_string(dir.path().join("btc.svg")).unwrap(),
                SVG_B
            );
        }
    }

    #[tokio::test]
    async fn cached_png_wins_over_svg_and_neither_fetches() {
        let dir = tempfile::tempdir().unwrap();
        std::fs::write(dir.path().join("btc.png"), b"png").unwrap();
        std::fs::write(dir.path().join("btc.svg"), b"svg").unwrap();
        let t = Recorded::default();
        let icon = resolve_icon(dir.path(), "BTC", &t, MAX_CACHED_ICONS)
            .await
            .unwrap();
        assert_eq!(
            icon,
            Icon::Cached {
                path: dir.path().join("btc.png"),
                media: "image/png"
            }
        );
        std::fs::remove_file(dir.path().join("btc.png")).unwrap();
        let icon = resolve_icon(dir.path(), "BTC", &t, MAX_CACHED_ICONS)
            .await
            .unwrap();
        assert_eq!(
            icon,
            Icon::Cached {
                path: dir.path().join("btc.svg"),
                media: "image/svg+xml"
            }
        );
        assert!(t.urls().is_empty());
    }

    #[tokio::test]
    async fn cache_full_serves_compact_svg_without_fetching_or_writing() {
        let dir = tempfile::tempdir().unwrap();
        std::fs::write(dir.path().join("a.png"), b"1").unwrap();
        std::fs::write(dir.path().join("b.png"), b"2").unwrap();
        let t = Recorded::default();
        let icon = resolve_icon(dir.path(), "zed", &t, 2).await.unwrap();
        assert_eq!(
            icon,
            Icon::Inline {
                media: "image/svg+xml",
                body: limit_svg('Z').into_bytes()
            }
        );
        assert!(t.urls().is_empty());
        assert_eq!(names(dir.path()), vec!["a.png", "b.png"]);
        // one under the limit still fetches
        let icon = resolve_icon(dir.path(), "zed", &Recorded::with(Ok((404, vec![]))), 3)
            .await
            .unwrap();
        assert!(matches!(
            icon,
            Icon::Inline {
                media: "image/svg+xml",
                ..
            }
        ));
        assert!(dir.path().join("zed.svg").exists());
    }

    #[tokio::test]
    async fn invalid_symbols_never_touch_the_filesystem_or_network() {
        let dir = tempfile::tempdir().unwrap();
        let t = Recorded::default();
        for s in ["../x", "a/b", "", "..", "a b", "\u{e9}"] {
            let err = resolve_icon(dir.path(), s, &t, MAX_CACHED_ICONS)
                .await
                .unwrap_err();
            assert_eq!(err.status.as_u16(), 400, "{s:?}");
            assert_eq!(err.detail, "Invalid symbol");
        }
        assert!(t.urls().is_empty());
        assert!(names(dir.path()).is_empty());
    }

    #[tokio::test]
    async fn unwritable_cache_is_a_500_after_the_png_write_falls_through() {
        let dir = tempfile::tempdir().unwrap();
        let blocker = dir.path().join("file");
        std::fs::write(&blocker, b"x").unwrap();
        // cache dir lives under a regular file: every write fails.
        let t = Recorded::with(Ok((200, b"png".to_vec())));
        let err = resolve_icon(&blocker.join("cache"), "btc", &t, MAX_CACHED_ICONS)
            .await
            .unwrap_err();
        assert_eq!(err.status.as_u16(), 500);
    }

    #[tokio::test]
    async fn overlong_symbol_is_a_500_like_python_enametoolong() {
        let dir = tempfile::tempdir().unwrap();
        let sym = "a".repeat(300);
        let err = resolve_icon(dir.path(), &sym, &Recorded::default(), MAX_CACHED_ICONS)
            .await
            .unwrap_err();
        assert_eq!(err.status.as_u16(), 500);
    }
}
