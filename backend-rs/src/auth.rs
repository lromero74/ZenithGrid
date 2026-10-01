//! Port of app/auth/dependencies.py: `get_current_user`, `require_superuser`,
//! and the RBAC permission resolution.
//!
//! Order of checks and every error string/status must match Python exactly:
//! the parity suite (parity/test_auth_dependency.py) exercises each branch.

use axum::extract::FromRequestParts;
use axum::http::request::Parts;
use chrono::{DateTime, NaiveDateTime};
use jsonwebtoken::{Algorithm, DecodingKey, Validation};
use serde_json::{Map, Value};
use sqlx::PgPool;

use crate::AppState;
use crate::error::ApiError;
use crate::pytime::utcnow;

#[derive(Debug, Clone, sqlx::FromRow)]
pub struct UserRow {
    pub id: i32,
    pub email: String,
    pub display_name: Option<String>,
    pub is_active: Option<bool>,
    pub is_superuser: Option<bool>,
    pub mfa_enabled: Option<bool>,
    pub mfa_email_enabled: Option<bool>,
    pub email_verified: Option<bool>,
    pub email_verified_at: Option<NaiveDateTime>,
    pub created_at: Option<NaiveDateTime>,
    pub last_login_at: Option<NaiveDateTime>,
    pub terms_accepted_at: Option<NaiveDateTime>,
    pub last_seen_history_count: Option<i32>,
    pub last_seen_failed_count: Option<i32>,
    pub tokens_valid_after: Option<NaiveDateTime>,
}

#[derive(Debug, Clone, sqlx::FromRow)]
pub struct GroupRow {
    pub id: i32,
    pub name: String,
    pub description: Option<String>,
}

/// The authenticated user with RBAC loaded (User -> Groups -> Roles -> Permissions).
#[derive(Debug, Clone)]
pub struct CurrentUser {
    pub user: UserRow,
    pub groups: Vec<GroupRow>,
    pub permissions: Vec<String>,
    /// Decoded JWT claims (routes like logout/sessions read jti/sid/exp).
    pub claims: Map<String, Value>,
}

impl CurrentUser {
    pub fn is_superuser(&self) -> bool {
        self.user.is_superuser.unwrap_or(false)
    }
    pub fn has_permission(&self, perm: &str) -> bool {
        self.is_superuser() || self.permissions.iter().any(|p| p == perm)
    }
}

const USER_COLUMNS: &str = "id, email, display_name, is_active, is_superuser, mfa_enabled, \
     mfa_email_enabled, email_verified, email_verified_at, created_at, last_login_at, \
     terms_accepted_at, last_seen_history_count, last_seen_failed_count, tokens_valid_after";

/// fastapi.security.HTTPBearer(auto_error=False): `scheme, _, param =
/// header.partition(" ")`; None unless scheme is "bearer" (any case) and
/// both parts are non-empty.
pub fn bearer_credentials(parts: &Parts) -> Option<String> {
    let raw = parts
        .headers
        .get(axum::http::header::AUTHORIZATION)?
        .to_str()
        .ok()?;
    let (scheme, param) = match raw.split_once(' ') {
        Some((s, p)) => (s, p),
        None => (raw, ""),
    };
    if raw.is_empty() || scheme.is_empty() || param.is_empty() {
        return None;
    }
    if !scheme.eq_ignore_ascii_case("bearer") {
        return None;
    }
    Some(param.to_string())
}

fn invalid_token() -> ApiError {
    ApiError::unauthorized("Invalid or expired token")
}

/// python-jose `jwt.decode(token, secret, algorithms=[alg])` semantics.
pub fn decode_token(token: &str, secret: &str, alg: &str) -> Result<Map<String, Value>, ApiError> {
    let algorithm = match alg {
        "HS256" => Algorithm::HS256,
        "HS384" => Algorithm::HS384,
        "HS512" => Algorithm::HS512,
        _ => {
            return Err(ApiError::internal(format!(
                "unsupported JWT algorithm {alg}"
            )));
        }
    };
    let mut v = Validation::new(algorithm);
    v.leeway = 0;
    v.required_spec_claims.clear();
    v.validate_exp = true;
    v.validate_nbf = true;
    v.validate_aud = true; // present `aud` with no expected audience -> invalid (as jose)
    let data = jsonwebtoken::decode::<Map<String, Value>>(
        token,
        &DecodingKey::from_secret(secret.as_bytes()),
        &v,
    )
    .map_err(|e| {
        if !matches!(e.kind(), jsonwebtoken::errors::ErrorKind::ExpiredSignature) {
            tracing::warn!("JWT decode error: {e}");
        }
        invalid_token()
    })?;
    let claims = data.claims;
    // jose: sub and jti, when present, must be strings.
    for key in ["sub", "jti"] {
        if let Some(val) = claims.get(key)
            && !val.is_string()
        {
            return Err(invalid_token());
        }
    }
    Ok(claims)
}

/// Python truthiness for a JSON claim value.
fn truthy(v: Option<&Value>) -> bool {
    match v {
        None | Some(Value::Null) => false,
        Some(Value::Bool(b)) => *b,
        Some(Value::Number(n)) => n.as_f64().is_some_and(|f| f != 0.0),
        Some(Value::String(s)) => !s.is_empty(),
        Some(Value::Array(a)) => !a.is_empty(),
        Some(Value::Object(o)) => !o.is_empty(),
    }
}

/// Python `int(payload.get("sub"))`: surrounding whitespace allowed, optional
/// sign, digits with single underscores between them. Anything else is the
/// ValueError/TypeError that becomes a 500 in Python.
pub fn python_int(v: Option<&Value>) -> Option<i64> {
    let s = v?.as_str()?.trim();
    let (sign, digits) = match s.as_bytes().first()? {
        b'-' => (-1, &s[1..]),
        b'+' => (1, &s[1..]),
        _ => (1, s),
    };
    if digits.is_empty()
        || digits.starts_with('_')
        || digits.ends_with('_')
        || digits.contains("__")
    {
        return None;
    }
    if !digits.chars().all(|c| c.is_ascii_digit() || c == '_') {
        return None;
    }
    digits
        .replace('_', "")
        .parse::<i64>()
        .ok()
        .map(|n| sign * n)
}

pub async fn load_user(db: &PgPool, user_id: i64) -> Result<Option<UserRow>, ApiError> {
    let Ok(id) = i32::try_from(user_id) else {
        return Ok(None);
    };
    Ok(sqlx::query_as::<_, UserRow>(&format!(
        "SELECT {USER_COLUMNS} FROM auth.users WHERE id = $1"
    ))
    .bind(id)
    .fetch_optional(db)
    .await?)
}

pub async fn load_rbac(
    db: &PgPool,
    user_id: i32,
) -> Result<(Vec<GroupRow>, Vec<String>), ApiError> {
    let groups = sqlx::query_as::<_, GroupRow>(
        "SELECT g.id, g.name, g.description FROM auth.groups g \
         JOIN auth.user_groups ug ON ug.group_id = g.id WHERE ug.user_id = $1 ORDER BY g.id",
    )
    .bind(user_id)
    .fetch_all(db)
    .await?;
    let permissions: Vec<(String,)> = sqlx::query_as(
        "SELECT DISTINCT p.name FROM auth.permissions p \
         JOIN auth.role_permissions rp ON rp.permission_id = p.id \
         JOIN auth.group_roles gr ON gr.role_id = rp.role_id \
         JOIN auth.user_groups ug ON ug.group_id = gr.group_id \
         WHERE ug.user_id = $1 ORDER BY p.name",
    )
    .bind(user_id)
    .fetch_all(db)
    .await?;
    Ok((groups, permissions.into_iter().map(|(n,)| n).collect()))
}

/// session_service.check_session_valid (read-only: Python's expiry mutation
/// is never committed by the request session).
pub async fn session_valid(db: &PgPool, sid: &str) -> Result<bool, ApiError> {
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

fn session_expired() -> ApiError {
    ApiError::unauthorized("Session expired — please log in again")
}

/// `utils.timeutil.utcfromtimestamp(iat)` for a numeric iat claim.
pub(crate) fn from_timestamp(v: &Value) -> Option<NaiveDateTime> {
    let f = v.as_f64()?;
    let secs = f.floor() as i64;
    let micros = ((f - f.floor()) * 1_000_000.0).round() as u32;
    DateTime::from_timestamp(secs, micros * 1000).map(|d| d.naive_utc())
}

pub async fn authenticate(state: &AppState, parts: &Parts) -> Result<CurrentUser, ApiError> {
    let Some(token) = bearer_credentials(parts) else {
        return Err(ApiError::unauthorized("Not authenticated"));
    };
    let s = &state.settings;
    let claims = decode_token(&token, &s.jwt_secret_key, &s.jwt_algorithm)?;

    if claims.get("type").and_then(Value::as_str) != Some("access") {
        return Err(ApiError::unauthorized("Invalid token type"));
    }

    if truthy(claims.get("jti")) {
        let jti = claims["jti"].as_str().unwrap_or_default();
        let revoked: Option<(i32,)> =
            sqlx::query_as("SELECT id FROM auth.revoked_tokens WHERE jti = $1")
                .bind(jti)
                .fetch_optional(&state.db)
                .await?;
        if revoked.is_some() {
            return Err(ApiError::unauthorized("Token has been revoked"));
        }
    }

    let Some(user_id) = python_int(claims.get("sub")) else {
        return Err(ApiError::internal("int(sub) failed"));
    };
    let Some(user) = load_user(&state.db, user_id).await? else {
        return Err(ApiError::unauthorized("User not found"));
    };
    if !user.is_active.unwrap_or(false) {
        return Err(ApiError::forbidden("User account is disabled"));
    }

    if let (Some(valid_after), true) = (user.tokens_valid_after, truthy(claims.get("iat")))
        && let Some(issued) = from_timestamp(&claims["iat"])
        && issued < valid_after
    {
        return Err(session_expired());
    }

    if truthy(claims.get("sid")) {
        let sid = claims["sid"].as_str().unwrap_or_default();
        if !session_valid(&state.db, sid).await? {
            return Err(session_expired());
        }
    }

    let (groups, permissions) = load_rbac(&state.db, user.id).await?;
    Ok(CurrentUser {
        user,
        groups,
        permissions,
        claims,
    })
}

impl FromRequestParts<AppState> for CurrentUser {
    type Rejection = ApiError;

    async fn from_request_parts(
        parts: &mut Parts,
        state: &AppState,
    ) -> Result<Self, Self::Rejection> {
        authenticate(state, parts).await
    }
}

/// `require_superuser`.
pub struct Superuser(pub CurrentUser);

impl FromRequestParts<AppState> for Superuser {
    type Rejection = ApiError;

    async fn from_request_parts(
        parts: &mut Parts,
        state: &AppState,
    ) -> Result<Self, Self::Rejection> {
        let user = authenticate(state, parts).await?;
        if !user.is_superuser() {
            return Err(ApiError::forbidden("Superuser privileges required"));
        }
        Ok(Superuser(user))
    }
}

/// `require_permission(perm)` check for handlers.
pub fn require_permission(user: &CurrentUser, perm: &str) -> Result<(), ApiError> {
    if user.has_permission(perm) {
        Ok(())
    } else {
        Err(ApiError::forbidden(format!("Permission required: {perm}")))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn python_int_semantics() {
        assert_eq!(python_int(Some(&json!("2"))), Some(2));
        assert_eq!(python_int(Some(&json!(" 12 "))), Some(12));
        assert_eq!(python_int(Some(&json!("+3"))), Some(3));
        assert_eq!(python_int(Some(&json!("1_000"))), Some(1000));
        assert_eq!(python_int(Some(&json!("abc"))), None);
        assert_eq!(python_int(Some(&json!("1__0"))), None);
        assert_eq!(python_int(Some(&json!("2.0"))), None);
        assert_eq!(python_int(None), None);
    }

    #[test]
    fn truthiness_matches_python() {
        assert!(!truthy(Some(&json!(""))));
        assert!(!truthy(Some(&json!(0))));
        assert!(truthy(Some(&json!("x"))));
        assert!(!truthy(None));
    }
}
