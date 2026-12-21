//! Signed Coinbase Advanced Trade client (port of
//! `backend/app/coinbase_api/auth.py` +
//! `backend/app/exchange_clients/coinbase_unified_client.py`).
//!
//! Primary auth is CDP JWT (ES256): claims `sub=key_name`, `iss="cdp"`,
//! `nbf=now`, `exp=now+120`, `uri="METHOD api.coinbase.com<path-no-query>"`,
//! header `kid=key_name`, `nonce=<now>`; sent as `Authorization: Bearer <jwt>`.
//! Legacy HMAC auth signs `timestamp + METHOD + path + body` with HMAC-SHA256
//! hex and sends `CB-ACCESS-KEY` / `CB-ACCESS-SIGN` / `CB-ACCESS-TIMESTAMP`.
//! Base URL is `https://api.coinbase.com`; HTTP timeout 30s, up to 3 attempts
//! with 1s/2s/4s backoff, retrying 429/401 with freshly built headers.
//!
//! Secrets never appear in logs or responses: only the key name (HMAC) or the
//! JWT `kid` header (public identifier, not the secret) leaves the client.

use std::collections::HashMap;
use std::sync::Mutex;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use base64::Engine;
use serde_json::{Value, json};
use sha2::Digest;

/// Coinbase REST base URL (mirrors `auth.BASE_URL`).
pub const BASE_URL: &str = "https://api.coinbase.com";
/// Host embedded in the signed JWT `uri` claim.
pub const JWT_URI_HOST: &str = "api.coinbase.com";
/// JWT lifetime in seconds (`exp = nbf + 120`).
pub const JWT_TTL_SECS: u64 = 120;
/// HTTP timeout, seconds (mirrors `httpx.AsyncClient(timeout=30.0)`).
pub const HTTP_TIMEOUT_SECS: u64 = 30;
/// Max attempts per request (mirrors `max_retries = 3`).
pub const MAX_ATTEMPTS: u32 = 3;
/// Minimum interval between requests of one client, seconds.
pub const MIN_REQUEST_INTERVAL_SECS: f64 = 0.15;

/// Which credential set the client authenticates with.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum AuthType {
    Cdp,
    Hmac,
}

/// Build the JWT `uri` claim: `METHOD api.coinbase.com<path>` with any query
/// string stripped (mirrors `generate_jwt`'s `request_path.split("?")[0]`).
pub fn jwt_uri(method: &str, request_path: &str) -> String {
    let base = request_path.split('?').next().unwrap_or(request_path);
    format!("{method} {JWT_URI_HOST}{base}")
}

/// Raw HMAC-SHA256 (RFC 2104) over `sha2`, avoiding a second `hmac`-crate
/// version next to the one already paired with `sha1` elsewhere.
pub(crate) fn hmac_sha256(key: &[u8], msg: &[u8]) -> [u8; 32] {
    const BLOCK: usize = 64;
    let mut kb = [0u8; BLOCK];
    if key.len() > BLOCK {
        kb[..32].copy_from_slice(&sha2::Sha256::digest(key));
    } else {
        kb[..key.len()].copy_from_slice(key);
    }
    let mut ipad = [0x36u8; BLOCK];
    let mut opad = [0x5cu8; BLOCK];
    for i in 0..BLOCK {
        ipad[i] ^= kb[i];
        opad[i] ^= kb[i];
    }
    let mut inner = sha2::Sha256::new();
    inner.update(ipad);
    inner.update(msg);
    let inner_sum = inner.finalize();
    let mut outer = sha2::Sha256::new();
    outer.update(opad);
    outer.update(inner_sum);
    outer.finalize().into()
}

/// HMAC-SHA256 hex of `timestamp + METHOD + path + body` (mirrors
/// `generate_hmac_signature`).
pub fn hmac_signature(
    api_secret: &str,
    timestamp: &str,
    method: &str,
    request_path: &str,
    body: &str,
) -> String {
    let sum = hmac_sha256(
        api_secret.as_bytes(),
        format!("{timestamp}{method}{request_path}{body}").as_bytes(),
    );
    let mut hex = String::with_capacity(64);
    for b in sum {
        use std::fmt::Write as _;
        let _ = write!(hex, "{b:02x}");
    }
    hex
}

/// Claims for a CDP JWT at fixed `now` (pure constructor so tests pin time;
/// mirrors the `payload` dict in `generate_jwt`).
pub fn jwt_claims(key_name: &str, method: &str, request_path: &str, now: u64) -> Value {
    json!({
        "sub": key_name,
        "iss": "cdp",
        "nbf": now,
        "exp": now + JWT_TTL_SECS,
        "uri": jwt_uri(method, request_path),
    })
}

fn b64u(bytes: &[u8]) -> String {
    base64::engine::general_purpose::URL_SAFE_NO_PAD.encode(bytes)
}

fn pem_to_der(pem: &str) -> anyhow::Result<Vec<u8>> {
    let body: String = pem.lines().filter(|l| !l.starts_with("-----")).collect();
    Ok(base64::engine::general_purpose::STANDARD.decode(body)?)
}

/// True when `der` is a SEC1 ECPrivateKey (ASN.1 version 1) rather than a
/// PKCS#8 PrivateKeyInfo (version 0): skips the outer SEQUENCE header, then
/// reads the version INTEGER.
fn is_sec1_der(der: &[u8]) -> bool {
    if der.first() != Some(&0x30) || der.len() < 6 {
        return false;
    }
    let len_byte = der[1];
    let ver_at = if len_byte & 0x80 == 0 {
        2
    } else {
        2 + (len_byte & 0x7f) as usize
    };
    der.get(ver_at) == Some(&0x02)
        && der.get(ver_at + 1) == Some(&0x01)
        && der.get(ver_at + 2) == Some(&0x01)
}

fn der_len(n: usize, out: &mut Vec<u8>) {
    if n < 128 {
        out.push(n as u8);
    } else {
        let bytes = n.to_be_bytes();
        let start = bytes.iter().position(|&b| b != 0).unwrap_or(7);
        out.push(0x80 | (8 - start) as u8);
        out.extend_from_slice(&bytes[start..]);
    }
}

/// Wrap a SEC1 ECPrivateKey DER in a PKCS#8 PrivateKeyInfo for P-256: version
/// 0 + ecPublicKey/prime256v1 AlgorithmIdentifier + the SEC1 bytes as the
/// privateKey OCTET STRING. Fixed prefix, no new crates.
fn sec1_to_pkcs8(sec1: &[u8]) -> Vec<u8> {
    const ALG_ID: &[u8] = &[
        0x30, 0x13, 0x06, 0x07, 0x2a, 0x86, 0x48, 0xce, 0x3d, 0x02, 0x01, 0x06, 0x08, 0x2a, 0x86,
        0x48, 0xce, 0x3d, 0x03, 0x01, 0x07,
    ];
    let mut body = vec![0x02, 0x01, 0x00];
    body.extend_from_slice(ALG_ID);
    body.push(0x04);
    der_len(sec1.len(), &mut body);
    body.extend_from_slice(sec1);
    let mut out = vec![0x30];
    der_len(body.len(), &mut out);
    out.extend(body);
    out
}

/// Sign a CDP JWT (ES256) for `method`/`path` at current time (mirrors
/// `generate_jwt`, including `kid` + `nonce` header entries). Accepts both
/// the PKCS#8 PEM (`BEGIN PRIVATE KEY`) and the SEC1 PEM
/// (`BEGIN EC PRIVATE KEY`) Coinbase CDP/Advanced Trade issues, like
/// Python's `load_pem_private_key`.
pub fn generate_jwt(
    key_name: &str,
    private_key_pem: &str,
    method: &str,
    request_path: &str,
) -> anyhow::Result<String> {
    let now = SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs();
    // Header order matches PyJWT (`typ`, `alg`, then caller headers).
    let header = json!({"typ": "JWT", "alg": "ES256", "kid": key_name, "nonce": now.to_string()});
    let claims = jwt_claims(key_name, method, request_path, now);
    let signing_input = format!(
        "{}.{}",
        b64u(header.to_string().as_bytes()),
        b64u(claims.to_string().as_bytes())
    );
    let der = pem_to_der(private_key_pem)?;
    let pkcs8 = if is_sec1_der(&der) {
        sec1_to_pkcs8(&der)
    } else {
        der
    };
    let rng = ring::rand::SystemRandom::new();
    let keys = ring::signature::EcdsaKeyPair::from_pkcs8(
        &ring::signature::ECDSA_P256_SHA256_FIXED_SIGNING,
        &pkcs8,
        &rng,
    )?;
    let sig = keys.sign(&rng, signing_input.as_bytes())?;
    Ok(format!("{signing_input}.{}", b64u(sig.as_ref())))
}

/// Header set for one CDP request (mirrors `_build_headers` cdp branch).
pub fn cdp_headers(token: &str) -> HashMap<String, String> {
    HashMap::from([
        ("Authorization".to_string(), format!("Bearer {token}")),
        ("Content-Type".to_string(), "application/json".to_string()),
    ])
}

/// Header set for one HMAC request (mirrors `_build_headers` hmac branch).
pub fn hmac_headers(
    api_key: &str,
    api_secret: &str,
    timestamp: &str,
    method: &str,
    request_path: &str,
    body: &str,
) -> HashMap<String, String> {
    HashMap::from([
        ("CB-ACCESS-KEY".to_string(), api_key.to_string()),
        (
            "CB-ACCESS-SIGN".to_string(),
            hmac_signature(api_secret, timestamp, method, request_path, body),
        ),
        ("CB-ACCESS-TIMESTAMP".to_string(), timestamp.to_string()),
        ("Content-Type".to_string(), "application/json".to_string()),
    ])
}

fn f64_or_zero(v: Option<&Value>) -> f64 {
    match v {
        Some(Value::Number(n)) => n.as_f64().unwrap_or(0.0),
        Some(Value::String(s)) => s.parse::<f64>().unwrap_or(0.0),
        _ => 0.0,
    }
}

/// Normalize a `transaction_summary` payload to the UI fields (mirrors
/// `fee_summary_service._normalize`).
pub fn normalize_fee_summary(res: &Value) -> Value {
    let fee_tier = res.get("fee_tier");
    json!({
        "available": true,
        "volume_30d": f64_or_zero(res.get("total_volume")),
        "fees_30d": f64_or_zero(res.get("total_fees")),
        "tier": fee_tier.and_then(|t| t.get("pricing_tier")).cloned().unwrap_or(Value::Null),
        "maker_rate": f64_or_zero(fee_tier.and_then(|t| t.get("maker_fee_rate"))),
        "taker_rate": f64_or_zero(fee_tier.and_then(|t| t.get("taker_fee_rate"))),
    })
}

/// Scan an accounts-list payload for one currency's available balance
/// (mirrors `get_currency_balance`'s loop: exact match, first hit, 0.0 miss).
pub fn balance_for_currency(accounts: &[Value], currency: &str) -> f64 {
    for a in accounts {
        if a.get("currency").and_then(|c| c.as_str()) == Some(currency) {
            return f64_or_zero(a.get("available_balance").and_then(|b| b.get("value")));
        }
    }
    0.0
}

/// True when a portfolio breakdown holds a spot position for `asset`
/// (mirrors the `pos.get("asset") == ...` scan in the CDP balance reads).
pub fn breakdown_has_asset(breakdown: &Value, asset: &str) -> bool {
    breakdown
        .get("spot_positions")
        .and_then(|p| p.as_array())
        .map(|positions| {
            positions
                .iter()
                .any(|pos| pos.get("asset").and_then(|a| a.as_str()) == Some(asset))
        })
        .unwrap_or(false)
}

/// Scan a breakdown's spot positions for one asset's tradable balance
/// (mirrors the CDP branch of `get_btc_balance` / `get_eth_balance`).
pub fn breakdown_balance(breakdown: &Value, asset: &str) -> f64 {
    if let Some(positions) = breakdown.get("spot_positions").and_then(|p| p.as_array()) {
        for pos in positions {
            if pos.get("asset").and_then(|a| a.as_str()) == Some(asset) {
                return f64_or_zero(pos.get("available_to_trade_crypto"));
            }
        }
    }
    0.0
}

/// HMAC ticker read: last-trade `price` field, `None` when missing or
/// non-positive (mirrors `_hmac_current_price`'s refuse-zero guard).
pub fn ticker_last_price(ticker: &Value) -> Option<f64> {
    let p = f64_or_zero(ticker.get("price"));
    if p > 0.0 { Some(p) } else { None }
}

/// Most-recent-trade fallback (mirrors `get_current_price`'s `trades[0]`
/// fallback when bid/ask are unavailable).
pub fn ticker_trade_price(ticker: &Value) -> Option<f64> {
    let p = f64_or_zero(
        ticker
            .get("trades")
            .and_then(|t| t.as_array())
            .and_then(|t| t.first())
            .and_then(|t| t.get("price")),
    );
    if p > 0.0 { Some(p) } else { None }
}

/// USD-equivalent stable pairs that never need a ticker (mirrors
/// `app.constants.get_usd_equivalent_pair_price`: 1.0 when both legs are
/// USD-equivalent).
pub fn stable_pair_price(product_id: &str) -> Option<f64> {
    const STABLES: &[&str] = &[
        "USD", "USDC", "USDT", "DAI", "GUSD", "PAX", "BUSD", "USDP", "PYUSD", "USDS", "USD1",
    ];
    let mut parts = product_id.splitn(2, '-');
    match (parts.next(), parts.next()) {
        (Some(base), Some(quote))
            if STABLES.contains(&base.to_uppercase().as_str())
                && STABLES.contains(&quote.to_uppercase().as_str()) =>
        {
            Some(1.0)
        }
        _ => None,
    }
}

/// CDP/public ticker read: mid-price of best bid/ask (mirrors
/// `public_market_data.get_current_price`).
pub fn ticker_mid_price(ticker: &Value) -> Option<f64> {
    let bid = f64_or_zero(ticker.get("best_bid"));
    let ask = f64_or_zero(ticker.get("best_ask"));
    if bid > 0.0 && ask > 0.0 {
        Some((bid + ask) / 2.0)
    } else {
        None
    }
}

/// Dust floor for BTC value in the aggregate-USD scan (mirrors
/// `app.constants.MIN_USD_BALANCE_FOR_AGGREGATE`).
pub const MIN_USD_FOR_AGGREGATE: f64 = 0.10;

/// Cache key for per-account fee state. Always scoped to `account_id`
/// (never just user_id, never unscoped).
pub fn fee_cache_key(account_id: i32) -> String {
    format!("fee_summary:account:{account_id}")
}

/// Backoff before retry `attempt` (1-based): 1s, 2s, 4s (mirrors `2**attempt`
/// with `attempt` 0-based in Python).
pub fn backoff_secs(attempt_one_based: u32) -> u64 {
    2u64.pow(attempt_one_based.saturating_sub(1))
}

/// Exchange failure mapped from HTTP/network outcomes. 429/401 are retried
/// with freshly built headers; anything else surfaces like Python's
/// non-429 branch (log + raise) or the CB-open `ExchangeUnavailableError`.
#[derive(Debug, Clone)]
pub enum ExchangeError {
    /// 401/429 persisted after all attempts, or circuit open.
    Unavailable(String),
    /// Non-retryable HTTP status with a truncated body.
    Status(u16, String),
    /// Local failure (signing, JSON, client build). Never carries secrets.
    Local(String),
}

impl std::fmt::Display for ExchangeError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            ExchangeError::Unavailable(m) => write!(f, "exchange unavailable: {m}"),
            ExchangeError::Status(s, _) => write!(f, "coinbase HTTP {s}"),
            ExchangeError::Local(m) => write!(f, "exchange error: {m}"),
        }
    }
}

/// Credentials for one account. Scoped to `account_id` at construction, like
/// `CoinbaseCredentials(key_name, private_key, account_id)`.
#[derive(Debug, Clone)]
pub enum Credentials {
    Cdp {
        key_name: String,
        private_key: String,
    },
    Hmac {
        api_key: String,
        api_secret: String,
    },
}

impl Credentials {
    /// Auto-detect auth method with Python's priority: explicit CDP pair
    /// first, then HMAC pair (mirrors `CoinbaseClient.__init__`).
    pub fn detect(
        key_name: Option<String>,
        private_key: Option<String>,
        api_key: Option<String>,
        api_secret: Option<String>,
    ) -> Option<Self> {
        match (key_name, private_key) {
            (Some(k), Some(p)) if !k.is_empty() && !p.is_empty() => {
                return Some(Credentials::Cdp {
                    key_name: k,
                    private_key: p,
                });
            }
            _ => {}
        }
        match (api_key, api_secret) {
            (Some(k), Some(s)) if !k.is_empty() && !s.is_empty() => Some(Credentials::Hmac {
                api_key: k,
                api_secret: s,
            }),
            _ => None,
        }
    }

    fn auth_type(&self) -> AuthType {
        match self {
            Credentials::Cdp { .. } => AuthType::Cdp,
            Credentials::Hmac { .. } => AuthType::Hmac,
        }
    }

    /// Fresh header set per attempt (mirrors `_build_headers`: JWTs and HMAC
    /// timestamps are short-lived, so retries never reuse headers).
    fn headers(
        &self,
        method: &str,
        endpoint: &str,
        body: &str,
    ) -> Result<HashMap<String, String>, ExchangeError> {
        match self {
            Credentials::Cdp {
                key_name,
                private_key,
            } => {
                let token = generate_jwt(key_name, private_key, method, endpoint)
                    .map_err(|e| ExchangeError::Local(format!("jwt sign failed: {e}")))?;
                Ok(cdp_headers(&token))
            }
            Credentials::Hmac {
                api_key,
                api_secret,
            } => {
                let ts = SystemTime::now()
                    .duration_since(UNIX_EPOCH)
                    .map_err(|e| ExchangeError::Local(format!("clock error: {e}")))?
                    .as_secs()
                    .to_string();
                Ok(hmac_headers(
                    api_key, api_secret, &ts, method, endpoint, body,
                ))
            }
        }
    }
}

/// Minimal HTTP surface the client needs; a mock impl drives the retry tests
/// with recorded responses (no sockets, no live network).
///
/// The `+ Send` future bound is load-bearing: the public price gate
/// (account_client::price_gate) shares one in-flight `send` across
/// concurrent handler tasks, which requires the future to be `Send`.
#[cfg_attr(test, allow(dead_code))]
pub trait Transport: Send + Sync {
    fn send(
        &self,
        method: &str,
        url: &str,
        headers: &HashMap<String, String>,
        body: Option<&str>,
    ) -> impl std::future::Future<Output = Result<(u16, Value), ExchangeError>> + Send;
}

/// Production transport over reqwest (30s timeout, set by caller).
pub struct ReqwestTransport {
    pub client: reqwest::Client,
}

impl Transport for ReqwestTransport {
    async fn send(
        &self,
        method: &str,
        url: &str,
        headers: &HashMap<String, String>,
        body: Option<&str>,
    ) -> Result<(u16, Value), ExchangeError> {
        let mut req = match method {
            "GET" => self.client.get(url),
            "POST" => self.client.post(url),
            "DELETE" => self.client.delete(url),
            m => return Err(ExchangeError::Local(format!("unsupported method: {m}"))),
        };
        for (k, v) in headers {
            req = req.header(k.as_str(), v.as_str());
        }
        if let Some(b) = body {
            req = req.body(b.to_string());
        }
        let resp = req
            .send()
            .await
            .map_err(|e| ExchangeError::Local(format!("transport: {e}")))?;
        let status = resp.status().as_u16();
        let text = resp.text().await.unwrap_or_default();
        let json: Value =
            serde_json::from_str(&text).unwrap_or(Value::String(text.chars().take(500).collect()));
        Ok((status, json))
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Circuit {
    Closed,
    Open,
    HalfOpen,
}

/// Signed client: per-account credentials + rate limit (150ms) + circuit
/// breaker (5 failures / 60s recovery). Mirrors `CoinbaseClient`.
pub struct CoinbaseClient<T: Transport = ReqwestTransport> {
    credentials: Credentials,
    /// Scoping tag, mirroring `account_id` on the Python client: cache keys
    /// and requests always carry this, never just a user id.
    pub account_id: Option<i32>,
    transport: T,
    last_request: Mutex<Option<Instant>>,
    failures: Mutex<u32>,
    circuit: Mutex<(Circuit, Option<Instant>)>,
}

impl<T: Transport> CoinbaseClient<T> {
    pub fn new(credentials: Credentials, account_id: Option<i32>, transport: T) -> Self {
        Self {
            credentials,
            account_id,
            transport,
            last_request: Mutex::new(None),
            failures: Mutex::new(0),
            circuit: Mutex::new((Circuit::Closed, None)),
        }
    }

    pub fn auth_type(&self) -> AuthType {
        self.credentials.auth_type()
    }

    fn circuit_allows(&self) -> bool {
        let mut guard = self.circuit.lock().unwrap();
        match guard.0 {
            Circuit::Closed => true,
            Circuit::HalfOpen => true,
            Circuit::Open => {
                let ready = guard
                    .1
                    .is_some_and(|t| t.elapsed() >= Duration::from_secs(60));
                if ready {
                    guard.0 = Circuit::HalfOpen;
                    true
                } else {
                    false
                }
            }
        }
    }

    fn record_success(&self) {
        *self.failures.lock().unwrap() = 0;
        *self.circuit.lock().unwrap() = (Circuit::Closed, None);
    }

    fn record_failure(&self, network_like: bool) {
        if !network_like {
            return;
        }
        let mut fails = self.failures.lock().unwrap();
        *fails += 1;
        if *fails >= 5 {
            *self.circuit.lock().unwrap() = (Circuit::Open, Some(Instant::now()));
        }
    }

    async fn pace(&self) {
        let wait = {
            let mut last = self.last_request.lock().unwrap();
            let now = Instant::now();
            let wait = match *last {
                Some(t) => {
                    let gap = Duration::from_secs_f64(MIN_REQUEST_INTERVAL_SECS);
                    gap.checked_sub(now.duration_since(t))
                        .unwrap_or(Duration::ZERO)
                }
                None => Duration::ZERO,
            };
            *last = Some(now + wait);
            wait
        };
        if !wait.is_zero() {
            tokio::time::sleep(wait).await;
        }
    }

    /// Authenticated request with fresh headers per attempt and 1s/2s/4s
    /// backoff on 429/401 (mirrors `authenticated_request`).
    pub async fn request(
        &self,
        method: &str,
        endpoint: &str,
        body: Option<&str>,
    ) -> Result<Value, ExchangeError> {
        if !self.circuit_allows() {
            return Err(ExchangeError::Unavailable(
                "Circuit breaker open — Coinbase API unavailable, retrying shortly".to_string(),
            ));
        }
        self.pace().await;
        let url = format!("{BASE_URL}{endpoint}");
        let mut last_status = 0;
        for attempt in 1..=MAX_ATTEMPTS {
            let headers = self
                .credentials
                .headers(method, endpoint, body.unwrap_or(""))?;
            match self.transport.send(method, &url, &headers, body).await {
                Ok((status, _)) if status == 429 || status == 401 => {
                    last_status = status;
                    self.record_failure(true);
                    if attempt < MAX_ATTEMPTS {
                        tokio::time::sleep(Duration::from_secs(backoff_secs(attempt))).await;
                        continue;
                    }
                }
                Ok((status, json)) if (200..300).contains(&status) => {
                    self.record_success();
                    return Ok(json);
                }
                Ok((status, json)) => {
                    let body_txt = json.to_string().chars().take(300).collect::<String>();
                    let network_like = matches!(status, 502 | 503);
                    self.record_failure(network_like);
                    return Err(ExchangeError::Status(status, body_txt));
                }
                Err(e) => {
                    self.record_failure(true);
                    if attempt < MAX_ATTEMPTS {
                        tokio::time::sleep(Duration::from_secs(backoff_secs(attempt))).await;
                        continue;
                    }
                    return Err(e);
                }
            }
        }
        Err(ExchangeError::Unavailable(format!(
            "HTTP {last_status} persisted after {MAX_ATTEMPTS} attempts"
        )))
    }

    /// `GET /api/v3/brokerage/transaction_summary` (fee tier + 30d volume).
    pub async fn get_transaction_summary(&self) -> Result<Value, ExchangeError> {
        self.request("GET", "/api/v3/brokerage/transaction_summary", None)
            .await
    }

    /// `GET /api/v3/brokerage/accounts?limit=250` with cursor pagination
    /// (mirrors `account_balance_api.get_accounts`: up to 10 pages, stops on
    /// an empty page or a missing cursor). Query is stripped from the signed
    /// JWT `uri` by `jwt_uri`, like Python's `request_path.split("?")[0]`.
    pub async fn list_accounts(&self) -> Result<Vec<Value>, ExchangeError> {
        let mut out = Vec::new();
        let mut cursor: Option<String> = None;
        for _ in 0..10 {
            let mut endpoint = "/api/v3/brokerage/accounts?limit=250".to_string();
            if let Some(c) = &cursor {
                endpoint.push_str("&cursor=");
                endpoint.push_str(c);
            }
            let res = self.request("GET", &endpoint, None).await?;
            let page_empty = res
                .get("accounts")
                .and_then(|a| a.as_array())
                .map(|a| a.is_empty())
                .unwrap_or(true);
            if let Some(arr) = res.get("accounts").and_then(|a| a.as_array()) {
                out.extend(arr.iter().cloned());
            }
            if page_empty {
                break;
            }
            cursor = res
                .get("cursor")
                .and_then(|c| c.as_str())
                .filter(|s| !s.is_empty())
                .map(str::to_string);
            if cursor.is_none() {
                break;
            }
        }
        Ok(out)
    }

    /// `GET /api/v3/brokerage/market/products` (mirrors
    /// `public_market_data.list_products`, including its 1-hour cache: the
    /// catalog is served from the global `public_all_products` entry when
    /// fresh, exactly like Python; `bypass_cache` forces a fresh fetch like
    /// Python's `bypass_cache` / the router's `force_refresh`. Fetch errors
    /// propagate and store nothing, like Python's get-then-set pattern.)
    pub async fn list_products(&self, bypass_cache: bool) -> Result<Vec<Value>, ExchangeError> {
        let cache = crate::portfolio_cache::global();
        let key = crate::portfolio_cache::products_key();
        if !bypass_cache
            && let Some(cached) = cache.get_body(&key)
            && let Some(products) = cached.as_array()
        {
            return Ok(products.clone());
        }
        let res = self
            .request("GET", "/api/v3/brokerage/market/products", None)
            .await?;
        let out = res
            .get("products")
            .and_then(|p| p.as_array())
            .cloned()
            .unwrap_or_default();
        if !bypass_cache {
            cache.set_body(
                &key,
                Value::Array(out.clone()),
                crate::portfolio_cache::PRODUCTS_TTL,
            );
        }
        Ok(out)
    }

    /// `GET /api/v3/brokerage/market/products/{product_id}` (mirrors
    /// `public_market_data.get_product`).
    pub async fn get_product(&self, product_id: &str) -> Result<Value, ExchangeError> {
        self.request(
            "GET",
            &format!("/api/v3/brokerage/market/products/{product_id}"),
            None,
        )
        .await
    }

    /// `GET /api/v3/brokerage/market/products/{product_id}/ticker` (mirrors
    /// `public_market_data.get_ticker`).
    pub async fn get_ticker(&self, product_id: &str) -> Result<Value, ExchangeError> {
        self.request(
            "GET",
            &format!("/api/v3/brokerage/market/products/{product_id}/ticker"),
            None,
        )
        .await
    }

    /// `GET /api/v3/brokerage/portfolios` (mirrors
    /// `account_balance_api.get_portfolios`).
    pub async fn get_portfolios(&self) -> Result<Vec<Value>, ExchangeError> {
        let res = self
            .request("GET", "/api/v3/brokerage/portfolios", None)
            .await?;
        Ok(res
            .get("portfolios")
            .and_then(|p| p.as_array())
            .cloned()
            .unwrap_or_default())
    }

    /// `GET /api/v3/brokerage/portfolios/{uuid}` returning the `breakdown`
    /// (mirrors `account_balance_api.get_portfolio_breakdown`, including the
    /// first-portfolio default when no uuid is given).
    pub async fn get_portfolio_breakdown(
        &self,
        portfolio_uuid: Option<&str>,
    ) -> Result<Value, ExchangeError> {
        let uuid = match portfolio_uuid {
            Some(u) => u.to_string(),
            None => {
                let portfolios = self.get_portfolios().await?;
                let first = portfolios.into_iter().next().ok_or_else(|| {
                    ExchangeError::Local("No portfolios found for this API key".to_string())
                })?;
                first
                    .get("uuid")
                    .and_then(|u| u.as_str())
                    .unwrap_or("")
                    .to_string()
            }
        };
        let res = self
            .request("GET", &format!("/api/v3/brokerage/portfolios/{uuid}"), None)
            .await?;
        Ok(res.get("breakdown").cloned().unwrap_or(Value::Null))
    }

    /// Available balance of one currency via the accounts list (mirrors
    /// `get_currency_balance`: exact-currency scan, no stablecoin grouping).
    pub async fn currency_balance(&self, currency: &str) -> Result<f64, ExchangeError> {
        Ok(balance_for_currency(&self.list_accounts().await?, currency))
    }

    /// Mirrors `get_btc_balance`: CDP reads the portfolio breakdown first
    /// (falling back to the accounts list), HMAC reads the accounts list.
    pub async fn btc_balance(&self) -> Result<f64, ExchangeError> {
        if self.auth_type() == AuthType::Cdp {
            if let Ok(bd) = self.get_portfolio_breakdown(None).await
                && breakdown_has_asset(&bd, "BTC")
            {
                return Ok(breakdown_balance(&bd, "BTC"));
            }
            if let Ok(accounts) = self.list_accounts().await {
                return Ok(balance_for_currency(&accounts, "BTC"));
            }
            return Ok(0.0);
        }
        self.currency_balance("BTC").await
    }

    /// ETH balance. CDP reads the portfolio breakdown first; Coinbase omits
    /// dust positions from it, so when the lookup fails or holds no ETH it
    /// falls back to the accounts list (the true wallet, like `btc_balance`).
    /// The flag says whether the value may be cached: a read that failed
    /// everywhere is 0.0 uncached, so a transient failure is never pinned as a
    /// real zero for the whole 60s TTL.
    pub async fn eth_balance(&self) -> Result<(f64, bool), ExchangeError> {
        if self.auth_type() == AuthType::Cdp {
            if let Ok(bd) = self.get_portfolio_breakdown(None).await
                && breakdown_has_asset(&bd, "ETH")
            {
                return Ok((breakdown_balance(&bd, "ETH"), true));
            }
            return Ok(match self.currency_balance("ETH").await {
                Ok(v) => (v, true),
                Err(_) => (0.0, false),
            });
        }
        Ok((self.currency_balance("ETH").await?, true))
    }

    /// Mirrors `get_current_price` / `_hmac_current_price`: stable pairs
    /// resolve to 1.0 without a ticker; HMAC keeps the legacy last-trade
    /// `price` field (refusing 0.0, deliberately uncached like Python's
    /// `_hmac_current_price`); CDP uses the mid-price with the
    /// most-recent-trade fallback, cached `PRICE_TTL` under `price_` exactly
    /// like Python's CDP `get_current_price` path.
    pub async fn current_price(&self, product_id: &str) -> Result<f64, ExchangeError> {
        if let Some(p) = stable_pair_price(product_id) {
            return Ok(p);
        }
        if self.auth_type() == AuthType::Hmac {
            let ticker = self.get_ticker(product_id).await?;
            return ticker_last_price(&ticker).ok_or_else(|| {
                ExchangeError::Local(format!(
                    "Invalid/missing price for {product_id}; refusing to return 0.0"
                ))
            });
        }
        let key = crate::portfolio_cache::price_key(product_id);
        crate::portfolio_cache::global()
            .get_or_fetch(&key, crate::portfolio_cache::PRICE_TTL, || async {
                let ticker = self.get_ticker(product_id).await?;
                ticker_mid_price(&ticker)
                    .or_else(|| ticker_trade_price(&ticker))
                    .ok_or_else(|| {
                        ExchangeError::Local(format!(
                            "Invalid/missing price for {product_id}; refusing to return 0.0"
                        ))
                    })
            })
            .await
    }

    /// Mirror of the post-trade `trading_client.invalidate_balance_cache()`
    /// calls in `buy_executor` / `sell_bookkeeping`: a placed order may fill
    /// and move balances, so drop the cached balances/aggregates
    /// (best-effort, like Python's try/except around the call). Scoped to
    /// this client's account; an unscoped client falls back to Python's
    /// account-less branch (clear every scoped balance/aggregate key).
    /// Call on Ok responses only — rejects never reach the exchange.
    fn note_trade(&self) {
        let cache = crate::portfolio_cache::global();
        match self.account_id {
            Some(id) => cache.invalidate_account(id),
            None => cache.invalidate_all(),
        }
    }

    /// `POST /api/v3/brokerage/orders` market IOC (mirrors
    /// `create_market_order`: `size` wins when both are given, and at least
    /// one is required). Amounts are caller-formatted decimal strings:
    /// Python's product-precision padding lives in `product_precision`, so a
    /// later certified task ports that table rather than this client
    /// guessing decimals. Rejects arrive as 2xx `success: false` (passed
    /// through like Python) or non-2xx `ExchangeError::Status`.
    pub async fn create_market_order(
        &self,
        product_id: &str,
        side: &str,
        size: Option<&str>,
        funds: Option<&str>,
        client_order_id: Option<&str>,
    ) -> Result<Value, ExchangeError> {
        // Python truthiness: "" falls through like None (never submit empty sizes).
        let size = size.filter(|s| !s.is_empty());
        let funds = funds.filter(|f| !f.is_empty());
        let mut config = serde_json::Map::new();
        if let Some(s) = size {
            parse_order_amount(s, "size")?;
            config.insert("base_size".to_string(), Value::String(s.to_string()));
        } else if let Some(f) = funds {
            parse_order_amount(f, "funds")?;
            config.insert("quote_size".to_string(), Value::String(f.to_string()));
        } else {
            return Err(ExchangeError::Local(
                "Must specify either size or funds".to_string(),
            ));
        }
        let body = serde_json::json!({
            "client_order_id": resolve_client_order_id(client_order_id)?,
            "product_id": product_id,
            "side": side,
            "order_configuration": {"market_market_ioc": config},
        });
        let body_str = serde_json::to_string(&body)
            .map_err(|e| ExchangeError::Local(format!("order body encode failed: {e}")))?;
        let res = self
            .request("POST", "/api/v3/brokerage/orders", Some(&body_str))
            .await;
        // A placed order may fill: drop this account's cached
        // balances/aggregates so the next aggregate read re-prices
        // (mirrors the post-trade `invalidate_balance_cache`).
        if res.is_ok() {
            self.note_trade();
        }
        res
    }

    /// `POST /api/v3/brokerage/orders` limit GTC/GTD (mirrors
    /// `create_limit_order`: `time_in_force == "gtd"` needs `end_time`
    /// pre-formatted as `%Y-%m-%dT%H:%M:%SZ`; anything else falls back to
    /// GTC like Python's else-branch). `funds` converts to base size via
    /// f64 funds/price floored to the product's base increment (mirrors
    /// `format_base_amount_for_product` quantize-DOWN); prefer
    /// `size` when the caller already holds a precision-formatted base
    /// amount. `funds` converts via the product's own base increment and
    /// `limit_price` formats at the product's quote precision (mirrors
    /// `order_api.create_limit_order` through `crate::precision`); both
    /// quantize DOWN, never up. Unknown products fall back to 8 decimals
    /// here, while Python's `ensure_product_precision` fail-closed fetch
    /// refuses funds orders for them — wiring must decide refuse-vs-fallback.
    #[allow(clippy::too_many_arguments)]
    pub async fn create_limit_order(
        &self,
        product_id: &str,
        side: &str,
        limit_price: &str,
        size: Option<&str>,
        funds: Option<&str>,
        time_in_force: &str,
        end_time: Option<&str>,
        post_only: bool,
        client_order_id: Option<&str>,
    ) -> Result<Value, ExchangeError> {
        // Python truthiness: "" falls through like None (never submit empty sizes).
        let size = size.filter(|s| !s.is_empty());
        let funds = funds.filter(|f| !f.is_empty());
        let price = parse_order_amount(limit_price, "limit price")?;
        let base_size = if let Some(s) = size {
            parse_order_amount(s, "size")?;
            s.to_string()
        } else if let Some(f) = funds {
            let quote = parse_order_amount(f, "funds")?;
            format_base_quotient(quote, price, product_id)?
        } else {
            return Err(ExchangeError::Local(
                "Must specify either size or funds".to_string(),
            ));
        };
        let mut config = serde_json::Map::new();
        config.insert("base_size".to_string(), Value::String(base_size));
        config.insert(
            "limit_price".to_string(),
            Value::String(crate::precision::format_quote_amount_for_product(
                price, product_id,
            )),
        );
        config.insert("post_only".to_string(), Value::Bool(post_only));
        let key = if time_in_force == "gtd" {
            let end = end_time.ok_or_else(|| {
                ExchangeError::Local("end_time is required for GTD orders".to_string())
            })?;
            config.insert("end_time".to_string(), Value::String(end.to_string()));
            "limit_limit_gtd"
        } else {
            "limit_limit_gtc"
        };
        let body = serde_json::json!({
            "client_order_id": resolve_client_order_id(client_order_id)?,
            "product_id": product_id,
            "side": side,
            "order_configuration": {key: config},
        });
        let body_str = serde_json::to_string(&body)
            .map_err(|e| ExchangeError::Local(format!("order body encode failed: {e}")))?;
        let res = self
            .request("POST", "/api/v3/brokerage/orders", Some(&body_str))
            .await;
        // Same post-trade invalidation as market orders (limit fills move
        // balances too). Cancels are excluded — Python invalidates only
        // after fills, never after cancel.
        if res.is_ok() {
            self.note_trade();
        }
        res
    }

    /// `GET /api/v3/brokerage/orders/historical/{order_id}` returning the
    /// unwrapped `order` object when present (mirrors `get_order`: both
    /// CDP and HMAC nest details under `order`).
    pub async fn get_order(&self, order_id: &str) -> Result<Value, ExchangeError> {
        let res = self
            .request(
                "GET",
                &format!("/api/v3/brokerage/orders/historical/{order_id}"),
                None,
            )
            .await?;
        Ok(res.get("order").cloned().unwrap_or(res))
    }

    /// `POST /api/v3/brokerage/orders/batch_cancel` for one order (mirrors
    /// `cancel_order`).
    pub async fn cancel_order(&self, order_id: &str) -> Result<Value, ExchangeError> {
        self.cancel_orders(std::slice::from_ref(&order_id)).await
    }

    /// `POST /api/v3/brokerage/orders/batch_cancel` for many (mirrors
    /// `CoinbaseClient.cancel_orders`, including the empty short-circuit).
    pub async fn cancel_orders(&self, order_ids: &[&str]) -> Result<Value, ExchangeError> {
        if order_ids.is_empty() {
            return Ok(serde_json::json!({"results": []}));
        }
        let body = serde_json::json!({"order_ids": order_ids});
        let body_str = serde_json::to_string(&body)
            .map_err(|e| ExchangeError::Local(format!("cancel body encode failed: {e}")))?;
        self.request(
            "POST",
            "/api/v3/brokerage/orders/batch_cancel",
            Some(&body_str),
        )
        .await
    }
}

/// Idempotency key for order placement.
///
/// Mirrors `_resolve_client_order_id` + `validate_client_order_id`: a
/// caller-supplied id must be 1-128 chars of `[A-Za-z0-9._:-]`; otherwise
/// a fresh `<epoch-ms>-<32-hex>` id is generated, matching Python's
/// `f"{int(time.time() * 1000)}-{uuid4hex}"`.
pub fn resolve_client_order_id(client_order_id: Option<&str>) -> Result<String, ExchangeError> {
    match client_order_id {
        None => {
            let ms = SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .map_err(|e| ExchangeError::Local(format!("clock error: {e}")))?
                .as_millis();
            Ok(format!("{ms}-{}", uuid::Uuid::new_v4().simple()))
        }
        Some(id) => {
            let ok = (1..=128).contains(&id.len())
                && id
                    .chars()
                    .all(|c| c.is_ascii_alphanumeric() || matches!(c, '.' | '_' | ':' | '-'));
            if ok {
                Ok(id.to_string())
            } else {
                Err(ExchangeError::Local(
                    "client_order_id must be 1-128 bounded ASCII identifier characters".to_string(),
                ))
            }
        }
    }
}

/// Fail-closed amount parse for the order write path. Mirrors Python
/// `float()` (accepts the same spellings, rejects garbage) plus the
/// services-layer `size <= 0` refusal and the precision formatter's inability
/// to represent NaN/Inf (`decimal.InvalidOperation`). Market amounts stay
/// caller-formatted strings, so this validates without reformatting.
fn parse_order_amount(raw: &str, field: &str) -> Result<f64, ExchangeError> {
    let amount: f64 = raw
        .parse()
        .map_err(|_| ExchangeError::Local(format!("invalid {field} amount: {raw}")))?;
    if !amount.is_finite() || amount <= 0.0 {
        return Err(ExchangeError::Local(format!(
            "invalid {field} amount: {raw}"
        )));
    }
    Ok(amount)
}

/// Funds-to-base conversion at the product's own base increment (mirrors
/// `order_api.create_limit_order`'s `format_base_amount_for_product(funds /
/// limit_price, product_id)`: quantize DOWN, never up, so the base size
/// cannot exceed what the funds cover).
fn format_base_quotient(quote: f64, price: f64, product_id: &str) -> Result<String, ExchangeError> {
    let base = quote / price;
    if !base.is_finite() || base <= 0.0 {
        return Err(ExchangeError::Local(format!(
            "invalid funds amount: {quote}/{price} is not a positive finite base size"
        )));
    }
    Ok(crate::precision::format_base_amount_for_product(
        base, product_id,
    ))
}

/// One-hour per-account fee cache (mirrors `fee_summary_service._CACHE_TTL`
/// + `_cache`, keyed by account id, never user id).
pub struct FeeCache {
    ttl: Duration,
    entries: Mutex<HashMap<i32, (Instant, Value)>>,
}

impl FeeCache {
    pub fn new() -> Self {
        Self {
            ttl: Duration::from_secs(3600),
            entries: Mutex::new(HashMap::new()),
        }
    }

    /// Same per-account-id TTL map with a caller-chosen TTL (the dust-sweep
    /// response cache reuses it at 60s).
    pub fn with_ttl(ttl: Duration) -> Self {
        Self {
            ttl,
            entries: Mutex::new(HashMap::new()),
        }
    }

    pub fn get(&self, account_id: i32) -> Option<Value> {
        let mut entries = self.entries.lock().unwrap();
        match entries.get(&account_id) {
            Some((exp, v)) if *exp > Instant::now() => Some(v.clone()),
            Some(_) => {
                entries.remove(&account_id);
                None
            }
            None => None,
        }
    }

    pub fn put(&self, account_id: i32, value: Value) {
        self.entries
            .lock()
            .unwrap()
            .insert(account_id, (Instant::now() + self.ttl, value));
    }

    pub fn clear(&self, account_id: Option<i32>) {
        let mut entries = self.entries.lock().unwrap();
        match account_id {
            Some(id) => {
                entries.remove(&id);
            }
            None => entries.clear(),
        }
    }
}

impl Default for FeeCache {
    fn default() -> Self {
        Self::new()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn hmac_vector_get_summary() {
        assert_eq!(
            hmac_signature(
                "test-secret",
                "1700000000",
                "GET",
                "/api/v3/brokerage/transaction_summary",
                ""
            ),
            "8c88e875f4d9e5d0275fffe432bf33ad8f486742cca897c60394df23a0087810"
        );
    }

    #[test]
    fn hmac_vector_post_order_with_body() {
        assert_eq!(
            hmac_signature(
                "s3cr3t-k3y",
                "1700000060",
                "POST",
                "/api/v3/brokerage/orders",
                "{\"side\":\"BUY\"}"
            ),
            "c153fc0056b73d152095615d5898845604cd43721d2c85707dad243562924c59"
        );
    }

    #[test]
    fn hmac_vector_get_account() {
        assert_eq!(
            hmac_signature(
                "test-secret",
                "1700000000",
                "GET",
                "/api/v3/brokerage/accounts/abc-123",
                ""
            ),
            "8c54ec340ddc1e4d49767dda35ed03886771220017de0555b5a0b205642c6933"
        );
    }

    #[test]
    fn jwt_uri_strips_query() {
        assert_eq!(
            jwt_uri("GET", "/api/v3/brokerage/transaction_summary?limit=10"),
            "GET api.coinbase.com/api/v3/brokerage/transaction_summary"
        );
        assert_eq!(
            jwt_uri("POST", "/api/v3/brokerage/orders"),
            "POST api.coinbase.com/api/v3/brokerage/orders"
        );
    }

    #[test]
    fn jwt_claims_shape_at_fixed_time() {
        let c = jwt_claims(
            "test-key-name",
            "GET",
            "/api/v3/brokerage/transaction_summary?limit=10",
            1_700_000_000,
        );
        assert_eq!(c["sub"], "test-key-name");
        assert_eq!(c["iss"], "cdp");
        assert_eq!(c["nbf"], 1_700_000_000);
        assert_eq!(c["exp"], 1_700_000_120);
        assert_eq!(
            c["uri"],
            "GET api.coinbase.com/api/v3/brokerage/transaction_summary"
        );
    }

    #[test]
    fn jwt_signs_and_verifies_es256() {
        let token = generate_jwt(
            TEST_KEY_NAME,
            TEST_PRIVATE_PEM,
            "GET",
            "/api/v3/brokerage/transaction_summary",
        )
        .unwrap();
        let mut validation = jsonwebtoken::Validation::new(jsonwebtoken::Algorithm::ES256);
        validation.validate_exp = false;
        validation.set_issuer(&["cdp"]);
        let key = jsonwebtoken::DecodingKey::from_ec_pem(TEST_PUBLIC_PEM.as_bytes()).unwrap();
        let data = jsonwebtoken::decode::<serde_json::Value>(&token, &key, &validation).unwrap();
        assert_eq!(data.claims["sub"], TEST_KEY_NAME);
        assert_eq!(
            data.claims["uri"],
            "GET api.coinbase.com/api/v3/brokerage/transaction_summary"
        );
        assert_eq!(
            data.claims["exp"].as_u64().unwrap() - data.claims["nbf"].as_u64().unwrap(),
            120
        );
        let header = jsonwebtoken::decode_header(&token).unwrap();
        assert_eq!(header.alg, jsonwebtoken::Algorithm::ES256);
        assert_eq!(header.kid.as_deref(), Some(TEST_KEY_NAME));
    }

    #[test]
    fn jwt_accepts_sec1_pem() {
        // Coinbase CDP/Advanced Trade issues SEC1 PEM ("BEGIN EC PRIVATE
        // KEY"), not PKCS#8: generate_jwt must sign with it like Python's
        // `load_pem_private_key` does.
        let token = generate_jwt(
            TEST_KEY_NAME,
            TEST_SEC1_PRIVATE_PEM,
            "GET",
            "/api/v3/brokerage/transaction_summary",
        )
        .unwrap();
        let mut validation = jsonwebtoken::Validation::new(jsonwebtoken::Algorithm::ES256);
        validation.validate_exp = false;
        validation.set_issuer(&["cdp"]);
        let key = jsonwebtoken::DecodingKey::from_ec_pem(TEST_SEC1_PUBLIC_PEM.as_bytes()).unwrap();
        let data = jsonwebtoken::decode::<serde_json::Value>(&token, &key, &validation).unwrap();
        assert_eq!(data.claims["sub"], TEST_KEY_NAME);
        assert_eq!(
            data.claims["uri"],
            "GET api.coinbase.com/api/v3/brokerage/transaction_summary"
        );
        let header = jsonwebtoken::decode_header(&token).unwrap();
        assert_eq!(header.alg, jsonwebtoken::Algorithm::ES256);
        assert_eq!(header.kid.as_deref(), Some(TEST_KEY_NAME));
    }

    #[test]
    fn sec1_detector_only_matches_version_one() {
        let sec1 = pem_to_der(TEST_SEC1_PRIVATE_PEM).unwrap();
        let pkcs8 = pem_to_der(TEST_PRIVATE_PEM).unwrap();
        assert!(is_sec1_der(&sec1));
        assert!(!is_sec1_der(&pkcs8));
        assert!(!is_sec1_der(&[]));
        assert!(!is_sec1_der(b"not-der"));
    }

    #[test]
    fn header_sets_match_python_names() {
        let cdp = cdp_headers("TOKEN");
        assert_eq!(
            cdp.get("Authorization").map(String::as_str),
            Some("Bearer TOKEN")
        );
        assert_eq!(
            cdp.get("Content-Type").map(String::as_str),
            Some("application/json")
        );
        let h = hmac_headers(
            "KEY",
            "test-secret",
            "1700000000",
            "GET",
            "/api/v3/brokerage/transaction_summary",
            "",
        );
        assert_eq!(h.get("CB-ACCESS-KEY").map(String::as_str), Some("KEY"));
        assert_eq!(
            h.get("CB-ACCESS-SIGN").map(String::as_str),
            Some("8c88e875f4d9e5d0275fffe432bf33ad8f486742cca897c60394df23a0087810")
        );
        assert_eq!(
            h.get("CB-ACCESS-TIMESTAMP").map(String::as_str),
            Some("1700000000")
        );
        assert_eq!(
            h.get("Content-Type").map(String::as_str),
            Some("application/json")
        );
    }

    #[test]
    fn fee_normalize_matches_python() {
        let res = serde_json::json!({
            "total_volume": 1234.5, "total_fees": 12.34,
            "fee_tier": {"pricing_tier": "Tier 1", "maker_fee_rate": "0.004", "taker_fee_rate": "0.006"},
        });
        let n = normalize_fee_summary(&res);
        assert_eq!(n["available"], true);
        assert_eq!(n["volume_30d"], 1234.5);
        assert_eq!(n["fees_30d"], 12.34);
        assert_eq!(n["tier"], "Tier 1");
        assert_eq!(n["maker_rate"], 0.004);
        assert_eq!(n["taker_rate"], 0.006);
        let empty = normalize_fee_summary(&serde_json::json!({}));
        assert_eq!(empty["available"], true);
        assert_eq!(empty["volume_30d"], 0.0);
        assert_eq!(empty["tier"], serde_json::Value::Null);
    }

    #[test]
    fn fee_cache_key_scoped_to_account() {
        assert_ne!(fee_cache_key(1), fee_cache_key(2));
        assert!(fee_cache_key(1).contains('1'));
    }

    use std::sync::atomic::{AtomicUsize, Ordering};

    /// Recorded-response transport: no sockets, no live network.
    struct MockTransport {
        script: Mutex<Vec<(u16, Value)>>,
        calls: AtomicUsize,
        seen_auth: Mutex<Vec<Option<String>>>,
        seen: Mutex<Vec<(String, String)>>,
        seen_bodies: Mutex<Vec<Option<String>>>,
    }

    impl MockTransport {
        fn new(script: Vec<(u16, Value)>) -> Self {
            Self {
                script: Mutex::new(script),
                calls: AtomicUsize::new(0),
                seen_auth: Mutex::new(Vec::new()),
                seen: Mutex::new(Vec::new()),
                seen_bodies: Mutex::new(Vec::new()),
            }
        }

        fn urls(&self) -> Vec<String> {
            self.seen
                .lock()
                .unwrap()
                .iter()
                .map(|(m, u)| format!("{m} {u}"))
                .collect()
        }

        fn bodies(&self) -> Vec<Option<String>> {
            self.seen_bodies.lock().unwrap().clone()
        }
    }

    impl Transport for MockTransport {
        async fn send(
            &self,
            method: &str,
            url: &str,
            headers: &HashMap<String, String>,
            body: Option<&str>,
        ) -> Result<(u16, Value), ExchangeError> {
            self.calls.fetch_add(1, Ordering::SeqCst);
            self.seen
                .lock()
                .unwrap()
                .push((method.to_string(), url.to_string()));
            self.seen_bodies
                .lock()
                .unwrap()
                .push(body.map(str::to_string));
            let auth_val = headers
                .get("Authorization")
                .cloned()
                .or_else(|| headers.get("CB-ACCESS-SIGN").cloned());
            self.seen_auth.lock().unwrap().push(auth_val);
            let mut script = self.script.lock().unwrap();
            if script.is_empty() {
                return Err(ExchangeError::Local("script exhausted".to_string()));
            }
            Ok(script.remove(0))
        }
    }

    #[tokio::test]
    async fn retries_429_then_succeeds_with_fresh_headers() {
        let t = MockTransport::new(vec![
            (429, serde_json::json!({"message": "rate limited"})),
            (200, serde_json::json!({"total_volume": 10.0})),
        ]);
        let creds = Credentials::Hmac {
            api_key: "k".to_string(),
            api_secret: "s".to_string(),
        };
        let client = CoinbaseClient::new(creds, Some(7), t);
        let out = client
            .request("GET", "/api/v3/brokerage/transaction_summary", None)
            .await
            .unwrap();
        assert_eq!(out["total_volume"], 10.0);
        // Two attempts ran, each with a freshly built header set (Python
        // regenerates JWTs/timestamps per attempt, never reusing headers).
        let seen = client.transport.seen_auth.lock().unwrap();
        assert_eq!(seen.len(), 2);
        assert!(seen[0].is_some() && seen[1].is_some());
    }

    #[tokio::test]
    async fn persistent_401_maps_to_unavailable() {
        let t = MockTransport::new(vec![
            (401, serde_json::json!({})),
            (401, serde_json::json!({})),
            (401, serde_json::json!({})),
        ]);
        let creds = Credentials::Hmac {
            api_key: "k".to_string(),
            api_secret: "s".to_string(),
        };
        let client = CoinbaseClient::new(creds, Some(7), t);
        let err = client.request("GET", "/x", None).await.unwrap_err();
        assert!(matches!(err, ExchangeError::Unavailable(_)));
    }

    #[tokio::test]
    async fn non_retryable_status_passes_through() {
        let t = MockTransport::new(vec![(404, serde_json::json!({"message": "not found"}))]);
        let creds = Credentials::Hmac {
            api_key: "k".to_string(),
            api_secret: "s".to_string(),
        };
        let client = CoinbaseClient::new(creds, Some(7), t);
        let err = client.request("GET", "/x", None).await.unwrap_err();
        assert!(matches!(err, ExchangeError::Status(404, _)));
    }

    #[test]
    fn auth_detect_prefers_cdp_over_hmac() {
        let c = Credentials::detect(
            Some("kid".to_string()),
            Some("pk".to_string()),
            Some("ak".to_string()),
            Some("as".to_string()),
        )
        .unwrap();
        assert!(matches!(c, Credentials::Cdp { .. }));
        let h = Credentials::detect(None, None, Some("ak".to_string()), Some("as".to_string()))
            .unwrap();
        assert!(matches!(h, Credentials::Hmac { .. }));
        assert!(Credentials::detect(None, None, None, None).is_none());
        assert!(
            Credentials::detect(Some("".to_string()), Some("pk".to_string()), None, None).is_none()
        );
    }

    #[test]
    fn backoff_matches_python_schedule() {
        assert_eq!(
            (backoff_secs(1), backoff_secs(2), backoff_secs(3)),
            (1, 2, 4)
        );
    }

    #[test]
    fn fee_cache_is_per_account() {
        let cache = FeeCache::new();
        cache.put(1, serde_json::json!({"tier": "A"}));
        assert_eq!(cache.get(1).unwrap()["tier"], "A");
        assert!(cache.get(2).is_none());
        cache.clear(Some(1));
        assert!(cache.get(1).is_none());
    }

    fn hmac_client(script: Vec<(u16, Value)>) -> CoinbaseClient<MockTransport> {
        let creds = Credentials::Hmac {
            api_key: "k".to_string(),
            api_secret: "s".to_string(),
        };
        CoinbaseClient::new(creds, Some(7), MockTransport::new(script))
    }

    fn cdp_client(script: Vec<(u16, Value)>) -> CoinbaseClient<MockTransport> {
        // Test-only probe key (same pair as the JWT tests above): signs
        // offline, never a live secret.
        let creds = Credentials::Cdp {
            key_name: TEST_KEY_NAME.to_string(),
            private_key: TEST_PRIVATE_PEM.to_string(),
        };
        CoinbaseClient::new(creds, Some(7), MockTransport::new(script))
    }

    #[tokio::test]
    async fn list_accounts_single_page_shape() {
        let client = hmac_client(vec![(
            200,
            serde_json::json!({
                "accounts": [
                    {"currency": "BTC", "available_balance": {"value": "1.5"}},
                    {"currency": "USD", "available_balance": {"value": 1000.0}},
                ],
                "cursor": "",
            }),
        )]);
        let out = client.list_accounts().await.unwrap();
        assert_eq!(out.len(), 2);
        assert_eq!(balance_for_currency(&out, "BTC"), 1.5);
        assert_eq!(balance_for_currency(&out, "USD"), 1000.0);
        assert_eq!(balance_for_currency(&out, "ETH"), 0.0);
        assert_eq!(
            client.transport.urls(),
            vec!["GET https://api.coinbase.com/api/v3/brokerage/accounts?limit=250".to_string()]
        );
    }

    #[tokio::test]
    async fn list_accounts_paginates_on_cursor() {
        let client = hmac_client(vec![
            (
                200,
                serde_json::json!({"accounts": [{"currency": "BTC"}], "cursor": "page2-cursor"}),
            ),
            (
                200,
                serde_json::json!({"accounts": [{"currency": "ETH"}], "cursor": ""}),
            ),
        ]);
        let out = client.list_accounts().await.unwrap();
        assert_eq!(out.len(), 2);
        assert_eq!(out[1]["currency"], "ETH");
        let urls = client.transport.urls();
        assert_eq!(urls.len(), 2);
        assert!(urls[1].ends_with("accounts?limit=250&cursor=page2-cursor"));
    }

    #[tokio::test]
    async fn list_products_extracts_array() {
        let client = hmac_client(vec![(
            200,
            serde_json::json!({"products": [{"product_id": "BTC-USD", "price": "50000"}]}),
        )]);
        let out = client.list_products(true).await.unwrap();
        assert_eq!(out.len(), 1);
        assert_eq!(out[0]["product_id"], "BTC-USD");
        assert_eq!(
            client.transport.urls(),
            vec!["GET https://api.coinbase.com/api/v3/brokerage/market/products".to_string()]
        );
        let empty = hmac_client(vec![(200, serde_json::json!({}))]);
        assert!(empty.list_products(true).await.unwrap().is_empty());
    }

    #[tokio::test]
    async fn list_products_serves_1h_catalog_cache() {
        // Item 2: Python's `list_products` caches the catalog 1h under the
        // global `public_all_products` key — a second call must not hit the
        // wire (the script holds no second response: a refetch errors), and
        // `bypass_cache` forces a fresh fetch like Python's `force_refresh`.
        let client = hmac_client(vec![
            (
                200,
                serde_json::json!({"products": [{"product_id": "BTC-USD"}]}),
            ),
            (
                200,
                serde_json::json!({"products": [{"product_id": "ETH-USD"}]}),
            ),
        ]);
        let first = client.list_products(false).await.unwrap();
        assert_eq!(first[0]["product_id"], "BTC-USD");
        let second = client.list_products(false).await.unwrap();
        assert_eq!(second[0]["product_id"], "BTC-USD");
        let fresh = client.list_products(true).await.unwrap();
        assert_eq!(fresh[0]["product_id"], "ETH-USD");
        assert_eq!(client.transport.calls.load(Ordering::SeqCst), 2);
        crate::portfolio_cache::global().delete(&crate::portfolio_cache::products_key());
    }

    #[tokio::test]
    async fn ticker_and_product_hit_shaped_endpoints() {
        let client = hmac_client(vec![
            (
                200,
                serde_json::json!({"best_bid": "100", "best_ask": "102", "price": "101"}),
            ),
            (200, serde_json::json!({"product_id": "ETH-BTC"})),
        ]);
        let ticker = client.get_ticker("ETH-BTC").await.unwrap();
        assert_eq!(ticker_mid_price(&ticker), Some(101.0));
        assert_eq!(ticker_last_price(&ticker), Some(101.0));
        client.get_product("ETH-BTC").await.unwrap();
        assert_eq!(
            client.transport.urls(),
            vec![
                "GET https://api.coinbase.com/api/v3/brokerage/market/products/ETH-BTC/ticker"
                    .to_string(),
                "GET https://api.coinbase.com/api/v3/brokerage/market/products/ETH-BTC".to_string(),
            ]
        );
    }

    #[test]
    fn ticker_price_guards_match_python() {
        assert_eq!(ticker_last_price(&serde_json::json!({})), None);
        assert_eq!(ticker_last_price(&serde_json::json!({"price": "0"})), None);
        assert_eq!(ticker_last_price(&serde_json::json!({"price": "-5"})), None);
        assert_eq!(ticker_mid_price(&serde_json::json!({})), None);
        assert_eq!(
            ticker_mid_price(&serde_json::json!({"best_bid": "0", "best_ask": "5"})),
            None
        );
        assert_eq!(balance_for_currency(&[], "BTC"), 0.0);
        assert_eq!(
            balance_for_currency(&[serde_json::json!({"currency": "BTC"})], "BTC"),
            0.0
        );
        assert!(!breakdown_has_asset(&serde_json::json!({}), "BTC"));
        assert_eq!(breakdown_balance(&serde_json::json!({}), "BTC"), 0.0);
    }

    #[tokio::test]
    async fn btc_balance_cdp_prefers_breakdown() {
        let client = cdp_client(vec![
            (
                200,
                serde_json::json!({"portfolios": [{"uuid": "u1", "name": "dflt"}]}),
            ),
            (
                200,
                serde_json::json!({"breakdown": {"spot_positions": [
                    {"asset": "BTC", "available_to_trade_crypto": "0.5"},
                ]}}),
            ),
        ]);
        assert_eq!(client.btc_balance().await.unwrap(), 0.5);
        let urls = client.transport.urls();
        assert_eq!(urls.len(), 2);
        assert!(urls[0].ends_with("/api/v3/brokerage/portfolios"));
        assert!(urls[1].ends_with("/api/v3/brokerage/portfolios/u1"));
        // Same script, ETH read: no ETH in breakdown or accounts list → 0.0.
        let eth_only = cdp_client(vec![
            (200, serde_json::json!({"portfolios": [{"uuid": "u1"}]})),
            (
                200,
                serde_json::json!({"breakdown": {"spot_positions": [
                    {"asset": "BTC", "available_to_trade_crypto": "0.5"},
                ]}}),
            ),
            (200, serde_json::json!({"accounts": [], "cursor": ""})),
        ]);
        assert_eq!(eth_only.eth_balance().await.unwrap(), (0.0, true));
    }

    #[tokio::test]
    async fn eth_balance_cdp_preserves_dust_in_every_wire_form() {
        // Live smoke 2026-11-21: Python returned 9.5081377e-09 ETH where Rust
        // returned 0.0. Dust must survive every wire form of the field.
        for raw in [
            serde_json::json!("0.0000000095081377"),
            serde_json::json!("9.5081377E-9"),
            serde_json::json!("9.5081377e-09"),
            serde_json::json!(9.5081377e-9),
        ] {
            let client = cdp_client(vec![
                (200, serde_json::json!({"portfolios": [{"uuid": "u1"}]})),
                (
                    200,
                    serde_json::json!({"breakdown": {"spot_positions": [
                        {"asset": "ETH", "available_to_trade_crypto": raw},
                    ]}}),
                ),
            ]);
            assert_eq!(
                client.eth_balance().await.unwrap(),
                (9.5081377e-9, true),
                "{raw}"
            );
        }
    }

    #[tokio::test]
    async fn eth_balance_cdp_failed_lookup_is_not_cacheable() {
        // Python returns 0.0 on a failed lookup but never caches it; the Rust
        // route caches any Ok value 60s, so a transient breakdown failure
        // must come back flagged non-cacheable.
        let client = cdp_client(vec![
            (500, serde_json::json!({"message": "boom"})),
            (500, serde_json::json!({"message": "boom"})),
        ]);
        assert_eq!(client.eth_balance().await.unwrap(), (0.0, false));
    }

    #[tokio::test]
    async fn eth_balance_cdp_dust_missing_from_breakdown_reads_accounts_list() {
        // Live prod 2026-11-21: Coinbase omits the dust ETH position from the
        // breakdown but the accounts list holds the wallet.
        let client = cdp_client(vec![
            (200, serde_json::json!({"portfolios": [{"uuid": "u1"}]})),
            (
                200,
                serde_json::json!({"breakdown": {"spot_positions": [
                    {"asset": "BTC", "available_to_trade_crypto": "0.5"},
                ]}}),
            ),
            (
                200,
                serde_json::json!({"accounts": [
                    {"currency": "ETH", "available_balance": {"value": "0.0000000095081377"}},
                ], "cursor": ""}),
            ),
        ]);
        assert_eq!(client.eth_balance().await.unwrap(), (9.5081377e-9, true));
    }

    #[tokio::test]
    async fn btc_balance_cdp_falls_back_to_accounts() {
        let client = cdp_client(vec![
            (500, serde_json::json!({"message": "boom"})),
            (
                200,
                serde_json::json!({"accounts": [
                    {"currency": "BTC", "available_balance": {"value": "2.0"}},
                ]}),
            ),
        ]);
        assert_eq!(client.btc_balance().await.unwrap(), 2.0);
    }

    #[tokio::test]
    async fn current_price_hmac_refuses_zero() {
        let client = hmac_client(vec![(200, serde_json::json!({"price": "50000.5"}))]);
        assert_eq!(client.current_price("BTC-USD").await.unwrap(), 50000.5);
        let zero = hmac_client(vec![(200, serde_json::json!({}))]);
        let err = zero.current_price("BTC-USD").await.unwrap_err();
        assert!(matches!(err, ExchangeError::Local(_)));
    }

    #[tokio::test]
    async fn current_price_cdp_uses_mid() {
        let client = cdp_client(vec![(
            200,
            serde_json::json!({"best_bid": "100", "best_ask": "102"}),
        )]);
        assert_eq!(client.current_price("ETH-BTC").await.unwrap(), 101.0);
        // Most-recent-trade fallback when bid/ask are missing (a different
        // product: the CDP price cache is global, so reusing ETH-BTC here
        // would serve the leg above's cached mid instead of this fixture).
        let trades = cdp_client(vec![(
            200,
            serde_json::json!({"trades": [{"price": "99.5"}]}),
        )]);
        assert_eq!(trades.current_price("LTC-BTC").await.unwrap(), 99.5);
    }

    /// Serializes the tests that assert against the process-global cache:
    /// trade invalidation clears shared prefixes, so two such tests must
    /// never interleave. Async-aware mutex: the guard is held across the
    /// mocked order calls below (clippy `await_holding_lock` clean).
    async fn cache_test_lock() -> tokio::sync::MutexGuard<'static, ()> {
        static LOCK: tokio::sync::Mutex<()> = tokio::sync::Mutex::const_new(());
        LOCK.lock().await
    }

    #[tokio::test]
    async fn market_order_invalidates_account_aggregate() {
        // Item 1: a trade between two aggregate reads must not serve the
        // 300s-stale value — placing an order drops this account's cached
        // balances and aggregates, like Python's post-trade
        // `invalidate_balance_cache` (buy_executor / sell_bookkeeping).
        let _guard = cache_test_lock().await;
        let acct = 200_001; // unique: the global cache is process-shared
        let cache = crate::portfolio_cache::global();
        let agg = crate::portfolio_cache::aggregate_usd_key(acct);
        let bal = crate::portfolio_cache::balance_key("BTC", acct);
        cache.set(agg.clone(), 100.0, crate::portfolio_cache::AGGREGATE_TTL);
        cache.set(bal.clone(), 1.5, crate::portfolio_cache::BALANCE_TTL);
        let creds = Credentials::Hmac {
            api_key: "k".to_string(),
            api_secret: "s".to_string(),
        };
        let client = CoinbaseClient::new(
            creds,
            Some(acct),
            MockTransport::new(vec![(200, serde_json::json!({"success": true}))]),
        );
        client
            .create_market_order("BTC-USD", "BUY", Some("0.001"), None, Some("t-1"))
            .await
            .unwrap();
        assert_eq!(cache.get(&agg), None);
        assert_eq!(cache.get(&bal), None);
    }

    #[tokio::test]
    async fn limit_order_invalidates_account_balances() {
        // Limit placements fill too — same post-trade invalidation.
        let _guard = cache_test_lock().await;
        let acct = 200_002;
        let cache = crate::portfolio_cache::global();
        let bal = crate::portfolio_cache::balance_key("USD", acct);
        let agg = crate::portfolio_cache::aggregate_btc_key(acct);
        cache.set(bal.clone(), 500.0, crate::portfolio_cache::BALANCE_TTL);
        cache.set(agg.clone(), 0.01, crate::portfolio_cache::AGGREGATE_TTL);
        let creds = Credentials::Hmac {
            api_key: "k".to_string(),
            api_secret: "s".to_string(),
        };
        let client = CoinbaseClient::new(
            creds,
            Some(acct),
            MockTransport::new(vec![(200, serde_json::json!({"success": true}))]),
        );
        client
            .create_limit_order(
                "BTC-USD",
                "BUY",
                "50000",
                Some("0.001"),
                None,
                "gtc",
                None,
                false,
                Some("t-2"),
            )
            .await
            .unwrap();
        assert_eq!(cache.get(&bal), None);
        assert_eq!(cache.get(&agg), None);
    }

    #[tokio::test]
    async fn unscoped_order_clears_global_scopes() {
        // No account scope: mirror Python's account-less
        // `invalidate_balance_cache(None)` — every scoped balance/aggregate
        // key goes, global market prices stay.
        let _guard = cache_test_lock().await;
        let cache = crate::portfolio_cache::global();
        let bal = crate::portfolio_cache::balance_key("BTC", 7);
        let agg = crate::portfolio_cache::aggregate_usd_key(8);
        let price = crate::portfolio_cache::price_key("BTC-USD");
        cache.set(bal.clone(), 1.0, crate::portfolio_cache::BALANCE_TTL);
        cache.set(agg.clone(), 2.0, crate::portfolio_cache::AGGREGATE_TTL);
        cache.set(price.clone(), 64000.0, crate::portfolio_cache::PRICE_TTL);
        let creds = Credentials::Hmac {
            api_key: "k".to_string(),
            api_secret: "s".to_string(),
        };
        let client = CoinbaseClient::new(
            creds,
            None,
            MockTransport::new(vec![(200, serde_json::json!({"success": true}))]),
        );
        client
            .create_market_order("BTC-USD", "BUY", Some("0.001"), None, Some("t-3"))
            .await
            .unwrap();
        assert_eq!(cache.get(&bal), None);
        assert_eq!(cache.get(&agg), None);
        assert_eq!(cache.get(&price), Some(64000.0));
        cache.delete(&price);
    }

    #[tokio::test]
    async fn rejected_order_keeps_cache() {
        // Validation rejects never reach the exchange (no trade), so the
        // cache is untouched — invalidation happens on Ok only.
        let _guard = cache_test_lock().await;
        let acct = 200_004;
        let cache = crate::portfolio_cache::global();
        let agg = crate::portfolio_cache::aggregate_usd_key(acct);
        cache.set(agg.clone(), 100.0, crate::portfolio_cache::AGGREGATE_TTL);
        let client = hmac_client(vec![]);
        let _ = client
            .create_market_order("BTC-USD", "BUY", None, Some("0"), Some("t-4"))
            .await
            .unwrap_err();
        assert!(client.transport.urls().is_empty());
        assert_eq!(cache.get(&agg), Some(100.0));
        cache.delete(&agg);
    }

    #[tokio::test]
    async fn current_price_cdp_serves_60s_price_cache() {
        // Item 3: Python's CDP `get_current_price` caches 60s under
        // `price_`; a second read must not hit the wire even when upstream
        // moved (the script holds no second response — a refetch errors).
        let client = cdp_client(vec![(
            200,
            serde_json::json!({"best_bid": "100", "best_ask": "102"}),
        )]);
        assert_eq!(client.current_price("AVAX-USD").await.unwrap(), 101.0);
        assert_eq!(client.current_price("AVAX-USD").await.unwrap(), 101.0);
        assert_eq!(client.transport.calls.load(Ordering::SeqCst), 1);
        assert_eq!(
            crate::portfolio_cache::global().get(&crate::portfolio_cache::price_key("AVAX-USD")),
            Some(101.0)
        );
    }

    #[test]
    fn stable_pair_shortcut_matches_python() {
        assert_eq!(stable_pair_price("USDC-USD"), Some(1.0));
        assert_eq!(stable_pair_price("usdt-usd"), Some(1.0));
        assert_eq!(stable_pair_price("BTC-USD"), None);
        assert_eq!(stable_pair_price("ETH-BTC"), None);
        assert_eq!(stable_pair_price("BTCUSD"), None);
    }

    #[tokio::test]
    async fn stable_pair_skips_ticker() {
        let client = cdp_client(vec![]);
        assert_eq!(client.current_price("USDC-USD").await.unwrap(), 1.0);
        assert!(client.transport.urls().is_empty());
    }

    #[test]
    fn client_carries_account_scope() {
        let creds = Credentials::Hmac {
            api_key: "k".to_string(),
            api_secret: "s".to_string(),
        };
        let t = MockTransport::new(vec![]);
        let client = CoinbaseClient::new(creds, Some(42), t);
        assert_eq!(client.account_id, Some(42));
        assert_eq!(client.auth_type(), AuthType::Hmac);
    }

    // ===== Spot order write path (port of `order_api.py`) =====
    // Request bodies below were recorded from the Python authority by
    // replaying `create_market_order` / `create_limit_order` /
    // `cancel_order` / `get_order` against a stub `request_func` and
    // capturing (method, endpoint, data). Response fixtures mirror the
    // shapes Python callers observe (`success_response` / `error_response`
    // on place, `results` on batch cancel, `order` wrapper on get).

    fn last_body(client: &CoinbaseClient<MockTransport>) -> Value {
        let bodies = client.transport.bodies();
        assert_eq!(bodies.len(), 1);
        serde_json::from_str(bodies[0].as_ref().expect("write calls send a body")).unwrap()
    }

    #[tokio::test]
    async fn place_market_order_posts_python_shaped_body() {
        let client = hmac_client(vec![(
            200,
            serde_json::json!({
                "success": true,
                "success_response": {"order_id": "order-abc-123", "status": "FILLED"},
                "error_response": {},
            }),
        )]);
        let out = client
            .create_market_order("BTC-USD", "BUY", Some("0.00100000"), None, Some("fix-id-1"))
            .await
            .unwrap();
        assert_eq!(out["success_response"]["order_id"], "order-abc-123");
        assert_eq!(
            client.transport.urls(),
            vec!["POST https://api.coinbase.com/api/v3/brokerage/orders".to_string()]
        );
        assert_eq!(
            last_body(&client),
            serde_json::json!({
                "client_order_id": "fix-id-1",
                "product_id": "BTC-USD",
                "side": "BUY",
                "order_configuration": {"market_market_ioc": {"base_size": "0.00100000"}},
            })
        );
    }

    #[tokio::test]
    async fn place_market_order_funds_variant_uses_quote_size() {
        let client = hmac_client(vec![(200, serde_json::json!({"success": true}))]);
        client
            .create_market_order("BTC-USD", "BUY", None, Some("50.00"), Some("fix-id-9"))
            .await
            .unwrap();
        assert_eq!(
            last_body(&client)["order_configuration"],
            serde_json::json!({"market_market_ioc": {"quote_size": "50.00"}})
        );
    }

    #[tokio::test]
    async fn place_market_order_requires_size_or_funds() {
        let client = hmac_client(vec![]);
        let err = client
            .create_market_order("BTC-USD", "BUY", None, None, Some("fix-id-1"))
            .await
            .unwrap_err();
        assert!(matches!(err, ExchangeError::Local(_)));
        assert!(client.transport.urls().is_empty());
    }

    #[tokio::test]
    async fn place_market_order_empty_size_is_missing() {
        // Python truthiness: "" falls through like None (never submits empty base_size).
        let client = hmac_client(vec![]);
        let err = client
            .create_market_order("BTC-USD", "BUY", Some(""), None, Some("fix-id-2"))
            .await
            .unwrap_err();
        assert!(matches!(err, ExchangeError::Local(_)));
        assert!(client.transport.urls().is_empty());
    }

    #[tokio::test]
    async fn place_market_order_empty_funds_is_missing() {
        let client = hmac_client(vec![]);
        let err = client
            .create_market_order("BTC-USD", "BUY", None, Some(""), Some("fix-id-3"))
            .await
            .unwrap_err();
        assert!(matches!(err, ExchangeError::Local(_)));
        assert!(client.transport.urls().is_empty());
    }

    #[tokio::test]
    async fn place_limit_order_empty_size_is_missing() {
        let client = hmac_client(vec![]);
        let err = client
            .create_limit_order(
                "BTC-USD",
                "BUY",
                "50000",
                Some(""),
                None,
                "gtc",
                None,
                false,
                Some("fix-id-4"),
            )
            .await
            .unwrap_err();
        assert!(matches!(err, ExchangeError::Local(_)));
        assert!(client.transport.urls().is_empty());
    }

    #[tokio::test]
    async fn place_reject_insufficient_funds_passes_through() {
        // Coinbase reports rejects as 200 + success:false (mirrors the
        // `error_response.message == INSUFFICIENT_FUND` shape the Python
        // trading router branches on).
        let client = hmac_client(vec![(
            200,
            serde_json::json!({
                "success": false,
                "failure_reason": "UNKNOWN_FAILURE_REASON",
                "success_response": {},
                "error_response": {"message": "INSUFFICIENT_FUND"},
            }),
        )]);
        let out = client
            .create_market_order("BTC-USD", "BUY", None, Some("999999.00"), Some("fix-id-1"))
            .await
            .unwrap();
        assert_eq!(out["success"], false);
        assert_eq!(out["error_response"]["message"], "INSUFFICIENT_FUND");
    }

    // ===== Write-client validation guards (fail-closed, pre-wiring gate) =====
    // Python authority (`backend/app/coinbase_api/order_api.py`): truthiness
    // on size/funds, `float()` parse, product-precision quantize-DOWN; the
    // services layer rejects non-positive sizes. This unwired client enforces
    // the union at its boundary so a future wiring cannot submit
    // NaN/Inf/negative/zero amounts or misattributed errors.

    fn local_msg(err: &ExchangeError) -> &str {
        match err {
            ExchangeError::Local(m) => m,
            other => panic!("expected Local error, got {other}"),
        }
    }

    #[tokio::test]
    async fn market_rejects_nonfinite_and_nonpositive_funds() {
        for bad in ["nan", "inf", "-inf", "-100", "0", "0.00", "abc"] {
            let client = hmac_client(vec![]);
            let err = client
                .create_market_order("BTC-USD", "BUY", None, Some(bad), Some("fix-id-1"))
                .await
                .unwrap_err();
            assert!(
                local_msg(&err).contains("invalid funds amount"),
                "funds {bad:?} got: {err}"
            );
            assert!(client.transport.urls().is_empty());
        }
    }

    #[tokio::test]
    async fn market_rejects_nonfinite_and_nonpositive_size() {
        for bad in ["nan", "inf", "-5", "0", "abc"] {
            let client = hmac_client(vec![]);
            let err = client
                .create_market_order("BTC-USD", "BUY", Some(bad), None, Some("fix-id-1"))
                .await
                .unwrap_err();
            assert!(
                local_msg(&err).contains("invalid size amount"),
                "size {bad:?} got: {err}"
            );
            assert!(client.transport.urls().is_empty());
        }
    }

    #[tokio::test]
    async fn limit_rejects_nonfinite_and_nonpositive_funds() {
        for bad in ["nan", "inf", "-100", "0", "abc"] {
            let client = hmac_client(vec![]);
            let err = client
                .create_limit_order(
                    "BTC-USD",
                    "BUY",
                    "50000",
                    None,
                    Some(bad),
                    "gtc",
                    None,
                    false,
                    Some("fix-id-1"),
                )
                .await
                .unwrap_err();
            assert!(
                local_msg(&err).contains("invalid funds amount"),
                "funds {bad:?} got: {err}"
            );
            assert!(client.transport.urls().is_empty());
        }
    }

    #[tokio::test]
    async fn limit_rejects_bad_price_even_when_size_given() {
        for bad in ["nan", "inf", "-5", "0", "abc"] {
            let client = hmac_client(vec![]);
            let err = client
                .create_limit_order(
                    "BTC-USD",
                    "BUY",
                    bad,
                    Some("0.01"),
                    None,
                    "gtc",
                    None,
                    false,
                    Some("fix-id-1"),
                )
                .await
                .unwrap_err();
            assert!(
                local_msg(&err).contains("invalid limit price"),
                "price {bad:?} got: {err}"
            );
            assert!(client.transport.urls().is_empty());
        }
    }

    #[tokio::test]
    async fn limit_funds_with_unparsable_price_reports_price_not_missing_size() {
        let client = hmac_client(vec![]);
        let err = client
            .create_limit_order(
                "BTC-USD",
                "BUY",
                "abc",
                None,
                Some("100"),
                "gtc",
                None,
                false,
                Some("fix-id-1"),
            )
            .await
            .unwrap_err();
        assert!(
            local_msg(&err).contains("invalid limit price"),
            "got: {err}"
        );
        assert!(client.transport.urls().is_empty());
    }

    #[tokio::test]
    async fn limit_funds_formats_base_to_product_precision() {
        // Mirrors `format_base_amount_for_product` quantize-DOWN + 8-decimal
        // shape for 8-decimal products (the Python default and seed norm):
        // 10/3 floors to 3.33333333, never the raw f64 quotient.
        for (funds, price, want) in [
            ("100", "50000", "0.00200000"),
            ("10", "3", "3.33333333"),
            ("100", "333.333", "0.30000030"),
        ] {
            let client = hmac_client(vec![(200, serde_json::json!({"success": true}))]);
            client
                .create_limit_order(
                    "BTC-USD",
                    "BUY",
                    price,
                    None,
                    Some(funds),
                    "gtc",
                    None,
                    false,
                    Some("fix-id-1"),
                )
                .await
                .unwrap();
            assert_eq!(
                last_body(&client)["order_configuration"]["limit_limit_gtc"]["base_size"],
                serde_json::json!(want),
                "funds={funds} price={price}"
            );
        }
    }

    #[tokio::test]
    async fn limit_applies_product_precision_at_both_sites() {
        // XLM-BTC: base_increment "1" (precision 0) — funds convert to a
        // whole number with no decimals; quote_decimals 8 pads the price.
        let client = hmac_client(vec![(200, serde_json::json!({"success": true}))]);
        client
            .create_limit_order(
                "XLM-BTC",
                "BUY",
                "2",
                None,
                Some("10"),
                "gtc",
                None,
                false,
                Some("fix-id-1"),
            )
            .await
            .unwrap();
        let cfg = &last_body(&client)["order_configuration"]["limit_limit_gtc"];
        assert_eq!(cfg["base_size"], serde_json::json!("5"));
        assert_eq!(cfg["limit_price"], serde_json::json!("2.00000000"));

        // DASH-BTC: quote_decimals 6 — limit price floors to 6, never up.
        // `size` passthrough is untouched by this port.
        let dash = hmac_client(vec![(200, serde_json::json!({"success": true}))]);
        dash.create_limit_order(
            "DASH-BTC",
            "BUY",
            "0.00010174",
            Some("1.0"),
            None,
            "gtc",
            None,
            false,
            Some("fix-id-2"),
        )
        .await
        .unwrap();
        let cfg = &last_body(&dash)["order_configuration"]["limit_limit_gtc"];
        assert_eq!(cfg["limit_price"], serde_json::json!("0.000101"));
        assert_eq!(cfg["base_size"], serde_json::json!("1.0"));

        // Unknown product: 8-decimal fallback exactly like Python, floored.
        let unk = hmac_client(vec![(200, serde_json::json!({"success": true}))]);
        unk.create_limit_order(
            "FOO-BAR",
            "BUY",
            "3",
            None,
            Some("10"),
            "gtc",
            None,
            false,
            Some("fix-id-3"),
        )
        .await
        .unwrap();
        let cfg = &last_body(&unk)["order_configuration"]["limit_limit_gtc"];
        assert_eq!(cfg["base_size"], serde_json::json!("3.33333333"));
        assert_eq!(cfg["limit_price"], serde_json::json!("3.00000000"));
    }

    #[tokio::test]
    async fn place_invalid_product_maps_to_status() {
        let client = hmac_client(vec![(
            400,
            serde_json::json!({
                "success": false,
                "error_response": {"error": "INVALID_PRODUCT_ID", "message": "Invalid product id BAD-USD"},
                "success_response": {},
            }),
        )]);
        let err = client
            .create_market_order("BAD-USD", "BUY", Some("1.0"), None, Some("fix-id-1"))
            .await
            .unwrap_err();
        assert!(matches!(err, ExchangeError::Status(400, _)));
    }

    #[test]
    fn client_order_id_generated_and_validated() {
        let generated = resolve_client_order_id(None).unwrap();
        let (ms, rand) = generated
            .split_once('-')
            .expect("generated id has ms-rand shape");
        assert!(ms.parse::<u64>().is_ok());
        assert_eq!(rand.len(), 32);
        assert!(rand.chars().all(|c| c.is_ascii_hexdigit()));
        assert_eq!(
            resolve_client_order_id(Some("fix-id-1")).unwrap(),
            "fix-id-1"
        );
        for bad in ["", "has space", "bang!", "x".repeat(129).as_str()] {
            assert!(
                matches!(
                    resolve_client_order_id(Some(bad)),
                    Err(ExchangeError::Local(_))
                ),
                "rejects {bad:?}"
            );
        }
    }

    #[tokio::test]
    async fn invalid_client_order_id_sends_no_request() {
        let client = hmac_client(vec![]);
        let err = client
            .create_market_order("BTC-USD", "BUY", Some("1.0"), None, Some("no good"))
            .await
            .unwrap_err();
        assert!(matches!(err, ExchangeError::Local(_)));
        assert!(client.transport.urls().is_empty());
    }

    #[tokio::test]
    async fn place_limit_gtc_and_gtd_match_python_shapes() {
        let client = hmac_client(vec![
            (200, serde_json::json!({"success": true})),
            (200, serde_json::json!({"success": true})),
        ]);
        client
            .create_limit_order(
                "ETH-USD",
                "SELL",
                "2500.00",
                Some("0.50000000"),
                None,
                "gtc",
                None,
                false,
                Some("fix-id-2"),
            )
            .await
            .unwrap();
        assert_eq!(
            last_body(&client),
            serde_json::json!({
                "client_order_id": "fix-id-2",
                "product_id": "ETH-USD",
                "side": "SELL",
                "order_configuration": {"limit_limit_gtc": {
                    "limit_price": "2500.00", "post_only": false, "base_size": "0.50000000",
                }},
            })
        );
        client
            .create_limit_order(
                "ETH-USD",
                "BUY",
                "2400.00",
                Some("0.25000000"),
                None,
                "gtd",
                Some("2026-01-02T03:04:05Z"),
                true,
                Some("fix-id-3"),
            )
            .await
            .unwrap();
        let bodies = client.transport.bodies();
        let gtd: Value = serde_json::from_str(bodies[1].as_ref().unwrap()).unwrap();
        assert_eq!(
            gtd["order_configuration"],
            serde_json::json!({"limit_limit_gtd": {
                "limit_price": "2400.00", "end_time": "2026-01-02T03:04:05Z",
                "post_only": true, "base_size": "0.25000000",
            }})
        );
    }

    #[tokio::test]
    async fn place_limit_gtd_requires_end_time() {
        let client = hmac_client(vec![]);
        let err = client
            .create_limit_order(
                "ETH-USD",
                "BUY",
                "2400.00",
                Some("0.25"),
                None,
                "gtd",
                None,
                false,
                None,
            )
            .await
            .unwrap_err();
        assert!(matches!(err, ExchangeError::Local(_)));
        assert!(client.transport.urls().is_empty());
    }

    #[tokio::test]
    async fn get_order_unwraps_order_key_like_python() {
        let client = hmac_client(vec![(
            200,
            serde_json::json!({"order": {"order_id": "order-abc-123", "status": "FILLED"}}),
        )]);
        let out = client.get_order("order-abc-123").await.unwrap();
        assert_eq!(out["status"], "FILLED");
        assert_eq!(
            client.transport.urls(),
            vec![
                "GET https://api.coinbase.com/api/v3/brokerage/orders/historical/order-abc-123"
                    .to_string()
            ]
        );
        let bare = hmac_client(vec![(200, serde_json::json!({"order_id": "x"}))]);
        assert_eq!(bare.get_order("x").await.unwrap()["order_id"], "x");
    }

    #[tokio::test]
    async fn get_unknown_order_maps_to_status() {
        let client = hmac_client(vec![(404, serde_json::json!({"message": "not found"}))]);
        let err = client.get_order("nope").await.unwrap_err();
        assert!(matches!(err, ExchangeError::Status(404, _)));
    }

    #[tokio::test]
    async fn cancel_order_posts_batch_cancel() {
        let client = hmac_client(vec![(
            200,
            serde_json::json!({"results": [{"order_id": "order-abc-123", "success": true}]}),
        )]);
        let out = client.cancel_order("order-abc-123").await.unwrap();
        assert!(out["results"][0]["success"].as_bool().unwrap());
        assert_eq!(
            client.transport.urls(),
            vec!["POST https://api.coinbase.com/api/v3/brokerage/orders/batch_cancel".to_string()]
        );
        assert_eq!(
            last_body(&client),
            serde_json::json!({"order_ids": ["order-abc-123"]})
        );
    }

    #[tokio::test]
    async fn cancel_unknown_order_surfaces_failure_shape() {
        let client = hmac_client(vec![(
            200,
            serde_json::json!({"results": [{
                "order_id": "nope", "success": false,
                "failure_reason": "UNKNOWN_CANCEL_ORDER_ERROR",
            }]}),
        )]);
        let out = client.cancel_order("nope").await.unwrap();
        assert_eq!(out["results"][0]["success"], false);
    }

    #[tokio::test]
    async fn cancel_orders_empty_short_circuits_like_python() {
        let client = hmac_client(vec![]);
        let out = client.cancel_orders(&[]).await.unwrap();
        assert_eq!(out, serde_json::json!({"results": []}));
        assert!(client.transport.urls().is_empty());
    }

    const TEST_KEY_NAME: &str = "test-key-name";
    const TEST_PRIVATE_PEM: &str = "-----BEGIN PRIVATE KEY-----\nMIGHAgEAMBMGByqGSM49AgEGCCqGSM49AwEHBG0wawIBAQQgXW1ek6QOq0w2MbJn\nkEdhNcIaq6mflmCJdmkoIvr4gkShRANCAAQX2yAlK3d9355dtYNOsSTE7Paf/eaG\nNov5NvGmRBl51Q35yINLDs8OXLKdPMew6z4iW/b56kerGh2+oqlnPdFm\n-----END PRIVATE KEY-----";
    const TEST_PUBLIC_PEM: &str = "-----BEGIN PUBLIC KEY-----\nMFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEF9sgJSt3fd+eXbWDTrEkxOz2n/3m\nhjaL+TbxpkQZedUN+ciDSw7PDlyynTzHsOs+Ilv2+epHqxodvqKpZz3RZg==\n-----END PUBLIC KEY-----";
    // Test-only SEC1 key pair (generated locally via
    // `openssl ecparam -genkey -name prime256v1`; never a live key).
    const TEST_SEC1_PRIVATE_PEM: &str = "-----BEGIN EC PRIVATE KEY-----\nMHcCAQEEIOjGz/HeCTitBnSh0AYJ+YOcksnWHJQu4KBC/+AjLUdooAoGCCqGSM49\nAwEHoUQDQgAEQIYGEtCYajhlpXm5NEOIfEYV5PgwfCmBxcIMPsouNOm7NNYBPSrZ\n5l3dJR+RGJ7dB244yI4/dHbXYg1xF4xGTQ==\n-----END EC PRIVATE KEY-----";
    const TEST_SEC1_PUBLIC_PEM: &str = "-----BEGIN PUBLIC KEY-----\nMFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEQIYGEtCYajhlpXm5NEOIfEYV5Pgw\nfCmBxcIMPsouNOm7NNYBPSrZ5l3dJR+RGJ7dB244yI4/dHbXYg1xF4xGTQ==\n-----END PUBLIC KEY-----";
}
