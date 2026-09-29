//! Port of app/routers/friends_router.py except GET /api/friends/online.
//!
//! Deliberately NOT ported (needs live process state that does not exist in
//! Rust — named, not dropped): `GET /api/friends/online`, which intersects
//! friendships with the Python websocket manager's connected-user set and
//! enriches with game-room state. A port would return `[]` in production.

use axum::body::Bytes;
use axum::extract::{Path, State};
use axum::routing::{delete, get, post};
use axum::{Json, Router};
use chrono::NaiveDateTime;
use serde_json::{Value, json};

use crate::AppState;
use crate::auth::{CurrentUser, require_permission};
use crate::error::{ApiError, ApiResult};
use crate::jbody::{self, Errors};
use crate::params::Params;
use crate::pytime::opt_iso;

pub const SOCIAL_CHAT: &str = "social:chat";

/// Ids here target int4 columns. Out-of-range values error in Python
/// (asyncpg int4 overflow) exactly like an internal failure, so they 500
/// here too. (Saturated huge values overflow i32 as well, so negative huge
/// inputs land on the same 500 through this helper.)
fn id_i32(raw: i64) -> ApiResult<i32> {
    i32::try_from(raw).map_err(ApiError::internal)
}

pub fn router() -> Router<AppState> {
    Router::new()
        .route("/api/friends", get(list_friends))
        .route("/api/friends/blocked", get(list_blocked_users))
        .route("/api/friends/request", post(send_friend_request))
        .route("/api/friends/requests", get(list_friend_requests))
        .route("/api/friends/requests/sent", get(list_sent_friend_requests))
        .route(
            "/api/friends/requests/sent/{request_id}",
            delete(cancel_sent_friend_request),
        )
        .route(
            "/api/friends/requests/{request_id}/accept",
            post(accept_friend_request),
        )
        .route(
            "/api/friends/requests/{request_id}",
            delete(reject_friend_request),
        )
        .route("/api/friends/block", post(block_user))
        .route("/api/friends/block/{user_id}", delete(unblock_user))
        .route("/api/friends/{friend_id}", delete(remove_friend))
}

#[derive(sqlx::FromRow)]
struct FriendRow {
    id: i32,
    display_name: Option<String>,
}

/// GET /api/friends -> list_friends
async fn list_friends(State(state): State<AppState>, user: CurrentUser) -> ApiResult<Json<Value>> {
    require_permission(&user, SOCIAL_CHAT)?;
    let rows: Vec<FriendRow> = sqlx::query_as(
        "SELECT u.id, u.display_name FROM social.friendships f \
         JOIN auth.users u ON u.id = f.friend_id \
         WHERE f.user_id = $1 ORDER BY u.display_name",
    )
    .bind(user.user.id)
    .fetch_all(&state.db)
    .await?;
    Ok(Json(Value::Array(
        rows.into_iter()
            .map(|r| json!({ "id": r.id, "display_name": r.display_name }))
            .collect(),
    )))
}

#[derive(sqlx::FromRow)]
struct BlockedRow {
    user_id: i32,
    display_name: Option<String>,
}

/// GET /api/friends/blocked -> list_blocked_users
async fn list_blocked_users(
    State(state): State<AppState>,
    user: CurrentUser,
) -> ApiResult<Json<Value>> {
    require_permission(&user, SOCIAL_CHAT)?;
    let rows: Vec<BlockedRow> = sqlx::query_as(
        "SELECT u.id AS user_id, u.display_name FROM social.blocked_users b \
         JOIN auth.users u ON u.id = b.blocked_id \
         WHERE b.blocker_id = $1 ORDER BY u.display_name",
    )
    .bind(user.user.id)
    .fetch_all(&state.db)
    .await?;
    Ok(Json(Value::Array(
        rows.into_iter()
            .map(|r| json!({ "user_id": r.user_id, "display_name": r.display_name }))
            .collect(),
    )))
}

#[derive(sqlx::FromRow)]
struct IncomingRequestRow {
    id: i32,
    from_user_id: i32,
    from_display_name: Option<String>,
    created_at: Option<NaiveDateTime>,
}

/// GET /api/friends/requests -> list_friend_requests
async fn list_friend_requests(
    State(state): State<AppState>,
    user: CurrentUser,
) -> ApiResult<Json<Value>> {
    require_permission(&user, SOCIAL_CHAT)?;
    let rows: Vec<IncomingRequestRow> = sqlx::query_as(
        "SELECT r.id, r.from_user_id, u.display_name AS from_display_name, r.created_at \
         FROM social.friend_requests r JOIN auth.users u ON u.id = r.from_user_id \
         WHERE r.to_user_id = $1 ORDER BY r.created_at DESC",
    )
    .bind(user.user.id)
    .fetch_all(&state.db)
    .await?;
    Ok(Json(Value::Array(
        rows.into_iter()
            .map(|r| {
                json!({
                    "id": r.id,
                    "from_user_id": r.from_user_id,
                    "from_display_name": r.from_display_name,
                    "created_at": opt_iso(&r.created_at),
                })
            })
            .collect(),
    )))
}

#[derive(sqlx::FromRow)]
struct SentRequestRow {
    id: i32,
    to_user_id: i32,
    to_display_name: Option<String>,
    created_at: Option<NaiveDateTime>,
}

/// GET /api/friends/requests/sent -> list_sent_friend_requests
async fn list_sent_friend_requests(
    State(state): State<AppState>,
    user: CurrentUser,
) -> ApiResult<Json<Value>> {
    require_permission(&user, SOCIAL_CHAT)?;
    let rows: Vec<SentRequestRow> = sqlx::query_as(
        "SELECT r.id, r.to_user_id, u.display_name AS to_display_name, r.created_at \
         FROM social.friend_requests r JOIN auth.users u ON u.id = r.to_user_id \
         WHERE r.from_user_id = $1 ORDER BY r.created_at DESC",
    )
    .bind(user.user.id)
    .fetch_all(&state.db)
    .await?;
    Ok(Json(Value::Array(
        rows.into_iter()
            .map(|r| {
                json!({
                    "id": r.id,
                    "to_user_id": r.to_user_id,
                    "to_display_name": r.to_display_name,
                    "created_at": opt_iso(&r.created_at),
                })
            })
            .collect(),
    )))
}

/// POST /api/friends/request -> send_friend_request (by display name).
async fn send_friend_request(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, SOCIAL_CHAT)?;
    // Body validation precedes the rate-limit check (FastAPI validates the
    // body before the handler runs): a 422 beats an exhausted quota.
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let display_name = match &obj {
        None => None,
        Some(o) => {
            jbody::req_str_constrained(&mut errors, o, o, "display_name", Some(1), Some(50), None)
        }
    };
    errors.finish()?;
    let display_name = display_name.expect("validated");
    if !crate::friend_limiter::allow_friend_request(user.user.id) {
        return Err(ApiError::too_many_requests(
            "Too many friend requests. Please try again later.",
        ));
    }
    let me = user.user.id;
    // Exact case-insensitive match (no wildcards added); a value carrying
    // LIKE metacharacters can match several rows, which is a 500 in Python
    // (scalar_one_or_none raises) — mirrored here.
    let targets: Vec<(i32, Option<String>)> = sqlx::query_as(
        "SELECT id, display_name FROM auth.users \
         WHERE display_name ILIKE $1 AND is_active IS TRUE",
    )
    .bind(&display_name)
    .fetch_all(&state.db)
    .await?;
    let (target_id, target_name) = match targets.as_slice() {
        [] => return Err(ApiError::not_found("User not found")),
        [(id, name)] => (*id, name.clone()),
        _ => return Err(ApiError::internal("multiple users match display_name")),
    };
    if target_id == me {
        return Err(ApiError::bad_request(
            "Cannot send friend request to yourself",
        ));
    }
    // scalar_one_or_none: several rows raise in Python (500), so the
    // cardinality is enforced here instead of taking the first row.
    let friendship: Vec<(i32,)> =
        sqlx::query_as("SELECT id FROM social.friendships WHERE user_id = $1 AND friend_id = $2")
            .bind(me)
            .bind(target_id)
            .fetch_all(&state.db)
            .await?;
    match friendship.len() {
        0 => {}
        1 => {
            return Err(ApiError::new(
                axum::http::StatusCode::CONFLICT,
                "Already friends",
            ));
        }
        _ => return Err(ApiError::internal("duplicate friendships")),
    }
    let blocked: Vec<(i32,)> = sqlx::query_as(
        "SELECT id FROM social.blocked_users \
         WHERE (blocker_id = $1 AND blocked_id = $2) OR (blocker_id = $2 AND blocked_id = $1)",
    )
    .bind(me)
    .bind(target_id)
    .fetch_all(&state.db)
    .await?;
    match blocked.len() {
        0 => {}
        1 => return Err(ApiError::forbidden("Cannot send friend request")),
        _ => return Err(ApiError::internal("duplicate blocks")),
    }
    let pending: Vec<(i32,)> = sqlx::query_as(
        "SELECT id FROM social.friend_requests \
         WHERE (from_user_id = $1 AND to_user_id = $2) OR (from_user_id = $2 AND to_user_id = $1)",
    )
    .bind(me)
    .bind(target_id)
    .fetch_all(&state.db)
    .await?;
    match pending.len() {
        0 => {}
        1 => {
            return Err(ApiError::new(
                axum::http::StatusCode::CONFLICT,
                "Friend request already pending",
            ));
        }
        _ => return Err(ApiError::internal("duplicate friend requests")),
    }
    let row: (i32,) = sqlx::query_as(
        "INSERT INTO social.friend_requests (from_user_id, to_user_id) VALUES ($1, $2) RETURNING id",
    )
    .bind(me)
    .bind(target_id)
    .fetch_one(&state.db)
    .await?;
    Ok(Json(json!({
        "id": row.0,
        "to_user_id": target_id,
        "to_display_name": target_name,
    })))
}

/// DELETE /api/friends/requests/sent/{request_id} -> cancel_sent_friend_request.
async fn cancel_sent_friend_request(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, SOCIAL_CHAT)?;
    let mut p = Params::new(None);
    let request_id = p.path_int("request_id", &raw_id);
    p.finish()?;
    let request_id = id_i32(request_id.expect("validated"))?;
    let row: Option<(i32,)> =
        sqlx::query_as("SELECT id FROM social.friend_requests WHERE id = $1 AND from_user_id = $2")
            .bind(request_id)
            .bind(user.user.id)
            .fetch_optional(&state.db)
            .await?;
    if row.is_none() {
        return Err(ApiError::not_found("Sent request not found"));
    }
    sqlx::query("DELETE FROM social.friend_requests WHERE id = $1")
        .bind(request_id)
        .execute(&state.db)
        .await?;
    Ok(Json(json!({ "status": "cancelled" })))
}

#[derive(sqlx::FromRow)]
struct FriendRequestRow {
    id: i32,
    from_user_id: i32,
}

/// POST /api/friends/requests/{request_id}/accept -> accept_friend_request.
async fn accept_friend_request(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, SOCIAL_CHAT)?;
    let mut p = Params::new(None);
    let request_id = p.path_int("request_id", &raw_id);
    p.finish()?;
    let request_id = id_i32(request_id.expect("validated"))?;
    let req: Option<FriendRequestRow> = sqlx::query_as(
        "SELECT id, from_user_id FROM social.friend_requests WHERE id = $1 AND to_user_id = $2",
    )
    .bind(request_id)
    .bind(user.user.id)
    .fetch_optional(&state.db)
    .await?;
    let Some(req) = req else {
        return Err(ApiError::not_found("Friend request not found"));
    };
    // Bidirectional friendship, then the request is gone. The websocket
    // accept notification is best-effort in Python (caught); no-op here.
    sqlx::query("INSERT INTO social.friendships (user_id, friend_id) VALUES ($1, $2), ($2, $1)")
        .bind(user.user.id)
        .bind(req.from_user_id)
        .execute(&state.db)
        .await?;
    sqlx::query("DELETE FROM social.friend_requests WHERE id = $1")
        .bind(req.id)
        .execute(&state.db)
        .await?;
    Ok(Json(
        json!({ "friend_id": req.from_user_id, "status": "accepted" }),
    ))
}

/// DELETE /api/friends/requests/{request_id} -> reject_friend_request.
async fn reject_friend_request(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, SOCIAL_CHAT)?;
    let mut p = Params::new(None);
    let request_id = p.path_int("request_id", &raw_id);
    p.finish()?;
    let request_id = id_i32(request_id.expect("validated"))?;
    let row: Option<(i32,)> =
        sqlx::query_as("SELECT id FROM social.friend_requests WHERE id = $1 AND to_user_id = $2")
            .bind(request_id)
            .bind(user.user.id)
            .fetch_optional(&state.db)
            .await?;
    if row.is_none() {
        return Err(ApiError::not_found("Friend request not found"));
    }
    sqlx::query("DELETE FROM social.friend_requests WHERE id = $1")
        .bind(request_id)
        .execute(&state.db)
        .await?;
    Ok(Json(json!({ "status": "rejected" })))
}

/// DELETE /api/friends/{friend_id} -> remove_friend (both directions,
/// always 200 — removing a non-friend is a silent no-op, like Python).
async fn remove_friend(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, SOCIAL_CHAT)?;
    let mut p = Params::new(None);
    let friend_id = p.path_int("friend_id", &raw_id);
    p.finish()?;
    let friend_id = id_i32(friend_id.expect("validated"))?;
    sqlx::query(
        "DELETE FROM social.friendships \
         WHERE (user_id = $1 AND friend_id = $2) OR (user_id = $2 AND friend_id = $1)",
    )
    .bind(user.user.id)
    .bind(friend_id)
    .execute(&state.db)
    .await?;
    Ok(Json(json!({ "status": "removed" })))
}

/// POST /api/friends/block -> block_user (also drops friendships and
/// pending requests in both directions).
async fn block_user(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, SOCIAL_CHAT)?;
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let target = match &obj {
        None => None,
        Some(o) => jbody::req_int(&mut errors, o, o, "user_id", None, None),
    };
    errors.finish()?;
    let target = id_i32(target.expect("validated"))?;
    let me = user.user.id;
    if target == me {
        return Err(ApiError::bad_request("Cannot block yourself"));
    }
    let exists: Option<(i32,)> = sqlx::query_as("SELECT id FROM auth.users WHERE id = $1")
        .bind(target)
        .fetch_optional(&state.db)
        .await?;
    if exists.is_none() {
        return Err(ApiError::not_found("User not found"));
    }
    let already: Option<(i32,)> = sqlx::query_as(
        "SELECT id FROM social.blocked_users WHERE blocker_id = $1 AND blocked_id = $2",
    )
    .bind(me)
    .bind(target)
    .fetch_optional(&state.db)
    .await?;
    if already.is_some() {
        return Err(ApiError::new(
            axum::http::StatusCode::CONFLICT,
            "User already blocked",
        ));
    }
    sqlx::query(
        "DELETE FROM social.friendships \
         WHERE (user_id = $1 AND friend_id = $2) OR (user_id = $2 AND friend_id = $1)",
    )
    .bind(me)
    .bind(target)
    .execute(&state.db)
    .await?;
    sqlx::query(
        "DELETE FROM social.friend_requests \
         WHERE (from_user_id = $1 AND to_user_id = $2) OR (from_user_id = $2 AND to_user_id = $1)",
    )
    .bind(me)
    .bind(target)
    .execute(&state.db)
    .await?;
    sqlx::query("INSERT INTO social.blocked_users (blocker_id, blocked_id) VALUES ($1, $2)")
        .bind(me)
        .bind(target)
        .execute(&state.db)
        .await?;
    Ok(Json(json!({ "status": "blocked" })))
}

/// DELETE /api/friends/block/{user_id} -> unblock_user.
async fn unblock_user(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, SOCIAL_CHAT)?;
    let mut p = Params::new(None);
    let target = p.path_int("user_id", &raw_id);
    p.finish()?;
    let target = id_i32(target.expect("validated"))?;
    let row: Option<(i32,)> = sqlx::query_as(
        "SELECT id FROM social.blocked_users WHERE blocker_id = $1 AND blocked_id = $2",
    )
    .bind(user.user.id)
    .bind(target)
    .fetch_optional(&state.db)
    .await?;
    if row.is_none() {
        return Err(ApiError::not_found("Block not found"));
    }
    sqlx::query("DELETE FROM social.blocked_users WHERE blocker_id = $1 AND blocked_id = $2")
        .bind(user.user.id)
        .bind(target)
        .execute(&state.db)
        .await?;
    Ok(Json(json!({ "status": "unblocked" })))
}
