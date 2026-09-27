//! Port of the read-only GET routes in app/routers/friends_router.py.
//!
//! Write routes (request/accept/reject/remove/block/unblock) are not ported
//! yet — only list_friends, list_blocked_users, list_friend_requests, and
//! list_sent_friend_requests.

use axum::extract::State;
use axum::routing::get;
use axum::{Json, Router};
use chrono::NaiveDateTime;
use serde_json::{Value, json};

use crate::AppState;
use crate::auth::{CurrentUser, require_permission};
use crate::error::ApiResult;
use crate::pytime::opt_iso;

pub const SOCIAL_CHAT: &str = "social:chat";

pub fn router() -> Router<AppState> {
    Router::new()
        .route("/api/friends", get(list_friends))
        .route("/api/friends/blocked", get(list_blocked_users))
        .route("/api/friends/requests", get(list_friend_requests))
        .route("/api/friends/requests/sent", get(list_sent_friend_requests))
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
