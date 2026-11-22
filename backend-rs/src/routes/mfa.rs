//! Port of app/auth_routers/{mfa_totp_router, mfa_email_router,
//! device_trust_router}.py — the 12 `/api/auth/mfa/*` routes.
//!
//! Security mirroring notes (checked against the Python sources):
//! - TOTP verification is `pyotp.TOTP(secret).verify(code, valid_window=1)`:
//!   SHA-1, 30 s steps, counters -1/0/+1 around `floor(now / 30)`.
//! - Email codes/links are single-use (`used_at` set on first success) and
//!   expiry-checked against `utcnow()`.
//! - MFA attempts are rate-limited 5 per 300 s keyed by the raw token string,
//!   429 `"Too many MFA attempts. Please login again."` (no `Retry-After`).
//! - Status codes distinguish bad codes (401) from unknown devices (404)
//!   from locked-out/rate-limited (429) exactly like Python; the messages
//!   below are byte-identical to the Python `detail` strings.
//! - Secrets, seeds, codes, and passwords are never logged.

use std::collections::HashMap;
use std::net::SocketAddr;
use std::sync::{LazyLock, Mutex};
use std::time::Instant;

use axum::extract::{ConnectInfo, Path, State};
use axum::http::{HeaderMap, StatusCode};
use axum::routing::{delete, get, post};
use axum::{Json, Router};
use chrono::NaiveDateTime;
use hmac::{Hmac, KeyInit, Mac};
use serde_json::{Map, Value, json};
use sha1::Sha1;
use sqlx::PgPool;

use crate::AppState;
use crate::auth::{CurrentUser, decode_token, load_rbac, python_int};
use crate::error::{ApiError, ApiResult};
use crate::params::Params;
use crate::pytime::{isoformat, opt_iso, utcnow};

/// Handler-raised 401 (an `HTTPException` from route code, e.g. a bad TOTP
/// code or a dead MFA token). Unlike the auth extractor, FastAPI sends no
/// `WWW-Authenticate: Bearer` challenge on these.
pub(crate) fn auth_failed(detail: impl Into<String>) -> ApiError {
    ApiError::new(StatusCode::UNAUTHORIZED, detail)
}

pub fn router() -> Router<AppState> {
    Router::new()
        .route("/api/auth/mfa/setup", post(mfa_setup))
        .route("/api/auth/mfa/verify-setup", post(mfa_verify_setup))
        .route("/api/auth/mfa/disable", post(mfa_disable))
        .route("/api/auth/mfa/verify", post(mfa_verify))
        .route(
            "/api/auth/mfa/verify-email-code",
            post(mfa_verify_email_code),
        )
        .route(
            "/api/auth/mfa/verify-email-link",
            post(mfa_verify_email_link),
        )
        .route("/api/auth/mfa/email/enable", post(mfa_email_enable))
        .route("/api/auth/mfa/email/disable", post(mfa_email_disable))
        .route("/api/auth/mfa/resend-email", post(mfa_resend_email))
        .route("/api/auth/mfa/devices", get(list_trusted_devices))
        .route(
            "/api/auth/mfa/devices/{device_id}",
            delete(revoke_trusted_device),
        )
        .route("/api/auth/mfa/devices", delete(revoke_all_trusted_devices))
}

// ---------------------------------------------------------------------------
// Rate limiting (mirrors rate_limiters._check/_record_mfa_rate_limit)
// ---------------------------------------------------------------------------

/// `rate_limit_backend._LIMITS["mfa"]`: 5 attempts per 300 s, keyed by the
/// raw token string. Process-global like Python's module-level dict.
const MFA_MAX_ATTEMPTS: usize = 5;
const MFA_WINDOW_SECS: u64 = 300;

static MFA_ATTEMPTS: LazyLock<Mutex<HashMap<String, Vec<Instant>>>> =
    LazyLock::new(|| Mutex::new(HashMap::new()));

fn prune_locked(store: &mut HashMap<String, Vec<Instant>>, key: &str) {
    if let Some(times) = store.get_mut(key) {
        times.retain(|t| t.elapsed().as_secs() < MFA_WINDOW_SECS);
        if times.is_empty() {
            store.remove(key);
        }
    }
}

fn check_mfa_rate_limit(token: &str) -> ApiResult<()> {
    let mut store = MFA_ATTEMPTS
        .lock()
        .map_err(|_| ApiError::internal("mfa limiter"))?;
    prune_locked(&mut store, token);
    if store
        .get(token)
        .is_some_and(|t| t.len() >= MFA_MAX_ATTEMPTS)
    {
        return Err(ApiError::too_many_requests(
            "Too many MFA attempts. Please login again.",
        ));
    }
    Ok(())
}

fn record_mfa_attempt(token: &str) {
    if let Ok(mut store) = MFA_ATTEMPTS.lock() {
        store
            .entry(token.to_string())
            .or_default()
            .push(Instant::now());
    }
}

// ---------------------------------------------------------------------------
// TOTP (mirrors pyotp: base32 secret, SHA-1, 30 s step, 6 digits)
// ---------------------------------------------------------------------------

const B32_ALPHABET: &[u8; 32] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZ234567";

/// `base64.b32decode(secret, casefold=True)`: ASCII-only, uppercased,
/// length a multiple of 8, valid trailing padding, valid alphabet.
/// Anything else raised `binascii.Error` in Python (a 500); here it is `Err`.
fn b32_decode(secret: &str) -> Result<Vec<u8>, ()> {
    if !secret.is_ascii() {
        return Err(());
    }
    let upper = secret.to_ascii_uppercase();
    let s = upper.as_bytes();
    if !s.len().is_multiple_of(8) {
        return Err(());
    }
    let full = s.iter().filter(|b| **b != b'=').count();
    let pad = s.len() - full;
    if !matches!(pad, 0 | 1 | 3 | 4 | 6) {
        return Err(());
    }
    if s[..full].contains(&b'=') {
        return Err(());
    }
    let val = |b: u8| -> Result<u64, ()> {
        B32_ALPHABET
            .iter()
            .position(|c| *c == b)
            .map(|v| v as u64)
            .ok_or(())
    };
    let mut acc: u64 = 0;
    let mut have = 0u32;
    let mut out = Vec::with_capacity(s.len() / 8 * 5);
    for b in &s[..full] {
        acc = (acc << 5) | val(*b)?;
        have += 5;
        while have >= 8 {
            have -= 8;
            out.push((acc >> have) as u8);
            acc &= (1 << have) - 1;
        }
    }
    Ok(out)
}

fn b32_encode(raw: &[u8]) -> String {
    let mut out = String::with_capacity((raw.len() * 8).div_ceil(5));
    let mut bits: u32 = 0;
    let mut have = 0;
    for b in raw {
        bits = (bits << 8) | u32::from(*b);
        have += 8;
        while have >= 5 {
            have -= 5;
            out.push(B32_ALPHABET[((bits >> have) & 31) as usize] as char);
        }
    }
    if have > 0 {
        out.push(B32_ALPHABET[((bits << (5 - have)) & 31) as usize] as char);
    }
    out
}

/// RFC 4226 HOTP, 6 digits, zero-padded.
fn hotp(key: &[u8], counter: u64) -> String {
    let mut mac = Hmac::<Sha1>::new_from_slice(key).expect("hmac takes any key size");
    mac.update(&counter.to_be_bytes());
    let digest = mac.finalize().into_bytes();
    let o = (digest[19] & 0x0f) as usize;
    let code =
        u32::from_be_bytes([digest[o], digest[o + 1], digest[o + 2], digest[o + 3]]) & 0x7fff_ffff;
    format!("{:06}", code % 1_000_000)
}

/// `pyotp.TOTP(secret).verify(code, valid_window=1)` at `now_secs`.
/// `Err` = undecodable secret (a 500 in Python); `Ok(false)` = bad code.
fn totp_verify(secret: &str, code: &str, now_secs: u64) -> Result<bool, ()> {
    let key = b32_decode(secret)?;
    let step = now_secs / 30;
    for offset in [-1_i64, 0, 1] {
        let counter = step.wrapping_add_signed(offset);
        if hotp(&key, counter) == code {
            return Ok(true);
        }
    }
    Ok(false)
}

const MFA_VERIFY_BUCKET: &str = "mfa_verify";

/// Python's `_MFA_MAX_FAILURES` / `_MFA_LOCKOUT_WINDOW` for `verify_mfa`.
/// Records a failed code (the 5th within 900 s is a 429, not a 403).
pub(crate) fn record_mfa_verify_failure(user_id: i32) -> ApiResult<()> {
    crate::ratelimit::record_user_failure(
        user_id,
        MFA_VERIFY_BUCKET,
        5,
        900.0,
        "Too many invalid MFA attempts. Please try again later.",
    )
}

pub(crate) fn clear_mfa_verify_failures(user_id: i32) {
    crate::ratelimit::clear_user_failures(user_id, MFA_VERIFY_BUCKET);
}

/// TOTP branch of `auth.mfa_verification.verify_mfa`: empty/missing code is
/// 403 "MFA code required" (not counted as a failure); the stored (Fernet)
/// secret is decrypted and the code checked with `valid_window=1`; a mismatch
/// records a failure and is 403 "Invalid MFA code" (429 at the 5th); success
/// clears the failure count.
pub(crate) fn verify_totp_action_code(
    user_id: i32,
    stored_secret: &str,
    code: Option<&str>,
    encryption_key: &str,
    now_secs: u64,
) -> ApiResult<()> {
    let Some(code) = code.filter(|c| !c.is_empty()) else {
        return Err(ApiError::forbidden("MFA code required"));
    };
    let secret = decrypt_value(stored_secret, encryption_key)?;
    let ok = totp_verify(&secret, code, now_secs)
        .map_err(|()| ApiError::internal("invalid TOTP secret"))?;
    if ok {
        clear_mfa_verify_failures(user_id);
        Ok(())
    } else {
        record_mfa_verify_failure(user_id)?;
        Err(ApiError::forbidden("Invalid MFA code"))
    }
}

pub(crate) fn totp_now_secs() -> u64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0)
}

/// `pyotp.random_base32()`: 32 chars uniform over the base32 alphabet
/// (equivalent distribution to 20 random bytes, base32-encoded, no padding).
fn random_base32_secret() -> String {
    let mut bytes = [0u8; 20];
    rand::fill(&mut bytes);
    b32_encode(&bytes)
}

// ---------------------------------------------------------------------------
// Provisioning URI + QR (mirrors pyotp.utils.build_uri + qrcode)
// ---------------------------------------------------------------------------

/// `urllib.parse.quote` with `safe="/"`: keep unreserved marks and `/`.
fn pct_encode(s: &str, keep_slash: bool) -> String {
    const KEEP: &[u8] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.-~";
    let mut out = String::new();
    for b in s.as_bytes() {
        if KEEP.contains(b) || (keep_slash && *b == b'/') {
            out.push(*b as char);
        } else {
            out.push_str(&format!("%{b:02X}"));
        }
    }
    out
}

/// `totp.provisioning_uri(name=email, issuer_name=brand shortName)`.
/// `urlencode` uses quote_plus with `+` rewritten to `%20`, so values keep
/// no extra characters versus `quote(safe="")`.
fn provisioning_uri(email: &str, issuer: &str, secret: &str) -> String {
    let label = format!("{}:{}", pct_encode(issuer, true), pct_encode(email, true));
    format!(
        "otpauth://totp/{}?secret={}&issuer={}",
        label,
        secret,
        pct_encode(issuer, false)
    )
}

/// QR PNG for the provisioning URI. Python uses `qrcode.QRCode(version=1,
/// box_size=6, border=2)` + PIL PNG; exact bytes differ by renderer, so the
/// parity suite only asserts the field is present (the URI embeds a fresh
/// random secret on every call anyway).
fn qr_code_base64_png(uri: &str) -> ApiResult<String> {
    use base64::Engine as _;
    use image::{GrayImage, ImageEncoder as _, Luma};
    use qrcode::QrCode;
    let code = QrCode::new(uri).map_err(ApiError::internal)?;
    // Python: box_size=6, border=2 (quiet zone), black on white.
    let img: GrayImage = code
        .render::<Luma<u8>>()
        .quiet_zone(true)
        .module_dimensions(6, 6)
        .dark_color(Luma([0u8]))
        .light_color(Luma([255u8]))
        .build();
    let (w, h) = (img.width(), img.height());
    let mut png = Vec::new();
    image::codecs::png::PngEncoder::new(&mut png)
        .write_image(img.as_raw(), w, h, image::ExtendedColorType::L8)
        .map_err(ApiError::internal)?;
    Ok(base64::prelude::BASE64_STANDARD.encode(&png))
}

// ---------------------------------------------------------------------------
// JWT (mirrors helpers.create_access_token/create_refresh_token; MFA tokens
// are only decoded — /login, which mints them, is not ported)
// ---------------------------------------------------------------------------

fn encode_jwt(claims: &Map<String, Value>, secret: &str) -> ApiResult<String> {
    let header = jsonwebtoken::Header::new(jsonwebtoken::Algorithm::HS256);
    jsonwebtoken::encode(
        &header,
        claims,
        &jsonwebtoken::EncodingKey::from_secret(secret.as_bytes()),
    )
    .map_err(ApiError::internal)
}

fn jwt_times(expire: chrono::NaiveDateTime, issued: chrono::NaiveDateTime) -> (i64, i64) {
    (expire.and_utc().timestamp(), issued.and_utc().timestamp())
}

pub(crate) fn create_access_token(
    user_id: i64,
    email: &str,
    session_id: Option<&str>,
    secret: &str,
    expire_minutes: i64,
) -> ApiResult<String> {
    let now = utcnow();
    let (exp, iat) = jwt_times(now + chrono::Duration::minutes(expire_minutes), now);
    let mut claims = Map::new();
    claims.insert("sub".into(), json!(user_id.to_string()));
    claims.insert("email".into(), json!(email));
    claims.insert("type".into(), json!("access"));
    claims.insert("jti".into(), json!(uuid::Uuid::new_v4().to_string()));
    claims.insert("exp".into(), json!(exp));
    claims.insert("iat".into(), json!(iat));
    if let Some(sid) = session_id {
        claims.insert("sid".into(), json!(sid));
    }
    encode_jwt(&claims, secret)
}

pub(crate) fn create_refresh_token(
    user_id: i64,
    session_id: Option<&str>,
    secret: &str,
    expire_days: i64,
) -> ApiResult<String> {
    let now = utcnow();
    let (exp, iat) = jwt_times(now + chrono::Duration::days(expire_days), now);
    let mut claims = Map::new();
    claims.insert("sub".into(), json!(user_id.to_string()));
    claims.insert("type".into(), json!("refresh"));
    claims.insert("jti".into(), json!(uuid::Uuid::new_v4().to_string()));
    claims.insert("exp".into(), json!(exp));
    claims.insert("iat".into(), json!(iat));
    if let Some(sid) = session_id {
        claims.insert("sid".into(), json!(sid));
    }
    encode_jwt(&claims, secret)
}

fn create_device_trust_token(user_id: i64, device_id: &str, secret: &str) -> ApiResult<String> {
    let now = utcnow();
    let (exp, iat) = jwt_times(now + chrono::Duration::days(30), now);
    let mut claims = Map::new();
    claims.insert("sub".into(), json!(user_id.to_string()));
    claims.insert("type".into(), json!("device_trust"));
    claims.insert("device_id".into(), json!(device_id));
    claims.insert("exp".into(), json!(exp));
    claims.insert("iat".into(), json!(iat));
    encode_jwt(&claims, secret)
}

/// `helpers._decode_mfa_token`: 401 `"Invalid or expired MFA token. Please
/// login again."` on any decode failure, 401 `"Invalid token type."` for a
/// non-MFA token. A non-integer `sub` is a 500 like Python's `int(...)`.
/// Never logs: the token is a credential.
fn decode_mfa_token(token: &str, secret: &str, alg: &str) -> ApiResult<i64> {
    let claims = decode_token(token, secret, alg)
        .map_err(|_| auth_failed("Invalid or expired MFA token. Please login again."))?;
    if claims.get("type").and_then(Value::as_str) != Some("mfa") {
        return Err(auth_failed("Invalid token type."));
    }
    match python_int(claims.get("sub")) {
        Some(id) => Ok(id),
        None => Err(ApiError::internal("int(sub) failed")),
    }
}

// ---------------------------------------------------------------------------
// Secrets (Fernet decrypt + bcrypt verify; failures never log secret bytes)
// ---------------------------------------------------------------------------

/// `encryption.decrypt_value` with key rotation (`ENCRYPTION_KEY` may hold a
/// comma-separated list; the first encrypts, all decrypt). Empty input
/// passes through like Python. `InvalidToken` re-raises in Python (a 500).
pub(crate) fn decrypt_value(ciphertext: &str, encryption_key: &str) -> ApiResult<String> {
    if ciphertext.is_empty() {
        return Ok(String::new());
    }
    let mut fernets = Vec::new();
    for key in encryption_key
        .split(',')
        .map(str::trim)
        .filter(|k| !k.is_empty())
    {
        match fernet::Fernet::new(key) {
            Some(f) => fernets.push(f),
            None => return Err(ApiError::internal("bad encryption key")),
        }
    }
    if fernets.is_empty() {
        return Err(ApiError::internal("missing encryption key"));
    }
    fernet::MultiFernet::new(fernets)
        .decrypt(ciphertext)
        .ok()
        .and_then(|bytes| String::from_utf8(bytes).ok())
        .ok_or_else(|| ApiError::internal("fernet decrypt failed"))
}

/// `auth_helpers.verify_password` (`bcrypt.checkpw`). A wrong password is
/// `false`; an undecodable stored hash raised in Python (a 500).
pub(crate) fn verify_password(plain: &str, hashed: &str) -> ApiResult<bool> {
    bcrypt::verify(plain, hashed).map_err(|_| ApiError::internal("password verify failed"))
}

// ---------------------------------------------------------------------------
// User row (fresh read per request, like the ORM object Python mutates)
// ---------------------------------------------------------------------------

#[derive(Debug, Clone, sqlx::FromRow)]
pub(crate) struct MfaUser {
    pub(crate) id: i32,
    pub(crate) email: String,
    pub(crate) display_name: Option<String>,
    pub(crate) is_active: Option<bool>,
    pub(crate) is_superuser: Option<bool>,
    pub(crate) mfa_enabled: Option<bool>,
    pub(crate) totp_secret: Option<String>,
    pub(crate) mfa_email_enabled: Option<bool>,
    pub(crate) email_verified: Option<bool>,
    pub(crate) email_verified_at: Option<NaiveDateTime>,
    pub(crate) created_at: Option<NaiveDateTime>,
    pub(crate) last_login_at: Option<NaiveDateTime>,
    pub(crate) terms_accepted_at: Option<NaiveDateTime>,
    pub(crate) last_seen_history_count: Option<i32>,
    pub(crate) last_seen_failed_count: Option<i32>,
    pub(crate) hashed_password: String,
    pub(crate) session_policy_override: Option<Value>,
}

pub(crate) const MFA_USER_COLUMNS: &str = "id, email, display_name, is_active, is_superuser, mfa_enabled, \
     totp_secret, mfa_email_enabled, email_verified, email_verified_at, created_at, \
     last_login_at, terms_accepted_at, last_seen_history_count, last_seen_failed_count, \
     hashed_password, session_policy_override";

pub(crate) async fn load_mfa_user(db: &PgPool, user_id: i32) -> ApiResult<Option<MfaUser>> {
    Ok(sqlx::query_as::<_, MfaUser>(&format!(
        "SELECT {MFA_USER_COLUMNS} FROM auth.users WHERE id = $1"
    ))
    .bind(user_id)
    .fetch_optional(db)
    .await?)
}

pub(crate) fn user_json(
    u: &MfaUser,
    groups: &[crate::auth::GroupRow],
    permissions: &[String],
) -> Value {
    json!({
        "id": u.id,
        "email": u.email,
        "display_name": u.display_name,
        "is_active": u.is_active.unwrap_or(false),
        "is_superuser": u.is_superuser.unwrap_or(false),
        "mfa_enabled": u.mfa_enabled.unwrap_or(false),
        "mfa_email_enabled": u.mfa_email_enabled.unwrap_or(false),
        "email_verified": u.email_verified.unwrap_or(false),
        "email_verified_at": opt_iso(&u.email_verified_at),
        "created_at": opt_iso(&u.created_at),
        "last_login_at": opt_iso(&u.last_login_at),
        "terms_accepted_at": opt_iso(&u.terms_accepted_at),
        "last_seen_history_count": u.last_seen_history_count.unwrap_or(0),
        "last_seen_failed_count": u.last_seen_failed_count.unwrap_or(0),
        "groups": groups.iter().map(|g| json!({
            "id": g.id, "name": g.name, "description": g.description,
        })).collect::<Vec<_>>(),
        "permissions": permissions,
    })
}

pub(crate) async fn user_json_for(db: &PgPool, u: &MfaUser) -> ApiResult<Value> {
    let (groups, permissions) = load_rbac(db, u.id).await?;
    Ok(user_json(u, &groups, &permissions))
}

// ---------------------------------------------------------------------------
// Request-body validation (pydantic v2 shapes, collected into one 422)
// ---------------------------------------------------------------------------

/// One collected body error; `finish` renders FastAPI's 422.
#[derive(Default)]
struct BodyErrors {
    errors: Vec<Value>,
    /// The raw parsed body, echoed as `input` for `missing` errors.
    input: Value,
}

impl BodyErrors {
    fn missing(&mut self, field: &str) {
        self.errors.push(json!({
            "type": "missing", "loc": ["body", field],
            "msg": "Field required", "input": self.input,
        }));
    }

    fn bad_type(&mut self, field: &str, input: &Value) {
        self.errors.push(json!({
            "type": "string_type", "loc": ["body", field],
            "msg": "Input should be a valid string", "input": input,
        }));
    }

    fn too_short(&mut self, field: &str, input: &str, min_length: usize) {
        self.errors.push(json!({
            "type": "string_too_short", "loc": ["body", field],
            "msg": format!("String should have at least {min_length} characters"),
            "input": input, "ctx": {"min_length": min_length},
        }));
    }

    fn too_long(&mut self, field: &str, input: &str, max_length: usize) {
        self.errors.push(json!({
            "type": "string_too_long", "loc": ["body", field],
            "msg": format!("String should have at most {max_length} characters"),
            "input": input, "ctx": {"max_length": max_length},
        }));
    }

    fn pattern(&mut self, field: &str, input: &str, pattern: &str) {
        self.errors.push(json!({
            "type": "string_pattern_mismatch", "loc": ["body", field],
            "msg": format!("String should match pattern '{pattern}'"),
            "input": input, "ctx": {"pattern": pattern},
        }));
    }

    fn bool_error(&mut self, field: &str, input: &Value) {
        self.errors.push(json!({
            "type": "bool_parsing", "loc": ["body", field],
            "msg": "Input should be a valid boolean, unable to interpret input",
            "input": input,
        }));
    }

    fn finish(self) -> Result<(), ApiError> {
        if self.errors.is_empty() {
            Ok(())
        } else {
            Err(ApiError {
                status: StatusCode::UNPROCESSABLE_ENTITY,
                detail: Value::Array(self.errors),
                bearer_challenge: false,
                retry_after: None,
            })
        }
    }
}

const CODE_PATTERN: &str = r"^\d{6}$";

fn is_code(s: &str) -> bool {
    s.len() == 6 && s.bytes().all(|b| b.is_ascii_digit())
}

/// Required free string (`mfa_token`, `token`, `password[min 1]` handled by
/// callers for length).
fn req_str<'a>(e: &mut BodyErrors, body: &'a Map<String, Value>, field: &str) -> Option<&'a str> {
    match body.get(field) {
        None => {
            e.missing(field);
            None
        }
        Some(Value::String(s)) => Some(s.as_str()),
        Some(other) => {
            e.bad_type(field, other);
            None
        }
    }
}

/// Required `str` with `min_length`/`max_length` (no pattern).
fn req_sized_str<'a>(
    e: &mut BodyErrors,
    body: &'a Map<String, Value>,
    field: &str,
    min_length: usize,
    max_length: usize,
) -> Option<&'a str> {
    let s = req_str(e, body, field)?;
    if s.len() < min_length {
        e.too_short(field, s, min_length);
        return None;
    }
    if s.len() > max_length {
        e.too_long(field, s, max_length);
        return None;
    }
    Some(s)
}

/// Required 6-digit code field (`totp_code`, `email_code`).
fn req_code<'a>(e: &mut BodyErrors, body: &'a Map<String, Value>, field: &str) -> Option<&'a str> {
    let s = req_str(e, body, field)?;
    if s.len() < 6 {
        e.too_short(field, s, 6);
        return None;
    }
    if s.len() > 6 {
        e.too_long(field, s, 6);
        return None;
    }
    if !is_code(s) {
        e.pattern(field, s, CODE_PATTERN);
        return None;
    }
    Some(s)
}

/// Optional 6-digit code (`MFAEmailDisableRequest.totp_code`).
fn opt_code<'a>(
    e: &mut BodyErrors,
    body: &'a Map<String, Value>,
    field: &str,
) -> Option<Option<&'a str>> {
    match body.get(field) {
        None | Some(Value::Null) => Some(None),
        Some(Value::String(s)) => {
            if s.len() < 6 {
                e.too_short(field, s, 6);
                return None;
            }
            if s.len() > 6 {
                e.too_long(field, s, 6);
                return None;
            }
            if !is_code(s) {
                e.pattern(field, s, CODE_PATTERN);
                return None;
            }
            Some(Some(s.as_str()))
        }
        Some(other) => {
            e.bad_type(field, other);
            None
        }
    }
}

/// `remember_device: bool = False` (pydantic lax boolean).
fn lax_bool(e: &mut BodyErrors, body: &Map<String, Value>, field: &str) -> Option<bool> {
    match body.get(field) {
        None => Some(false),
        Some(Value::Bool(b)) => Some(*b),
        Some(Value::Number(n)) => {
            if n.as_i64() == Some(1) {
                Some(true)
            } else if n.as_i64() == Some(0) {
                Some(false)
            } else {
                e.bool_error(field, body.get(field).unwrap_or(&Value::Null));
                None
            }
        }
        Some(Value::String(s)) => match s.to_ascii_lowercase().as_str() {
            "1" | "true" | "t" | "yes" | "y" | "on" => Some(true),
            "0" | "false" | "f" | "no" | "n" | "off" => Some(false),
            _ => {
                e.bool_error(field, body.get(field).unwrap_or(&Value::Null));
                None
            }
        },
        Some(other) => {
            e.bool_error(field, other);
            None
        }
    }
}

/// Parse the JSON body, mirroring FastAPI's body handling. Returns the object
/// map plus whether the payload was a JSON object at all.
fn parse_body(raw: &[u8]) -> Result<Map<String, Value>, ApiError> {
    match serde_json::from_slice::<Value>(raw) {
        Ok(Value::Object(map)) => Ok(map),
        Ok(other) => Err(ApiError {
            status: StatusCode::UNPROCESSABLE_ENTITY,
            detail: json!([{
                "type": "model_attributes_type", "loc": ["body"],
                "msg": "Input should be a valid dictionary or object to extract fields from",
                "input": other,
            }]),
            bearer_challenge: false,
            retry_after: None,
        }),
        Err(_) => Err(ApiError {
            status: StatusCode::UNPROCESSABLE_ENTITY,
            detail: json!([{
                "type": "json_invalid", "loc": ["body"],
                "msg": "JSON decode error",
                "input": {},
            }]),
            bearer_challenge: false,
            retry_after: None,
        }),
    }
}

// ---------------------------------------------------------------------------
// Client IP (mirrors utils.client_ip)
// ---------------------------------------------------------------------------

/// Socket peer address when the server was built with connect info (it is
/// in `main.rs`); `None` in unit tests that call the router directly.
pub(crate) struct PeerAddr(pub(crate) Option<SocketAddr>);

impl axum::extract::FromRequestParts<AppState> for PeerAddr {
    type Rejection = std::convert::Infallible;

    async fn from_request_parts(
        parts: &mut axum::http::request::Parts,
        _state: &AppState,
    ) -> Result<Self, Self::Rejection> {
        Ok(PeerAddr(
            parts
                .extensions
                .get::<ConnectInfo<SocketAddr>>()
                .map(|c| c.0),
        ))
    }
}

fn is_loopback(host: &str) -> bool {
    host.parse::<std::net::IpAddr>()
        .map(|ip| ip.is_loopback())
        .unwrap_or(false)
}

/// Header value as Starlette's ASGI scope gives it to
/// `client_ip_from_scope`: raw bytes decoded latin-1.
fn latin1(v: &axum::http::HeaderValue) -> String {
    v.as_bytes().iter().map(|b| char::from(*b)).collect()
}

/// `app.utils.client_ip.client_ip_from_scope`: the LAST `cf-connecting-ip`
/// header wins; every `x-forwarded-for` header is joined with ", " before the
/// rightmost non-loopback hop is picked; else the socket peer.
pub(crate) fn client_ip(headers: &HeaderMap, peer: Option<SocketAddr>) -> String {
    let cf = headers
        .get_all("cf-connecting-ip")
        .iter()
        .next_back()
        .map(latin1);
    if let Some(cf) = cf.as_deref().map(str::trim).filter(|s| !s.is_empty()) {
        return cf.to_string();
    }
    let xff: Vec<String> = headers
        .get_all("x-forwarded-for")
        .iter()
        .map(latin1)
        .collect();
    let hops: Vec<&str> = xff
        .iter()
        .flat_map(|h| h.split(','))
        .map(str::trim)
        .filter(|h| !h.is_empty())
        .collect();
    for hop in hops.iter().rev() {
        if !is_loopback(hop) {
            return (*hop).to_string();
        }
    }
    peer.map(|p| p.ip().to_string())
        .unwrap_or_else(|| "unknown".into())
}

// ---------------------------------------------------------------------------
// Session binding (mirrors session_policy_service + part of session_service)
// ---------------------------------------------------------------------------

/// The five policy fields and their most-restrictive merge. Only
/// `session_timeout_minutes` shapes the MFA response (session expiry);
/// every limit is enforced best-effort and never blocks login —
/// `_complete_mfa_login` swallows all session errors.
pub(crate) fn resolve_session_policy(
    group_policies: &[Value],
    override_policy: Option<&Value>,
) -> Map<String, Value> {
    const MIN_WINS: &[&str] = &[
        "session_timeout_minutes",
        "max_simultaneous_sessions",
        "max_sessions_per_ip",
    ];
    const MAX_WINS: &[&str] = &["relogin_cooldown_minutes"];
    const TRUE_WINS: &[&str] = &["auto_logout"];
    let mut merged = Map::new();
    let consider = |merged: &mut Map<String, Value>, field: &str, value: &Value| {
        if value.is_null() {
            return;
        }
        match merged.get(field) {
            None => {
                merged.insert(field.into(), value.clone());
            }
            Some(existing) => {
                let better = if MIN_WINS.contains(&field) {
                    json_min(value, existing)
                } else if MAX_WINS.contains(&field) {
                    json_max(value, existing)
                } else {
                    json_or(existing, value)
                };
                merged.insert(field.into(), better);
            }
        }
    };
    for policy in group_policies {
        let Value::Object(obj) = policy else { continue };
        for field in MIN_WINS.iter().chain(MAX_WINS).chain(TRUE_WINS) {
            if let Some(v) = obj.get(*field) {
                consider(&mut merged, field, v);
            }
        }
    }
    if let Some(Value::Object(over)) = override_policy {
        for field in MIN_WINS.iter().chain(MAX_WINS).chain(TRUE_WINS) {
            if let Some(v) = over.get(*field) {
                merged.insert((*field).into(), v.clone());
            }
        }
    }
    merged
}

/// Numeric min for JSON numbers (group policies come from JSON columns, so
/// only numbers/bools occur in practice; non-comparable values keep the
/// existing one, matching Python's `min` raising... which cannot happen on
/// real rows).
fn json_min(a: &Value, b: &Value) -> Value {
    match (a.as_f64(), b.as_f64()) {
        (Some(x), Some(y)) => {
            if x <= y {
                a.clone()
            } else {
                b.clone()
            }
        }
        _ => b.clone(),
    }
}

fn json_max(a: &Value, b: &Value) -> Value {
    match (a.as_f64(), b.as_f64()) {
        (Some(x), Some(y)) => {
            if x >= y {
                a.clone()
            } else {
                b.clone()
            }
        }
        _ => b.clone(),
    }
}

fn json_or(a: &Value, b: &Value) -> Value {
    if a.as_bool() == Some(true) || b.as_bool() == Some(true) {
        Value::Bool(true)
    } else {
        a.clone()
    }
}

/// Minute-valued policy field as `timedelta(minutes=v)` seconds, rounded.
/// Python truthiness applies: 0/None disable, negatives count.
pub(crate) fn policy_minutes_seconds(policy: &Map<String, Value>, field: &str) -> Option<i64> {
    let v = policy
        .get(field)
        .and_then(Value::as_f64)
        .filter(|v| *v != 0.0)?;
    Some((v * 60.0).round() as i64)
}

/// Count-valued policy field (`if max_simultaneous:` — 0/None disable).
pub(crate) fn policy_count(policy: &Map<String, Value>, field: &str) -> Option<i64> {
    policy
        .get(field)
        .and_then(Value::as_i64)
        .filter(|v| *v != 0)
}

pub(crate) fn has_any_limits(policy: &Map<String, Value>) -> bool {
    [
        "session_timeout_minutes",
        "max_simultaneous_sessions",
        "max_sessions_per_ip",
        "relogin_cooldown_minutes",
        "auto_logout",
    ]
    .iter()
    .any(|f| policy.get(*f).is_some_and(|v| !v.is_null()))
}

/// Best-effort session creation: expire stale rows, enforce the limits, and
/// insert the new session. Any failure (including a denied limit) yields
/// `None` and rolls back — Python catches `Exception` around the whole
/// block and logs a warning, so login still succeeds.
async fn try_create_session(
    db: &PgPool,
    user_id: i32,
    policy: &Map<String, Value>,
    ip: &str,
    user_agent: &str,
) -> Option<(String, Option<NaiveDateTime>)> {
    let mut tx = db.begin().await.ok()?;
    let now = utcnow();
    // expire_stale_sessions_for_user: stale rows end at their expiry time.
    let stale: Vec<(String, Option<NaiveDateTime>)> = sqlx::query_as(
        "SELECT session_id, expires_at FROM auth.active_sessions \
         WHERE user_id = $1 AND is_active IS TRUE AND expires_at IS NOT NULL AND expires_at < $2",
    )
    .bind(user_id)
    .bind(now)
    .fetch_all(&mut *tx)
    .await
    .ok()?;
    for (sid, expires_at) in stale {
        sqlx::query(
            "UPDATE auth.active_sessions SET is_active = FALSE, ended_at = $2 \
             WHERE session_id = $1",
        )
        .bind(&sid)
        .bind(expires_at.unwrap_or(now))
        .execute(&mut *tx)
        .await
        .ok()?;
    }
    // relogin_cooldown_minutes.
    if let Some(cooldown_secs) = policy_minutes_seconds(policy, "relogin_cooldown_minutes") {
        let last_ended: Option<NaiveDateTime> = sqlx::query_scalar(
            "SELECT max(ended_at) FROM auth.active_sessions \
             WHERE user_id = $1 AND ip_address = $2 AND ended_at IS NOT NULL",
        )
        .bind(user_id)
        .bind(ip)
        .fetch_one(&mut *tx)
        .await
        .ok()?;
        if let Some(ended) = last_ended {
            let until = ended + chrono::Duration::seconds(cooldown_secs);
            if now < until {
                return None;
            }
        }
    }
    // max_simultaneous_sessions.
    if let Some(max_sim) = policy_count(policy, "max_simultaneous_sessions") {
        let count: i64 = sqlx::query_scalar(
            "SELECT count(*) FROM auth.active_sessions WHERE user_id = $1 AND is_active IS TRUE",
        )
        .bind(user_id)
        .fetch_one(&mut *tx)
        .await
        .ok()?;
        if count >= max_sim {
            return None;
        }
    }
    // max_sessions_per_ip.
    if let Some(max_ip) = policy_count(policy, "max_sessions_per_ip") {
        let count: i64 = sqlx::query_scalar(
            "SELECT count(*) FROM auth.active_sessions \
             WHERE user_id = $1 AND ip_address = $2 AND is_active IS TRUE",
        )
        .bind(user_id)
        .bind(ip)
        .fetch_one(&mut *tx)
        .await
        .ok()?;
        if count >= max_ip {
            return None;
        }
    }
    let session_id = uuid::Uuid::new_v4().to_string();
    let expires_at = policy_minutes_seconds(policy, "session_timeout_minutes")
        .map(|t| now + chrono::Duration::seconds(t));
    sqlx::query(
        "INSERT INTO auth.active_sessions \
         (user_id, session_id, ip_address, user_agent, created_at, expires_at, is_active) \
         VALUES ($1, $2, $3, $4, $5, $6, TRUE)",
    )
    .bind(user_id)
    .bind(&session_id)
    .bind(ip)
    .bind(user_agent)
    .bind(now)
    .bind(expires_at)
    .execute(&mut *tx)
    .await
    .ok()?;
    tx.commit().await.ok()?;
    Some((session_id, expires_at))
}

pub(crate) async fn load_group_policies(db: &PgPool, user_id: i32) -> ApiResult<Vec<Value>> {
    let rows: Vec<(Option<Value>,)> = sqlx::query_as(
        "SELECT g.session_policy FROM auth.groups g \
         JOIN auth.user_groups ug ON ug.group_id = g.id WHERE ug.user_id = $1 ORDER BY g.id",
    )
    .bind(user_id)
    .fetch_all(db)
    .await?;
    Ok(rows.into_iter().filter_map(|(p,)| p).collect())
}

// ---------------------------------------------------------------------------
// Device trust (mirrors helpers._create_device_trust + _parse_device_name)
// ---------------------------------------------------------------------------

fn parse_device_name(user_agent: &str) -> String {
    if user_agent.is_empty() {
        return "Unknown Device".into();
    }
    let ua = user_agent.to_ascii_lowercase();
    let os = if ua.contains("iphone") {
        "iPhone"
    } else if ua.contains("ipad") {
        "iPad"
    } else if ua.contains("android") {
        "Android"
    } else if ua.contains("macintosh") || ua.contains("mac os") {
        "Mac"
    } else if ua.contains("windows") {
        "Windows"
    } else if ua.contains("linux") {
        "Linux"
    } else {
        "Unknown OS"
    };
    let browser = if ua.contains("firefox") {
        "Firefox"
    } else if ua.contains("edg/") || ua.contains("edge") {
        "Edge"
    } else if ua.contains("chrome") && ua.contains("safari") {
        "Chrome"
    } else if ua.contains("safari") {
        "Safari"
    } else {
        "Browser"
    };
    format!("{browser} on {os}")
}

/// IP geolocation (free tier, plain HTTP). Any failure yields `None`, and
/// loopback/unknown IPs are never looked up — matching Python.
async fn geolocate_ip(ip: &str) -> Option<String> {
    if ip.is_empty() || ip == "unknown" || is_loopback(ip) || ip == "localhost" {
        return None;
    }
    let client = reqwest::Client::builder()
        .timeout(std::time::Duration::from_secs(5))
        .build()
        .ok()?;
    let resp = client
        .get(format!(
            "http://ip-api.com/json/{ip}?fields=city,regionName,country,status"
        ))
        .send()
        .await
        .ok()?;
    if !resp.status().is_success() {
        return None;
    }
    let data: Value = resp.json().await.ok()?;
    if data.get("status").and_then(Value::as_str) != Some("success") {
        return None;
    }
    let parts: Vec<&str> = ["city", "regionName", "country"]
        .iter()
        .filter_map(|k| data.get(*k).and_then(Value::as_str))
        .filter(|s| !s.is_empty())
        .collect();
    if parts.is_empty() {
        None
    } else {
        Some(parts.join(", "))
    }
}

/// Create the trusted-device row and return the 30-day JWT. A DB failure
/// propagates (Python has no guard here either).
async fn create_device_trust(
    db: &PgPool,
    user: &MfaUser,
    headers: &HeaderMap,
    ip: &str,
    secret: &str,
) -> ApiResult<String> {
    let device_uuid = uuid::Uuid::new_v4().to_string();
    let expires = utcnow() + chrono::Duration::days(30);
    let token = create_device_trust_token(user.id as i64, &device_uuid, secret)?;
    let user_agent = headers
        .get("user-agent")
        .and_then(|v| v.to_str().ok())
        .unwrap_or("");
    let location = geolocate_ip(ip).await;
    sqlx::query(
        "INSERT INTO auth.trusted_devices \
         (user_id, device_id, device_name, ip_address, location, created_at, expires_at) \
         VALUES ($1, $2, $3, $4, $5, $6, $7)",
    )
    .bind(user.id)
    .bind(&device_uuid)
    .bind(parse_device_name(user_agent))
    .bind(ip)
    .bind(location)
    .bind(utcnow())
    .bind(expires)
    .execute(db)
    .await?;
    Ok(token)
}

// ---------------------------------------------------------------------------
// Shared login completion
// ---------------------------------------------------------------------------

/// `helpers._complete_mfa_login`: best-effort `last_login_at` update,
/// session binding when a policy applies, tokens, optional device trust.
async fn complete_mfa_login(
    state: &AppState,
    user: &MfaUser,
    remember_device: bool,
    headers: &HeaderMap,
    ip: &str,
) -> ApiResult<Value> {
    let s = &state.settings;
    // Non-critical last_login_at update (never blocks login).
    if sqlx::query("UPDATE auth.users SET last_login_at = $2 WHERE id = $1")
        .bind(user.id)
        .bind(utcnow())
        .execute(&state.db)
        .await
        .is_err()
    {
        tracing::warn!("Non-critical: failed to update last_login_at");
    }
    let user_agent = headers
        .get("user-agent")
        .and_then(|v| v.to_str().ok())
        .unwrap_or("");
    let group_policies = load_group_policies(&state.db, user.id).await?;
    let policy = resolve_session_policy(&group_policies, user.session_policy_override.as_ref());
    let limited = has_any_limits(&policy);
    let (session_id, session_expires_at) = if limited {
        try_create_session(&state.db, user.id, &policy, ip, user_agent)
            .await
            .map_or((None, None), |(sid, exp)| (Some(sid), exp))
    } else {
        (None, None)
    };
    let sid = session_id.as_deref();
    let access_token = create_access_token(
        user.id as i64,
        &user.email,
        sid,
        &s.jwt_secret_key,
        s.jwt_access_token_expire_minutes,
    )?;
    let refresh_token = create_refresh_token(
        user.id as i64,
        sid,
        &s.jwt_secret_key,
        s.jwt_refresh_token_expire_days,
    )?;
    let device_trust = if remember_device {
        Some(create_device_trust(&state.db, user, headers, ip, &s.jwt_secret_key).await?)
    } else {
        None
    };
    let fresh = load_mfa_user(&state.db, user.id)
        .await?
        .unwrap_or_else(|| user.clone());
    let user_value = user_json_for(&state.db, &fresh).await?;
    let mut body = json!({
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_type": "bearer",
        "expires_in": s.jwt_access_token_expire_minutes * 60,
        "user": user_value,
        "mfa_required": false,
        "mfa_token": Value::Null,
        "mfa_methods": Value::Null,
        "device_trust_token": device_trust,
    });
    if limited {
        body["session_policy"] = Value::Object(policy);
        body["session_expires_at"] =
            session_expires_at.map_or(Value::Null, |e| json!(isoformat(&e)));
    } else {
        body["session_policy"] = Value::Null;
        body["session_expires_at"] = Value::Null;
    }
    Ok(body)
}

// ---------------------------------------------------------------------------
// Handlers
// ---------------------------------------------------------------------------

/// Fresh MFA user row for an authenticated caller, or the 401/403 the auth
/// layer already produced. (The extractor guarantees an active user.)
async fn authed_user(db: &PgPool, user: &CurrentUser) -> ApiResult<MfaUser> {
    load_mfa_user(db, user.user.id)
        .await?
        .ok_or_else(|| auth_failed("User not found"))
}

/// POST /api/auth/mfa/setup — issue a fresh TOTP secret + QR. MFA must not
/// already be enabled; demo accounts (no `@` in email) are refused.
async fn mfa_setup(State(state): State<AppState>, user: CurrentUser) -> ApiResult<Json<Value>> {
    let u = authed_user(&state.db, &user).await?;
    if !u.email.contains('@') {
        return Err(ApiError::forbidden("Demo accounts cannot enable MFA"));
    }
    if u.mfa_enabled.unwrap_or(false) {
        return Err(ApiError::bad_request(
            "MFA is already enabled. Disable it first to re-setup.",
        ));
    }
    let secret = random_base32_secret();
    let issuer = state
        .brand
        .get("shortName")
        .and_then(Value::as_str)
        .unwrap_or("Zenith Grid");
    let uri = provisioning_uri(&u.email, issuer, &secret);
    let qr = qr_code_base64_png(&uri)?;
    Ok(Json(json!({
        "qr_code_base64": qr,
        "secret_key": secret,
        "provisioning_uri": uri,
    })))
}

/// POST /api/auth/mfa/verify-setup — confirm the secret with a first TOTP
/// code, then store it encrypted and enable MFA.
async fn mfa_verify_setup(
    State(state): State<AppState>,
    user: CurrentUser,
    body: axum::body::Bytes,
) -> ApiResult<Json<Value>> {
    let map = parse_body(&body)?;
    let mut e = BodyErrors {
        input: Value::Object(map.clone()),
        ..Default::default()
    };
    let secret_key = req_sized_str(&mut e, &map, "secret_key", 16, 64).map(str::to_string);
    let totp_code = req_code(&mut e, &map, "totp_code").map(str::to_string);
    e.finish()?;
    let (secret_key, totp_code) = (
        secret_key.unwrap_or_default(),
        totp_code.unwrap_or_default(),
    );
    let u = authed_user(&state.db, &user).await?;
    if u.mfa_enabled.unwrap_or(false) {
        return Err(ApiError::bad_request("MFA is already enabled."));
    }
    // Undecodable secrets raised in Python (a 500), never a 400.
    let ok = totp_verify(&secret_key, &totp_code, totp_now_secs())
        .map_err(|_| ApiError::internal("totp verify failed"))?;
    if !ok {
        return Err(ApiError::bad_request(
            "Invalid TOTP code. Please try again.",
        ));
    }
    let encrypted = encrypt_totp_secret(&secret_key, &state.settings.encryption_key)?;
    sqlx::query(
        "UPDATE auth.users SET totp_secret = $2, mfa_enabled = TRUE, updated_at = $3 WHERE id = $1",
    )
    .bind(u.id)
    .bind(&encrypted)
    .bind(utcnow())
    .execute(&state.db)
    .await?;
    let fresh = authed_user(&state.db, &user).await?;
    Ok(Json(user_json_for(&state.db, &fresh).await?))
}

/// Fernet-encrypt a TOTP secret. Python's `encrypt_value` needs a configured
/// key (`RuntimeError` → 500 when unset).
fn encrypt_totp_secret(plain: &str, encryption_key: &str) -> ApiResult<String> {
    let first = encryption_key
        .split(',')
        .map(str::trim)
        .find(|k| !k.is_empty());
    match first.and_then(fernet::Fernet::new) {
        Some(f) => Ok(f.encrypt(plain.as_bytes())),
        None => Err(ApiError::internal("missing encryption key")),
    }
}

/// POST /api/auth/mfa/disable — password + TOTP code required.
async fn mfa_disable(
    State(state): State<AppState>,
    user: CurrentUser,
    body: axum::body::Bytes,
) -> ApiResult<Json<Value>> {
    let map = parse_body(&body)?;
    let mut e = BodyErrors {
        input: Value::Object(map.clone()),
        ..Default::default()
    };
    let password = req_sized_str(&mut e, &map, "password", 1, usize::MAX).map(str::to_string);
    let totp_code = req_code(&mut e, &map, "totp_code").map(str::to_string);
    e.finish()?;
    let (password, totp_code) = (password.unwrap_or_default(), totp_code.unwrap_or_default());
    let u = authed_user(&state.db, &user).await?;
    if !u.mfa_enabled.unwrap_or(false) {
        return Err(ApiError::bad_request("MFA is not enabled."));
    }
    if !verify_password(&password, &u.hashed_password)? {
        return Err(ApiError::bad_request("Invalid password."));
    }
    let stored = u.totp_secret.clone().unwrap_or_default();
    let secret = decrypt_value(&stored, &state.settings.encryption_key)?;
    let ok = totp_verify(&secret, &totp_code, totp_now_secs())
        .map_err(|_| ApiError::internal("totp verify failed"))?;
    if !ok {
        return Err(ApiError::bad_request("Invalid TOTP code."));
    }
    sqlx::query(
        "UPDATE auth.users SET mfa_enabled = FALSE, totp_secret = NULL, updated_at = $2 WHERE id = $1",
    )
    .bind(u.id)
    .bind(utcnow())
    .execute(&state.db)
    .await?;
    let fresh = authed_user(&state.db, &user).await?;
    Ok(Json(user_json_for(&state.db, &fresh).await?))
}

/// POST /api/auth/mfa/verify — complete a login MFA challenge. Note this
/// path issues tokens WITHOUT session binding (unlike the email paths).
async fn mfa_verify(
    State(state): State<AppState>,
    headers: HeaderMap,
    peer: PeerAddr,
    body: axum::body::Bytes,
) -> ApiResult<Json<Value>> {
    let map = parse_body(&body)?;
    let mut e = BodyErrors {
        input: Value::Object(map.clone()),
        ..Default::default()
    };
    let mfa_token = req_str(&mut e, &map, "mfa_token").map(str::to_string);
    let totp_code = req_code(&mut e, &map, "totp_code").map(str::to_string);
    let remember_device = lax_bool(&mut e, &map, "remember_device").unwrap_or(false);
    e.finish()?;
    let (mfa_token, totp_code) = (mfa_token.unwrap_or_default(), totp_code.unwrap_or_default());
    let s = &state.settings;
    check_mfa_rate_limit(&mfa_token)?;
    record_mfa_attempt(&mfa_token);
    let user_id = decode_mfa_token(&mfa_token, &s.jwt_secret_key, &s.jwt_algorithm)?;
    let user_id32 = i32::try_from(user_id).map_err(|_| ApiError::internal("int(sub) failed"))?;
    let Some(u) = load_mfa_user(&state.db, user_id32).await? else {
        return Err(auth_failed("User not found or disabled."));
    };
    if !u.is_active.unwrap_or(false) {
        return Err(auth_failed("User not found or disabled."));
    }
    if !u.mfa_enabled.unwrap_or(false) || u.totp_secret.is_none() {
        return Err(ApiError::bad_request(
            "MFA is not configured for this user.",
        ));
    }
    let stored = u.totp_secret.clone().unwrap_or_default();
    let secret = decrypt_value(&stored, &s.encryption_key)?;
    let ok = totp_verify(&secret, &totp_code, totp_now_secs())
        .map_err(|_| ApiError::internal("totp verify failed"))?;
    if !ok {
        return Err(auth_failed("Invalid TOTP code."));
    }
    // Non-critical last_login_at update (never blocks login).
    if sqlx::query("UPDATE auth.users SET last_login_at = $2 WHERE id = $1")
        .bind(u.id)
        .bind(utcnow())
        .execute(&state.db)
        .await
        .is_err()
    {
        tracing::warn!("Non-critical: failed to update last_login_at");
    }
    let access_token = create_access_token(
        u.id as i64,
        &u.email,
        None,
        &s.jwt_secret_key,
        s.jwt_access_token_expire_minutes,
    )?;
    let refresh_token = create_refresh_token(
        u.id as i64,
        None,
        &s.jwt_secret_key,
        s.jwt_refresh_token_expire_days,
    )?;
    let ip = client_ip(&headers, peer.0);
    let device_trust = if remember_device {
        Some(create_device_trust(&state.db, &u, &headers, &ip, &s.jwt_secret_key).await?)
    } else {
        None
    };
    let fresh = load_mfa_user(&state.db, u.id).await?.unwrap_or(u);
    Ok(Json(json!({
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_type": "bearer",
        "expires_in": s.jwt_access_token_expire_minutes * 60,
        "user": user_json_for(&state.db, &fresh).await?,
        "mfa_required": false,
        "mfa_token": Value::Null,
        "mfa_methods": Value::Null,
        "device_trust_token": device_trust,
        "session_policy": Value::Null,
        "session_expires_at": Value::Null,
    })))
}

async fn active_mfa_user(db: &PgPool, user_id: i64) -> ApiResult<MfaUser> {
    let user_id32 = i32::try_from(user_id).map_err(|_| ApiError::internal("int(sub) failed"))?;
    let Some(u) = load_mfa_user(db, user_id32).await? else {
        return Err(auth_failed("User not found or disabled."));
    };
    if !u.is_active.unwrap_or(false) {
        return Err(auth_failed("User not found or disabled."));
    }
    Ok(u)
}

/// POST /api/auth/mfa/verify-email-code — single-use code from the login email.
async fn mfa_verify_email_code(
    State(state): State<AppState>,
    headers: HeaderMap,
    peer: PeerAddr,
    body: axum::body::Bytes,
) -> ApiResult<Json<Value>> {
    let map = parse_body(&body)?;
    let mut e = BodyErrors {
        input: Value::Object(map.clone()),
        ..Default::default()
    };
    let mfa_token = req_str(&mut e, &map, "mfa_token").map(str::to_string);
    let email_code = req_code(&mut e, &map, "email_code").map(str::to_string);
    let remember_device = lax_bool(&mut e, &map, "remember_device").unwrap_or(false);
    e.finish()?;
    let (mfa_token, email_code) = (
        mfa_token.unwrap_or_default(),
        email_code.unwrap_or_default(),
    );
    check_mfa_rate_limit(&mfa_token)?;
    record_mfa_attempt(&mfa_token);
    let s = &state.settings;
    let user_id = decode_mfa_token(&mfa_token, &s.jwt_secret_key, &s.jwt_algorithm)?;
    let u = active_mfa_user(&state.db, user_id).await?;
    let now = utcnow();
    let row: Option<(i32, Option<NaiveDateTime>)> = sqlx::query_as(
        "SELECT id, expires_at FROM auth.email_verification_tokens \
         WHERE user_id = $1 AND token_type = 'mfa_email' AND verification_code = $2 \
         AND used_at IS NULL",
    )
    .bind(u.id)
    .bind(&email_code)
    .fetch_optional(&state.db)
    .await?;
    let Some((token_id, expires_at)) = row else {
        return Err(auth_failed("Invalid verification code."));
    };
    if expires_at.is_none_or(|exp| exp < now) {
        return Err(auth_failed(
            "Verification code has expired. Please login again.",
        ));
    }
    sqlx::query("UPDATE auth.email_verification_tokens SET used_at = $2 WHERE id = $1")
        .bind(token_id)
        .bind(now)
        .execute(&state.db)
        .await?;
    let ip = client_ip(&headers, peer.0);
    Ok(Json(
        complete_mfa_login(&state, &u, remember_device, &headers, &ip).await?,
    ))
}

/// POST /api/auth/mfa/verify-email-link — single-use link token, no
/// mfa_token needed. A used link is 400; unknown/expired links are 401.
async fn mfa_verify_email_link(
    State(state): State<AppState>,
    headers: HeaderMap,
    peer: PeerAddr,
    body: axum::body::Bytes,
) -> ApiResult<Json<Value>> {
    let map = parse_body(&body)?;
    let mut e = BodyErrors {
        input: Value::Object(map.clone()),
        ..Default::default()
    };
    let token = req_str(&mut e, &map, "token").map(str::to_string);
    let remember_device = lax_bool(&mut e, &map, "remember_device").unwrap_or(false);
    e.finish()?;
    let token = token.unwrap_or_default();
    check_mfa_rate_limit(&token)?;
    record_mfa_attempt(&token);
    let row: Option<(i32, i32, Option<NaiveDateTime>, Option<NaiveDateTime>)> = sqlx::query_as(
        "SELECT id, user_id, used_at, expires_at FROM auth.email_verification_tokens \
         WHERE token = $1 AND token_type = 'mfa_email'",
    )
    .bind(&token)
    .fetch_optional(&state.db)
    .await?;
    let Some((token_id, user_id, used_at, expires_at)) = row else {
        return Err(auth_failed("Invalid verification link."));
    };
    if used_at.is_some() {
        return Err(ApiError::bad_request(
            "This verification link has already been used.",
        ));
    }
    let now = utcnow();
    if expires_at.is_none_or(|exp| exp < now) {
        return Err(auth_failed(
            "This verification link has expired. Please login again.",
        ));
    }
    let u = active_mfa_user(&state.db, user_id as i64).await?;
    sqlx::query("UPDATE auth.email_verification_tokens SET used_at = $2 WHERE id = $1")
        .bind(token_id)
        .bind(now)
        .execute(&state.db)
        .await?;
    let ip = client_ip(&headers, peer.0);
    Ok(Json(
        complete_mfa_login(&state, &u, remember_device, &headers, &ip).await?,
    ))
}

/// POST /api/auth/mfa/email/enable — password-confirmed, verified email only.
async fn mfa_email_enable(
    State(state): State<AppState>,
    user: CurrentUser,
    body: axum::body::Bytes,
) -> ApiResult<Json<Value>> {
    let map = parse_body(&body)?;
    let mut e = BodyErrors {
        input: Value::Object(map.clone()),
        ..Default::default()
    };
    let password = req_sized_str(&mut e, &map, "password", 1, usize::MAX).map(str::to_string);
    e.finish()?;
    let password = password.unwrap_or_default();
    let u = authed_user(&state.db, &user).await?;
    if !u.email.contains('@') {
        return Err(ApiError::forbidden("Demo accounts cannot enable MFA"));
    }
    if u.mfa_email_enabled.unwrap_or(false) {
        return Err(ApiError::bad_request("Email MFA is already enabled."));
    }
    if !u.email_verified.unwrap_or(false) {
        return Err(ApiError::bad_request(
            "You must verify your email address before enabling email MFA.",
        ));
    }
    if !verify_password(&password, &u.hashed_password)? {
        return Err(ApiError::bad_request("Invalid password."));
    }
    sqlx::query("UPDATE auth.users SET mfa_email_enabled = TRUE, updated_at = $2 WHERE id = $1")
        .bind(u.id)
        .bind(utcnow())
        .execute(&state.db)
        .await?;
    let fresh = authed_user(&state.db, &user).await?;
    Ok(Json(user_json_for(&state.db, &fresh).await?))
}

/// POST /api/auth/mfa/email/disable — password-confirmed; a TOTP gate
/// applies while TOTP is active, and the last MFA method cannot go.
async fn mfa_email_disable(
    State(state): State<AppState>,
    user: CurrentUser,
    body: axum::body::Bytes,
) -> ApiResult<Json<Value>> {
    let map = parse_body(&body)?;
    let mut e = BodyErrors {
        input: Value::Object(map.clone()),
        ..Default::default()
    };
    let password = req_sized_str(&mut e, &map, "password", 1, usize::MAX).map(str::to_string);
    let totp_code = opt_code(&mut e, &map, "totp_code")
        .unwrap_or(None)
        .map(str::to_string);
    e.finish()?;
    let password = password.unwrap_or_default();
    let u = authed_user(&state.db, &user).await?;
    if !u.mfa_email_enabled.unwrap_or(false) {
        return Err(ApiError::bad_request("Email MFA is not enabled."));
    }
    if !verify_password(&password, &u.hashed_password)? {
        return Err(ApiError::bad_request("Invalid password."));
    }
    let totp_active = u.mfa_enabled.unwrap_or(false) && u.totp_secret.is_some();
    if totp_active {
        let Some(code) = totp_code else {
            return Err(ApiError::forbidden(
                "TOTP verification required. Provide your authenticator code.",
            ));
        };
        let stored = u.totp_secret.clone().unwrap_or_default();
        let secret = decrypt_value(&stored, &state.settings.encryption_key)?;
        let ok = totp_verify(&secret, &code, totp_now_secs())
            .map_err(|_| ApiError::internal("totp verify failed"))?;
        if !ok {
            return Err(ApiError::forbidden("Invalid TOTP code."));
        }
    }
    if !u.mfa_enabled.unwrap_or(false) {
        return Err(ApiError::bad_request(
            "Cannot disable email MFA — it's your only MFA method. Enable authenticator app (TOTP) first.",
        ));
    }
    sqlx::query("UPDATE auth.users SET mfa_email_enabled = FALSE, updated_at = $2 WHERE id = $1")
        .bind(u.id)
        .bind(utcnow())
        .execute(&state.db)
        .await?;
    let fresh = authed_user(&state.db, &user).await?;
    Ok(Json(user_json_for(&state.db, &fresh).await?))
}

/// POST /api/auth/mfa/resend-email — invalidate old MFA email tokens, mint
/// a new one. The token arrives in the JSON body or as a query parameter.
///
/// Records the new token row and sends the code/link via SES (non-fatal on
/// failure, like Python).
async fn mfa_resend_email(
    State(state): State<AppState>,
    headers: HeaderMap,
    peer: PeerAddr,
    axum::extract::RawQuery(query): axum::extract::RawQuery,
    body: axum::body::Bytes,
) -> ApiResult<Json<Value>> {
    let _ = (headers, peer);
    let mut mfa_token = String::new();
    if let Some(q) = query.as_deref() {
        for (k, v) in crate::params::form_urlencoded_pairs(q) {
            if k == "mfa_token" {
                mfa_token = v; // last value wins, like Starlette
            }
        }
    }
    if !body.is_empty()
        && let Ok(Value::Object(map)) = serde_json::from_slice::<Value>(&body)
        && let Some(Value::String(t)) = map.get("mfa_token")
    {
        mfa_token = t.clone();
    }
    if mfa_token.is_empty() {
        return Err(ApiError::bad_request("MFA token is required."));
    }
    check_mfa_rate_limit(&mfa_token)?;
    record_mfa_attempt(&mfa_token);
    let s = &state.settings;
    let user_id = decode_mfa_token(&mfa_token, &s.jwt_secret_key, &s.jwt_algorithm)?;
    let u = active_mfa_user(&state.db, user_id).await?;
    let now = utcnow();
    sqlx::query(
        "UPDATE auth.email_verification_tokens SET used_at = $2 \
         WHERE user_id = $1 AND token_type = 'mfa_email' AND used_at IS NULL",
    )
    .bind(u.id)
    .bind(now)
    .execute(&state.db)
    .await?;
    let token_str = uuid::Uuid::new_v4().simple().to_string();
    let verify_code = format!("{:06}", rand::random_range(0..1_000_000u32));
    sqlx::query(
        "INSERT INTO auth.email_verification_tokens \
         (user_id, token, verification_code, token_type, created_at, expires_at) \
         VALUES ($1, $2, $3, 'mfa_email', $4, $5)",
    )
    .bind(u.id)
    .bind(&token_str)
    .bind(&verify_code)
    .bind(now)
    .bind(now + chrono::Duration::minutes(s.mfa_email_code_lifetime_minutes))
    .execute(&state.db)
    .await?;
    crate::email::send_mfa_verification(
        state.mailer.as_ref(),
        &state.brand,
        &s.frontend_url,
        &u.email,
        u.display_name.as_deref(),
        &token_str,
        &verify_code,
    )
    .await;
    Ok(Json(
        json!({"message": "Verification email sent. Please check your inbox."}),
    ))
}

#[derive(sqlx::FromRow)]
struct TrustedDeviceRow {
    id: i32,
    device_name: Option<String>,
    ip_address: Option<String>,
    location: Option<String>,
    created_at: Option<NaiveDateTime>,
    expires_at: Option<NaiveDateTime>,
}

fn device_json(d: &TrustedDeviceRow) -> Value {
    json!({
        "id": d.id,
        "device_name": d.device_name,
        "ip_address": d.ip_address,
        "location": d.location,
        "created_at": d.created_at.map_or(Value::Null, |t| json!(isoformat(&t))),
        "expires_at": d.expires_at.map_or(Value::Null, |t| json!(isoformat(&t))),
    })
}

/// GET /api/auth/mfa/devices — active (non-expired) trusted devices, newest
/// first. `created_at` is NOT NULL in practice; a NULL renders `null`,
/// matching Python's response-model validation failure only if it happens.
async fn list_trusted_devices(
    State(state): State<AppState>,
    user: CurrentUser,
) -> ApiResult<Json<Value>> {
    let devices: Vec<TrustedDeviceRow> = sqlx::query_as(
        "SELECT id, device_name, ip_address, location, created_at, expires_at \
         FROM auth.trusted_devices WHERE user_id = $1 AND expires_at > $2 \
         ORDER BY created_at DESC",
    )
    .bind(user.user.id)
    .bind(utcnow())
    .fetch_all(&state.db)
    .await?;
    Ok(Json(Value::Array(
        devices.iter().map(device_json).collect(),
    )))
}

/// DELETE /api/auth/mfa/devices/{device_id} — revoke one device (404 when
/// the id is unknown or belongs to someone else: no oracle difference).
async fn revoke_trusted_device(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(device_id): Path<String>,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(None);
    let id = p.path_int("device_id", &device_id);
    p.finish()?;
    // Python passes the unbounded int to asyncpg, which raises outside the
    // int4 range (a 500) — so only in-range ids reach the lookup.
    let id32 = match i32::try_from(id.unwrap_or(i64::MAX)) {
        Ok(v) => v,
        Err(_) => return Err(ApiError::internal("device id out of range")),
    };
    let row: Option<(i32,)> =
        sqlx::query_as("SELECT id FROM auth.trusted_devices WHERE id = $1 AND user_id = $2")
            .bind(id32)
            .bind(user.user.id)
            .fetch_optional(&state.db)
            .await?;
    let Some((db_id,)) = row else {
        return Err(ApiError::not_found("Trusted device not found."));
    };
    sqlx::query("DELETE FROM auth.trusted_devices WHERE id = $1")
        .bind(db_id)
        .execute(&state.db)
        .await?;
    Ok(Json(
        json!({"message": "Device trust revoked successfully"}),
    ))
}

/// DELETE /api/auth/mfa/devices — revoke all of the caller's devices.
async fn revoke_all_trusted_devices(
    State(state): State<AppState>,
    user: CurrentUser,
) -> ApiResult<Json<Value>> {
    let count: i64 =
        sqlx::query_scalar("SELECT count(*) FROM auth.trusted_devices WHERE user_id = $1")
            .bind(user.user.id)
            .fetch_one(&state.db)
            .await?;
    sqlx::query("DELETE FROM auth.trusted_devices WHERE user_id = $1")
        .bind(user.user.id)
        .execute(&state.db)
        .await?;
    Ok(Json(
        json!({"message": format!("All {count} trusted device(s) revoked")}),
    ))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn hdrs(pairs: &[(&str, &str)]) -> HeaderMap {
        let mut h = HeaderMap::new();
        for (k, v) in pairs {
            h.append(
                axum::http::HeaderName::from_bytes(k.as_bytes()).unwrap(),
                axum::http::HeaderValue::from_str(v).unwrap(),
            );
        }
        h
    }

    #[test]
    fn client_ip_mirrors_python_resolver() {
        let peer: Option<SocketAddr> = Some("10.9.8.7:1234".parse().unwrap());
        // CF header wins over XFF and peer; trimmed; the last CF header wins.
        let h = hdrs(&[
            ("cf-connecting-ip", "1.1.1.1"),
            ("cf-connecting-ip", " 2.2.2.2 "),
            ("x-forwarded-for", "3.3.3.3"),
        ]);
        assert_eq!(client_ip(&h, peer), "2.2.2.2");
        // Blank CF falls through to XFF.
        let h = hdrs(&[("cf-connecting-ip", "  "), ("x-forwarded-for", "3.3.3.3")]);
        assert_eq!(client_ip(&h, peer), "3.3.3.3");
        // Rightmost non-loopback hop; client-prepended entries never reached.
        let h = hdrs(&[("x-forwarded-for", "6.6.6.6, 4.4.4.4, 127.0.0.1, ::1")]);
        assert_eq!(client_ip(&h, peer), "4.4.4.4");
        // Several XFF headers are joined in order before walking from the right.
        let h = hdrs(&[
            ("x-forwarded-for", "6.6.6.6, 4.4.4.4"),
            ("x-forwarded-for", "127.0.0.1"),
        ]);
        assert_eq!(client_ip(&h, peer), "4.4.4.4");
        // All-loopback / garbage non-IP hop: a non-IP hop is not loopback.
        let h = hdrs(&[("x-forwarded-for", "127.0.0.1, ::1")]);
        assert_eq!(client_ip(&h, peer), "10.9.8.7");
        let h = hdrs(&[("x-forwarded-for", "unknown")]);
        assert_eq!(client_ip(&h, peer), "unknown");
        assert_eq!(client_ip(&HeaderMap::new(), None), "unknown");
    }

    /// RFC 4226 Appendix D HOTP vectors (SHA-1, secret "12345678901234567890").
    #[test]
    fn hotp_matches_rfc_vectors() {
        let key = b32_decode("GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ").unwrap();
        assert_eq!(key, b"12345678901234567890");
        for (counter, code) in [
            (0, "755224"),
            (1, "287082"),
            (2, "359152"),
            (3, "969429"),
            (4, "338314"),
        ] {
            assert_eq!(hotp(&key, counter), code, "counter {counter}");
        }
    }

    // A valid Fernet key (32 bytes, url-safe base64); test-only.
    const ACTION_KEY: &str = "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=";
    const ACTION_SECRET: &str = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ";

    fn forbidden_detail(r: ApiResult<()>) -> String {
        match r {
            Err(e) => format!("{e:?}"),
            Ok(()) => "ok".to_string(),
        }
    }

    #[test]
    fn action_totp_valid_code_passes() {
        let stored = encrypt_totp_secret(ACTION_SECRET, ACTION_KEY).unwrap();
        let now = 1_700_000_000_u64;
        let code = hotp(&b32_decode(ACTION_SECRET).unwrap(), now / 30);
        assert!(verify_totp_action_code(910_001, &stored, Some(&code), ACTION_KEY, now).is_ok());
    }

    #[test]
    fn action_totp_wrong_code_is_invalid_mfa_code() {
        let stored = encrypt_totp_secret(ACTION_SECRET, ACTION_KEY).unwrap();
        let d = forbidden_detail(verify_totp_action_code(
            910_002,
            &stored,
            Some("000000"),
            ACTION_KEY,
            1_700_000_000,
        ));
        assert!(d.contains("Invalid MFA code"), "{d}");
    }

    #[test]
    fn action_totp_missing_or_empty_code_is_required() {
        let stored = encrypt_totp_secret(ACTION_SECRET, ACTION_KEY).unwrap();
        for code in [None, Some("")] {
            let d = forbidden_detail(verify_totp_action_code(
                910_003, &stored, code, ACTION_KEY, 1,
            ));
            assert!(d.contains("MFA code required"), "{d}");
        }
    }

    fn wrong(uid: i32) -> ApiResult<()> {
        let stored = encrypt_totp_secret(ACTION_SECRET, ACTION_KEY).unwrap();
        verify_totp_action_code(uid, &stored, Some("000000"), ACTION_KEY, 1_700_000_000)
    }

    #[test]
    fn action_totp_fifth_wrong_code_is_429_with_retry_after() {
        for _ in 0..4 {
            let d = forbidden_detail(wrong(910_010));
            assert!(d.contains("Invalid MFA code"), "{d}");
        }
        let err = wrong(910_010).unwrap_err();
        assert_eq!(err.status, axum::http::StatusCode::TOO_MANY_REQUESTS);
        assert_eq!(
            err.detail,
            "Too many invalid MFA attempts. Please try again later."
        );
        assert!(err.retry_after.is_some_and(|r| (1..=901).contains(&r)));
    }

    #[test]
    fn action_totp_success_clears_failures() {
        let stored = encrypt_totp_secret(ACTION_SECRET, ACTION_KEY).unwrap();
        let now = 1_700_000_000_u64;
        let code = hotp(&b32_decode(ACTION_SECRET).unwrap(), now / 30);
        for _ in 0..4 {
            assert_eq!(
                wrong(910_020).unwrap_err().status,
                axum::http::StatusCode::FORBIDDEN
            );
        }
        verify_totp_action_code(910_020, &stored, Some(&code), ACTION_KEY, now).unwrap();
        // Counter reset: four more wrong codes are still plain 403s.
        for _ in 0..4 {
            assert_eq!(
                wrong(910_020).unwrap_err().status,
                axum::http::StatusCode::FORBIDDEN
            );
        }
    }

    #[test]
    fn action_totp_missing_code_does_not_count() {
        let stored = encrypt_totp_secret(ACTION_SECRET, ACTION_KEY).unwrap();
        for _ in 0..10 {
            let d = forbidden_detail(verify_totp_action_code(
                910_030, &stored, None, ACTION_KEY, 1,
            ));
            assert!(d.contains("MFA code required"), "{d}");
        }
        assert_eq!(
            wrong(910_030).unwrap_err().status,
            axum::http::StatusCode::FORBIDDEN
        );
    }

    #[test]
    fn action_totp_lockout_is_per_user() {
        for _ in 0..5 {
            let _ = wrong(910_040);
        }
        assert_eq!(
            wrong(910_040).unwrap_err().status,
            axum::http::StatusCode::TOO_MANY_REQUESTS
        );
        assert_eq!(
            wrong(910_041).unwrap_err().status,
            axum::http::StatusCode::FORBIDDEN
        );
    }

    #[test]
    fn totp_window_is_minus_one_to_plus_one_steps() {
        let secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ";
        // Counter 1 spans [30, 60).
        let at = |secs: u64| hotp(&b32_decode(secret).unwrap(), secs / 30);
        let code = at(45);
        assert!(totp_verify(secret, &code, 45).unwrap());
        // ±1 step accepted (like valid_window=1), ±2 steps rejected.
        assert!(totp_verify(secret, &code, 0).unwrap());
        assert!(totp_verify(secret, &code, 15).unwrap());
        assert!(totp_verify(secret, &code, 75).unwrap());
        assert!(totp_verify(secret, &code, 89).unwrap());
        assert!(!totp_verify(secret, &code, 90).unwrap());
        assert!(!totp_verify(secret, &code, 105).unwrap());
        assert!(!totp_verify(secret, &code, 120).unwrap());
        // Wrong code never verifies, even in-window.
        assert!(!totp_verify(secret, "000000", 45).unwrap());
    }

    #[test]
    fn base32_decode_matches_python_b32decode_casefold() {
        // Lowercase accepted (casefold=True).
        assert!(b32_decode("gezdgnbvgy3tqojqgezdgnbvgy3tqojq").is_ok());
        // Padding accepted when well-formed.
        assert!(b32_decode("MY======").is_ok());
        // Bad length, bad alphabet, bad padding all fail (500 in Python).
        assert!(b32_decode("ABC").is_err());
        assert!(b32_decode("!!!!!!!!!!!!!!!!").is_err());
        assert!(b32_decode("MY=====").is_err());
        assert!(b32_decode("========").is_err());
        assert!(b32_decode("caf\u{00e9}caf\u{00e9}caf\u{00e9}caf\u{00e9}").is_err());
        // Round-trip: generated secrets always decode.
        for _ in 0..10 {
            let s = random_base32_secret();
            assert_eq!(s.len(), 32);
            assert_eq!(b32_encode(&b32_decode(&s).unwrap()), s);
        }
    }

    #[test]
    fn provisioning_uri_matches_pyotp_build_uri() {
        assert_eq!(
            provisioning_uri("user@parity.test", "Zenith Grid", "JBSWY3DPEHPK3PXP"),
            "otpauth://totp/Zenith%20Grid:user%40parity.test\
             ?secret=JBSWY3DPEHPK3PXP&issuer=Zenith%20Grid"
        );
    }

    #[test]
    fn device_names_match_python_parser() {
        assert_eq!(parse_device_name(""), "Unknown Device");
        assert_eq!(
            parse_device_name("Mozilla/5.0 (Macintosh; Intel Mac OS X) Chrome/120 Safari/537.36"),
            "Chrome on Mac"
        );
        assert_eq!(
            parse_device_name("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0) Version/17.0 Safari/604.1"),
            "Safari on iPhone"
        );
        assert_eq!(parse_device_name("curl/8.0"), "Browser on Unknown OS");
    }

    #[test]
    fn session_policy_merge_is_most_restrictive() {
        let g1 = json!({"session_timeout_minutes": 60, "max_simultaneous_sessions": 3});
        let g2 = json!({"session_timeout_minutes": 30, "relogin_cooldown_minutes": 5});
        let merged = resolve_session_policy(&[g1, g2], None);
        assert_eq!(merged["session_timeout_minutes"], json!(30));
        assert_eq!(merged["max_simultaneous_sessions"], json!(3));
        assert_eq!(merged["relogin_cooldown_minutes"], json!(5));
        assert!(!has_any_limits(&Map::new()));
        assert!(has_any_limits(&merged));
        // A null override value masks the field but is not a limit.
        let over = json!({"session_timeout_minutes": null});
        let merged = resolve_session_policy(&[], Some(&over));
        assert_eq!(merged["session_timeout_minutes"], Value::Null);
        assert!(!has_any_limits(&merged));
    }
}
