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
fn hmac_sha256(key: &[u8], msg: &[u8]) -> [u8; 32] {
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
#[allow(async_fn_in_trait)]
#[cfg_attr(test, allow(dead_code))]
pub trait Transport: Send + Sync {
    async fn send(
        &self,
        method: &str,
        url: &str,
        headers: &HashMap<String, String>,
        body: Option<&str>,
    ) -> Result<(u16, Value), ExchangeError>;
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
    }

    impl MockTransport {
        fn new(script: Vec<(u16, Value)>) -> Self {
            Self {
                script: Mutex::new(script),
                calls: AtomicUsize::new(0),
                seen_auth: Mutex::new(Vec::new()),
            }
        }
    }

    impl Transport for MockTransport {
        async fn send(
            &self,
            _method: &str,
            _url: &str,
            headers: &HashMap<String, String>,
            _body: Option<&str>,
        ) -> Result<(u16, Value), ExchangeError> {
            self.calls.fetch_add(1, Ordering::SeqCst);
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

    const TEST_KEY_NAME: &str = "test-key-name";
    const TEST_PRIVATE_PEM: &str = "-----BEGIN PRIVATE KEY-----\nMIGHAgEAMBMGByqGSM49AgEGCCqGSM49AwEHBG0wawIBAQQgXW1ek6QOq0w2MbJn\nkEdhNcIaq6mflmCJdmkoIvr4gkShRANCAAQX2yAlK3d9355dtYNOsSTE7Paf/eaG\nNov5NvGmRBl51Q35yINLDs8OXLKdPMew6z4iW/b56kerGh2+oqlnPdFm\n-----END PRIVATE KEY-----";
    const TEST_PUBLIC_PEM: &str = "-----BEGIN PUBLIC KEY-----\nMFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEF9sgJSt3fd+eXbWDTrEkxOz2n/3m\nhjaL+TbxpkQZedUN+ciDSw7PDlyynTzHsOs+Ilv2+epHqxodvqKpZz3RZg==\n-----END PUBLIC KEY-----";
    // Test-only SEC1 key pair (generated locally via
    // `openssl ecparam -genkey -name prime256v1`; never a live key).
    const TEST_SEC1_PRIVATE_PEM: &str = "-----BEGIN EC PRIVATE KEY-----\nMHcCAQEEIOjGz/HeCTitBnSh0AYJ+YOcksnWHJQu4KBC/+AjLUdooAoGCCqGSM49\nAwEHoUQDQgAEQIYGEtCYajhlpXm5NEOIfEYV5PgwfCmBxcIMPsouNOm7NNYBPSrZ\n5l3dJR+RGJ7dB244yI4/dHbXYg1xF4xGTQ==\n-----END EC PRIVATE KEY-----";
    const TEST_SEC1_PUBLIC_PEM: &str = "-----BEGIN PUBLIC KEY-----\nMFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEQIYGEtCYajhlpXm5NEOIfEYV5Pgw\nfCmBxcIMPsouNOm7NNYBPSrZ5l3dJR+RGJ7dB244yI4/dHbXYg1xF4xGTQ==\n-----END PUBLIC KEY-----";
}
