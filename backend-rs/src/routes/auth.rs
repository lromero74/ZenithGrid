//! Port of app/auth_routers/ (auth_core_router.py and friends).

use axum::routing::get;
use axum::{Json, Router};
use serde_json::{Value, json};

use crate::AppState;
use crate::auth::CurrentUser;
use crate::pytime::opt_iso;

pub fn router() -> Router<AppState> {
    Router::new().route("/api/auth/me", get(me))
}

/// helpers._build_user_response -> UserResponse.
pub fn user_response(cu: &CurrentUser) -> Value {
    let u = &cu.user;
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
        "groups": cu.groups.iter().map(|g| json!({
            "id": g.id, "name": g.name, "description": g.description,
        })).collect::<Vec<_>>(),
        "permissions": cu.permissions,
    })
}

/// GET /api/auth/me
async fn me(user: CurrentUser) -> Json<Value> {
    Json(user_response(&user))
}
