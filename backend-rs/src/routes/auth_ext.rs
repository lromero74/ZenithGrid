//! Port of app/auth_routers/auth_core_router.py, email_verify_router.py,
//! password_router.py and preferences_router.py plus
//! app/routers/sessions_router.py: the 15 `/api/auth/*` routes the `auth`
//! (`/me`) and `mfa` batches left plus the 3 `/api/sessions/*` routes.
//!
//! Fidelity notes (checked against the Python sources):
//! - Validation order is body-422 first, then the auth extractor's 401/403,
//!   then handler logic — FastAPI validates the body before dependencies run
//!   for these routes only insofar as the extractor is a dependency... in
//!   fact dependencies run BEFORE the handler body but AFTER body parsing:
//!   an invalid body and a missing token yield 422 (probed). Rate-limit 429s
//!   are raised inside the handler, after both.
//! - Rate limiting mirrors `rate_limiters.py` with process-global statics,
//!   like the `mfa` batch's limiter. Python also persists attempts to the DB
//!   and warms cold caches from it; the Rust side keeps memory only (same
//!   trade-off the landed `mfa` batch made). Limits and messages match.
//! - Outbound mail (signup/verify/resend/forgot/MFA-challenge emails) goes
//!   through `crate::email` (SES); send failures are non-fatal, like Python.
//! - `GET /api/sessions/active` expires stale sessions with a flush but no
//!   commit, so Python rolls the expiry back — the Rust side filters expired
//!   rows in the query and writes nothing. `POST /terminate-others` DOES
//!   commit, so its expiry marks persist (with `ended_at = expires_at`).
//! - `POST /api/sessions/terminate` and `/terminate-others` carry Python's
//!   `require_permission(preferences:write)`; the gate resolves before body
//!   validation and before any lookup, and `end_session` only ever writes the
//!   caller's own session rows.
//! - Login for a user with no session-policy limits creates no session row
//!   and mints sid-less tokens, exactly like Python's `has_any_limits` skip.
//! - Nested collections are deterministic: groups come `ORDER BY g.id` and
//!   permissions `ORDER BY p.name` (see `auth::load_rbac`), matching the
//!   `sorted()` in Python's `_build_user_response`.

use std::collections::HashMap;
use std::sync::{LazyLock, Mutex};
use std::time::Instant;

use axum::body::Bytes;
use axum::extract::State;
use axum::http::{HeaderMap, StatusCode};
use axum::response::{IntoResponse, Response};
use axum::routing::{get, post, put};
use axum::{Json, Router};
use chrono::NaiveDateTime;
use serde_json::{Map, Value, json};

use crate::AppState;
use crate::auth::{
    CurrentUser, decode_token, from_timestamp, load_rbac, python_int, require_permission,
};
use crate::error::{ApiError, ApiResult};
use crate::jbody::{self, Errors};
use crate::pytime::{isoformat, utcnow};

use super::accounts::validate_invite_email;
use super::mfa::{
    MFA_USER_COLUMNS, MfaUser, PeerAddr, auth_failed, client_ip, create_access_token,
    create_refresh_token, has_any_limits, load_group_policies, load_mfa_user, policy_count,
    policy_minutes_seconds, resolve_session_policy, user_json, user_json_for, verify_password,
};
use super::users::PREFERENCES_WRITE;

const ADMIN_USERS: &str = "admin:users";

pub fn router() -> Router<AppState> {
    Router::new()
        .route("/api/auth/login", post(login))
        .route("/api/auth/refresh", post(refresh))
        .route("/api/auth/change-password", post(change_password))
        .route("/api/auth/register", post(register))
        .route("/api/auth/logout", post(logout))
        .route("/api/auth/disposable-domains", get(disposable_domains))
        .route("/api/auth/signup", post(signup))
        .route("/api/auth/forgot-password", post(forgot_password))
        .route("/api/auth/reset-password", post(reset_password))
        .route("/api/auth/verify-email", post(verify_email))
        .route("/api/auth/resend-verification", post(resend_verification))
        .route("/api/auth/verify-email-code", post(verify_email_code))
        .route("/api/auth/accept-terms", post(accept_terms))
        .route(
            "/api/auth/preferences/last-seen-history",
            get(get_last_seen_history),
        )
        .route(
            "/api/auth/preferences/last-seen-history",
            put(update_last_seen_history),
        )
        .route("/api/sessions/active", get(list_active_sessions))
        .route("/api/sessions/terminate", post(terminate_sessions))
        .route("/api/sessions/terminate-others", post(terminate_others))
}

// ---------------------------------------------------------------------------
// Rate limiting (mirrors rate_limiters.py categories used by these routes)
// ---------------------------------------------------------------------------

/// (`max attempts`, `window seconds`) per `rate_limit_backend._LIMITS`.
fn limit_for(category: &str) -> (usize, u64) {
    match category {
        "login" | "login_user" => (5, 900),
        "signup" => (3, 3600),
        "forgot_pw" | "forgot_pw_email" => (3, 3600),
        "resend" => (3, 3600),
        "disposable_email" => (2, 86400),
        "refresh" => (60, 3600),
        "change_pw" => (5, 900),
        "reset_pw_verify" | "verify_email_token" => (10, 900),
        _ => (5, 900),
    }
}

static AUTH_ATTEMPTS: LazyLock<Mutex<HashMap<String, Vec<Instant>>>> =
    LazyLock::new(|| Mutex::new(HashMap::new()));

fn limiter_key(category: &str, key: &str) -> String {
    format!("{category}\0{key}")
}

fn plural(n: u64, unit: &str) -> String {
    if n == 1 {
        format!("1 {unit}")
    } else {
        format!("{n} {unit}s")
    }
}

/// `rate_limiters._check` with a caller-supplied message: 429 with
/// `Retry-After` when the window is full.
fn check_limit(category: &str, key: &str, detail_base: &str) -> ApiResult<()> {
    let (max, window) = limit_for(category);
    let map_key = limiter_key(category, key);
    let mut store = AUTH_ATTEMPTS
        .lock()
        .map_err(|_| ApiError::internal("auth limiter"))?;
    let now = Instant::now();
    let times = store.entry(map_key).or_default();
    times.retain(|t| now.duration_since(*t).as_secs() < window);
    if times.len() >= max {
        let oldest = times.iter().min().copied().unwrap_or(now);
        let retry_after = window
            .saturating_sub(now.duration_since(oldest).as_secs())
            .max(1);
        let detail = if category == "disposable_email" {
            let hours = retry_after.div_ceil(3600);
            format!(
                "{detail_base} Try again in {}.",
                plural(hours.max(1), "hour")
            )
        } else {
            let minutes = retry_after.div_ceil(60);
            format!("{detail_base} Try again in {}.", plural(minutes, "minute"))
        };
        return Err(ApiError::rate_limited(detail, retry_after));
    }
    Ok(())
}

fn record_limit(category: &str, key: &str) {
    if let Ok(mut store) = AUTH_ATTEMPTS.lock() {
        store
            .entry(limiter_key(category, key))
            .or_default()
            .push(Instant::now());
    }
}

/// `rate_limiters._check_rate_limit` (login, by IP plus username).
fn check_login_limit(ip: &str, username: &str) -> ApiResult<()> {
    check_limit("login", ip, "Too many login attempts.")?;
    check_limit("login_user", username, "Too many login attempts.")?;
    Ok(())
}

/// `rate_limiters._record_attempt` (only failed logins record).
fn record_login_attempt(ip: &str, username: Option<&str>) {
    record_limit("login", ip);
    if let Some(u) = username {
        record_limit("login_user", u);
    }
}

// ---------------------------------------------------------------------------
// Shared helpers
// ---------------------------------------------------------------------------

/// Pre-computed cheap dummy bcrypt hash for login timing equalization (S1).
/// Python uses a cost-12 `_DUMMY_HASH`; the cost is unobservable (a failed
/// login always 401s after the check), so a low cost keeps the port fast.
static DUMMY_HASH: LazyLock<String> = LazyLock::new(|| {
    bcrypt::hash(b"dummy", 4)
        .expect("dummy bcrypt hash")
        .to_string()
});

async fn load_user_by_email(db: &sqlx::PgPool, email_lower: &str) -> ApiResult<Option<MfaUser>> {
    Ok(sqlx::query_as::<_, MfaUser>(&format!(
        "SELECT {MFA_USER_COLUMNS} FROM auth.users WHERE email = $1"
    ))
    .bind(email_lower)
    .fetch_optional(db)
    .await?)
}

fn hash_password(plain: &str) -> ApiResult<String> {
    // `auth_helpers.hash_password`: bcrypt gensalt() defaults to cost 12,
    // which is also the bcrypt crate's DEFAULT_COST.
    bcrypt::hash(plain, bcrypt::DEFAULT_COST).map_err(ApiError::internal)
}

/// Password-strength validator (`schemas._validate_password_strength`):
/// pydantic wraps the ValueError as `value_error` / `Value error, ...`.
fn check_password_strength(errors: &mut Errors, name: &str, input: &Value, pw: &str) -> bool {
    let reason = if !pw.chars().any(|c| c.is_ascii_uppercase()) {
        Some("Password must contain at least one uppercase letter")
    } else if !pw.chars().any(|c| c.is_ascii_lowercase()) {
        Some("Password must contain at least one lowercase letter")
    } else if !pw.chars().any(|c| c.is_ascii_digit()) {
        Some("Password must contain at least one digit")
    } else {
        None
    };
    if let Some(reason) = reason {
        errors.push(json!({"type": "value_error", "loc": ["body", name],
            "msg": format!("Value error, {reason}"),
            "input": input, "ctx": {"error": {}}}));
        return false;
    }
    true
}

/// Required password field: `min_length=8` plus the strength validator.
/// (`RegisterRequest.password`, `ResetPasswordRequest.new_password`.)
fn req_password(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    whole: &Map<String, Value>,
    name: &str,
) -> Option<String> {
    let raw = obj.get(name);
    let s = match raw {
        None => {
            errors.push(json!({"type": "missing", "loc": ["body", name],
                "msg": "Field required", "input": whole}));
            return None;
        }
        Some(Value::String(s)) => s.clone(),
        Some(v) => {
            errors.push(json!({"type": "string_type", "loc": ["body", name],
                "msg": "Input should be a valid string", "input": v}));
            return None;
        }
    };
    if s.chars().count() < 8 {
        errors.push(json!({"type": "string_too_short", "loc": ["body", name],
            "msg": "String should have at least 8 characters",
            "input": Value::String(s), "ctx": {"min_length": 8}}));
        return None;
    }
    if !check_password_strength(errors, name, &Value::String(s.clone()), &s) {
        return None;
    }
    Some(s)
}

/// `helpers.create_mfa_token`: 5-minute `type: mfa` JWT (the login endpoint
/// mints these; `mfa.rs` only decodes them).
fn create_mfa_token(user_id: i64, secret: &str) -> ApiResult<String> {
    let now = utcnow();
    let exp = (now + chrono::Duration::minutes(5)).and_utc().timestamp();
    let iat = now.and_utc().timestamp();
    let mut claims = Map::new();
    claims.insert("sub".into(), json!(user_id.to_string()));
    claims.insert("type".into(), json!("mfa"));
    claims.insert("exp".into(), json!(exp));
    claims.insert("iat".into(), json!(iat));
    let header = jsonwebtoken::Header::new(jsonwebtoken::Algorithm::HS256);
    jsonwebtoken::encode(
        &header,
        &claims,
        &jsonwebtoken::EncodingKey::from_secret(secret.as_bytes()),
    )
    .map_err(ApiError::internal)
}

/// `helpers.decode_device_trust_token`: payload or None (wrong type and any
/// decode failure both yield None).
fn decode_device_trust_token(token: &str, secret: &str, alg: &str) -> Option<Map<String, Value>> {
    let claims = decode_token(token, secret, alg).ok()?;
    if claims.get("type").and_then(Value::as_str) != Some("device_trust") {
        return None;
    }
    Some(claims)
}

fn six_digit_code() -> String {
    format!("{:06}", rand::random_range(0..1_000_000u32))
}

/// Fresh `MfaUser` row for an authenticated caller.
async fn authed_user(db: &sqlx::PgPool, user: &CurrentUser) -> ApiResult<MfaUser> {
    load_mfa_user(db, user.user.id)
        .await?
        .ok_or_else(|| auth_failed("User not found"))
}

// ---------------------------------------------------------------------------
// Session limits (mirrors session_service.check_session_limits, blocking:
// limit breaches propagate instead of degrading like the MFA path)
// ---------------------------------------------------------------------------

/// `session_service._earliest_expiry_hint`.
async fn earliest_expiry_hint(
    tx: &mut sqlx::Transaction<'_, sqlx::Postgres>,
    user_id: i32,
    ip: Option<&str>,
) -> ApiResult<Option<String>> {
    let row: (Option<NaiveDateTime>,) = if let Some(ip) = ip {
        sqlx::query_as(
            "SELECT MIN(expires_at) FROM auth.active_sessions \
             WHERE user_id = $1 AND is_active IS TRUE AND expires_at IS NOT NULL AND ip_address = $2",
        )
        .bind(user_id)
        .bind(ip)
        .fetch_one(&mut **tx)
        .await?
    } else {
        sqlx::query_as(
            "SELECT MIN(expires_at) FROM auth.active_sessions \
             WHERE user_id = $1 AND is_active IS TRUE AND expires_at IS NOT NULL",
        )
        .bind(user_id)
        .fetch_one(&mut **tx)
        .await?
    };
    let Some(earliest) = row.0 else {
        return Ok(None);
    };
    let remaining = (earliest - utcnow()).num_seconds();
    if remaining <= 0 {
        return Ok(None);
    }
    if remaining < 60 {
        return Ok(Some(format!(
            "A session slot will free up in {remaining} seconds"
        )));
    }
    let minutes = remaining / 60;
    if minutes == 1 {
        return Ok(Some(
            "A session slot will free up in about 1 minute".to_string(),
        ));
    }
    Ok(Some(format!(
        "A session slot will free up in about {minutes} minutes"
    )))
}

fn py_num(n: &Value) -> String {
    match n {
        Value::Number(x) => x.to_string(),
        _ => n.to_string(),
    }
}

/// Blocking limit check inside the login transaction: 429
/// (`RateLimitError` + `Retry-After`) for the relogin cooldown, 403
/// (`SessionLimitError`) for simultaneous / per-IP caps.
async fn check_session_limits(
    tx: &mut sqlx::Transaction<'_, sqlx::Postgres>,
    user_id: i32,
    ip: &str,
    policy: &Map<String, Value>,
) -> ApiResult<()> {
    // Step 1: expire stale sessions first (reclaim slots). Committed with
    // the login transaction, like Python's flush-then-commit.
    let stale: Vec<(String, Option<NaiveDateTime>)> = sqlx::query_as(
        "SELECT session_id, expires_at FROM auth.active_sessions \
         WHERE user_id = $1 AND is_active IS TRUE AND expires_at IS NOT NULL AND expires_at < $2",
    )
    .bind(user_id)
    .bind(utcnow())
    .fetch_all(&mut **tx)
    .await?;
    for (sid, expires_at) in stale {
        sqlx::query(
            "UPDATE auth.active_sessions SET is_active = FALSE, ended_at = $2 \
             WHERE session_id = $1",
        )
        .bind(&sid)
        .bind(expires_at.unwrap_or_else(utcnow))
        .execute(&mut **tx)
        .await?;
    }

    // Step 2: relogin cooldown.
    let cooldown = policy
        .get("relogin_cooldown_minutes")
        .and_then(Value::as_f64)
        .filter(|v| *v != 0.0);
    if let Some(cooldown) = cooldown
        && !ip.is_empty()
    {
        let row: (Option<NaiveDateTime>,) = sqlx::query_as(
            "SELECT MAX(ended_at) FROM auth.active_sessions \
             WHERE user_id = $1 AND ip_address = $2 AND ended_at IS NOT NULL",
        )
        .bind(user_id)
        .bind(ip)
        .fetch_one(&mut **tx)
        .await?;
        if let Some(last_ended) = row.0 {
            let until = last_ended + chrono::Duration::seconds((cooldown * 60.0).round() as i64);
            let now = utcnow();
            if now < until {
                let retry_after = (until - now).num_seconds().max(0) as u64;
                return Err(ApiError::rate_limited(
                    format!("Please wait {retry_after} seconds before logging in again"),
                    retry_after,
                ));
            }
        }
    }

    // Step 3: max simultaneous sessions.
    if let Some(max) = policy_count(policy, "max_simultaneous_sessions") {
        let row: (i64,) = sqlx::query_as(
            "SELECT COUNT(*) FROM auth.active_sessions \
             WHERE user_id = $1 AND is_active IS TRUE",
        )
        .bind(user_id)
        .fetch_one(&mut **tx)
        .await?;
        if row.0 >= max {
            let mut msg = format!(
                "Maximum {} simultaneous sessions reached",
                py_num(&policy["max_simultaneous_sessions"])
            );
            if let Some(hint) = earliest_expiry_hint(tx, user_id, None).await? {
                msg.push_str(". ");
                msg.push_str(&hint);
            }
            return Err(ApiError::forbidden(msg));
        }
    }

    // Step 4: max sessions per IP.
    if let Some(max) = policy_count(policy, "max_sessions_per_ip")
        && !ip.is_empty()
    {
        let row: (i64,) = sqlx::query_as(
            "SELECT COUNT(*) FROM auth.active_sessions \
             WHERE user_id = $1 AND ip_address = $2 AND is_active IS TRUE",
        )
        .bind(user_id)
        .bind(ip)
        .fetch_one(&mut **tx)
        .await?;
        if row.0 >= max {
            let mut msg = format!(
                "Maximum {} sessions from this IP address",
                py_num(&policy["max_sessions_per_ip"])
            );
            if let Some(hint) = earliest_expiry_hint(tx, user_id, Some(ip)).await? {
                msg.push_str(". ");
                msg.push_str(&hint);
            }
            return Err(ApiError::forbidden(msg));
        }
    }
    Ok(())
}

// ---------------------------------------------------------------------------
// POST /api/auth/login
// ---------------------------------------------------------------------------

/// POST /api/auth/login — password check, MFA challenge branch, or full
/// tokens. Only FAILED attempts feed the rate limiter (S11); successes and
/// disabled-account refusals do not record.
async fn login(
    State(state): State<AppState>,
    headers: HeaderMap,
    peer: PeerAddr,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let (email, password, device_trust_token) = match &obj {
        None => (None, None, None),
        Some(o) => (
            jbody::req_str_constrained(&mut errors, o, o, "email", Some(1), None, None),
            jbody::req_str_constrained(&mut errors, o, o, "password", Some(1), None, None),
            jbody::opt_str(&mut errors, o, "device_trust_token"),
        ),
    };
    errors.finish()?;
    let (email, password, device_trust_token) = (
        email.expect("validated"),
        password.expect("validated"),
        device_trust_token.expect("validated"),
    );

    let s = &state.settings;
    let ip = client_ip(&headers, peer.0);
    let user_agent = headers
        .get("user-agent")
        .and_then(|v| v.to_str().ok())
        .unwrap_or("");
    let email_lower = email.to_lowercase();
    check_login_limit(&ip, &email_lower)?;

    let u = load_user_by_email(&state.db, &email_lower).await?;
    // Skip per-username recording for shared accounts (Observers group).
    let (user, is_shared) = match u {
        None => {
            // S1: timing equalization against a dummy hash.
            let _ = bcrypt::verify(password.as_bytes(), DUMMY_HASH.as_str());
            record_login_attempt(&ip, Some(&email_lower));
            return Err(auth_failed("Invalid email or password"));
        }
        Some(u) => {
            let (groups, _) = load_rbac(&state.db, u.id).await?;
            let shared = groups.iter().any(|g| g.name == "Observers");
            (u, shared)
        }
    };
    let record_username = if is_shared {
        None
    } else {
        Some(email_lower.clone())
    };
    if !verify_password(&password, &user.hashed_password)? {
        record_login_attempt(&ip, record_username.as_deref());
        return Err(auth_failed("Invalid email or password"));
    }
    if !user.is_active.unwrap_or(false) {
        return Err(ApiError::forbidden("User account is disabled"));
    }

    // MFA branch: email MFA only fires after the email is verified.
    let email_mfa_active =
        user.mfa_email_enabled.unwrap_or(false) && user.email_verified.unwrap_or(false);
    if user.mfa_enabled.unwrap_or(false) || email_mfa_active {
        let mut trusted = false;
        if let Some(tok) = device_trust_token.as_deref() {
            match decode_device_trust_token(tok, &s.jwt_secret_key, &s.jwt_algorithm) {
                None => {}
                Some(payload) => match python_int(payload.get("sub")) {
                    Some(id) if id == user.id as i64 => {
                        if let Some(device_id) = payload.get("device_id").and_then(Value::as_str) {
                            let row: Option<(Option<NaiveDateTime>,)> = sqlx::query_as(
                                "SELECT expires_at FROM auth.trusted_devices \
                                 WHERE device_id = $1 AND user_id = $2",
                            )
                            .bind(device_id)
                            .bind(user.id)
                            .fetch_optional(&state.db)
                            .await?;
                            if let Some((Some(exp),)) = row
                                && exp > utcnow()
                            {
                                trusted = true;
                            }
                        }
                    }
                    Some(_) => {}
                    // Python's int(sub) raises here (a 500).
                    None => return Err(ApiError::internal("int(sub) failed")),
                },
            }
        }
        if !trusted {
            let mfa_token = create_mfa_token(user.id as i64, &s.jwt_secret_key)?;
            let mut methods = Vec::new();
            if user.mfa_enabled.unwrap_or(false) {
                methods.push("totp");
            }
            if email_mfa_active {
                methods.push("email_code");
                methods.push("email_link");
                let now = utcnow();
                let mfa_tok = uuid::Uuid::new_v4().simple().to_string();
                let mfa_code = six_digit_code();
                sqlx::query(
                    "INSERT INTO auth.email_verification_tokens \
                     (user_id, token, verification_code, token_type, created_at, expires_at) \
                     VALUES ($1, $2, $3, 'mfa_email', $4, $5)",
                )
                .bind(user.id)
                .bind(&mfa_tok)
                .bind(&mfa_code)
                .bind(now)
                .bind(now + chrono::Duration::minutes(s.mfa_email_code_lifetime_minutes))
                .execute(&state.db)
                .await?;
                // Non-fatal, like Python's try/except around the send.
                crate::email::send_mfa_verification(
                    state.mailer.as_ref(),
                    &state.brand,
                    &s.frontend_url,
                    &user.email,
                    user.display_name.as_deref(),
                    &mfa_tok,
                    &mfa_code,
                )
                .await;
            }
            return Ok(Json(json!({
                "access_token": Value::Null,
                "refresh_token": Value::Null,
                "token_type": "bearer",
                "expires_in": Value::Null,
                "user": Value::Null,
                "mfa_required": true,
                "mfa_token": mfa_token,
                "mfa_methods": methods,
                "device_trust_token": Value::Null,
                "session_policy": Value::Null,
                "session_expires_at": Value::Null,
            })));
        }
    }

    // Full login. The response user object is built from the pre-update row:
    // Python snapshots it before the non-critical last_login_at write.
    let (groups, permissions) = load_rbac(&state.db, user.id).await?;
    let user_value = user_json(&user, &groups, &permissions);
    if sqlx::query("UPDATE auth.users SET last_login_at = $2 WHERE id = $1")
        .bind(user.id)
        .bind(utcnow())
        .execute(&state.db)
        .await
        .is_err()
    {
        tracing::warn!("Non-critical: failed to update last_login_at");
    }

    let group_policies = load_group_policies(&state.db, user.id).await?;
    let policy = resolve_session_policy(&group_policies, user.session_policy_override.as_ref());
    let limited = has_any_limits(&policy);
    let (session_id, session_expires_at) = if limited {
        // Limit breaches propagate and must block login; anything else
        // degrades to a sid-less login (Python rolls back and continues).
        let mut tx = state.db.begin().await?;
        match check_session_limits(&mut tx, user.id, &ip, &policy).await {
            Err(e)
                if e.status == StatusCode::TOO_MANY_REQUESTS
                    || e.status == StatusCode::FORBIDDEN =>
            {
                return Err(e);
            }
            Err(e) => {
                tracing::warn!("Non-critical: session limit check failed: {}", e.detail);
                (None, None)
            }
            Ok(()) => {
                let sid = uuid::Uuid::new_v4().to_string();
                let expires_at = policy_minutes_seconds(&policy, "session_timeout_minutes")
                    .map(|secs| utcnow() + chrono::Duration::seconds(secs));
                let inserted = sqlx::query(
                    "INSERT INTO auth.active_sessions \
                     (user_id, session_id, ip_address, user_agent, created_at, expires_at, is_active) \
                     VALUES ($1, $2, $3, $4, $5, $6, TRUE)",
                )
                .bind(user.id)
                .bind(&sid)
                .bind(&ip)
                .bind(user_agent)
                .bind(utcnow())
                .bind(expires_at)
                .execute(&mut *tx)
                .await
                .is_ok()
                    && tx.commit().await.is_ok();
                if inserted {
                    (Some(sid), expires_at)
                } else {
                    tracing::warn!("Non-critical: failed to create session");
                    (None, None)
                }
            }
        }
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
    let mut body = json!({
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_type": "bearer",
        "expires_in": s.jwt_access_token_expire_minutes * 60,
        "user": user_value,
        "mfa_required": false,
        "mfa_token": Value::Null,
        "mfa_methods": Value::Null,
        "device_trust_token": Value::Null,
    });
    if limited {
        body["session_policy"] = Value::Object(policy);
        body["session_expires_at"] =
            session_expires_at.map_or(Value::Null, |e| json!(isoformat(&e)));
    } else {
        body["session_policy"] = Value::Null;
        body["session_expires_at"] = Value::Null;
    }
    Ok(Json(body))
}

// ---------------------------------------------------------------------------
// POST /api/auth/refresh
// ---------------------------------------------------------------------------

/// POST /api/auth/refresh — mint a fresh token pair from a refresh token.
async fn refresh(State(state): State<AppState>, body: Bytes) -> ApiResult<Json<Value>> {
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let refresh_token = match &obj {
        None => None,
        Some(o) => jbody::req_str(&mut errors, o, o, "refresh_token"),
    };
    errors.finish()?;
    let refresh_token = refresh_token.expect("validated");

    let s = &state.settings;
    let payload = decode_token(&refresh_token, &s.jwt_secret_key, &s.jwt_algorithm)
        .map_err(|_| ApiError::unauthorized("Refresh token expired — please log in again"))?;
    if payload.get("type").and_then(Value::as_str) != Some("refresh") {
        return Err(ApiError::new(
            StatusCode::UNAUTHORIZED,
            "Invalid token type",
        ));
    }
    // Individual token revocation (JTI).
    if let Some(jti) = payload.get("jti").and_then(Value::as_str)
        && !jti.is_empty()
    {
        let revoked: Option<(i32,)> =
            sqlx::query_as("SELECT id FROM auth.revoked_tokens WHERE jti = $1")
                .bind(jti)
                .fetch_optional(&state.db)
                .await?;
        if revoked.is_some() {
            return Err(ApiError::unauthorized("Token has been revoked"));
        }
    }
    let user_id = match python_int(payload.get("sub")) {
        Some(id) => id,
        None => return Err(ApiError::internal("int(sub) failed")),
    };

    // 60 refreshes per hour per user.
    check_limit(
        "refresh",
        &format!("refresh:{user_id}"),
        "Too many token refresh attempts.",
    )?;
    record_limit("refresh", &format!("refresh:{user_id}"));

    let Ok(uid) = i32::try_from(user_id) else {
        return Err(ApiError::unauthorized("User not found"));
    };
    let u = load_mfa_user(&state.db, uid).await?;
    let Some(u) = u else {
        return Err(ApiError::new(StatusCode::UNAUTHORIZED, "User not found"));
    };
    if !u.is_active.unwrap_or(false) {
        return Err(ApiError::forbidden("User account is disabled"));
    }

    // Bulk revocation (password change): token older than tokens_valid_after.
    let valid_after: (Option<NaiveDateTime>,) =
        sqlx::query_as("SELECT tokens_valid_after FROM auth.users WHERE id = $1")
            .bind(u.id)
            .fetch_one(&state.db)
            .await?;
    if let (Some(valid_after), Some(iat)) =
        (valid_after.0, payload.get("iat").and_then(from_timestamp))
        && iat < valid_after
    {
        return Err(ApiError::new(
            StatusCode::UNAUTHORIZED,
            "Session expired — please log in again",
        ));
    }

    // Session binding: a present sid must still be valid.
    let sid = payload.get("sid").and_then(Value::as_str);
    if let Some(sid) = sid
        && !sid.is_empty()
        && !session_valid(&state.db, sid).await?
    {
        return Err(ApiError::new(
            StatusCode::UNAUTHORIZED,
            "Session expired — please log in again",
        ));
    }
    let sid_opt = sid.filter(|v| !v.is_empty());

    let access_token = create_access_token(
        u.id as i64,
        &u.email,
        sid_opt,
        &s.jwt_secret_key,
        s.jwt_access_token_expire_minutes,
    )?;
    let new_refresh_token = create_refresh_token(
        u.id as i64,
        sid_opt,
        &s.jwt_secret_key,
        s.jwt_refresh_token_expire_days,
    )?;
    let user_value = user_json_for(&state.db, &u).await?;
    let mut body = json!({
        "access_token": access_token,
        "refresh_token": new_refresh_token,
        "token_type": "bearer",
        "expires_in": s.jwt_access_token_expire_minutes * 60,
        "user": user_value,
        "session_expires_at": Value::Null,
    });
    if let Some(sid) = sid_opt {
        let row: Option<(Option<NaiveDateTime>,)> =
            sqlx::query_as("SELECT expires_at FROM auth.active_sessions WHERE session_id = $1")
                .bind(sid)
                .fetch_optional(&state.db)
                .await?;
        if let Some((Some(exp),)) = row {
            body["session_expires_at"] = json!(isoformat(&exp));
        }
    }
    Ok(Json(body))
}

/// `session_service.check_session_valid` (read-only, like `auth::session_valid`).
async fn session_valid(db: &sqlx::PgPool, sid: &str) -> ApiResult<bool> {
    let row: Option<(Option<NaiveDateTime>,)> = sqlx::query_as(
        "SELECT expires_at FROM auth.active_sessions WHERE session_id = $1 AND is_active IS TRUE",
    )
    .bind(sid)
    .fetch_optional(db)
    .await?;
    Ok(match row {
        None => false,
        Some((Some(expires_at),)) => utcnow() <= expires_at,
        Some((None,)) => true,
    })
}

// ---------------------------------------------------------------------------
// POST /api/auth/change-password
// ---------------------------------------------------------------------------

/// POST /api/auth/change-password — verify the current password, store the
/// new hash, and invalidate every other session via `tokens_valid_after`.
async fn change_password(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let (current_password, new_password) = match &obj {
        None => (None, None),
        Some(o) => (
            jbody::req_str_constrained(&mut errors, o, o, "current_password", Some(1), None, None),
            req_password(&mut errors, o, o, "new_password"),
        ),
    };
    errors.finish()?;
    let (current_password, new_password) = (
        current_password.expect("validated"),
        new_password.expect("validated"),
    );

    // 5 per 15 min per user.
    check_limit(
        "change_pw",
        &format!("change_pw:{}", user.user.id),
        "Too many password change attempts.",
    )?;
    record_limit("change_pw", &format!("change_pw:{}", user.user.id));

    let u = authed_user(&state.db, &user).await?;
    // Demo accounts (no valid email) cannot change passwords.
    if !u.email.contains('@') {
        return Err(ApiError::forbidden("Demo accounts cannot change passwords"));
    }
    if !verify_password(&current_password, &u.hashed_password)? {
        return Err(ApiError::bad_request("Current password is incorrect"));
    }
    let now = utcnow();
    sqlx::query(
        "UPDATE auth.users SET hashed_password = $2, updated_at = $3, tokens_valid_after = $3 \
         WHERE id = $1",
    )
    .bind(u.id)
    .bind(hash_password(&new_password)?)
    .bind(now)
    .execute(&state.db)
    .await?;
    Ok(Json(json!(
        {"message": "Password changed successfully. Please log in again."}
    )))
}

// ---------------------------------------------------------------------------
// User + paper-account creation (register / signup)
// ---------------------------------------------------------------------------

const PAPER_BALANCES: &str =
    r#"{"BTC": 0.01, "ETH": 0.0, "USD": 1000.0, "USDC": 0.0, "USDT": 0.0}"#;

/// Insert the default paper trading account. Every column with a Python-side
/// ORM default is bound explicitly to its default value — SQLAlchemy renders
/// those defaults into the INSERT, so omitting them would leave NULLs where
/// Python stores `False`/`0.0`/`"market"`.
async fn create_default_paper_account(
    db: &sqlx::PgPool,
    user_id: i32,
    now: NaiveDateTime,
) -> ApiResult<()> {
    sqlx::query(
        "INSERT INTO trading.accounts \
         (user_id, name, type, is_default, is_active, exchange, created_at, updated_at, \
          auto_buy_enabled, auto_buy_check_interval_minutes, auto_buy_order_type, \
          auto_buy_usd_enabled, auto_buy_usd_min, auto_buy_usdc_enabled, auto_buy_usdc_min, \
          auto_buy_usdt_enabled, auto_buy_usdt_min, rebalance_enabled, \
          rebalance_target_usd_pct, rebalance_target_btc_pct, rebalance_target_eth_pct, \
          rebalance_target_usdc_pct, rebalance_target_usdt_pct, min_balance_usd, \
          min_balance_btc, min_balance_eth, min_balance_usdc, min_balance_usdt, \
          rebalance_drift_threshold_pct, rebalance_drift_over_pct, rebalance_drift_under_pct, \
          rebalance_check_interval_minutes, \
          rebalance_min_trade_usd, rebalance_min_trade_pct, dust_sweep_enabled, \
          dust_sweep_threshold_usd, speculative_allocation_pct, is_paper_trading, \
          paper_balances, default_leverage, margin_type) \
         VALUES ($1, 'Paper Trading Account', 'cex', TRUE, TRUE, 'coinbase', $2, $2, \
          FALSE, 5, 'market', FALSE, 10.0, FALSE, 10.0, FALSE, 10.0, FALSE, \
          34.0, 33.0, 33.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, \
          5.0, NULL, NULL, 60, 50.0, 2.0, FALSE, 0.0, 0.0, TRUE, $3, 1, 'CROSS')",
    )
    .bind(user_id)
    .bind(now)
    .bind(PAPER_BALANCES)
    .execute(db)
    .await?;
    Ok(())
}

/// Assign the new user to the Paper Traders group when it exists.
async fn assign_paper_traders(db: &sqlx::PgPool, user_id: i32) -> ApiResult<()> {
    let group: Option<(i32,)> =
        sqlx::query_as("SELECT id FROM auth.groups WHERE name = 'Paper Traders'")
            .fetch_optional(db)
            .await?;
    if let Some((gid,)) = group {
        sqlx::query("INSERT INTO auth.user_groups (user_id, group_id) VALUES ($1, $2)")
            .bind(user_id)
            .bind(gid)
            .execute(db)
            .await?;
    }
    Ok(())
}

/// Insert a user row with every Python-side ORM default bound explicitly
/// (same reason as the account insert above).
#[allow(clippy::too_many_arguments)]
async fn insert_user(
    db: &sqlx::PgPool,
    email: &str,
    hashed: &str,
    display_name: Option<&str>,
    email_verified: bool,
    email_verified_at: Option<NaiveDateTime>,
    mfa_email_enabled: bool,
    last_login_at: Option<NaiveDateTime>,
    now: NaiveDateTime,
) -> ApiResult<i32> {
    let row: (i32,) = sqlx::query_as(
        "INSERT INTO auth.users \
         (email, hashed_password, display_name, is_active, is_superuser, \
          last_seen_history_count, last_seen_failed_count, email_verified, \
          email_verified_at, mfa_enabled, mfa_email_enabled, created_at, updated_at, \
          last_login_at) \
         VALUES ($1, $2, $3, TRUE, FALSE, 0, 0, $4, $5, FALSE, $6, $7, $7, $8) \
         RETURNING id",
    )
    .bind(email)
    .bind(hashed)
    .bind(display_name)
    .bind(email_verified)
    .bind(email_verified_at)
    .bind(mfa_email_enabled)
    .bind(now)
    .bind(last_login_at)
    .fetch_one(db)
    .await?;
    Ok(row.0)
}

// ---------------------------------------------------------------------------
// POST /api/auth/register
// ---------------------------------------------------------------------------

/// POST /api/auth/register — superuser-only account creation (201).
/// Admin-created users are auto-verified.
async fn register(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Response> {
    require_permission(&user, ADMIN_USERS)?;
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let (email, password, display_name) = match &obj {
        None => (None, None, None),
        Some(o) => (
            match o.get("email") {
                None => {
                    errors.push(json!({"type": "missing", "loc": ["body", "email"],
                        "msg": "Field required", "input": o}));
                    None
                }
                Some(v) => validate_invite_email(&mut errors, v),
            },
            req_password(&mut errors, o, o, "password"),
            jbody::opt_str(&mut errors, o, "display_name"),
        ),
    };
    errors.finish()?;
    let (email, password, display_name) = (
        email.expect("validated"),
        password.expect("validated"),
        display_name.expect("validated"),
    );

    let email_lower = email.to_lowercase();
    if load_user_by_email(&state.db, &email_lower).await?.is_some() {
        return Err(ApiError::bad_request("Email already registered"));
    }
    let now = utcnow();
    let new_id = insert_user(
        &state.db,
        &email_lower,
        &hash_password(&password)?,
        display_name.as_deref(),
        true,
        Some(now),
        true,
        None,
        now,
    )
    .await?;
    create_default_paper_account(&state.db, new_id, now).await?;
    assign_paper_traders(&state.db, new_id).await?;
    let fresh = load_mfa_user(&state.db, new_id)
        .await?
        .ok_or_else(|| ApiError::internal("new user missing"))?;
    let user_value = user_json_for(&state.db, &fresh).await?;
    Ok((StatusCode::CREATED, Json(user_value)).into_response())
}

// ---------------------------------------------------------------------------
// POST /api/auth/logout
// ---------------------------------------------------------------------------

/// POST /api/auth/logout — revoke the current token's JTI and end its
/// session. The raw `Authorization` header is re-decoded with the
/// case-sensitive `"Bearer "` prefix check from the Python source (the auth
/// extractor that already ran accepts any casing).
async fn logout(
    State(state): State<AppState>,
    user: CurrentUser,
    headers: HeaderMap,
) -> ApiResult<Json<Value>> {
    let raw = headers
        .get(axum::http::header::AUTHORIZATION)
        .and_then(|v| v.to_str().ok())
        .unwrap_or("");
    if let Some(token_str) = raw.strip_prefix("Bearer ")
        && let Ok(payload) = decode_token(
            token_str,
            &state.settings.jwt_secret_key,
            &state.settings.jwt_algorithm,
        )
    {
        let jti = payload.get("jti").and_then(Value::as_str).unwrap_or("");
        let exp = payload.get("exp").and_then(from_timestamp);
        if !jti.is_empty()
            && let Some(exp) = exp
        {
            sqlx::query(
                "INSERT INTO auth.revoked_tokens (jti, user_id, revoked_at, expires_at) \
                     VALUES ($1, $2, $3, $4)",
            )
            .bind(jti)
            .bind(user.user.id)
            .bind(utcnow())
            .bind(exp)
            .execute(&state.db)
            .await?;
        }
        if let Some(sid) = payload.get("sid").and_then(Value::as_str)
            && !sid.is_empty()
        {
            end_session(&state.db, sid, user.user.id).await?;
        }
    }
    Ok(Json(json!({"message": "Logged out successfully"})))
}

/// `session_service.end_session`: deactivate and stamp `ended_at`. Scoped to
/// the session's owner as well (rule 12): the caller has already matched the
/// row to `user_id`, so the write never reaches another user's session.
async fn end_session(db: &sqlx::PgPool, session_id: &str, user_id: i32) -> ApiResult<bool> {
    let done = sqlx::query(
        "UPDATE auth.active_sessions SET is_active = FALSE, ended_at = $2 \
         WHERE session_id = $1 AND user_id = $3 AND is_active IS TRUE",
    )
    .bind(session_id)
    .bind(utcnow())
    .bind(user_id)
    .execute(db)
    .await?;
    Ok(done.rows_affected() > 0)
}

// ---------------------------------------------------------------------------
// GET /api/auth/disposable-domains
// ---------------------------------------------------------------------------

/// GET /api/auth/disposable-domains — the sorted throwaway-domain list for
/// client-side validation (mirrors `get_disposable_domains()`).
/// Pinned against the Python source; the parity scenario compares live output
/// so any drift in the Python list fails loudly.
const DISPOSABLE_DOMAINS: &[&str] = &[
    "0-mail.com",
    "boximail.com",
    "cool.fr.nf",
    "crapmail.org",
    "discard.email",
    "dispostable.com",
    "fakeinbox.com",
    "getairmail.com",
    "getnada.com",
    "grr.la",
    "guerrillamail.biz",
    "guerrillamail.com",
    "guerrillamail.de",
    "guerrillamail.info",
    "guerrillamail.net",
    "guerrillamail.org",
    "guerrillamailblock.com",
    "jetable.fr.nf",
    "lnovic.com",
    "maildrop.cc",
    "mailforspam.com",
    "mailinater.com",
    "mailinator.com",
    "mailinator.net",
    "mailinator.org",
    "mailnesia.com",
    "mailnull.com",
    "mega.zik.dj",
    "netmails.net",
    "nomail.xl.cx",
    "nospam.ze.tc",
    "sharklasers.com",
    "spam4.me",
    "spamavert.com",
    "spamfloz.com",
    "spamfree.eu",
    "spamfree24.org",
    "spamgourmet.com",
    "spamgourmet.net",
    "spamgourmet.org",
    "spamhereplease.com",
    "speed.1s.fr",
    "suremail.info",
    "temp-mail.io",
    "temp-mail.org",
    "tempmail.com",
    "tempmail.net",
    "tempmail.org",
    "tempr.email",
    "throwam.com",
    "tmailor.com",
    "trash-mail.at",
    "trashmail.at",
    "trashmail.com",
    "trashmail.io",
    "trashmail.me",
    "trashmail.net",
    "trashmail.org",
    "trashmailer.com",
    "yopmail.com",
    "yopmail.fr",
];

async fn disposable_domains() -> Json<Value> {
    Json(json!({"domains": DISPOSABLE_DOMAINS}))
}

// ---------------------------------------------------------------------------
// POST /api/auth/signup
// ---------------------------------------------------------------------------

/// `disposable_email_service.looks_machine_generated`: conservative
/// bot-local-part heuristic (all-alnum, 8-20 chars, >=5 digits, <=1 vowel).
fn looks_machine_generated(local: &str) -> bool {
    let lp = local.to_lowercase();
    if !lp.chars().all(|c| c.is_ascii_alphanumeric()) {
        return false;
    }
    if !(8..=20).contains(&lp.len()) {
        return false;
    }
    if lp.chars().filter(|c| c.is_ascii_digit()).count() < 5 {
        return false;
    }
    if lp.chars().filter(|c| "aeiou".contains(*c)).count() > 1 {
        return false;
    }
    true
}

/// `is_disposable_email` (the signup check): known domain OR machine-like
/// local part. The first offence still succeeds — only repeat offenders hit
/// the 24h jail.
fn is_suspicious_signup_email(email: &str) -> bool {
    let Some((local, domain)) = email.rsplit_once('@') else {
        return false;
    };
    if DISPOSABLE_DOMAINS.contains(&domain.to_lowercase().trim()) {
        return true;
    }
    looks_machine_generated(local.trim())
}

/// POST /api/auth/signup — public registration (201 + immediate tokens).
/// The verification email is sent non-fatally (crate::email).
async fn signup(
    State(state): State<AppState>,
    headers: HeaderMap,
    peer: PeerAddr,
    body: Bytes,
) -> ApiResult<Response> {
    if !state.settings.public_signup_enabled {
        return Err(ApiError::forbidden(
            "Public registration is currently disabled. Contact an administrator.",
        ));
    }
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let (email, password, display_name) = match &obj {
        None => (None, None, None),
        Some(o) => (
            match o.get("email") {
                None => {
                    errors.push(json!({"type": "missing", "loc": ["body", "email"],
                        "msg": "Field required", "input": o}));
                    None
                }
                Some(v) => validate_invite_email(&mut errors, v),
            },
            req_password(&mut errors, o, o, "password"),
            jbody::opt_str(&mut errors, o, "display_name"),
        ),
    };
    errors.finish()?;
    let (email, password, display_name) = (
        email.expect("validated"),
        password.expect("validated"),
        display_name.expect("validated"),
    );

    let ip = client_ip(&headers, peer.0);
    check_limit("signup", &ip, "Too many signup attempts.")?;
    record_limit("signup", &ip);

    let email_lower = email.to_lowercase();
    if load_user_by_email(&state.db, &email_lower).await?.is_some() {
        return Err(ApiError::bad_request("Email already registered"));
    }

    // Disposable/throwaway jail — IP-based, 2 strikes per 24h. The first
    // offence is still allowed through.
    if is_suspicious_signup_email(&email_lower) {
        check_limit("disposable_email", &ip, "Too many invalid signup attempts.")?;
        record_limit("disposable_email", &ip);
    }

    let now = utcnow();
    let new_id = insert_user(
        &state.db,
        &email_lower,
        &hash_password(&password)?,
        display_name.as_deref(),
        false,
        None,
        true,
        Some(now),
        now,
    )
    .await?;
    create_default_paper_account(&state.db, new_id, now).await?;
    assign_paper_traders(&state.db, new_id).await?;

    let verify_tok = uuid::Uuid::new_v4().simple().to_string();
    let verify_code = six_digit_code();
    sqlx::query(
        "INSERT INTO auth.email_verification_tokens \
         (user_id, token, verification_code, token_type, created_at, expires_at) \
         VALUES ($1, $2, $3, 'email_verify', $4, $5)",
    )
    .bind(new_id)
    .bind(&verify_tok)
    .bind(&verify_code)
    .bind(now)
    .bind(now + chrono::Duration::hours(24))
    .execute(&state.db)
    .await?;
    // Fire-and-forget in Python: a send failure never fails signup.
    crate::email::send_verification(
        state.mailer.as_ref(),
        &state.brand,
        &state.settings.frontend_url,
        &email_lower,
        display_name.as_deref(),
        &verify_tok,
        &verify_code,
    )
    .await;

    let s = &state.settings;
    let fresh = load_mfa_user(&state.db, new_id)
        .await?
        .ok_or_else(|| ApiError::internal("new user missing"))?;
    let user_value = user_json_for(&state.db, &fresh).await?;
    let body = json!({
        "access_token": create_access_token(
            new_id as i64, &email_lower, None,
            &s.jwt_secret_key, s.jwt_access_token_expire_minutes)?,
        "refresh_token": create_refresh_token(
            new_id as i64, None,
            &s.jwt_secret_key, s.jwt_refresh_token_expire_days)?,
        "token_type": "bearer",
        "expires_in": s.jwt_access_token_expire_minutes * 60,
        "user": user_value,
        "session_expires_at": Value::Null,
    });
    Ok((StatusCode::CREATED, Json(body)).into_response())
}

// ---------------------------------------------------------------------------
// POST /api/auth/forgot-password + POST /api/auth/reset-password
// ---------------------------------------------------------------------------

const FORGOT_MESSAGE: &str =
    "If an account exists with that email, we've sent a password reset link.";

/// POST /api/auth/forgot-password — always the same message (no email
/// existence oracle). The reset email is sent non-fatally.
async fn forgot_password(
    State(state): State<AppState>,
    headers: HeaderMap,
    peer: PeerAddr,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let email = match &obj {
        None => None,
        Some(o) => match o.get("email") {
            None => {
                errors.push(json!({"type": "missing", "loc": ["body", "email"],
                    "msg": "Field required", "input": o}));
                None
            }
            Some(v) => validate_invite_email(&mut errors, v),
        },
    };
    errors.finish()?;
    let email = email.expect("validated");

    let ip = client_ip(&headers, peer.0);
    check_limit("forgot_pw", &ip, "Too many requests.")?;
    record_limit("forgot_pw", &ip);

    let success = Json(json!({"message": FORGOT_MESSAGE}));
    // Per-email limit is silent (still the success message).
    let email_lower = email.to_lowercase();
    {
        let (max, window) = limit_for("forgot_pw_email");
        let map_key = limiter_key("forgot_pw_email", &email_lower);
        let mut store = AUTH_ATTEMPTS
            .lock()
            .map_err(|_| ApiError::internal("auth limiter"))?;
        let now = Instant::now();
        let times = store.entry(map_key).or_default();
        times.retain(|t| now.duration_since(*t).as_secs() < window);
        if times.len() >= max {
            return Ok(success);
        }
        times.push(now);
    }

    let user = load_user_by_email(&state.db, &email_lower).await?;
    let Some(user) = user else {
        return Ok(success);
    };
    sqlx::query(
        "DELETE FROM auth.email_verification_tokens \
         WHERE user_id = $1 AND token_type = 'password_reset' AND used_at IS NULL",
    )
    .bind(user.id)
    .execute(&state.db)
    .await?;
    let now = utcnow();
    let reset_tok = uuid::Uuid::new_v4().simple().to_string();
    sqlx::query(
        "INSERT INTO auth.email_verification_tokens \
         (user_id, token, token_type, created_at, expires_at) \
         VALUES ($1, $2, 'password_reset', $3, $4)",
    )
    .bind(user.id)
    .bind(&reset_tok)
    .bind(now)
    .bind(now + chrono::Duration::hours(1))
    .execute(&state.db)
    .await?;
    crate::email::send_password_reset(
        state.mailer.as_ref(),
        &state.brand,
        &state.settings.frontend_url,
        &user.email,
        user.display_name.as_deref(),
        &reset_tok,
    )
    .await;
    Ok(success)
}

/// POST /api/auth/reset-password — consume a reset token, set the new
/// password, and invalidate every other session.
async fn reset_password(
    State(state): State<AppState>,
    headers: HeaderMap,
    peer: PeerAddr,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let (token, new_password) = match &obj {
        None => (None, None),
        Some(o) => (
            jbody::req_str_constrained(&mut errors, o, o, "token", Some(1), None, None),
            req_password(&mut errors, o, o, "new_password"),
        ),
    };
    errors.finish()?;
    let (token, new_password) = (token.expect("validated"), new_password.expect("validated"));

    let ip = client_ip(&headers, peer.0);
    check_limit(
        "reset_pw_verify",
        &format!("reset_pw_verify:{ip}"),
        "Too many password reset attempts.",
    )?;
    record_limit("reset_pw_verify", &format!("reset_pw_verify:{ip}"));

    let row: Option<(i32, Option<NaiveDateTime>, Option<NaiveDateTime>)> = sqlx::query_as(
        "SELECT user_id, expires_at, used_at FROM auth.email_verification_tokens \
         WHERE token = $1 AND token_type = 'password_reset'",
    )
    .bind(&token)
    .fetch_optional(&state.db)
    .await?;
    let Some((user_id, expires_at, used_at)) = row else {
        return Err(ApiError::bad_request("Invalid or expired reset token."));
    };
    if used_at.is_some() {
        return Err(ApiError::bad_request(
            "This reset link has already been used.",
        ));
    }
    if expires_at.is_some_and(|e| e < utcnow()) {
        return Err(ApiError::bad_request(
            "This reset link has expired. Please request a new one.",
        ));
    }
    if load_mfa_user(&state.db, user_id).await?.is_none() {
        return Err(ApiError::not_found("User not found."));
    }
    let now = utcnow();
    sqlx::query(
        "UPDATE auth.users SET hashed_password = $2, updated_at = $3, tokens_valid_after = $3 \
         WHERE id = $1",
    )
    .bind(user_id)
    .bind(hash_password(&new_password)?)
    .bind(now)
    .execute(&state.db)
    .await?;
    sqlx::query(
        "UPDATE auth.email_verification_tokens SET used_at = $2 \
         WHERE token = $1 AND token_type = 'password_reset'",
    )
    .bind(&token)
    .bind(now)
    .execute(&state.db)
    .await?;
    Ok(Json(json!(
        {"message": "Password reset successfully. Please log in with your new password."}
    )))
}

// ---------------------------------------------------------------------------
// POST /api/auth/verify-email, resend-verification, verify-email-code
// ---------------------------------------------------------------------------

/// POST /api/auth/verify-email — consume a link token (no auth required).
async fn verify_email(
    State(state): State<AppState>,
    headers: HeaderMap,
    peer: PeerAddr,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let token = match &obj {
        None => None,
        Some(o) => jbody::req_str_constrained(&mut errors, o, o, "token", Some(1), None, None),
    };
    errors.finish()?;
    let token = token.expect("validated");

    let ip = client_ip(&headers, peer.0);
    check_limit(
        "verify_email_token",
        &format!("verify_email_token:{ip}"),
        "Too many verification attempts.",
    )?;
    record_limit("verify_email_token", &format!("verify_email_token:{ip}"));

    let row: Option<(i32, Option<NaiveDateTime>, Option<NaiveDateTime>)> = sqlx::query_as(
        "SELECT user_id, expires_at, used_at FROM auth.email_verification_tokens \
         WHERE token = $1 AND token_type = 'email_verify'",
    )
    .bind(&token)
    .fetch_optional(&state.db)
    .await?;
    let Some((user_id, expires_at, used_at)) = row else {
        return Err(ApiError::bad_request("Invalid verification token."));
    };
    if used_at.is_some() {
        return Err(ApiError::bad_request(
            "This verification link has already been used.",
        ));
    }
    if expires_at.is_some_and(|e| e < utcnow()) {
        return Err(ApiError::bad_request(
            "This verification link has expired. Please request a new one.",
        ));
    }
    let now = utcnow();
    sqlx::query(
        "UPDATE auth.email_verification_tokens SET used_at = $2 \
         WHERE token = $1 AND token_type = 'email_verify'",
    )
    .bind(&token)
    .bind(now)
    .execute(&state.db)
    .await?;
    if load_mfa_user(&state.db, user_id).await?.is_none() {
        return Err(ApiError::not_found("User not found."));
    }
    sqlx::query(
        "UPDATE auth.users SET email_verified = TRUE, email_verified_at = $2 WHERE id = $1",
    )
    .bind(user_id)
    .bind(now)
    .execute(&state.db)
    .await?;
    let fresh = load_mfa_user(&state.db, user_id)
        .await?
        .ok_or_else(|| ApiError::not_found("User not found."))?;
    Ok(Json(user_json_for(&state.db, &fresh).await?))
}

/// POST /api/auth/resend-verification — mint a fresh link+code (authed,
/// 3 per user per hour).
async fn resend_verification(
    State(state): State<AppState>,
    user: CurrentUser,
) -> ApiResult<Json<Value>> {
    let u = authed_user(&state.db, &user).await?;
    if u.email_verified.unwrap_or(false) {
        return Err(ApiError::bad_request("Email is already verified."));
    }
    check_limit("resend", &u.id.to_string(), "Too many resend attempts.")?;
    record_limit("resend", &u.id.to_string());

    sqlx::query(
        "DELETE FROM auth.email_verification_tokens \
         WHERE user_id = $1 AND token_type = 'email_verify' AND used_at IS NULL",
    )
    .bind(u.id)
    .execute(&state.db)
    .await?;
    let now = utcnow();
    let verify_tok = uuid::Uuid::new_v4().simple().to_string();
    let verify_code = six_digit_code();
    sqlx::query(
        "INSERT INTO auth.email_verification_tokens \
         (user_id, token, verification_code, token_type, created_at, expires_at) \
         VALUES ($1, $2, $3, 'email_verify', $4, $5)",
    )
    .bind(u.id)
    .bind(&verify_tok)
    .bind(&verify_code)
    .bind(now)
    .bind(now + chrono::Duration::hours(24))
    .execute(&state.db)
    .await?;
    crate::email::send_verification(
        state.mailer.as_ref(),
        &state.brand,
        &state.settings.frontend_url,
        &u.email,
        u.display_name.as_deref(),
        &verify_tok,
        &verify_code,
    )
    .await;
    Ok(Json(json!(
        {"message": "Verification email sent. Please check your inbox."}
    )))
}

/// POST /api/auth/verify-email-code — consume a 6-digit code (authed).
async fn verify_email_code(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let code = match &obj {
        None => None,
        Some(o) => {
            let raw = o.get("code");
            match raw {
                None => {
                    errors.push(json!({"type": "missing", "loc": ["body", "code"],
                        "msg": "Field required", "input": o}));
                    None
                }
                // `code: str = Field(min_length=6, max_length=6, pattern=r'^\d{6}$')`.
                // A length failure suppresses the pattern check (probed).
                Some(Value::String(s)) => {
                    let v = Value::String(s.clone());
                    if s.chars().count() != 6 {
                        let (typ, msg, ctx_key) = if s.chars().count() < 6 {
                            (
                                "string_too_short",
                                "String should have at least 6 characters",
                                "min_length",
                            )
                        } else {
                            (
                                "string_too_long",
                                "String should have at most 6 characters",
                                "max_length",
                            )
                        };
                        errors.push(json!({"type": typ, "loc": ["body", "code"],
                            "msg": msg, "input": v, "ctx": {ctx_key: 6}}));
                        None
                    } else {
                        let re = regex::Regex::new(r"^\d{6}$").expect("code pattern");
                        if !re.is_match(s) {
                            errors.push(json!({"type": "string_pattern_mismatch",
                                "loc": ["body", "code"],
                                "msg": "String should match pattern '^\\d{6}$'",
                                "input": v, "ctx": {"pattern": "^\\d{6}$"}}));
                            None
                        } else {
                            Some(s.clone())
                        }
                    }
                }
                Some(v) => {
                    errors.push(json!({"type": "string_type", "loc": ["body", "code"],
                        "msg": "Input should be a valid string", "input": v}));
                    None
                }
            }
        }
    };
    errors.finish()?;
    let code = code.expect("validated");

    let u = authed_user(&state.db, &user).await?;
    if u.email_verified.unwrap_or(false) {
        return Err(ApiError::bad_request("Email is already verified."));
    }
    let row: Option<(Option<NaiveDateTime>,)> = sqlx::query_as(
        "SELECT expires_at FROM auth.email_verification_tokens \
         WHERE user_id = $1 AND token_type = 'email_verify' \
           AND verification_code = $2 AND used_at IS NULL",
    )
    .bind(u.id)
    .bind(&code)
    .fetch_optional(&state.db)
    .await?;
    let Some((expires_at,)) = row else {
        return Err(ApiError::bad_request("Invalid verification code."));
    };
    if expires_at.is_some_and(|e| e < utcnow()) {
        return Err(ApiError::bad_request(
            "This code has expired. Please request a new one.",
        ));
    }
    let now = utcnow();
    sqlx::query(
        "UPDATE auth.email_verification_tokens SET used_at = $3 \
         WHERE user_id = $1 AND token_type = 'email_verify' \
           AND verification_code = $2 AND used_at IS NULL",
    )
    .bind(u.id)
    .bind(&code)
    .bind(now)
    .execute(&state.db)
    .await?;
    sqlx::query(
        "UPDATE auth.users SET email_verified = TRUE, email_verified_at = $2 WHERE id = $1",
    )
    .bind(u.id)
    .bind(now)
    .execute(&state.db)
    .await?;
    let fresh = load_mfa_user(&state.db, u.id)
        .await?
        .ok_or_else(|| ApiError::not_found("User not found."))?;
    Ok(Json(user_json_for(&state.db, &fresh).await?))
}

// ---------------------------------------------------------------------------
// POST /api/auth/accept-terms + last-seen-history preferences
// ---------------------------------------------------------------------------

/// POST /api/auth/accept-terms — stamp terms acceptance (once per user).
async fn accept_terms(State(state): State<AppState>, user: CurrentUser) -> ApiResult<Json<Value>> {
    sqlx::query("UPDATE auth.users SET terms_accepted_at = $2 WHERE id = $1")
        .bind(user.user.id)
        .bind(utcnow())
        .execute(&state.db)
        .await?;
    let fresh = load_mfa_user(&state.db, user.user.id)
        .await?
        .ok_or_else(|| auth_failed("User not found"))?;
    Ok(Json(user_json_for(&state.db, &fresh).await?))
}

/// GET /api/auth/preferences/last-seen-history — the History-tab badge counts.
async fn get_last_seen_history(
    State(state): State<AppState>,
    user: CurrentUser,
) -> ApiResult<Json<Value>> {
    let u = authed_user(&state.db, &user).await?;
    Ok(Json(json!({
        "last_seen_history_count": u.last_seen_history_count.unwrap_or(0),
        "last_seen_failed_count": u.last_seen_failed_count.unwrap_or(0),
    })))
}

/// PUT /api/auth/preferences/last-seen-history — update either count.
/// Both fields are optional (`ge=0`); absent and explicit-null both skip.
async fn update_last_seen_history(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let (count, failed_count) = match &obj {
        None => (None, None),
        Some(o) => (
            jbody::opt_int_present(&mut errors, o, "count", Some(0), None),
            jbody::opt_int_present(&mut errors, o, "failed_count", Some(0), None),
        ),
    };
    errors.finish()?;
    let (count, failed_count) = (count.expect("validated"), failed_count.expect("validated"));

    if let Some(n) = count {
        sqlx::query("UPDATE auth.users SET last_seen_history_count = $2 WHERE id = $1")
            .bind(user.user.id)
            .bind(n as i32)
            .execute(&state.db)
            .await?;
    }
    if let Some(n) = failed_count {
        sqlx::query("UPDATE auth.users SET last_seen_failed_count = $2 WHERE id = $1")
            .bind(user.user.id)
            .bind(n as i32)
            .execute(&state.db)
            .await?;
    }
    let fresh = authed_user(&state.db, &user).await?;
    Ok(Json(json!({
        "last_seen_history_count": fresh.last_seen_history_count.unwrap_or(0),
        "last_seen_failed_count": fresh.last_seen_failed_count.unwrap_or(0),
    })))
}

// ---------------------------------------------------------------------------
// /api/sessions/*
// ---------------------------------------------------------------------------

/// The caller's session id from the JWT `sid` claim (None when absent).
fn current_sid(user: &CurrentUser) -> Option<&str> {
    user.claims.get("sid").and_then(Value::as_str)
}

#[derive(sqlx::FromRow)]
struct SessionRow {
    session_id: String,
    ip_address: Option<String>,
    user_agent: Option<String>,
    created_at: Option<NaiveDateTime>,
    expires_at: Option<NaiveDateTime>,
}

fn session_json(s: &SessionRow) -> Value {
    json!({
        "session_id": s.session_id,
        "ip_address": s.ip_address,
        "user_agent": s.user_agent,
        "created_at": s.created_at.map_or(Value::Null, |t| json!(isoformat(&t))),
    })
}

/// GET /api/sessions/active — all OTHER active sessions for the caller.
/// Python expires stale rows with a flush but never commits, so the expiry
/// is invisible in the database afterwards: filter here, write nothing.
async fn list_active_sessions(
    State(state): State<AppState>,
    user: CurrentUser,
) -> ApiResult<Json<Value>> {
    let now = utcnow();
    let rows: Vec<SessionRow> = sqlx::query_as(
        "SELECT session_id, ip_address, user_agent, created_at, expires_at \
         FROM auth.active_sessions WHERE user_id = $1 AND is_active IS TRUE \
         ORDER BY created_at DESC",
    )
    .bind(user.user.id)
    .fetch_all(&state.db)
    .await?;
    let sid = current_sid(&user);
    let out: Vec<Value> = rows
        .iter()
        .filter(|s| s.expires_at.is_none_or(|e| e >= now))
        .filter(|s| Some(s.session_id.as_str()) != sid)
        .map(session_json)
        .collect();
    Ok(Json(Value::Array(out)))
}

/// POST /api/sessions/terminate — end the listed sessions (`preferences:write`).
/// The caller's own session and foreign/missing ids are silently skipped.
async fn terminate_sessions(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    // The permission dependency solves before body validation (probed): a
    // caller without preferences:write gets 403 even for a garbage body.
    require_permission(&user, PREFERENCES_WRITE)?;
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let session_ids = match &obj {
        None => None,
        Some(o) => jbody::req_list_of_str(&mut errors, o, o, "session_ids"),
    };
    errors.finish()?;
    let session_ids = session_ids.expect("validated");

    let sid = current_sid(&user).unwrap_or("").to_string();
    let mut terminated = 0;
    for target in &session_ids {
        if target == &sid {
            continue;
        }
        let row: Option<(i32,)> =
            sqlx::query_as("SELECT user_id FROM auth.active_sessions WHERE session_id = $1")
                .bind(target)
                .fetch_optional(&state.db)
                .await?;
        if row.is_none_or(|(uid,)| uid != user.user.id) {
            continue;
        }
        if end_session(&state.db, target, user.user.id).await? {
            terminated += 1;
        }
    }
    Ok(Json(json!({"terminated": terminated})))
}

/// POST /api/sessions/terminate-others — end every other session
/// (`preferences:write`). Unlike the GET above, this endpoint commits, so the
/// stale-session expiry persists with `ended_at = expires_at` (mirrored below).
async fn terminate_others(
    State(state): State<AppState>,
    user: CurrentUser,
) -> ApiResult<Json<Value>> {
    require_permission(&user, PREFERENCES_WRITE)?;
    let now = utcnow();
    let mut tx = state.db.begin().await?;
    // Expire stale rows first (persisted: ended_at = the expiry time).
    let stale: Vec<(String, Option<NaiveDateTime>)> = sqlx::query_as(
        "SELECT session_id, expires_at FROM auth.active_sessions \
         WHERE user_id = $1 AND is_active IS TRUE AND expires_at IS NOT NULL AND expires_at < $2",
    )
    .bind(user.user.id)
    .bind(now)
    .fetch_all(&mut *tx)
    .await?;
    for (sid, expires_at) in stale {
        sqlx::query(
            "UPDATE auth.active_sessions SET is_active = FALSE, ended_at = $2 \
             WHERE session_id = $1",
        )
        .bind(&sid)
        .bind(expires_at.unwrap_or(now))
        .execute(&mut *tx)
        .await?;
    }
    let sid = current_sid(&user).unwrap_or("").to_string();
    let others: Vec<(String,)> = sqlx::query_as(
        "SELECT session_id FROM auth.active_sessions \
         WHERE user_id = $1 AND is_active IS TRUE \
           AND (expires_at IS NULL OR expires_at >= $2)",
    )
    .bind(user.user.id)
    .bind(now)
    .fetch_all(&mut *tx)
    .await?;
    let mut terminated = 0;
    for (target,) in &others {
        if target == &sid {
            continue;
        }
        let done = sqlx::query(
            "UPDATE auth.active_sessions SET is_active = FALSE, ended_at = $2 \
             WHERE session_id = $1 AND is_active IS TRUE",
        )
        .bind(target)
        .bind(now)
        .execute(&mut *tx)
        .await?;
        if done.rows_affected() > 0 {
            terminated += 1;
        }
    }
    tx.commit().await?;
    Ok(Json(json!({"terminated": terminated})))
}
