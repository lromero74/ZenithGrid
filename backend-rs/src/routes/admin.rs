//! Port of app/routers/admin_router.py — the 21 `/api/admin/*` RBAC routes:
//! user list/status/groups, group CRUD + session policy, role CRUD,
//! permission list, per-user session policy/sessions, and fail2ban bans.
//!
//! Fidelity notes (checked against the Python sources):
//! - Every route is gated by `require_permission` (superusers bypass), and
//!   the gate runs after path validation but before body validation — a bad
//!   path id merges with body errors into one 422, while 403/404 precede
//!   any body 422 (same order FastAPI evaluates them in).
//! - GET /api/admin/users stays python-side (ledger PYTHON_ONLY): its
//!   `is_online` field reads the in-process websocket manager, which has
//!   no Rust counterpart, so parity could never prove the live field.
//!   `login_locations` geo enrichment (same ip-api.com contract as
//!   `_lookup_ip_geo_batch`) stays for the ban endpoints, which keep
//!   their Rust routes.
//! - Ban state lives in a process-global snapshot exactly like Python's
//!   module-level `_snapshot` (daily monitor in Python, on-demand here),
//!   with the same 10 s refresh rate limit and no `Retry-After` header.
//! - Huge path ids saturate to `i32::MAX` and 404 (Python ints are
//!   unbounded, so they simply match no row).

use std::collections::HashMap;
use std::sync::{LazyLock, Mutex};
use std::time::Duration;

use axum::body::Bytes;
use axum::extract::{Path, State};
use axum::http::StatusCode;
use axum::response::{IntoResponse, Response};
use axum::routing::{delete, get, post, put};
use axum::{Json, Router};
use chrono::NaiveDateTime;
use serde_json::{Map, Value, json};

use crate::AppState;
use crate::auth::{CurrentUser, require_permission};
use crate::error::{ApiError, ApiResult};
use crate::jbody::{self, Errors};
use crate::params::Params;
use crate::pytime::{isoformat, opt_iso, utcnow};

const ADMIN_USERS: &str = "admin:users";
const ADMIN_GROUPS: &str = "admin:groups";
const ADMIN_ROLES: &str = "admin:roles";
const ADMIN_PERMISSIONS: &str = "admin:permissions";

pub fn router() -> Router<AppState> {
    Router::new()
        .route("/api/admin/users/{user_id}/status", put(update_user_status))
        .route("/api/admin/users/{user_id}/groups", put(update_user_groups))
        .route(
            "/api/admin/users/{user_id}/session-policy",
            put(update_user_session_policy),
        )
        .route(
            "/api/admin/users/{user_id}/effective-session-policy",
            get(get_effective_session_policy),
        )
        .route(
            "/api/admin/users/{user_id}/sessions",
            get(list_user_sessions),
        )
        .route(
            "/api/admin/users/{user_id}/sessions/{session_id}",
            delete(force_end_session),
        )
        .route("/api/admin/groups", get(list_groups))
        .route("/api/admin/groups", post(create_group))
        .route("/api/admin/groups/{group_id}", put(update_group))
        .route("/api/admin/groups/{group_id}", delete(delete_group))
        .route(
            "/api/admin/groups/{group_id}/session-policy",
            put(update_group_session_policy),
        )
        .route("/api/admin/roles", get(list_roles))
        .route("/api/admin/roles", post(create_role))
        .route("/api/admin/roles/{role_id}", put(update_role))
        .route("/api/admin/roles/{role_id}", delete(delete_role))
        .route("/api/admin/permissions", get(list_permissions))
        .route("/api/admin/bans", get(get_banned_ips))
        .route("/api/admin/bans/refresh", post(refresh_bans))
        .route("/api/admin/bans/unban", post(unban_ip))
        .route("/api/admin/bans/{ip}/details", get(get_ban_details))
}

/// Path errors collected up front (accounts.rs convention).
fn take_param_errors(p: Params) -> Vec<Value> {
    match p.finish() {
        Ok(()) => Vec::new(),
        Err(e) => match e.detail {
            Value::Array(a) => a,
            other => vec![other],
        },
    }
}

/// Combined 422 from pre-collected path items plus body errors (path first).
fn finish_merged(path_items: Vec<Value>, errors: Errors) -> ApiResult<()> {
    let mut items = path_items;
    if let Err(e) = errors.finish()
        && let Value::Array(mut a) = e.detail
    {
        items.append(&mut a);
    }
    if items.is_empty() {
        Ok(())
    } else {
        Err(ApiError {
            status: StatusCode::UNPROCESSABLE_ENTITY,
            detail: Value::Array(items),
            bearer_challenge: false,
            retry_after: None,
        })
    }
}

fn opt_bool_json(v: Option<bool>) -> Value {
    v.map(Value::Bool).unwrap_or(Value::Null)
}

/// 400 when any id in a role/permission assignment names no row (mirrors the
/// group-assignment check; without it the FK violation 500s).
async fn check_ids(db: &sqlx::PgPool, table: &str, ids: &[i32], detail: &str) -> ApiResult<()> {
    let count: (i64,) = sqlx::query_as(&format!("SELECT count(*) FROM {table} WHERE id = ANY($1)"))
        .bind(ids)
        .fetch_one(db)
        .await?;
    if count.0 as usize != ids.len() {
        return Err(ApiError::bad_request(detail));
    }
    Ok(())
}

/// Narrow validated body ids to int32 (out-of-range 500s like asyncpg).
fn ids32(ids: Vec<i64>) -> ApiResult<Vec<i32>> {
    ids.into_iter().map(id32).collect()
}

/// Integer primary key from a validated path/body int. Out-of-int32 values
/// become the same 500 Python's asyncpg int32 bind raises (`db.get` /
/// `WHERE id == huge` never reach "not found" — the driver rejects first).
fn id32(n: i64) -> ApiResult<i32> {
    i32::try_from(n).map_err(ApiError::internal)
}

// ---------------------------------------------------------------------------
// Users
// ---------------------------------------------------------------------------

/// PUT /api/admin/users/{user_id}/status — enable/disable an account.
async fn update_user_status(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(None);
    let id = p.path_int("user_id", &raw_id);
    let path_items = take_param_errors(p);
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let is_active = match &obj {
        None => None,
        Some(o) => jbody::req_bool(&mut errors, o, o, "is_active"),
    };
    if path_items.is_empty() {
        require_permission(&user, ADMIN_USERS)?;
    }
    finish_merged(path_items, errors)?;
    let user_id = id32(id.expect("validated"))?;
    if user_id == user.user.id {
        return Err(ApiError::bad_request(
            "Cannot change your own account status",
        ));
    }
    let row: Option<(i32, String)> =
        sqlx::query_as("SELECT id, email FROM auth.users WHERE id = $1")
            .bind(user_id)
            .fetch_optional(&state.db)
            .await?;
    let Some((id, email)) = row else {
        return Err(ApiError::not_found("User not found"));
    };
    let active = is_active.expect("validated");
    sqlx::query("UPDATE auth.users SET is_active = $1 WHERE id = $2")
        .bind(active)
        .bind(user_id)
        .execute(&state.db)
        .await?;
    Ok(Json(json!({"id": id, "email": email, "is_active": active})))
}

/// PUT /api/admin/users/{user_id}/groups — replace group memberships.
async fn update_user_groups(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(None);
    let id = p.path_int("user_id", &raw_id);
    let path_items = take_param_errors(p);
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let group_ids = match &obj {
        None => None,
        Some(o) => jbody::req_int_list(&mut errors, o, o, "group_ids"),
    };
    if path_items.is_empty() {
        require_permission(&user, ADMIN_USERS)?;
    }
    finish_merged(path_items, errors)?;
    let user_id = id32(id.expect("validated"))?;
    let group_ids = group_ids.expect("validated");
    let target: Option<(i32, String, Option<bool>)> =
        sqlx::query_as("SELECT id, email, mfa_enabled FROM auth.users WHERE id = $1")
            .bind(user_id)
            .fetch_optional(&state.db)
            .await?;
    let Some((tid, email, mfa_enabled)) = target else {
        return Err(ApiError::not_found("User not found"));
    };
    let mut wanted = Vec::with_capacity(group_ids.len());
    for n in &group_ids {
        wanted.push(id32(*n)?);
    }
    let groups: Vec<(i32, String)> = if wanted.is_empty() {
        Vec::new()
    } else {
        sqlx::query_as("SELECT id, name FROM auth.groups WHERE id = ANY($1)")
            .bind(&wanted)
            .fetch_all(&state.db)
            .await?
    };
    if groups.len() != wanted.len() {
        return Err(ApiError::bad_request("One or more group IDs are invalid"));
    }
    // MFA gate: any role on any new group that requires MFA needs it on.
    if !groups.is_empty() {
        let roles: Vec<(i32, String, Option<bool>)> = sqlx::query_as(
            "SELECT gr.group_id, r.name, r.requires_mfa FROM auth.group_roles gr \
             JOIN auth.roles r ON r.id = gr.role_id WHERE gr.group_id = ANY($1)",
        )
        .bind(&wanted)
        .fetch_all(&state.db)
        .await?;
        let mut by_group: HashMap<i32, Vec<(String, bool)>> = HashMap::new();
        for (gid, name, req) in roles {
            by_group
                .entry(gid)
                .or_default()
                .push((name, req.unwrap_or(false)));
        }
        let mut ordered = groups.clone();
        ordered.sort_by_key(|(gid, _)| *gid);
        for (gid, gname) in ordered {
            if let Some(rr) = by_group.get(&gid) {
                for (rname, req) in rr {
                    if *req && !mfa_enabled.unwrap_or(false) {
                        return Err(ApiError::bad_request(format!(
                            "MFA must be enabled before joining group '{gname}' \
                             (role '{rname}' requires MFA)"
                        )));
                    }
                }
            }
        }
    }
    let mut tx = state.db.begin().await?;
    sqlx::query("DELETE FROM auth.user_groups WHERE user_id = $1")
        .bind(user_id)
        .execute(&mut *tx)
        .await?;
    if !groups.is_empty() {
        let mut ordered = groups.clone();
        ordered.sort_by_key(|(gid, _)| *gid);
        for (gid, _) in &ordered {
            sqlx::query("INSERT INTO auth.user_groups (user_id, group_id) VALUES ($1, $2)")
                .bind(user_id)
                .bind(gid)
                .execute(&mut *tx)
                .await?;
        }
    }
    tx.commit().await?;
    let mut ordered = groups;
    ordered.sort_by_key(|(gid, _)| *gid);
    Ok(Json(json!({
        "id": tid,
        "email": email,
        "groups": ordered.iter().map(|(gid, name)| json!({"id": gid, "name": name})).collect::<Vec<_>>(),
    })))
}

// ---------------------------------------------------------------------------
// Groups
// ---------------------------------------------------------------------------

#[derive(sqlx::FromRow)]
struct GroupRow {
    id: i32,
    name: String,
    description: Option<String>,
    is_system: Option<bool>,
    session_policy: Option<Value>,
}

/// GET /api/admin/groups — every group with roles and member count.
async fn list_groups(State(state): State<AppState>, user: CurrentUser) -> ApiResult<Json<Value>> {
    require_permission(&user, ADMIN_GROUPS)?;
    let groups: Vec<GroupRow> = sqlx::query_as::<_, GroupRow>(
        "SELECT id, name, description, is_system, session_policy \
             FROM auth.groups ORDER BY id",
    )
    .fetch_all(&state.db)
    .await?;
    let roles: Vec<(i32, i32, String)> = sqlx::query_as(
        "SELECT gr.group_id, r.id, r.name FROM auth.group_roles gr \
         JOIN auth.roles r ON r.id = gr.role_id ORDER BY gr.group_id, r.id",
    )
    .fetch_all(&state.db)
    .await?;
    let mut roles_by_group: HashMap<i32, Vec<(i32, String)>> = HashMap::new();
    for (gid, rid, name) in roles {
        roles_by_group.entry(gid).or_default().push((rid, name));
    }
    let counts: Vec<(i32, i64)> =
        sqlx::query_as("SELECT group_id, count(user_id) FROM auth.user_groups GROUP BY group_id")
            .fetch_all(&state.db)
            .await?;
    let counts: HashMap<i32, i64> = counts.into_iter().collect();
    let out: Vec<Value> = groups
        .into_iter()
        .map(|g| {
            let roles: Vec<Value> = roles_by_group
                .get(&g.id)
                .map(|rs| {
                    rs.iter()
                        .map(|(rid, name)| json!({"id": rid, "name": name}))
                        .collect()
                })
                .unwrap_or_default();
            json!({
                "id": g.id,
                "name": g.name,
                "description": g.description,
                "is_system": opt_bool_json(g.is_system),
                "session_policy": g.session_policy.unwrap_or(Value::Null),
                "member_count": counts.get(&g.id).copied().unwrap_or(0),
                "roles": roles,
            })
        })
        .collect();
    Ok(Json(Value::Array(out)))
}

/// POST /api/admin/groups -> 201.
async fn create_group(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Response> {
    require_permission(&user, ADMIN_GROUPS)?;
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let (name, description, role_ids) = match &obj {
        None => (None, None, None),
        Some(o) => (
            jbody::req_str(&mut errors, o, o, "name"),
            jbody::opt_str(&mut errors, o, "description"),
            jbody::opt_int_list_present(&mut errors, o, "role_ids"),
        ),
    };
    errors.finish()?;
    let (name, description, role_ids) = (
        name.expect("validated"),
        description.expect("validated"),
        role_ids.expect("validated"),
    );
    let existing: Option<(i32,)> = sqlx::query_as("SELECT id FROM auth.groups WHERE name = $1")
        .bind(&name)
        .fetch_optional(&state.db)
        .await?;
    if existing.is_some() {
        return Err(ApiError::bad_request(format!(
            "Group '{name}' already exists"
        )));
    }
    let role_ids: Option<Vec<i32>> = match role_ids {
        Some(ids) => Some(ids32(ids)?),
        None => None,
    };
    if let Some(ids) = &role_ids
        && !ids.is_empty()
    {
        check_ids(
            &state.db,
            "auth.roles",
            ids,
            "One or more role IDs are invalid",
        )
        .await?;
    }
    let now = utcnow();
    let row: (i32,) = sqlx::query_as(
        "INSERT INTO auth.groups (name, description, is_system, created_at) \
         VALUES ($1, $2, false, $3) RETURNING id",
    )
    .bind(&name)
    .bind(description.as_deref())
    .bind(now)
    .fetch_one(&state.db)
    .await?;
    if let Some(ids) = role_ids
        && !ids.is_empty()
    {
        for rid in ids {
            sqlx::query("INSERT INTO auth.group_roles (group_id, role_id) VALUES ($1, $2)")
                .bind(row.0)
                .bind(rid)
                .execute(&state.db)
                .await?;
        }
    }
    Ok((
        StatusCode::CREATED,
        Json(json!({
            "id": row.0,
            "name": name,
            "description": description,
            "is_system": false,
        })),
    )
        .into_response())
}

/// PUT /api/admin/groups/{group_id}.
async fn update_group(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(None);
    let id = p.path_int("group_id", &raw_id);
    let path_items = take_param_errors(p);
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let (name, description, role_ids) = match &obj {
        None => (None, None, None),
        Some(o) => (
            jbody::opt_str(&mut errors, o, "name"),
            jbody::opt_str(&mut errors, o, "description"),
            jbody::opt_int_list_present(&mut errors, o, "role_ids"),
        ),
    };
    if path_items.is_empty() {
        require_permission(&user, ADMIN_GROUPS)?;
    }
    finish_merged(path_items, errors)?;
    let group_id = id32(id.expect("validated"))?;
    let (name, description, role_ids) = (
        name.expect("validated"),
        description.expect("validated"),
        role_ids.expect("validated"),
    );
    let row: Option<GroupRow> = sqlx::query_as::<_, GroupRow>(
        "SELECT id, name, description, is_system, session_policy \
             FROM auth.groups WHERE id = $1",
    )
    .bind(group_id)
    .fetch_optional(&state.db)
    .await?;
    let Some(group) = row else {
        return Err(ApiError::not_found("Group not found"));
    };
    let role_ids: Option<Vec<i32>> = match role_ids {
        Some(ids) => Some(ids32(ids)?),
        None => None,
    };
    if let Some(ids) = &role_ids
        && !ids.is_empty()
    {
        check_ids(
            &state.db,
            "auth.roles",
            ids,
            "One or more role IDs are invalid",
        )
        .await?;
    }
    let name_changed = name.is_some();
    let desc_changed = description.is_some();
    let final_name = match name {
        Some(n) => {
            let clash: Option<(i32,)> =
                sqlx::query_as("SELECT id FROM auth.groups WHERE name = $1 AND id != $2")
                    .bind(&n)
                    .bind(group_id)
                    .fetch_optional(&state.db)
                    .await?;
            if clash.is_some() {
                return Err(ApiError::bad_request(format!("Group '{n}' already exists")));
            }
            n
        }
        None => group.name.clone(),
    };
    let final_description = description.or(group.description.clone());
    if name_changed || desc_changed {
        sqlx::query("UPDATE auth.groups SET name = $1, description = $2 WHERE id = $3")
            .bind(&final_name)
            .bind(final_description.as_deref())
            .bind(group_id)
            .execute(&state.db)
            .await?;
    }
    if let Some(ids) = role_ids {
        sqlx::query("DELETE FROM auth.group_roles WHERE group_id = $1")
            .bind(group_id)
            .execute(&state.db)
            .await?;
        for rid in ids {
            sqlx::query("INSERT INTO auth.group_roles (group_id, role_id) VALUES ($1, $2)")
                .bind(group_id)
                .bind(rid)
                .execute(&state.db)
                .await?;
        }
    }
    Ok(Json(json!({
        "id": group.id,
        "name": final_name,
        "description": final_description,
        "is_system": opt_bool_json(group.is_system),
    })))
}

/// DELETE /api/admin/groups/{group_id}.
async fn delete_group(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(None);
    let id = p.path_int("group_id", &raw_id);
    finish_merged(take_param_errors(p), Errors::default())?;
    require_permission(&user, ADMIN_GROUPS)?;
    let group_id = id32(id.expect("validated"))?;
    let row: Option<(String, Option<bool>)> =
        sqlx::query_as("SELECT name, is_system FROM auth.groups WHERE id = $1")
            .bind(group_id)
            .fetch_optional(&state.db)
            .await?;
    let Some((name, is_system)) = row else {
        return Err(ApiError::not_found("Group not found"));
    };
    if is_system.unwrap_or(false) {
        return Err(ApiError::bad_request("Cannot delete system groups"));
    }
    let members: (i64,) =
        sqlx::query_as("SELECT count(*) FROM auth.user_groups WHERE group_id = $1")
            .bind(group_id)
            .fetch_one(&state.db)
            .await?;
    if members.0 > 0 {
        return Err(ApiError::bad_request(
            "Group has active members. Remove all users before deleting.",
        ));
    }
    sqlx::query("DELETE FROM auth.groups WHERE id = $1")
        .bind(group_id)
        .execute(&state.db)
        .await?;
    Ok(Json(json!({"message": format!("Group '{name}' deleted")})))
}

// ---------------------------------------------------------------------------
// Roles + permissions
// ---------------------------------------------------------------------------

#[derive(sqlx::FromRow)]
struct RoleRow {
    id: i32,
    name: String,
    description: Option<String>,
    is_system: Option<bool>,
    requires_mfa: Option<bool>,
}

/// GET /api/admin/roles — every role with its permissions.
async fn list_roles(State(state): State<AppState>, user: CurrentUser) -> ApiResult<Json<Value>> {
    require_permission(&user, ADMIN_ROLES)?;
    let roles: Vec<RoleRow> = sqlx::query_as::<_, RoleRow>(
        "SELECT id, name, description, is_system, requires_mfa \
         FROM auth.roles ORDER BY id",
    )
    .fetch_all(&state.db)
    .await?;
    let perms: Vec<(i32, i32, String)> = sqlx::query_as(
        "SELECT rp.role_id, p.id, p.name FROM auth.role_permissions rp \
         JOIN auth.permissions p ON p.id = rp.permission_id \
         ORDER BY rp.role_id, p.id",
    )
    .fetch_all(&state.db)
    .await?;
    let mut perms_by_role: HashMap<i32, Vec<(i32, String)>> = HashMap::new();
    for (rid, pid, name) in perms {
        perms_by_role.entry(rid).or_default().push((pid, name));
    }
    let out: Vec<Value> = roles
        .into_iter()
        .map(|r| {
            let perms: Vec<Value> = perms_by_role
                .get(&r.id)
                .map(|ps| {
                    ps.iter()
                        .map(|(pid, name)| json!({"id": pid, "name": name}))
                        .collect()
                })
                .unwrap_or_default();
            json!({
                "id": r.id,
                "name": r.name,
                "description": r.description,
                "is_system": opt_bool_json(r.is_system),
                "requires_mfa": opt_bool_json(r.requires_mfa),
                "permissions": perms,
            })
        })
        .collect();
    Ok(Json(Value::Array(out)))
}

/// POST /api/admin/roles -> 201.
async fn create_role(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Response> {
    require_permission(&user, ADMIN_ROLES)?;
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let (name, description, requires_mfa, permission_ids) = match &obj {
        None => (None, None, None, None),
        Some(o) => (
            jbody::req_str(&mut errors, o, o, "name"),
            jbody::opt_str(&mut errors, o, "description"),
            jbody::opt_bool_default(&mut errors, o, "requires_mfa", false),
            jbody::opt_int_list_present(&mut errors, o, "permission_ids"),
        ),
    };
    errors.finish()?;
    let (name, description, requires_mfa, permission_ids) = (
        name.expect("validated"),
        description.expect("validated"),
        requires_mfa.expect("validated"),
        permission_ids.expect("validated"),
    );
    let existing: Option<(i32,)> = sqlx::query_as("SELECT id FROM auth.roles WHERE name = $1")
        .bind(&name)
        .fetch_optional(&state.db)
        .await?;
    if existing.is_some() {
        return Err(ApiError::bad_request(format!(
            "Role '{name}' already exists"
        )));
    }
    let permission_ids: Option<Vec<i32>> = match permission_ids {
        Some(ids) => Some(ids32(ids)?),
        None => None,
    };
    if let Some(ids) = &permission_ids
        && !ids.is_empty()
    {
        check_ids(
            &state.db,
            "auth.permissions",
            ids,
            "One or more permission IDs are invalid",
        )
        .await?;
    }
    let now = utcnow();
    let row: (i32,) = sqlx::query_as(
        "INSERT INTO auth.roles (name, description, is_system, requires_mfa, created_at) \
         VALUES ($1, $2, false, $3, $4) RETURNING id",
    )
    .bind(&name)
    .bind(description.as_deref())
    .bind(requires_mfa)
    .bind(now)
    .fetch_one(&state.db)
    .await?;
    if let Some(ids) = permission_ids
        && !ids.is_empty()
    {
        for pid in ids {
            sqlx::query(
                "INSERT INTO auth.role_permissions (role_id, permission_id) VALUES ($1, $2)",
            )
            .bind(row.0)
            .bind(pid)
            .execute(&state.db)
            .await?;
        }
    }
    Ok((
        StatusCode::CREATED,
        Json(json!({
            "id": row.0,
            "name": name,
            "description": description,
            "is_system": false,
            "requires_mfa": requires_mfa,
        })),
    )
        .into_response())
}

/// PUT /api/admin/roles/{role_id}.
async fn update_role(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(None);
    let id = p.path_int("role_id", &raw_id);
    let path_items = take_param_errors(p);
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let (name, description, requires_mfa, permission_ids) = match &obj {
        None => (None, None, None, None),
        Some(o) => (
            jbody::opt_str(&mut errors, o, "name"),
            jbody::opt_str(&mut errors, o, "description"),
            jbody::opt_bool_present(&mut errors, o, "requires_mfa"),
            jbody::opt_int_list_present(&mut errors, o, "permission_ids"),
        ),
    };
    if path_items.is_empty() {
        require_permission(&user, ADMIN_ROLES)?;
    }
    finish_merged(path_items, errors)?;
    let role_id = id32(id.expect("validated"))?;
    let (name, description, requires_mfa, permission_ids) = (
        name.expect("validated"),
        description.expect("validated"),
        requires_mfa.expect("validated"),
        permission_ids.expect("validated"),
    );
    let row: Option<RoleRow> = sqlx::query_as::<_, RoleRow>(
        "SELECT id, name, description, is_system, requires_mfa \
         FROM auth.roles WHERE id = $1",
    )
    .bind(role_id)
    .fetch_optional(&state.db)
    .await?;
    let Some(role) = row else {
        return Err(ApiError::not_found("Role not found"));
    };
    let permission_ids: Option<Vec<i32>> = match permission_ids {
        Some(ids) => Some(ids32(ids)?),
        None => None,
    };
    if let Some(ids) = &permission_ids
        && !ids.is_empty()
    {
        check_ids(
            &state.db,
            "auth.permissions",
            ids,
            "One or more permission IDs are invalid",
        )
        .await?;
    }
    let touched = name.is_some() || description.is_some() || requires_mfa.is_some();
    let final_name = match name {
        Some(n) => {
            let clash: Option<(i32,)> =
                sqlx::query_as("SELECT id FROM auth.roles WHERE name = $1 AND id != $2")
                    .bind(&n)
                    .bind(role_id)
                    .fetch_optional(&state.db)
                    .await?;
            if clash.is_some() {
                return Err(ApiError::bad_request(format!("Role '{n}' already exists")));
            }
            n
        }
        None => role.name.clone(),
    };
    let final_description = description.or(role.description.clone());
    let final_mfa = requires_mfa.unwrap_or(role.requires_mfa.unwrap_or(false));
    if touched {
        sqlx::query(
            "UPDATE auth.roles SET name = $1, description = $2, requires_mfa = $3 WHERE id = $4",
        )
        .bind(&final_name)
        .bind(final_description.as_deref())
        .bind(final_mfa)
        .bind(role_id)
        .execute(&state.db)
        .await?;
    }
    if let Some(ids) = permission_ids {
        sqlx::query("DELETE FROM auth.role_permissions WHERE role_id = $1")
            .bind(role_id)
            .execute(&state.db)
            .await?;
        for pid in ids {
            sqlx::query(
                "INSERT INTO auth.role_permissions (role_id, permission_id) VALUES ($1, $2)",
            )
            .bind(role_id)
            .bind(pid)
            .execute(&state.db)
            .await?;
        }
    }
    Ok(Json(json!({
        "id": role.id,
        "name": final_name,
        "description": final_description,
        "is_system": opt_bool_json(role.is_system),
        "requires_mfa": final_mfa,
    })))
}

/// DELETE /api/admin/roles/{role_id}.
async fn delete_role(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(None);
    let id = p.path_int("role_id", &raw_id);
    finish_merged(take_param_errors(p), Errors::default())?;
    require_permission(&user, ADMIN_ROLES)?;
    let role_id = id32(id.expect("validated"))?;
    let row: Option<(String, Option<bool>)> =
        sqlx::query_as("SELECT name, is_system FROM auth.roles WHERE id = $1")
            .bind(role_id)
            .fetch_optional(&state.db)
            .await?;
    let Some((name, is_system)) = row else {
        return Err(ApiError::not_found("Role not found"));
    };
    if is_system.unwrap_or(false) {
        return Err(ApiError::bad_request("Cannot delete system roles"));
    }
    let assigned: (i64,) =
        sqlx::query_as("SELECT count(*) FROM auth.group_roles WHERE role_id = $1")
            .bind(role_id)
            .fetch_one(&state.db)
            .await?;
    if assigned.0 > 0 {
        return Err(ApiError::bad_request(
            "Role is assigned to groups. Remove from all groups first.",
        ));
    }
    sqlx::query("DELETE FROM auth.roles WHERE id = $1")
        .bind(role_id)
        .execute(&state.db)
        .await?;
    Ok(Json(json!({"message": format!("Role '{name}' deleted")})))
}

/// GET /api/admin/permissions — read-only, ordered by name.
async fn list_permissions(
    State(state): State<AppState>,
    user: CurrentUser,
) -> ApiResult<Json<Value>> {
    require_permission(&user, ADMIN_PERMISSIONS)?;
    let rows: Vec<(i32, String, Option<String>)> =
        sqlx::query_as("SELECT id, name, description FROM auth.permissions ORDER BY name")
            .fetch_all(&state.db)
            .await?;
    Ok(Json(Value::Array(
        rows.into_iter()
            .map(|(id, name, description)| json!({"id": id, "name": name, "description": description}))
            .collect(),
    )))
}

// ---------------------------------------------------------------------------
// Session policy
// ---------------------------------------------------------------------------

/// Validated `SessionPolicyRequest` fields that were explicitly provided
/// (pydantic `exclude_none` drops absent-or-null, so `{}` sets `{}`).
fn parse_session_policy(
    errors: &mut Errors,
    obj: &Map<String, Value>,
) -> Option<Map<String, Value>> {
    let max_sessions = jbody::opt_int_present(errors, obj, "max_sessions", Some(1), Some(100));
    let duration =
        jbody::opt_int_present(errors, obj, "session_duration_hours", Some(1), Some(8760));
    let require_mfa = jbody::opt_bool_present(errors, obj, "require_mfa");
    let trusted_days =
        jbody::opt_int_present(errors, obj, "trusted_device_days", Some(0), Some(365));
    let (max_sessions, duration, require_mfa, trusted_days) =
        (max_sessions?, duration?, require_mfa?, trusted_days?);
    let mut out = Map::new();
    if let Some(v) = max_sessions {
        out.insert("max_sessions".to_string(), json!(v));
    }
    if let Some(v) = duration {
        out.insert("session_duration_hours".to_string(), json!(v));
    }
    if let Some(v) = require_mfa {
        out.insert("require_mfa".to_string(), json!(v));
    }
    if let Some(v) = trusted_days {
        out.insert("trusted_device_days".to_string(), json!(v));
    }
    Some(out)
}

/// Optional request body (`policy: Optional[...] = None`): an empty body or
/// JSON `null` clears the policy; anything else validates as the model.
fn parse_optional_policy(body: &[u8], errors: &mut Errors) -> Option<Option<Map<String, Value>>> {
    let start = body
        .iter()
        .position(|b| !b.is_ascii_whitespace())
        .unwrap_or(body.len());
    let end = body
        .iter()
        .rposition(|b| !b.is_ascii_whitespace())
        .map_or(0, |i| i + 1);
    if start >= end {
        return Some(None);
    }
    if end - start == 4 && body[start..end].eq(b"null") {
        return Some(None);
    }
    match jbody::parse_object(body, errors) {
        None => None,
        Some(obj) => parse_session_policy(errors, &obj).map(Some),
    }
}

/// PUT /api/admin/groups/{group_id}/session-policy — set or clear.
async fn update_group_session_policy(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(None);
    let id = p.path_int("group_id", &raw_id);
    let path_items = take_param_errors(p);
    let mut errors = Errors::default();
    let policy = parse_optional_policy(&body, &mut errors);
    if path_items.is_empty() {
        require_permission(&user, ADMIN_GROUPS)?;
    }
    finish_merged(path_items, errors)?;
    let group_id = id32(id.expect("validated"))?;
    let policy = policy.expect("validated");
    let row: Option<(String,)> = sqlx::query_as("SELECT name FROM auth.groups WHERE id = $1")
        .bind(group_id)
        .fetch_optional(&state.db)
        .await?;
    let Some((name,)) = row else {
        return Err(ApiError::not_found("Group not found"));
    };
    let stored: Option<Value> = policy.map(Value::Object);
    sqlx::query("UPDATE auth.groups SET session_policy = $1 WHERE id = $2")
        .bind(stored.clone())
        .bind(group_id)
        .execute(&state.db)
        .await?;
    Ok(Json(json!({
        "message": format!("Session policy updated for group '{name}'"),
        "policy": stored.unwrap_or(Value::Null),
    })))
}

/// PUT /api/admin/users/{user_id}/session-policy — set or clear the override.
async fn update_user_session_policy(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(None);
    let id = p.path_int("user_id", &raw_id);
    let path_items = take_param_errors(p);
    let mut errors = Errors::default();
    let policy = parse_optional_policy(&body, &mut errors);
    if path_items.is_empty() {
        require_permission(&user, ADMIN_USERS)?;
    }
    finish_merged(path_items, errors)?;
    let user_id = id32(id.expect("validated"))?;
    let policy = policy.expect("validated");
    let row: Option<(String,)> = sqlx::query_as("SELECT email FROM auth.users WHERE id = $1")
        .bind(user_id)
        .fetch_optional(&state.db)
        .await?;
    let Some((email,)) = row else {
        return Err(ApiError::not_found("User not found"));
    };
    let stored: Option<Value> = policy.map(Value::Object);
    sqlx::query("UPDATE auth.users SET session_policy_override = $1 WHERE id = $2")
        .bind(stored.clone())
        .bind(user_id)
        .execute(&state.db)
        .await?;
    Ok(Json(json!({
        "message": format!("Session policy override updated for user '{email}'"),
        "policy": stored.unwrap_or(Value::Null),
    })))
}

const MIN_WINS: [&str; 3] = [
    "session_timeout_minutes",
    "max_simultaneous_sessions",
    "max_sessions_per_ip",
];
const MAX_WINS: [&str; 1] = ["relogin_cooldown_minutes"];
const TRUE_WINS: [&str; 1] = ["auto_logout"];

fn all_policy_fields() -> Vec<&'static str> {
    MIN_WINS
        .into_iter()
        .chain(MAX_WINS)
        .chain(TRUE_WINS)
        .collect()
}

fn as_i64(v: &Value) -> Option<i64> {
    match v {
        Value::Number(n) => n
            .as_i64()
            .or_else(|| n.as_u64().and_then(|u| i64::try_from(u).ok())),
        _ => None,
    }
}

/// Port of `services/session_policy_service.resolve_session_policy`: merge
/// group policies most-restrictive-first, then mask with the user override.
fn resolve_session_policy(
    group_policies: &[Option<Value>],
    override_policy: &Option<Value>,
) -> Map<String, Value> {
    let mut merged = Map::new();
    for policy in group_policies.iter().flatten() {
        let Value::Object(map) = policy else { continue };
        for field in all_policy_fields() {
            let Some(value) = map.get(field) else {
                continue;
            };
            if value.is_null() {
                continue;
            }
            match merged.get(field) {
                None => {
                    merged.insert(field.to_string(), value.clone());
                }
                Some(existing) => {
                    if MIN_WINS.contains(&field) {
                        if let (Some(a), Some(b)) = (as_i64(existing), as_i64(value))
                            && b < a
                        {
                            merged.insert(field.to_string(), value.clone());
                        }
                    } else if MAX_WINS.contains(&field) {
                        if let (Some(a), Some(b)) = (as_i64(existing), as_i64(value))
                            && b > a
                        {
                            merged.insert(field.to_string(), value.clone());
                        }
                    } else if crate::pyfmt::py_truthy(value) && !crate::pyfmt::py_truthy(existing) {
                        merged.insert(field.to_string(), value.clone());
                    }
                }
            }
        }
    }
    if let Some(Value::Object(map)) = override_policy {
        for field in all_policy_fields() {
            if let Some(value) = map.get(field) {
                merged.insert(field.to_string(), value.clone());
            }
        }
    }
    merged
}

/// GET /api/admin/users/{user_id}/effective-session-policy.
async fn get_effective_session_policy(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(None);
    let id = p.path_int("user_id", &raw_id);
    finish_merged(take_param_errors(p), Errors::default())?;
    require_permission(&user, ADMIN_USERS)?;
    let user_id = id32(id.expect("validated"))?;
    let row: Option<(i32, String, Option<Value>)> =
        sqlx::query_as("SELECT id, email, session_policy_override FROM auth.users WHERE id = $1")
            .bind(user_id)
            .fetch_optional(&state.db)
            .await?;
    let Some((uid, email, override_policy)) = row else {
        return Err(ApiError::not_found("User not found"));
    };
    let groups: Vec<(Option<Value>,)> = sqlx::query_as(
        "SELECT g.session_policy FROM auth.groups g \
         JOIN auth.user_groups ug ON ug.group_id = g.id WHERE ug.user_id = $1",
    )
    .bind(user_id)
    .fetch_all(&state.db)
    .await?;
    let policies: Vec<Option<Value>> = groups.into_iter().map(|(v,)| v).collect();
    let effective = resolve_session_policy(&policies, &override_policy);
    Ok(Json(json!({
        "user_id": uid,
        "email": email,
        "effective_policy": Value::Object(effective),
    })))
}

// ---------------------------------------------------------------------------
// User sessions
// ---------------------------------------------------------------------------

#[derive(sqlx::FromRow)]
struct SessionRow {
    session_id: String,
    ip_address: Option<String>,
    user_agent: Option<String>,
    created_at: Option<NaiveDateTime>,
    expires_at: Option<NaiveDateTime>,
}

/// GET /api/admin/users/{user_id}/sessions — active sessions, newest first.
/// No 404 for unknown users (mirrors `get_user_sessions` returning `[]`).
async fn list_user_sessions(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(None);
    let id = p.path_int("user_id", &raw_id);
    finish_merged(take_param_errors(p), Errors::default())?;
    require_permission(&user, ADMIN_USERS)?;
    let user_id = id32(id.expect("validated"))?;
    let sessions: Vec<SessionRow> = sqlx::query_as::<_, SessionRow>(
        "SELECT session_id, ip_address, user_agent, created_at, expires_at \
         FROM auth.active_sessions WHERE user_id = $1 AND is_active IS TRUE \
         ORDER BY created_at DESC",
    )
    .bind(user_id)
    .fetch_all(&state.db)
    .await?;
    Ok(Json(json!({
        "user_id": user_id,
        "sessions": sessions.iter().map(|s| json!({
            "session_id": s.session_id,
            "ip_address": s.ip_address,
            "user_agent": s.user_agent,
            "created_at": opt_iso(&s.created_at),
            "expires_at": opt_iso(&s.expires_at),
        })).collect::<Vec<_>>(),
    })))
}

/// DELETE /api/admin/users/{user_id}/sessions/{session_id} — the session
/// must belong to the user in the path (IDOR guard), then it must still be
/// active; otherwise 404.
async fn force_end_session(
    State(state): State<AppState>,
    user: CurrentUser,
    Path((raw_id, session_id)): Path<(String, String)>,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(None);
    let id = p.path_int("user_id", &raw_id);
    finish_merged(take_param_errors(p), Errors::default())?;
    require_permission(&user, ADMIN_USERS)?;
    let user_id = id32(id.expect("validated"))?;
    let owns: Option<(i32,)> = sqlx::query_as(
        "SELECT id FROM auth.active_sessions WHERE session_id = $1 AND user_id = $2",
    )
    .bind(&session_id)
    .bind(user_id)
    .fetch_optional(&state.db)
    .await?;
    if owns.is_none() {
        return Err(ApiError::not_found("Active session not found"));
    }
    let ended = sqlx::query(
        "UPDATE auth.active_sessions SET is_active = false, ended_at = $1 \
         WHERE session_id = $2 AND is_active IS TRUE",
    )
    .bind(utcnow())
    .bind(&session_id)
    .execute(&state.db)
    .await?;
    if ended.rows_affected() == 0 {
        return Err(ApiError::not_found("Active session not found"));
    }
    Ok(Json(
        json!({"message": format!("Session {session_id} ended")}),
    ))
}

// ---------------------------------------------------------------------------
// Bans (fail2ban snapshot)
// ---------------------------------------------------------------------------

#[derive(Debug, Clone, Default)]
struct BannedIp {
    ip: String,
    jail: String,
    city: Option<String>,
    region: Option<String>,
    country: Option<String>,
    country_name: Option<String>,
    org: Option<String>,
    hostname: Option<String>,
}

#[derive(Debug, Clone, Default)]
struct BanSnapshot {
    banned_ips: Vec<BannedIp>,
    total_banned: i64,
    currently_banned: i64,
    total_failed: i64,
    last_updated: f64,
}

/// Process-global cached snapshot (Python's module-level `_snapshot`).
static BAN_SNAPSHOT: LazyLock<Mutex<BanSnapshot>> =
    LazyLock::new(|| Mutex::new(BanSnapshot::default()));

/// Last admin-triggered refresh, epoch seconds (Python's `_last_ban_refresh`).
static LAST_BAN_REFRESH: LazyLock<Mutex<f64>> = LazyLock::new(|| Mutex::new(0.0));

fn now_epoch() -> f64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

/// `utils.timeutil.utcfromtimestamp(ts).isoformat()`.
fn iso_from_timestamp(ts: f64) -> Option<String> {
    if ts <= 0.0 {
        return None;
    }
    let secs = ts.floor() as i64;
    let micros = ((ts - ts.floor()) * 1_000_000.0).round() as u32;
    chrono::DateTime::from_timestamp(secs, micros * 1_000).map(|d| isoformat(&d.naive_utc()))
}

fn opt_str_json(v: &Option<String>) -> Value {
    v.clone().map(Value::String).unwrap_or(Value::Null)
}

fn format_ban_snapshot(s: &BanSnapshot) -> Value {
    json!({
        "currently_banned": s.currently_banned,
        "total_banned": s.total_banned,
        "total_failed": s.total_failed,
        "last_updated": iso_from_timestamp(s.last_updated).map(Value::String).unwrap_or(Value::Null),
        "banned_ips": s.banned_ips.iter().map(|b| json!({
            "ip": b.ip,
            "jail": b.jail,
            "city": opt_str_json(&b.city),
            "region": opt_str_json(&b.region),
            "country": opt_str_json(&b.country),
            "country_name": opt_str_json(&b.country_name),
            "org": opt_str_json(&b.org),
            "hostname": opt_str_json(&b.hostname),
        })).collect::<Vec<_>>(),
    })
}

/// GET /api/admin/bans — the cached snapshot.
async fn get_banned_ips(
    State(_state): State<AppState>,
    user: CurrentUser,
) -> ApiResult<Json<Value>> {
    require_permission(&user, ADMIN_USERS)?;
    let snapshot = BAN_SNAPSHOT
        .lock()
        .map_err(|_| ApiError::internal("ban snapshot"))?
        .clone();
    Ok(Json(format_ban_snapshot(&snapshot)))
}

/// POST /api/admin/bans/refresh — force a refresh (10 s rate limit, no
/// `Retry-After`, exactly like the Python `HTTPException(429)`).
async fn refresh_bans(State(_state): State<AppState>, user: CurrentUser) -> ApiResult<Json<Value>> {
    require_permission(&user, ADMIN_USERS)?;
    let now = now_epoch();
    {
        let last = LAST_BAN_REFRESH
            .lock()
            .map_err(|_| ApiError::internal("ban refresh timer"))?;
        if now - *last < 10.0 {
            return Err(ApiError::too_many_requests(
                "Refresh rate limited \u{2014} wait 10 seconds between refreshes",
            ));
        }
    }
    let snapshot = query_bans().await;
    {
        let mut guard = BAN_SNAPSHOT
            .lock()
            .map_err(|_| ApiError::internal("ban snapshot"))?;
        *guard = snapshot.clone();
    }
    {
        let mut last = LAST_BAN_REFRESH
            .lock()
            .map_err(|_| ApiError::internal("ban refresh timer"))?;
        *last = now_epoch();
    }
    Ok(Json(format_ban_snapshot(&snapshot)))
}

fn ban_source() -> String {
    std::env::var("BAN_SOURCE")
        .unwrap_or_else(|_| "fail2ban".to_string())
        .to_lowercase()
}

fn f2b_prefix() -> Vec<String> {
    let in_container = std::env::var("CONTAINER_ID").is_ok_and(|v| !v.is_empty());
    if in_container && path_has("distrobox-host-exec") {
        vec!["distrobox-host-exec".to_string()]
    } else {
        Vec::new()
    }
}

fn path_has(bin: &str) -> bool {
    std::env::var_os("PATH")
        .is_some_and(|paths| std::env::split_paths(&paths).any(|d| d.join(bin).is_file()))
}

/// Run a command with a 10 s timeout. `None` covers spawn errors and
/// timeouts (Python's `FileNotFoundError`/`TimeoutExpired` paths).
async fn run_cmd(argv: Vec<String>) -> Option<std::process::Output> {
    if argv.is_empty() {
        return None;
    }
    let mut cmd = tokio::process::Command::new(&argv[0]);
    cmd.args(&argv[1..]);
    cmd.stdin(std::process::Stdio::null());
    cmd.stdout(std::process::Stdio::piped());
    cmd.stderr(std::process::Stdio::piped());
    let child = cmd.spawn().ok()?;
    // On timeout the child handle drops without a kill: acceptable, because
    // every command here (sudo/fail2ban/grep/zgrep) fails fast without a
    // tty — the timeout is a pure backstop, and wait_with_output owns the
    // handle so a post-timeout kill is not expressible.
    match tokio::time::timeout(Duration::from_secs(10), child.wait_with_output()).await {
        Ok(Ok(out)) => Some(out),
        _ => None,
    }
}

fn parse_jail_list(stdout: &str) -> Vec<String> {
    for line in stdout.lines() {
        if line.contains("Jail list:") {
            return line
                .split_once(':')
                .map(|x| x.1)
                .unwrap_or_default()
                .split(',')
                .map(|j| j.trim().to_string())
                .filter(|j| !j.is_empty())
                .collect();
        }
    }
    Vec::new()
}

fn parse_jail_status(stdout: &str) -> (i64, i64, i64, Vec<String>) {
    let mut currently = 0i64;
    let mut banned = 0i64;
    let mut failed = 0i64;
    let mut ips = Vec::new();
    for raw in stdout.lines() {
        let line = raw.trim();
        if line.contains("Currently banned:") {
            if let Some(n) = line
                .split(':')
                .next_back()
                .and_then(|s| s.trim().parse().ok())
            {
                currently = n;
            }
        } else if line.contains("Total banned:") {
            if let Some(n) = line
                .split(':')
                .next_back()
                .and_then(|s| s.trim().parse().ok())
            {
                banned = n;
            }
        } else if line.contains("Total failed:") {
            if let Some(n) = line
                .split(':')
                .next_back()
                .and_then(|s| s.trim().parse().ok())
            {
                failed = n;
            }
        } else if line.contains("Banned IP list:") {
            let after = line.split_once(':').map(|x| x.1).unwrap_or_default();
            for ip in after.split_whitespace() {
                if !ip.is_empty() {
                    ips.push(ip.to_string());
                }
            }
        }
    }
    (currently, banned, failed, ips)
}

fn geo_entry(entry: &Map<String, Value>) -> Option<(String, Map<String, Value>)> {
    let ip = entry.get("query")?.as_str()?.to_string();
    if entry.get("status")?.as_str()? != "success" {
        return Some((ip, Map::new()));
    }
    let mut geo = Map::new();
    geo.insert(
        "city".to_string(),
        entry.get("city").cloned().unwrap_or(Value::Null),
    );
    geo.insert(
        "region".to_string(),
        entry.get("regionName").cloned().unwrap_or(Value::Null),
    );
    geo.insert(
        "country".to_string(),
        entry.get("countryCode").cloned().unwrap_or(Value::Null),
    );
    geo.insert(
        "country_name".to_string(),
        entry.get("country").cloned().unwrap_or(Value::Null),
    );
    geo.insert(
        "org".to_string(),
        entry.get("isp").cloned().unwrap_or(Value::Null),
    );
    geo.insert("hostname".to_string(), Value::Null);
    Some((ip, geo))
}

/// Geo cache across refreshes (Python's module-level `_geo_cache`).
static GEO_CACHE: LazyLock<Mutex<HashMap<String, Map<String, Value>>>> =
    LazyLock::new(|| Mutex::new(HashMap::new()));

/// Batch geolocation via ip-api.com (failures yield `{}` per IP, uncached
/// failures are not stored — same contract as `_lookup_ip_geo_batch`).
async fn geo_batch(ips: &[String]) -> HashMap<String, Map<String, Value>> {
    let mut ordered: Vec<String> = Vec::new();
    for ip in ips {
        if !ordered.contains(ip) {
            ordered.push(ip.clone());
        }
    }
    let mut result: HashMap<String, Map<String, Value>> = HashMap::new();
    let mut uncached = Vec::new();
    if let Ok(cache) = GEO_CACHE.lock() {
        for ip in &ordered {
            if let Some(hit) = cache.get(ip) {
                result.insert(ip.clone(), hit.clone());
            } else {
                uncached.push(ip.clone());
            }
        }
    } else {
        uncached = ordered.clone();
    }
    if uncached.is_empty() {
        return result;
    }
    for batch in uncached.chunks(100) {
        match geo_batch_request(batch).await {
            Some(map) => {
                if let Ok(mut cache) = GEO_CACHE.lock() {
                    for (ip, geo) in &map {
                        // Failed lookups (`{}`) are not cached upstream either;
                        // only store entries that carried geo data.
                        if !geo.is_empty() && !result.contains_key(ip) {
                            cache.insert(ip.clone(), geo.clone());
                        }
                    }
                }
                for (ip, geo) in map {
                    result.entry(ip).or_insert(geo);
                }
            }
            None => {
                for ip in batch {
                    result.entry(ip.clone()).or_default();
                }
            }
        }
    }
    result
}

async fn geo_batch_request(batch: &[String]) -> Option<HashMap<String, Map<String, Value>>> {
    let client = reqwest::Client::new();
    let resp = client
        .post("http://ip-api.com/batch?fields=status,country,countryCode,regionName,city,isp,query")
        .json(&batch)
        .timeout(Duration::from_secs(15))
        .send()
        .await
        .ok()?;
    let entries: Vec<Map<String, Value>> = resp.json().await.ok()?;
    let mut out = HashMap::new();
    for entry in &entries {
        if let Some((ip, geo)) = geo_entry(entry) {
            out.insert(ip, geo);
        }
    }
    Some(out)
}

async fn query_fail2ban() -> BanSnapshot {
    let mut snapshot = BanSnapshot {
        last_updated: now_epoch(),
        ..BanSnapshot::default()
    };
    let prefix = f2b_prefix();
    let mut argv = prefix.clone();
    argv.extend([
        "sudo".to_string(),
        "fail2ban-client".to_string(),
        "status".to_string(),
    ]);
    let Some(out) = run_cmd(argv).await else {
        return snapshot;
    };
    if !out.status.success() {
        return snapshot;
    }
    let jails = parse_jail_list(&String::from_utf8_lossy(&out.stdout));
    let mut raw_bans: Vec<(String, String)> = Vec::new();
    for jail in jails {
        let mut argv = prefix.clone();
        argv.extend([
            "sudo".to_string(),
            "fail2ban-client".to_string(),
            "status".to_string(),
            jail.clone(),
        ]);
        let Some(jout) = run_cmd(argv).await else {
            continue;
        };
        if !jout.status.success() {
            continue;
        }
        let (currently, banned, failed, ips) =
            parse_jail_status(&String::from_utf8_lossy(&jout.stdout));
        snapshot.currently_banned += currently;
        snapshot.total_banned += banned;
        snapshot.total_failed += failed;
        for ip in ips {
            raw_bans.push((ip, jail.clone()));
        }
    }
    let all_ips: Vec<String> = raw_bans.iter().map(|(ip, _)| ip.clone()).collect();
    let geo_map = geo_batch(&all_ips).await;
    for (ip, jail) in raw_bans {
        let geo = geo_map.get(&ip);
        snapshot.banned_ips.push(BannedIp {
            ip,
            jail,
            city: geo
                .and_then(|g| g.get("city"))
                .and_then(Value::as_str)
                .map(str::to_string),
            region: geo
                .and_then(|g| g.get("region"))
                .and_then(Value::as_str)
                .map(str::to_string),
            country: geo
                .and_then(|g| g.get("country"))
                .and_then(Value::as_str)
                .map(str::to_string),
            country_name: geo
                .and_then(|g| g.get("country_name"))
                .and_then(Value::as_str)
                .map(str::to_string),
            org: geo
                .and_then(|g| g.get("org"))
                .and_then(Value::as_str)
                .map(str::to_string),
            hostname: None,
        });
    }
    snapshot
}

async fn query_cloudflare() -> BanSnapshot {
    let snapshot = BanSnapshot {
        last_updated: now_epoch(),
        ..BanSnapshot::default()
    };
    let token = std::env::var("CF_API_TOKEN").unwrap_or_default();
    let account = std::env::var("CF_ACCOUNT_ID").unwrap_or_default();
    if token.is_empty() || account.is_empty() {
        return snapshot;
    }
    let client = reqwest::Client::new();
    let mut raw_bans: Vec<(String, String)> = Vec::new();
    let mut page = 1u32;
    loop {
        let url = format!(
            "https://api.cloudflare.com/client/v4/accounts/{account}/firewall/access_rules/rules?per_page=100&page={page}"
        );
        let resp = client
            .get(&url)
            .bearer_auth(&token)
            .header("Accept", "application/json")
            .timeout(Duration::from_secs(15))
            .send()
            .await;
        let Ok(resp) = resp else { break };
        let payload: Value = resp.json().await.unwrap_or(Value::Null);
        if payload.get("success").and_then(Value::as_bool) != Some(true) {
            break;
        }
        let rules = payload
            .get("result")
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default();
        for rule in &rules {
            let cfg = rule.get("configuration");
            let target = cfg.and_then(|c| c.get("target")).and_then(Value::as_str);
            if target != Some("ip") && target != Some("ip6") {
                continue;
            }
            let Some(ip) = cfg.and_then(|c| c.get("value")).and_then(Value::as_str) else {
                continue;
            };
            if ip.is_empty() {
                continue;
            }
            let notes = rule
                .get("notes")
                .and_then(Value::as_str)
                .unwrap_or_default();
            let mut jail = "cloudflare".to_string();
            if let Some(rest) = notes.strip_prefix("fail2ban:") {
                let rest = rest.trim();
                jail = rest
                    .split_whitespace()
                    .next()
                    .unwrap_or("fail2ban")
                    .to_string();
            }
            raw_bans.push((ip.to_string(), jail));
        }
        let total_pages = payload
            .get("result_info")
            .and_then(|i| i.get("total_pages"))
            .and_then(Value::as_u64)
            .unwrap_or(1);
        if u64::from(page) >= total_pages {
            break;
        }
        page += 1;
    }
    let mut snapshot = snapshot;
    snapshot.currently_banned = raw_bans.len() as i64;
    snapshot.total_banned = raw_bans.len() as i64;
    let all_ips: Vec<String> = raw_bans.iter().map(|(ip, _)| ip.clone()).collect();
    let geo_map = geo_batch(&all_ips).await;
    for (ip, jail) in raw_bans {
        let geo = geo_map.get(&ip);
        snapshot.banned_ips.push(BannedIp {
            ip,
            jail,
            city: geo
                .and_then(|g| g.get("city"))
                .and_then(Value::as_str)
                .map(str::to_string),
            region: geo
                .and_then(|g| g.get("region"))
                .and_then(Value::as_str)
                .map(str::to_string),
            country: geo
                .and_then(|g| g.get("country"))
                .and_then(Value::as_str)
                .map(str::to_string),
            country_name: geo
                .and_then(|g| g.get("country_name"))
                .and_then(Value::as_str)
                .map(str::to_string),
            org: geo
                .and_then(|g| g.get("org"))
                .and_then(Value::as_str)
                .map(str::to_string),
            hostname: None,
        });
    }
    snapshot
}

async fn query_bans() -> BanSnapshot {
    match ban_source().as_str() {
        "cloudflare" => query_cloudflare().await,
        "both" => {
            let a = query_fail2ban().await;
            let b = query_cloudflare().await;
            let mut merged = BanSnapshot {
                last_updated: now_epoch(),
                ..BanSnapshot::default()
            };
            let mut seen = std::collections::HashSet::new();
            for snap in [&a, &b] {
                merged.currently_banned += snap.currently_banned;
                merged.total_banned += snap.total_banned;
                merged.total_failed += snap.total_failed;
                for entry in &snap.banned_ips {
                    if seen.insert((entry.ip.clone(), entry.jail.clone())) {
                        merged.banned_ips.push(entry.clone());
                    }
                }
            }
            merged
        }
        _ => query_fail2ban().await,
    }
}

/// POST /api/admin/bans/unban — unban an IP from every jail + firewalld.
async fn unban_ip(
    State(_state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, ADMIN_USERS)?;
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let ip = match &obj {
        None => None,
        Some(o) => jbody::req_str(&mut errors, o, o, "ip"),
    };
    errors.finish()?;
    let ip = ip.expect("validated").trim().to_string();
    if ip.parse::<std::net::IpAddr>().is_err() {
        return Err(ApiError::new(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Invalid IP address format",
        ));
    }
    let prefix = f2b_prefix();
    let mut status_argv = prefix.clone();
    status_argv.extend([
        "sudo".to_string(),
        "fail2ban-client".to_string(),
        "status".to_string(),
    ]);
    let mut unbanned_jails = Vec::new();
    match run_cmd(status_argv).await {
        None => {
            return Err(ApiError::internal(
                "Unban failed: could not query fail2ban status",
            ));
        }
        Some(out) => {
            for jail in parse_jail_list(&String::from_utf8_lossy(&out.stdout)) {
                let mut argv = prefix.clone();
                argv.extend([
                    "sudo".to_string(),
                    "fail2ban-client".to_string(),
                    "set".to_string(),
                    jail.clone(),
                    "unbanip".to_string(),
                    ip.clone(),
                ]);
                match run_cmd(argv).await {
                    None => {
                        return Err(ApiError::internal(format!(
                            "Unban failed: could not unban {ip} from {jail}"
                        )));
                    }
                    Some(uout) => {
                        if uout.status.success() {
                            unbanned_jails.push(jail);
                        }
                    }
                }
            }
        }
    }
    let mut fw = prefix.clone();
    fw.extend([
        "sudo".to_string(),
        "firewall-cmd".to_string(),
        format!("--remove-rich-rule=rule family='ipv4' source address='{ip}' drop"),
    ]);
    let _ = run_cmd(fw).await;
    let snapshot = query_bans().await;
    if let Ok(mut guard) = BAN_SNAPSHOT.lock() {
        *guard = snapshot;
    }
    let message = if unbanned_jails.is_empty() {
        format!("IP {ip} was not found in any jail")
    } else {
        format!("IP {ip} unbanned")
    };
    Ok(Json(json!({
        "ip": ip,
        "unbanned_from": unbanned_jails,
        "message": message,
    })))
}

/// GET /api/admin/bans/{ip}/details — attack patterns from nginx + intrusion
/// logs (missing logs simply contribute nothing, like grep's nonzero exit).
async fn get_ban_details(
    State(_state): State<AppState>,
    user: CurrentUser,
    Path(ip): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, ADMIN_USERS)?;
    if ip.parse::<std::net::IpAddr>().is_err() {
        return Err(ApiError::new(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Invalid IP address format",
        ));
    }
    let mut candidates: Vec<(String, String, bool)> = vec![(
        "/var/log/nginx/access.log".to_string(),
        "nginx".to_string(),
        false,
    )];
    if let Ok(entries) = std::fs::read_dir("/var/log/nginx") {
        let mut rotated: Vec<String> = entries
            .filter_map(|e| e.ok())
            .map(|e| e.path().to_string_lossy().into_owned())
            .filter(|name| name.starts_with("/var/log/nginx/access.log-"))
            .collect();
        rotated.sort();
        // Only the 3 most recent rotated logs, to keep it fast.
        for path in rotated.iter().skip(rotated.len().saturating_sub(3)) {
            let gz = path.ends_with(".gz");
            candidates.push((path.clone(), "nginx".to_string(), gz));
        }
    }
    candidates.push((
        "/var/log/zenithgrid/intrusion.log".to_string(),
        "intrusion".to_string(),
        false,
    ));
    let mut patterns: Vec<(String, String)> = Vec::new();
    for (path, source, gz) in candidates {
        let tool = if gz { "zgrep" } else { "grep" };
        let out = run_cmd(vec![tool.to_string(), "-F".to_string(), ip.clone(), path]).await;
        let Some(out) = out else { continue };
        if !out.status.success() {
            continue;
        }
        for line in String::from_utf8_lossy(&out.stdout).split('\n').take(50) {
            let trimmed = line.trim();
            if trimmed.is_empty() {
                continue;
            }
            patterns.push((source.clone(), trimmed.chars().take(500).collect()));
        }
    }
    let mut categories: Map<String, Value> = Map::new();
    for (_, line) in &patterns {
        let lower = line.to_lowercase();
        let cat = if lower.contains(".php") || lower.contains("wp-") || lower.contains("xmlrpc") {
            "WordPress/PHP scan"
        } else if lower.contains(".env") {
            "Env file enumeration"
        } else if lower.contains("cgi-bin")
            || lower.contains("/bin/sh")
            || lower.contains("/bin/bash")
        {
            "Shell injection"
        } else if lower.contains("../") || lower.contains("%2e") {
            "Path traversal"
        } else if lower.contains("swagger")
            || lower.contains("actuator")
            || lower.contains("graphql")
        {
            "API framework scan"
        } else if lower.contains("console") || lower.contains("login") || lower.contains("admin") {
            "Admin panel probe"
        } else if lower.contains(".bak") || lower.contains(".old") || lower.contains("debug.log") {
            "Backup file scan"
        } else if line.contains("[INTRUSION]") {
            "POST body injection"
        } else {
            "Other"
        };
        let count = categories.get(cat).and_then(Value::as_i64).unwrap_or(0);
        categories.insert(cat.to_string(), json!(count + 1));
    }
    Ok(Json(json!({
        "ip": ip,
        "total_hits": patterns.len(),
        "categories": Value::Object(categories),
        "sample_requests": patterns.iter().take(20).map(|(_, l)| l).collect::<Vec<_>>(),
    })))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn groups(policies: &[Value]) -> Vec<Option<Value>> {
        policies.iter().map(|v| Some(v.clone())).collect()
    }

    #[test]
    fn session_policy_merge_matches_python() {
        // Pinned against app/services/session_policy_service.py
        // (/tmp probe 2026-09-29): min-wins take the smallest, max-wins the
        // largest, true-wins OR, unknown fields are dropped, and an override
        // masks field-by-field — even with an explicit null.
        let none: Option<Value> = None;
        assert!(resolve_session_policy(&[], &none).is_empty());
        assert_eq!(
            resolve_session_policy(&groups(&[json!({"max_simultaneous_sessions": 5})]), &none),
            Map::from_iter([("max_simultaneous_sessions".to_string(), json!(5))]),
        );
        assert_eq!(
            resolve_session_policy(
                &groups(&[
                    json!({"max_simultaneous_sessions": 5}),
                    json!({"max_simultaneous_sessions": 3})
                ]),
                &none,
            )["max_simultaneous_sessions"],
            json!(3),
        );
        assert_eq!(
            resolve_session_policy(
                &groups(&[
                    json!({"relogin_cooldown_minutes": 5}),
                    json!({"relogin_cooldown_minutes": 10})
                ]),
                &none,
            )["relogin_cooldown_minutes"],
            json!(10),
        );
        assert_eq!(
            resolve_session_policy(
                &groups(&[json!({"auto_logout": false}), json!({"auto_logout": true})]),
                &none,
            )["auto_logout"],
            json!(true),
        );
        // API-era fields are unknown to the legacy resolver: dropped.
        assert!(resolve_session_policy(&groups(&[json!({"max_sessions": 5})]), &none).is_empty());
        assert_eq!(
            resolve_session_policy(
                &groups(&[json!({"max_simultaneous_sessions": 5})]),
                &Some(json!({"max_simultaneous_sessions": 9})),
            )["max_simultaneous_sessions"],
            json!(9),
        );
        assert_eq!(
            resolve_session_policy(
                &groups(&[json!({"max_simultaneous_sessions": 5})]),
                &Some(json!({"max_simultaneous_sessions": null})),
            )["max_simultaneous_sessions"],
            Value::Null,
        );
    }

    #[test]
    fn ban_timestamp_formatting() {
        assert_eq!(iso_from_timestamp(0.0), None);
        assert_eq!(iso_from_timestamp(-1.0), None);
        // Whole seconds render without a fractional part, like isoformat().
        assert_eq!(
            iso_from_timestamp(1_700_000_000.0).as_deref(),
            Some("2023-11-14T22:13:20")
        );
    }

    #[test]
    fn jail_parsing() {
        assert!(parse_jail_list("No jails here").is_empty());
        assert_eq!(
            parse_jail_list("Status\nJail list:\tsshd, nginx-limit"),
            vec!["sshd".to_string(), "nginx-limit".to_string()],
        );
        let (c, b, f, ips) = parse_jail_status(
            "Currently banned: 2\nTotal banned: 5\nTotal failed: 9\nBanned IP list: 1.2.3.4 5.6.7.8",
        );
        assert_eq!((c, b, f), (2, 5, 9));
        assert_eq!(ips, vec!["1.2.3.4".to_string(), "5.6.7.8".to_string()]);
    }
}
