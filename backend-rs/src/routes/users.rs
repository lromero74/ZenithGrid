//! Port of the `/api/users` routes: `search_users` (declared in
//! app/routers/friends_router.py) and the display-name routes in
//! app/routers/display_name_router.py.

use std::sync::LazyLock;

use axum::body::Bytes;
use axum::extract::{RawQuery, State};
use axum::routing::{get, put};
use axum::{Json, Router};
use serde_json::{Value, json};

use crate::AppState;
use crate::auth::{CurrentUser, require_permission};
use crate::error::ApiResult;
use crate::jbody::{self, Errors};
use crate::params::Params;
use crate::routes::friends::SOCIAL_CHAT;

pub const ADMIN_USERS: &str = "admin:users";
pub const PREFERENCES_WRITE: &str = "preferences:write";

static DISPLAY_NAME_RE: LazyLock<regex::Regex> =
    LazyLock::new(|| regex::Regex::new(r"^[a-zA-Z0-9_\-]{3,20}$").expect("display-name pattern"));

pub fn router() -> Router<AppState> {
    Router::new()
        .route("/api/users/search", get(search_users))
        .route("/api/users/display-name", put(set_display_name))
        .route("/api/users/display-name/check", get(check_display_name))
        .route("/api/users/admin-display-name", put(set_admin_display_name))
}

/// RBAC user ids holding `perm`, plus superusers (who bypass all checks).
fn multiplayer_filter(perm: &str) -> String {
    format!(
        "id IN (SELECT ug.user_id FROM auth.user_groups ug \
         JOIN auth.group_roles gr ON gr.group_id = ug.group_id \
         JOIN auth.role_permissions rp ON rp.role_id = gr.role_id \
         JOIN auth.permissions p ON p.id = rp.permission_id \
         WHERE p.name = '{perm}') OR is_superuser IS TRUE"
    )
}

/// GET /api/users/search -> search_users (by display name; excludes
/// inactive, self, blocked users, and users without the social:chat
/// permission). LIKE wildcards in `q` are escaped, like Python.
async fn search_users(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    require_permission(&user, SOCIAL_CHAT)?;
    let mut p = Params::new(query.as_deref());
    let q = p.query_req_str("q", 1, 50);
    p.finish()?;
    let q = q.expect("validated");
    let safe = q
        .replace('\\', "\\\\")
        .replace('%', "\\%")
        .replace('_', "\\_");
    let multiplayer = multiplayer_filter(SOCIAL_CHAT);
    let sql = format!(
        "SELECT id, display_name FROM auth.users \
         WHERE display_name ILIKE '%' || $1 || '%' AND is_active IS TRUE AND id != $2 \
         AND id NOT IN (SELECT blocked_id FROM social.blocked_users WHERE blocker_id = $2 \
         UNION SELECT blocker_id FROM social.blocked_users WHERE blocked_id = $2) \
         AND ({multiplayer}) LIMIT 20"
    );
    let rows: Vec<(i32, Option<String>)> = sqlx::query_as(&sql)
        .bind(&safe)
        .bind(user.user.id)
        .fetch_all(&state.db)
        .await?;
    Ok(Json(Value::Array(
        rows.into_iter()
            .map(|(id, display_name)| json!({ "id": id, "display_name": display_name }))
            .collect(),
    )))
}

fn invalid_name(name: &str) -> bool {
    !DISPLAY_NAME_RE.is_match(name)
}

/// PUT /api/users/display-name -> set_display_name (unique,
/// case-insensitive, excluding self).
async fn set_display_name(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, PREFERENCES_WRITE)?;
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let raw = match &obj {
        None => None,
        Some(o) => {
            jbody::req_str_constrained(&mut errors, o, o, "display_name", Some(3), Some(20), None)
        }
    };
    errors.finish()?;
    let name = raw.expect("validated").trim().to_string();
    if invalid_name(&name) {
        return Err(crate::error::ApiError::bad_request(
            "Display name must be 3-20 characters: letters, numbers, underscores, hyphens only",
        ));
    }
    // scalar_one_or_none: duplicate display names raise in Python (500).
    let taken: Vec<(i32,)> = sqlx::query_as(
        "SELECT id FROM auth.users WHERE lower(display_name) = lower($1) AND id != $2",
    )
    .bind(&name)
    .bind(user.user.id)
    .fetch_all(&state.db)
    .await?;
    match taken.len() {
        0 => {}
        1 => {
            return Err(crate::error::ApiError::new(
                axum::http::StatusCode::CONFLICT,
                "Display name is already taken",
            ));
        }
        _ => {
            return Err(crate::error::ApiError::internal("duplicate display names"));
        }
    }
    sqlx::query("UPDATE auth.users SET display_name = $1 WHERE id = $2")
        .bind(&name)
        .bind(user.user.id)
        .execute(&state.db)
        .await?;
    Ok(Json(json!({ "display_name": name })))
}

/// GET /api/users/display-name/check -> check_display_name.
async fn check_display_name(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let name = p.query_req_str("name", 3, 20);
    p.finish()?;
    let name = name.expect("validated").trim().to_string();
    if invalid_name(&name) {
        return Ok(Json(
            json!({ "available": false, "reason": "Invalid format" }),
        ));
    }
    let taken: Vec<(i32,)> = sqlx::query_as(
        "SELECT id FROM auth.users WHERE lower(display_name) = lower($1) AND id != $2",
    )
    .bind(&name)
    .bind(user.user.id)
    .fetch_all(&state.db)
    .await?;
    if taken.len() > 1 {
        return Err(crate::error::ApiError::internal("duplicate display names"));
    }
    Ok(Json(json!({ "available": taken.is_empty(), "name": name })))
}

/// PUT /api/users/admin-display-name -> set_admin_display_name.
async fn set_admin_display_name(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, ADMIN_USERS)?;
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let raw = match &obj {
        None => None,
        Some(o) => jbody::req_str_constrained(
            &mut errors,
            o,
            o,
            "admin_display_name",
            Some(2),
            Some(50),
            None,
        ),
    };
    errors.finish()?;
    let name = raw.expect("validated").trim().to_string();
    // Pydantic lengths apply to the raw value; the 2-50 check to the stripped.
    if name.chars().count() < 2 || name.chars().count() > 50 {
        return Err(crate::error::ApiError::bad_request(
            "Admin display name must be 2-50 characters",
        ));
    }
    sqlx::query("UPDATE auth.users SET admin_display_name = $1 WHERE id = $2")
        .bind(&name)
        .bind(user.user.id)
        .execute(&state.db)
        .await?;
    Ok(Json(json!({ "admin_display_name": name })))
}
