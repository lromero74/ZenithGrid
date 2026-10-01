//! Port of app/routers/chat_router.py (+ services/chat/chat_service.py and
//! chat_message_service.py).
//!
//! Every branch mirrors the Python service, including the exact status codes
//! for membership failures (400 vs 403 differs per endpoint) and the message
//! dict shapes (edit responses carry no `is_admin`; search adds
//! `channel_name`/`channel_type`).

use axum::body::Bytes;
use axum::extract::{Path, RawQuery, State};
use axum::routing::{delete, get, patch, post};
use axum::{Json, Router};
use chrono::NaiveDateTime;
use serde_json::{Map, Value, json};
use std::sync::LazyLock;

use crate::AppState;
use crate::auth::{CurrentUser, require_permission};
use crate::error::{ApiError, ApiResult};
use crate::jbody::{self, Errors, narrow_i32};
use crate::params::Params;
use crate::pytime::{opt_iso, utcnow};

pub const SOCIAL_CHAT: &str = "social:chat";

static CHANNEL_TYPE_RE: LazyLock<regex::Regex> =
    LazyLock::new(|| regex::Regex::new(r"^(dm|group|channel|admin_dm)$").expect("channel type"));
static ROLE_RE: LazyLock<regex::Regex> =
    LazyLock::new(|| regex::Regex::new(r"^(admin|member)$").expect("role"));

/// The 16 emojis the frontend allows (must match EMOJI_LIST in
/// MessageBubble.tsx and ALLOWED_EMOJIS in chat_service.py).
const ALLOWED_EMOJIS: [&str; 16] = [
    "👍", "👎", "❤️", "😂", "😮", "😢", "😡", "🎉", "🔥", "👀", "💯", "🙏", "👏", "🤔", "😍", "🎮",
];

pub fn router() -> Router<AppState> {
    Router::new()
        .route("/api/chat/unread", get(unread_counts))
        .route(
            "/api/chat/channels",
            get(list_channels).post(create_channel),
        )
        .route(
            "/api/chat/channels/{channel_id}",
            patch(rename_channel).delete(delete_channel),
        )
        .route(
            "/api/chat/channels/{channel_id}/roles",
            patch(update_member_role),
        )
        .route(
            "/api/chat/channels/{channel_id}/messages",
            get(get_messages).post(send_message),
        )
        .route(
            "/api/chat/messages/{message_id}",
            patch(edit_message).delete(delete_message),
        )
        .route(
            "/api/chat/messages/{message_id}/reactions",
            post(toggle_reaction),
        )
        .route("/api/chat/messages/{message_id}/pin", post(toggle_pin))
        .route(
            "/api/chat/channels/{channel_id}/pinned",
            get(get_pinned_messages),
        )
        .route("/api/chat/channels/{channel_id}/read", post(mark_read))
        .route(
            "/api/chat/channels/{channel_id}/members",
            get(get_members).post(add_member),
        )
        .route(
            "/api/chat/channels/{channel_id}/members/{user_id}",
            delete(remove_member),
        )
        .route("/api/chat/search", get(search_messages))
        .route("/api/chat/giphy/search", get(giphy_search))
        .route("/api/chat/giphy/trending", get(giphy_trending))
}

/// GET /api/chat/unread -> {"counts": {channel_id: n}} (channels with n > 0).
async fn unread_counts(State(state): State<AppState>, user: CurrentUser) -> ApiResult<Json<Value>> {
    require_permission(&user, SOCIAL_CHAT)?;
    let rows: Vec<(i32, i64)> = sqlx::query_as(
        "SELECT m.channel_id, count(msg.id) FROM social.chat_channel_members m \
         LEFT JOIN social.chat_messages msg ON msg.channel_id = m.channel_id \
           AND msg.deleted_at IS NULL \
           AND (m.last_read_at IS NULL OR msg.created_at > m.last_read_at) \
         WHERE m.user_id = $1 GROUP BY m.channel_id",
    )
    .bind(user.user.id)
    .fetch_all(&state.db)
    .await?;
    let counts: Map<String, Value> = rows
        .into_iter()
        .filter(|(_, n)| *n > 0)
        .map(|(ch, n)| (ch.to_string(), json!(n)))
        .collect();
    Ok(Json(json!({ "counts": counts })))
}

// ----- Shared helpers -----

/// The caller's membership role, or None when not a member.
async fn member_role(state: &AppState, channel_id: i32, user_id: i32) -> ApiResult<Option<String>> {
    let row: Option<(String,)> = sqlx::query_as(
        "SELECT role FROM social.chat_channel_members WHERE channel_id = $1 AND user_id = $2",
    )
    .bind(channel_id)
    .bind(user_id)
    .fetch_optional(&state.db)
    .await?;
    Ok(row.map(|(r,)| r))
}

#[derive(sqlx::FromRow)]
struct ChannelRow {
    id: i32,
    #[sqlx(rename = "type")]
    kind: String,
    name: Option<String>,
}

async fn channel_row(state: &AppState, channel_id: i32) -> ApiResult<Option<ChannelRow>> {
    Ok(sqlx::query_as::<_, ChannelRow>(
        "SELECT id, type, name FROM social.chat_channels WHERE id = $1",
    )
    .bind(channel_id)
    .fetch_optional(&state.db)
    .await?)
}

async fn display_name(state: &AppState, user_id: i32) -> ApiResult<Option<String>> {
    let row: Option<(Option<String>,)> =
        sqlx::query_as("SELECT display_name FROM auth.users WHERE id = $1")
            .bind(user_id)
            .fetch_optional(&state.db)
            .await?;
    Ok(row.and_then(|(n,)| n))
}

// ----- Channel list -----

#[derive(sqlx::FromRow)]
struct MembershipRow {
    channel_id: i32,
    role: Option<String>,
}

#[derive(sqlx::FromRow)]
struct DmPartnerRow {
    channel_id: i32,
    display_name: Option<String>,
    admin_display_name: Option<String>,
    is_superuser: Option<bool>,
}

#[derive(sqlx::FromRow)]
struct LastMessageRow {
    id: i32,
    channel_id: i32,
    sender_id: i32,
    sender_name: Option<String>,
    content: Option<String>,
    created_at: Option<NaiveDateTime>,
}

/// GET /api/chat/channels -> get_user_channels
async fn list_channels(State(state): State<AppState>, user: CurrentUser) -> ApiResult<Json<Value>> {
    require_permission(&user, SOCIAL_CHAT)?;
    let me = user.user.id;
    let memberships: Vec<MembershipRow> = sqlx::query_as(
        "SELECT m.channel_id, m.role FROM social.chat_channel_members m \
         JOIN social.chat_channels c ON c.id = m.channel_id \
         WHERE m.user_id = $1 ORDER BY c.updated_at DESC",
    )
    .bind(me)
    .fetch_all(&state.db)
    .await?;
    if memberships.is_empty() {
        return Ok(Json(Value::Array(Vec::new())));
    }
    let channel_ids: Vec<i32> = memberships.iter().map(|m| m.channel_id).collect();

    let channels: Vec<ChannelRow> =
        sqlx::query_as("SELECT id, type, name FROM social.chat_channels WHERE id = ANY($1)")
            .bind(&channel_ids)
            .fetch_all(&state.db)
            .await?;
    let by_id: std::collections::HashMap<i32, &ChannelRow> =
        channels.iter().map(|c| (c.id, c)).collect();

    let member_counts: Vec<(i32, i64)> = sqlx::query_as(
        "SELECT channel_id, count(id) FROM social.chat_channel_members \
         WHERE channel_id = ANY($1) GROUP BY channel_id",
    )
    .bind(&channel_ids)
    .fetch_all(&state.db)
    .await?;
    let member_counts: std::collections::HashMap<i32, i64> = member_counts.into_iter().collect();

    let dm_ids: Vec<i32> = memberships
        .iter()
        .filter(|m| {
            matches!(
                by_id.get(&m.channel_id).map(|c| c.kind.as_str()),
                Some("dm") | Some("admin_dm")
            )
        })
        .map(|m| m.channel_id)
        .collect();
    let mut dm_names: std::collections::HashMap<i32, Option<String>> =
        std::collections::HashMap::new();
    if !dm_ids.is_empty() {
        let partners: Vec<DmPartnerRow> = sqlx::query_as(
            "SELECT m.channel_id, u.display_name, u.admin_display_name, u.is_superuser \
             FROM social.chat_channel_members m JOIN auth.users u ON u.id = m.user_id \
             WHERE m.channel_id = ANY($1) AND m.user_id != $2",
        )
        .bind(&dm_ids)
        .bind(me)
        .fetch_all(&state.db)
        .await?;
        for p in partners {
            let name = match by_id.get(&p.channel_id).map(|c| c.kind.as_str()) {
                Some("admin_dm") if p.is_superuser.unwrap_or(false) => Some(format!(
                    "Admin: {}",
                    p.admin_display_name
                        .or(p.display_name)
                        .unwrap_or_else(|| "Admin".to_string())
                )),
                _ => p.display_name,
            };
            dm_names.insert(p.channel_id, name);
        }
    }

    let latest: Vec<(i32, i32)> = sqlx::query_as(
        "SELECT channel_id, max(id) FROM social.chat_messages \
         WHERE channel_id = ANY($1) AND deleted_at IS NULL GROUP BY channel_id",
    )
    .bind(&channel_ids)
    .fetch_all(&state.db)
    .await?;
    let mut last_messages: std::collections::HashMap<i32, Value> = std::collections::HashMap::new();
    if !latest.is_empty() {
        let msg_ids: Vec<i32> = latest.iter().map(|(_, id)| *id).collect();
        let rows: Vec<LastMessageRow> = sqlx::query_as(
            "SELECT m.id, m.channel_id, m.sender_id, u.display_name AS sender_name, \
             m.content, m.created_at FROM social.chat_messages m \
             JOIN auth.users u ON u.id = m.sender_id WHERE m.id = ANY($1)",
        )
        .bind(&msg_ids)
        .fetch_all(&state.db)
        .await?;
        for r in rows {
            last_messages.insert(
                r.channel_id,
                json!({
                    "id": r.id,
                    "sender_id": r.sender_id,
                    "sender_name": r.sender_name,
                    "content": r.content.map(|c| c.chars().take(100).collect::<String>()).unwrap_or_default(),
                    "created_at": opt_iso(&r.created_at),
                }),
            );
        }
    }

    let unread: Vec<(i32, i64)> = sqlx::query_as(
        "SELECT m.channel_id, count(msg.id) FROM social.chat_channel_members m \
         LEFT JOIN social.chat_messages msg ON msg.channel_id = m.channel_id \
           AND msg.deleted_at IS NULL \
           AND (m.last_read_at IS NULL OR msg.created_at > m.last_read_at) \
         WHERE m.user_id = $1 AND m.channel_id = ANY($2) GROUP BY m.channel_id",
    )
    .bind(me)
    .bind(&channel_ids)
    .fetch_all(&state.db)
    .await?;
    let unread: std::collections::HashMap<i32, i64> = unread.into_iter().collect();

    let updated: Vec<(i32, Option<NaiveDateTime>)> =
        sqlx::query_as("SELECT id, updated_at FROM social.chat_channels WHERE id = ANY($1)")
            .bind(&channel_ids)
            .fetch_all(&state.db)
            .await?;
    let updated: std::collections::HashMap<i32, Option<NaiveDateTime>> =
        updated.into_iter().collect();

    let mut out = Vec::with_capacity(memberships.len());
    for m in &memberships {
        let Some(ch) = by_id.get(&m.channel_id) else {
            continue;
        };
        let name = if ch.kind == "dm" || ch.kind == "admin_dm" {
            dm_names
                .get(&ch.id)
                .cloned()
                .flatten()
                .map(Value::String)
                .unwrap_or(Value::Null)
        } else {
            ch.name.clone().map(Value::String).unwrap_or(Value::Null)
        };
        out.push(json!({
            "id": ch.id,
            "type": ch.kind,
            "name": name,
            "member_count": member_counts.get(&ch.id).copied().unwrap_or(0),
            "unread_count": unread.get(&ch.id).copied().unwrap_or(0),
            "last_message": last_messages.get(&ch.id).cloned().unwrap_or(Value::Null),
            "my_role": m.role,
            "updated_at": opt_iso(&updated.get(&ch.id).copied().flatten()),
        }));
    }
    Ok(Json(Value::Array(out)))
}

// ----- Channel creation -----

async fn friendship_exists(state: &AppState, user_id: i32, friend_id: i32) -> ApiResult<bool> {
    let row: Option<(i32,)> =
        sqlx::query_as("SELECT id FROM social.friendships WHERE user_id = $1 AND friend_id = $2")
            .bind(user_id)
            .bind(friend_id)
            .fetch_optional(&state.db)
            .await?;
    Ok(row.is_some())
}

async fn blocked_by(state: &AppState, blocker_id: i32, blocked_id: i32) -> ApiResult<bool> {
    let row: Option<(i32,)> = sqlx::query_as(
        "SELECT id FROM social.blocked_users WHERE blocker_id = $1 AND blocked_id = $2",
    )
    .bind(blocker_id)
    .bind(blocked_id)
    .fetch_optional(&state.db)
    .await?;
    Ok(row.is_some())
}

async fn existing_dm(
    state: &AppState,
    kind: &str,
    user_id: i32,
    other_id: i32,
) -> ApiResult<Option<ChannelRow>> {
    Ok(sqlx::query_as::<_, ChannelRow>(
        "SELECT c.id, c.type, c.name FROM social.chat_channels c \
         JOIN social.chat_channel_members m1 ON m1.channel_id = c.id \
         JOIN social.chat_channel_members m2 ON m2.channel_id = c.id \
         WHERE c.type = $1 AND m1.user_id = $2 AND m2.user_id = $3",
    )
    .bind(kind)
    .bind(user_id)
    .bind(other_id)
    .fetch_optional(&state.db)
    .await?)
}

async fn insert_channel(
    state: &AppState,
    kind: &str,
    name: Option<&str>,
    created_by: i32,
    members: &[(i32, &str)],
) -> ApiResult<ChannelRow> {
    // SQLAlchemy calls the utcnow() default separately per column.
    let created = utcnow();
    let updated = utcnow();
    let row: ChannelRow = sqlx::query_as(
        "INSERT INTO social.chat_channels (type, name, created_by, created_at, updated_at) \
         VALUES ($1, $2, $3, $4, $5) RETURNING id, type, name",
    )
    .bind(kind)
    .bind(name)
    .bind(created_by)
    .bind(created)
    .bind(updated)
    .fetch_one(&state.db)
    .await?;
    for (user_id, role) in members {
        sqlx::query(
            "INSERT INTO social.chat_channel_members (channel_id, user_id, role, joined_at) \
             VALUES ($1, $2, $3, $4)",
        )
        .bind(row.id)
        .bind(*user_id)
        .bind(*role)
        .bind(utcnow())
        .execute(&state.db)
        .await?;
    }
    Ok(row)
}

/// POST /api/chat/channels -> create_channel
async fn create_channel(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, SOCIAL_CHAT)?;
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let (kind, raw_name, member_ids, friend_id) = match &obj {
        None => (None, None, None, None),
        Some(o) => (
            jbody::req_str_constrained(
                &mut errors,
                o,
                o,
                "type",
                None,
                None,
                Some((r"^(dm|group|channel|admin_dm)$", &CHANNEL_TYPE_RE)),
            ),
            // Optional here: group/channel branches enforce presence (400), like Python.
            jbody::opt_str_max(&mut errors, o, "name", Some(100)),
            jbody::opt_int_list(&mut errors, o, "member_ids"),
            jbody::opt_int_present(&mut errors, o, "friend_id", None, None),
        ),
    };
    errors.finish()?;
    let (kind, raw_name, member_ids, friend_id) = (
        kind,
        raw_name.expect("validated"),
        member_ids.expect("validated"),
        friend_id.expect("validated"),
    );
    let me = user.user.id;

    match kind.as_deref() {
        Some("dm") => {
            let Some(fid) = friend_id else {
                return Err(ApiError::bad_request("friend_id required for DM"));
            };
            let fid = narrow_i32(fid);
            if !friendship_exists(&state, me, fid).await? {
                return Err(ApiError::bad_request(
                    "You can only message accepted friends",
                ));
            }
            if blocked_by(&state, fid, me).await? {
                return Err(ApiError::bad_request("Cannot message this user"));
            }
            if let Some(ch) = existing_dm(&state, "dm", me, fid).await? {
                return Ok(Json(json!({"id": ch.id, "type": ch.kind, "name": ch.name})));
            }
            let ch =
                insert_channel(&state, "dm", None, me, &[(me, "owner"), (fid, "owner")]).await?;
            Ok(Json(json!({"id": ch.id, "type": ch.kind, "name": ch.name})))
        }
        Some("admin_dm") => {
            let Some(fid) = friend_id else {
                return Err(ApiError::bad_request(
                    "friend_id (target user) required for admin DM",
                ));
            };
            let fid = narrow_i32(fid);
            if !user.is_superuser() && !user.has_permission("admin:users") {
                return Err(ApiError::forbidden("Admin permission required"));
            }
            if let Some(ch) = existing_dm(&state, "admin_dm", me, fid).await? {
                return Ok(Json(json!({"id": ch.id, "type": ch.kind, "name": ch.name})));
            }
            let ch = insert_channel(
                &state,
                "admin_dm",
                None,
                me,
                &[(me, "owner"), (fid, "member")],
            )
            .await?;
            Ok(Json(json!({"id": ch.id, "type": ch.kind, "name": ch.name})))
        }
        Some("group") => {
            let Some(group_name) = raw_name else {
                return Err(ApiError::bad_request("name required for group"));
            };
            if group_name.trim().is_empty() {
                return Err(ApiError::bad_request("Group name is required"));
            }
            let mut members: Vec<(i32, &str)> = vec![(me, "owner")];
            for mid in member_ids {
                let mid = narrow_i32(mid);
                if mid == me {
                    continue;
                }
                if !friendship_exists(&state, me, mid).await? {
                    return Err(ApiError::bad_request(format!(
                        "User {mid} is not your friend"
                    )));
                }
                members.push((mid, "member"));
            }
            let trimmed = group_name.trim().to_string();
            let ch = insert_channel(&state, "group", Some(&trimmed), me, &members).await?;
            Ok(Json(json!({"id": ch.id, "type": ch.kind, "name": ch.name})))
        }
        _ => {
            let Some(channel_name) = raw_name else {
                return Err(ApiError::bad_request("name required for channel"));
            };
            if channel_name.trim().is_empty() {
                return Err(ApiError::bad_request("Channel name is required"));
            }
            let trimmed = channel_name.trim().to_string();
            let ch =
                insert_channel(&state, "channel", Some(&trimmed), me, &[(me, "owner")]).await?;
            Ok(Json(json!({"id": ch.id, "type": ch.kind, "name": ch.name})))
        }
    }
}

// ----- Channel rename / delete / roles -----

/// PATCH /api/chat/channels/{channel_id} -> rename_channel
async fn rename_channel(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, SOCIAL_CHAT)?;
    let mut p = Params::new(None);
    let channel_id = p.path_int("channel_id", &raw_id);
    p.finish()?;
    let channel_id = narrow_i32(channel_id.expect("validated"));
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let name = match &obj {
        None => None,
        Some(o) => jbody::req_str_constrained(&mut errors, o, o, "name", Some(1), Some(100), None),
    };
    errors.finish()?;
    let name = name.expect("validated");
    let me = user.user.id;

    let ch = channel_row(&state, channel_id).await?;
    let Some(ch) = ch else {
        return Err(ApiError::bad_request("Channel not found"));
    };
    if ch.kind == "dm" {
        return Err(ApiError::bad_request("Cannot rename a DM"));
    }
    match member_role(&state, channel_id, me).await? {
        Some(role) if role == "owner" || role == "admin" => {}
        Some(_) => return Err(ApiError::bad_request("Only admins and owners can rename")),
        None => {
            return Err(ApiError::bad_request(
                "You are not a member of this channel",
            ));
        }
    }
    let trimmed = name.trim();
    if trimmed.is_empty() {
        return Err(ApiError::bad_request("Name cannot be empty"));
    }
    sqlx::query("UPDATE social.chat_channels SET name = $1, updated_at = $2 WHERE id = $3")
        .bind(trimmed)
        .bind(utcnow())
        .bind(channel_id)
        .execute(&state.db)
        .await?;
    Ok(Json(json!({"status": "renamed"})))
}

/// DELETE /api/chat/channels/{channel_id} -> delete_channel
async fn delete_channel(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, SOCIAL_CHAT)?;
    let mut p = Params::new(None);
    let channel_id = p.path_int("channel_id", &raw_id);
    p.finish()?;
    let channel_id = narrow_i32(channel_id.expect("validated"));
    let me = user.user.id;

    let ch = channel_row(&state, channel_id).await?;
    let Some(ch) = ch else {
        return Err(ApiError::bad_request("Channel not found"));
    };
    if ch.kind == "dm" {
        return Err(ApiError::bad_request("Cannot delete a DM"));
    }
    match member_role(&state, channel_id, me).await? {
        Some(role) if role == "owner" => {}
        Some(_) => return Err(ApiError::bad_request("Only the owner can delete a group")),
        None => {
            return Err(ApiError::bad_request(
                "You are not a member of this channel",
            ));
        }
    }
    sqlx::query("DELETE FROM social.chat_channels WHERE id = $1")
        .bind(channel_id)
        .execute(&state.db)
        .await?;
    Ok(Json(json!({"status": "deleted"})))
}

/// PATCH /api/chat/channels/{channel_id}/roles -> update_member_role
async fn update_member_role(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, SOCIAL_CHAT)?;
    let mut p = Params::new(None);
    let channel_id = p.path_int("channel_id", &raw_id);
    p.finish()?;
    let channel_id = narrow_i32(channel_id.expect("validated"));
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let (target, role) = match &obj {
        None => (None, None),
        Some(o) => (
            jbody::req_int(&mut errors, o, o, "user_id", None, None),
            jbody::req_str_constrained(
                &mut errors,
                o,
                o,
                "role",
                None,
                None,
                Some((r"^(admin|member)$", &ROLE_RE)),
            ),
        ),
    };
    errors.finish()?;
    let (target, role) = (target.expect("validated"), role.expect("validated"));
    let target = narrow_i32(target);
    let me = user.user.id;

    if role != "admin" && role != "member" {
        return Err(ApiError::bad_request("Role must be 'admin' or 'member'"));
    }
    let ch = channel_row(&state, channel_id).await?;
    let Some(ch) = ch else {
        return Err(ApiError::bad_request("Channel not found"));
    };
    if ch.kind == "dm" {
        return Err(ApiError::bad_request("Cannot change roles in a DM"));
    }
    match member_role(&state, channel_id, me).await? {
        Some(r) if r == "owner" => {}
        Some(_) => {
            return Err(ApiError::bad_request(
                "Only the owner can change member roles",
            ));
        }
        None => {
            return Err(ApiError::bad_request(
                "You are not a member of this channel",
            ));
        }
    }
    if target == me {
        return Err(ApiError::bad_request("Cannot change your own role"));
    }
    let target_role: Option<(String,)> = sqlx::query_as(
        "SELECT role FROM social.chat_channel_members WHERE channel_id = $1 AND user_id = $2",
    )
    .bind(channel_id)
    .bind(target)
    .fetch_optional(&state.db)
    .await?;
    if target_role.is_none() {
        return Err(ApiError::bad_request(
            "User is not a member of this channel",
        ));
    }
    sqlx::query(
        "UPDATE social.chat_channel_members SET role = $1 WHERE channel_id = $2 AND user_id = $3",
    )
    .bind(&role)
    .bind(channel_id)
    .bind(target)
    .execute(&state.db)
    .await?;
    Ok(Json(json!({
        "user_id": target,
        "display_name": display_name(&state, target).await?.unwrap_or_else(|| format!("User {target}")),
        "role": role,
    })))
}

// ----- Read tracking / membership -----

/// POST /api/chat/channels/{channel_id}/read -> mark_read
async fn mark_read(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, SOCIAL_CHAT)?;
    let mut p = Params::new(None);
    let channel_id = p.path_int("channel_id", &raw_id);
    p.finish()?;
    let channel_id = narrow_i32(channel_id.expect("validated"));
    let me = user.user.id;
    if member_role(&state, channel_id, me).await?.is_none() {
        return Err(ApiError::bad_request(
            "You are not a member of this channel",
        ));
    }
    sqlx::query("UPDATE social.chat_channel_members SET last_read_at = $1 WHERE channel_id = $2 AND user_id = $3")
        .bind(utcnow())
        .bind(channel_id)
        .bind(me)
        .execute(&state.db)
        .await?;
    Ok(Json(json!({"status": "read"})))
}

#[derive(sqlx::FromRow)]
struct MemberRow {
    user_id: i32,
    display_name: Option<String>,
    role: Option<String>,
    joined_at: Option<NaiveDateTime>,
    is_superuser: Option<bool>,
}

/// GET /api/chat/channels/{channel_id}/members -> get_members
async fn get_members(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, SOCIAL_CHAT)?;
    let mut p = Params::new(None);
    let channel_id = p.path_int("channel_id", &raw_id);
    p.finish()?;
    let channel_id = narrow_i32(channel_id.expect("validated"));
    let me = user.user.id;
    if member_role(&state, channel_id, me).await?.is_none() {
        return Err(ApiError::forbidden("You are not a member of this channel"));
    }
    let rows: Vec<MemberRow> = sqlx::query_as(
        "SELECT m.user_id, u.display_name, m.role, m.joined_at, u.is_superuser \
         FROM social.chat_channel_members m JOIN auth.users u ON u.id = m.user_id \
         WHERE m.channel_id = $1 ORDER BY u.display_name",
    )
    .bind(channel_id)
    .fetch_all(&state.db)
    .await?;
    Ok(Json(Value::Array(
        rows.into_iter()
            .map(|r| {
                json!({
                    "user_id": r.user_id,
                    "display_name": r.display_name,
                    "role": r.role,
                    "joined_at": opt_iso(&r.joined_at),
                    "is_admin": r.is_superuser.unwrap_or(false),
                })
            })
            .collect(),
    )))
}

/// POST /api/chat/channels/{channel_id}/members -> add_member
async fn add_member(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, SOCIAL_CHAT)?;
    let mut p = Params::new(None);
    let channel_id = p.path_int("channel_id", &raw_id);
    p.finish()?;
    let channel_id = narrow_i32(channel_id.expect("validated"));
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let target = match &obj {
        None => None,
        Some(o) => jbody::req_int(&mut errors, o, o, "user_id", None, None),
    };
    errors.finish()?;
    let target = narrow_i32(target.expect("validated"));
    let me = user.user.id;

    let ch = channel_row(&state, channel_id).await?;
    let Some(ch) = ch else {
        return Err(ApiError::bad_request("Channel not found"));
    };
    if ch.kind == "dm" {
        return Err(ApiError::bad_request("Cannot add members to a DM"));
    }
    match member_role(&state, channel_id, me).await? {
        Some(role) if role == "owner" || role == "admin" => {}
        Some(_) => {
            return Err(ApiError::bad_request(
                "Only admins and owners can add members",
            ));
        }
        None => {
            return Err(ApiError::bad_request(
                "You are not a member of this channel",
            ));
        }
    }
    if !friendship_exists(&state, me, target).await? {
        return Err(ApiError::bad_request(
            "You can only add friends to the chat",
        ));
    }
    if member_role(&state, channel_id, target).await?.is_some() {
        return Err(ApiError::bad_request("User is already a member"));
    }
    sqlx::query(
        "INSERT INTO social.chat_channel_members (channel_id, user_id, role, joined_at) \
         VALUES ($1, $2, 'member', $3)",
    )
    .bind(channel_id)
    .bind(target)
    .bind(utcnow())
    .execute(&state.db)
    .await?;
    Ok(Json(json!({
        "user_id": target,
        "display_name": display_name(&state, target).await?.unwrap_or_else(|| format!("User {target}")),
    })))
}

/// DELETE /api/chat/channels/{channel_id}/members/{user_id} -> remove_member
async fn remove_member(
    State(state): State<AppState>,
    user: CurrentUser,
    Path((raw_channel, raw_user)): Path<(String, String)>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, SOCIAL_CHAT)?;
    let mut p = Params::new(None);
    let channel_id = p.path_int("channel_id", &raw_channel);
    let target_id = p.path_int("user_id", &raw_user);
    p.finish()?;
    let channel_id = narrow_i32(channel_id.expect("validated"));
    let target = narrow_i32(target_id.expect("validated"));
    let me = user.user.id;

    let ch = channel_row(&state, channel_id).await?;
    let Some(ch) = ch else {
        return Err(ApiError::bad_request("Channel not found"));
    };
    if ch.kind == "dm" {
        return Err(ApiError::bad_request("Cannot remove members from a DM"));
    }
    if me != target {
        match member_role(&state, channel_id, me).await? {
            Some(role) if role == "owner" || role == "admin" => {}
            Some(_) => {
                return Err(ApiError::bad_request(
                    "Only admins and owners can remove members",
                ));
            }
            None => {
                return Err(ApiError::bad_request(
                    "You are not a member of this channel",
                ));
            }
        }
    }
    sqlx::query("DELETE FROM social.chat_channel_members WHERE channel_id = $1 AND user_id = $2")
        .bind(channel_id)
        .bind(target)
        .execute(&state.db)
        .await?;
    Ok(Json(json!({"status": "removed"})))
}

// ----- Messages -----

#[derive(sqlx::FromRow, Clone)]
struct MessageRow {
    id: i32,
    channel_id: i32,
    sender_id: i32,
    sender_name: Option<String>,
    sender_is_superuser: Option<bool>,
    content: Option<String>,
    media_url: Option<String>,
    reply_to_id: Option<i32>,
    is_pinned: Option<bool>,
    edited_at: Option<NaiveDateTime>,
    deleted_at: Option<NaiveDateTime>,
    created_at: Option<NaiveDateTime>,
}

#[derive(sqlx::FromRow)]
struct ReactionRow {
    message_id: i32,
    user_id: i32,
    emoji: String,
}

async fn reactions_for(
    state: &AppState,
    message_ids: &[i32],
) -> ApiResult<std::collections::HashMap<i32, Vec<Value>>> {
    let mut out: std::collections::HashMap<i32, Vec<Value>> = std::collections::HashMap::new();
    if message_ids.is_empty() {
        return Ok(out);
    }
    let rows: Vec<ReactionRow> = sqlx::query_as(
        "SELECT message_id, user_id, emoji FROM social.chat_message_reactions WHERE message_id = ANY($1)",
    )
    .bind(message_ids)
    .fetch_all(&state.db)
    .await?;
    // Group by message then emoji, preserving row order like Python's dict build.
    let mut order: std::collections::HashMap<i32, Vec<String>> = std::collections::HashMap::new();
    let mut grouped: std::collections::HashMap<(i32, String), Vec<i32>> =
        std::collections::HashMap::new();
    for r in rows {
        grouped
            .entry((r.message_id, r.emoji.clone()))
            .or_default()
            .push(r.user_id);
        order.entry(r.message_id).or_default();
        if !order[&r.message_id].contains(&r.emoji) {
            order.get_mut(&r.message_id).expect("present").push(r.emoji);
        }
    }
    for (mid, emojis) in order {
        out.insert(
            mid,
            emojis
                .into_iter()
                .map(|e| {
                    let uids = grouped.remove(&(mid, e.clone())).unwrap_or_default();
                    json!({"emoji": e, "count": uids.len(), "user_ids": uids})
                })
                .collect(),
        );
    }
    Ok(out)
}

async fn reply_preview(state: &AppState, reply_to_id: i32) -> ApiResult<Option<Value>> {
    let row: Option<MessageRow> = sqlx::query_as(
        "SELECT m.id, m.channel_id, m.sender_id, u.display_name AS sender_name, \
         u.is_superuser AS sender_is_superuser, m.content, m.media_url, m.reply_to_id, \
         m.is_pinned, m.edited_at, m.deleted_at, m.created_at \
         FROM social.chat_messages m JOIN auth.users u ON u.id = m.sender_id WHERE m.id = $1",
    )
    .bind(reply_to_id)
    .fetch_optional(&state.db)
    .await?;
    Ok(row.map(|m| {
        let deleted = m.deleted_at.is_some();
        json!({
            "id": m.id,
            "sender_name": m.sender_name.unwrap_or_else(|| "Unknown".to_string()),
            "content": if deleted { Value::Null } else {
                Value::String(m.content.map(|c| c.chars().take(100).collect::<String>()).unwrap_or_default())
            },
            "is_deleted": deleted,
        })
    }))
}

/// Full message dict. `is_admin` is included only on the list-style paths —
/// edit responses carry no `is_admin` key, like Python.
async fn message_dict(
    m: &MessageRow,
    reactions: &[Value],
    reply: Option<Value>,
    with_admin: bool,
) -> Value {
    let deleted = m.deleted_at.is_some();
    let mut d = serde_json::Map::new();
    d.insert("id".to_string(), json!(m.id));
    d.insert("channel_id".to_string(), json!(m.channel_id));
    d.insert("sender_id".to_string(), json!(m.sender_id));
    d.insert(
        "sender_name".to_string(),
        m.sender_name
            .clone()
            .map(Value::String)
            .unwrap_or(Value::Null),
    );
    d.insert(
        "content".to_string(),
        if deleted {
            Value::Null
        } else {
            Value::String(m.content.clone().unwrap_or_default())
        },
    );
    d.insert(
        "media_url".to_string(),
        if deleted {
            Value::Null
        } else {
            m.media_url
                .clone()
                .map(Value::String)
                .unwrap_or(Value::Null)
        },
    );
    d.insert("is_deleted".to_string(), json!(deleted));
    d.insert("edited_at".to_string(), opt_iso(&m.edited_at));
    d.insert("created_at".to_string(), opt_iso(&m.created_at));
    d.insert("is_pinned".to_string(), json!(m.is_pinned.unwrap_or(false)));
    d.insert("reply_to".to_string(), reply.unwrap_or(Value::Null));
    d.insert("reactions".to_string(), Value::Array(reactions.to_vec()));
    if with_admin {
        d.insert(
            "is_admin".to_string(),
            json!(m.sender_is_superuser.unwrap_or(false)),
        );
    }
    Value::Object(d)
}

/// Latest-first message fetch. `where_sql` uses $1 for the channel id and,
/// when `before` is given, $2 for the exclusive upper id bound; the limit
/// placeholder $N is filled in accordingly.
async fn fetch_messages(
    state: &AppState,
    where_sql: &str,
    channel_id: i32,
    before: Option<i32>,
    limit: i64,
) -> ApiResult<Vec<MessageRow>> {
    let limit_pos = if before.is_some() { 3 } else { 2 };
    let sql = format!(
        "SELECT m.id, m.channel_id, m.sender_id, u.display_name AS sender_name, \
         u.is_superuser AS sender_is_superuser, m.content, m.media_url, m.reply_to_id, \
         m.is_pinned, m.edited_at, m.deleted_at, m.created_at \
         FROM social.chat_messages m JOIN auth.users u ON u.id = m.sender_id \
         WHERE {where_sql} ORDER BY m.created_at DESC LIMIT ${limit_pos}"
    );
    let mut q = sqlx::query_as::<_, MessageRow>(&sql).bind(channel_id);
    if let Some(b) = before {
        q = q.bind(b);
    }
    Ok(q.bind(limit as i32).fetch_all(&state.db).await?)
}

/// GET /api/chat/channels/{channel_id}/messages -> get_messages
async fn get_messages(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    require_permission(&user, SOCIAL_CHAT)?;
    let mut p = Params::new(query.as_deref());
    let channel_id = p.path_int("channel_id", &raw_id);
    // Signature order: before, then limit (FastAPI collects errors so).
    let before = p.query_opt_int("before");
    let limit = p.query_int("limit", 50, Some(1), Some(100));
    p.finish()?;
    let channel_id = narrow_i32(channel_id.expect("validated"));
    let before: Option<i32> = before.map(narrow_i32);
    let me = user.user.id;

    if member_role(&state, channel_id, me).await?.is_none() {
        return Err(ApiError::forbidden("You are not a member of this channel"));
    }
    let where_sql = if before.is_some() {
        "m.channel_id = $1 AND m.id < $2"
    } else {
        "m.channel_id = $1"
    };
    let mut rows = fetch_messages(&state, where_sql, channel_id, before, limit).await?;
    rows.reverse(); // chronological, like Python

    let ids: Vec<i32> = rows
        .iter()
        .filter(|m| m.deleted_at.is_none())
        .map(|m| m.id)
        .collect();
    let reaction_map = reactions_for(&state, &ids).await?;
    let mut out = Vec::with_capacity(rows.len());
    for m in &rows {
        let reply = match (m.reply_to_id, m.deleted_at.is_none()) {
            (Some(rid), true) => reply_preview(&state, rid).await?,
            _ => None,
        };
        let empty: Vec<Value> = Vec::new();
        let reactions = reaction_map.get(&m.id).unwrap_or(&empty);
        out.push(message_dict(m, reactions, reply, true).await);
    }
    Ok(Json(Value::Array(out)))
}

#[derive(sqlx::FromRow)]
struct SenderRow {
    display_name: Option<String>,
    admin_display_name: Option<String>,
    is_superuser: Option<bool>,
}

/// POST /api/chat/channels/{channel_id}/messages -> send_message
async fn send_message(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, SOCIAL_CHAT)?;
    let mut p = Params::new(None);
    let channel_id = p.path_int("channel_id", &raw_id);
    p.finish()?;
    let channel_id = narrow_i32(channel_id.expect("validated"));
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    // `content` defaults to "" when absent; media_url/reply_to_id are optional.
    // Each returns None on validation failure (reported by finish() below).
    let (content, reply_to_id, media_url) = match &obj {
        None => (None, None, None),
        Some(o) => (
            jbody::default_str(&mut errors, o, "content", "", Some(2000)),
            jbody::opt_int_present(&mut errors, o, "reply_to_id", None, None),
            jbody::opt_str_max(&mut errors, o, "media_url", Some(500)),
        ),
    };
    errors.finish()?;
    let (content, reply_to_id, media_url) = (
        content.expect("validated"),
        reply_to_id.expect("validated"),
        media_url.expect("validated"),
    );
    let me = user.user.id;

    // Python strips content, then requires content-or-media.
    let stripped = content.trim().to_string();
    if stripped.is_empty() && media_url.as_deref().unwrap_or("").is_empty() {
        return Err(ApiError::bad_request("Message cannot be empty"));
    }
    if stripped.chars().count() > 2000 {
        return Err(ApiError::bad_request(
            "Message exceeds 2000 character limit",
        ));
    }

    if member_role(&state, channel_id, me).await?.is_none() {
        return Err(ApiError::bad_request(
            "You are not a member of this channel",
        ));
    }
    let ch = channel_row(&state, channel_id).await?;
    // For DMs, both sides must still be friends (admin_dm skips the check).
    if ch.as_ref().is_some_and(|c| c.kind == "dm") {
        let other: Option<(i32,)> = sqlx::query_as(
            "SELECT user_id FROM social.chat_channel_members WHERE channel_id = $1 AND user_id != $2",
        )
        .bind(channel_id)
        .bind(me)
        .fetch_optional(&state.db)
        .await?;
        if let Some((other_id,)) = other
            && !friendship_exists(&state, me, other_id).await?
        {
            return Err(ApiError::bad_request(
                "You can only message accepted friends",
            ));
        }
    }

    if let Some(rid) = &reply_to_id {
        let rid = narrow_i32(*rid);
        let target: Option<(i32,)> =
            sqlx::query_as("SELECT channel_id FROM social.chat_messages WHERE id = $1")
                .bind(rid)
                .fetch_optional(&state.db)
                .await?;
        if target.is_none_or(|(cid,)| cid != channel_id) {
            return Err(ApiError::bad_request("Invalid reply target"));
        }
    }

    if let Some(url) = media_url.as_deref().filter(|u| !u.is_empty()) {
        if !url.starts_with("https://media") || !url.contains("giphy.com/") {
            return Err(ApiError::bad_request(
                "Only Giphy URLs are allowed for media",
            ));
        }
        if url.len() > 500 {
            return Err(ApiError::bad_request("Media URL too long"));
        }
    }

    let reply_to: Option<i32> = reply_to_id.map(narrow_i32);
    let created = utcnow();
    // media_url is stored exactly as given ("" stays "", like Python).
    let media_stored = media_url;
    let row: (i32,) = sqlx::query_as(
        "INSERT INTO social.chat_messages (channel_id, sender_id, content, media_url, reply_to_id, created_at) \
         VALUES ($1, $2, $3, $4, $5, $6) RETURNING id",
    )
    .bind(channel_id)
    .bind(me)
    .bind(&stripped)
    .bind(media_stored.clone())
    .bind(reply_to)
    .bind(created)
    .fetch_one(&state.db)
    .await?;
    touch_channel(&state, channel_id).await?;

    let sender: Option<SenderRow> = sqlx::query_as(
        "SELECT display_name, admin_display_name, is_superuser FROM auth.users WHERE id = $1",
    )
    .bind(me)
    .fetch_optional(&state.db)
    .await?;
    // Python keeps a NULL display_name as null (no "User {id}" fallback
    // except when the sender row itself is missing, or in admin-DM styling).
    let (sender_name, is_admin): (Option<String>, bool) = match sender {
        Some(s)
            if ch.as_ref().is_some_and(|c| c.kind == "admin_dm")
                && s.is_superuser.unwrap_or(false) =>
        {
            let base = s
                .admin_display_name
                .or(s.display_name)
                .unwrap_or_else(|| format!("User {me}"));
            (Some(format!("{base} (Admin)")), true)
        }
        Some(s) => (s.display_name, s.is_superuser.unwrap_or(false)),
        None => (Some(format!("User {me}")), false),
    };

    let reactions = reactions_for(&state, &[row.0]).await?;
    let empty: Vec<Value> = Vec::new();
    let msg = MessageRow {
        id: row.0,
        channel_id,
        sender_id: me,
        sender_name,
        sender_is_superuser: Some(is_admin),
        content: Some(stripped),
        media_url: media_stored,
        reply_to_id: reply_to,
        is_pinned: Some(false),
        edited_at: None,
        deleted_at: None,
        created_at: Some(created),
    };
    let reply = match reply_to {
        Some(rid) => reply_preview(&state, rid).await?,
        None => None,
    };
    Ok(Json(
        message_dict(&msg, reactions.get(&row.0).unwrap_or(&empty), reply, true).await,
    ))
}

async fn touch_channel(state: &AppState, channel_id: i32) -> ApiResult<()> {
    sqlx::query("UPDATE social.chat_channels SET updated_at = $1 WHERE id = $2")
        .bind(utcnow())
        .bind(channel_id)
        .execute(&state.db)
        .await?;
    Ok(())
}

async fn message_row(state: &AppState, message_id: i32) -> ApiResult<Option<MessageRow>> {
    Ok(sqlx::query_as::<_, MessageRow>(
        "SELECT m.id, m.channel_id, m.sender_id, u.display_name AS sender_name, \
         u.is_superuser AS sender_is_superuser, m.content, m.media_url, m.reply_to_id, \
         m.is_pinned, m.edited_at, m.deleted_at, m.created_at \
         FROM social.chat_messages m JOIN auth.users u ON u.id = m.sender_id WHERE m.id = $1",
    )
    .bind(message_id)
    .fetch_optional(&state.db)
    .await?)
}

/// PATCH /api/chat/messages/{message_id} -> edit_message
async fn edit_message(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, SOCIAL_CHAT)?;
    let mut p = Params::new(None);
    let message_id = p.path_int("message_id", &raw_id);
    p.finish()?;
    let message_id = narrow_i32(message_id.expect("validated"));
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let content = match &obj {
        None => None,
        Some(o) => {
            jbody::req_str_constrained(&mut errors, o, o, "content", Some(1), Some(2000), None)
        }
    };
    errors.finish()?;
    let content = content.expect("validated");
    let me = user.user.id;

    let trimmed = content.trim();
    if trimmed.is_empty() {
        return Err(ApiError::bad_request("Message cannot be empty"));
    }
    if trimmed.chars().count() > 2000 {
        return Err(ApiError::bad_request(
            "Message exceeds 2000 character limit",
        ));
    }
    let msg = message_row(&state, message_id).await?;
    let Some(msg) = msg else {
        return Err(ApiError::bad_request("Message not found"));
    };
    if msg.sender_id != me {
        return Err(ApiError::bad_request("You can only edit your own messages"));
    }
    if msg.deleted_at.is_some() {
        return Err(ApiError::bad_request("Cannot edit a deleted message"));
    }
    let now = utcnow();
    sqlx::query("UPDATE social.chat_messages SET content = $1, edited_at = $2 WHERE id = $3")
        .bind(trimmed)
        .bind(now)
        .bind(message_id)
        .execute(&state.db)
        .await?;
    let msg = MessageRow {
        content: Some(trimmed.to_string()),
        edited_at: Some(now),
        ..msg
    };
    let reply = match msg.reply_to_id {
        Some(rid) => reply_preview(&state, rid).await?,
        None => None,
    };
    let reactions = reactions_for(&state, &[message_id]).await?;
    let empty: Vec<Value> = Vec::new();
    // Note: no `is_admin` key here, matching Python's edit response.
    Ok(Json(
        message_dict(
            &msg,
            reactions.get(&message_id).unwrap_or(&empty),
            reply,
            false,
        )
        .await,
    ))
}

/// DELETE /api/chat/messages/{message_id} -> delete_message
async fn delete_message(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, SOCIAL_CHAT)?;
    let mut p = Params::new(None);
    let message_id = p.path_int("message_id", &raw_id);
    p.finish()?;
    let message_id = narrow_i32(message_id.expect("validated"));
    let me = user.user.id;

    let msg = message_row(&state, message_id).await?;
    let Some(msg) = msg else {
        return Err(ApiError::bad_request("Message not found"));
    };
    if msg.deleted_at.is_some() {
        return Err(ApiError::bad_request("Message already deleted"));
    }
    if msg.sender_id != me {
        match member_role(&state, msg.channel_id, me).await? {
            Some(role) if role == "owner" || role == "admin" => {}
            Some(_) => {
                return Err(ApiError::bad_request(
                    "You can only delete your own messages",
                ));
            }
            None => {
                return Err(ApiError::bad_request(
                    "You are not a member of this channel",
                ));
            }
        }
    }
    sqlx::query("UPDATE social.chat_messages SET deleted_at = $1 WHERE id = $2")
        .bind(utcnow())
        .bind(message_id)
        .execute(&state.db)
        .await?;
    Ok(Json(json!({"id": msg.id, "channel_id": msg.channel_id})))
}

/// POST /api/chat/messages/{message_id}/reactions -> toggle_reaction
async fn toggle_reaction(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, SOCIAL_CHAT)?;
    let mut p = Params::new(None);
    let message_id = p.path_int("message_id", &raw_id);
    p.finish()?;
    let message_id = narrow_i32(message_id.expect("validated"));
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let emoji = match &obj {
        None => None,
        Some(o) => jbody::req_str_constrained(&mut errors, o, o, "emoji", Some(1), Some(32), None),
    };
    errors.finish()?;
    let emoji = emoji.expect("validated");
    let me = user.user.id;

    if !ALLOWED_EMOJIS.contains(&emoji.as_str()) {
        return Err(ApiError::bad_request("Invalid emoji"));
    }
    let msg = message_row(&state, message_id).await?;
    let Some(msg) = msg else {
        return Err(ApiError::bad_request("Message not found"));
    };
    if msg.deleted_at.is_some() {
        return Err(ApiError::bad_request("Cannot react to a deleted message"));
    }
    if member_role(&state, msg.channel_id, me).await?.is_none() {
        return Err(ApiError::bad_request(
            "You are not a member of this channel",
        ));
    }
    let existing: Option<(i32,)> = sqlx::query_as(
        "SELECT id FROM social.chat_message_reactions WHERE message_id = $1 AND user_id = $2 AND emoji = $3",
    )
    .bind(message_id)
    .bind(me)
    .bind(&emoji)
    .fetch_optional(&state.db)
    .await?;
    let action = if let Some((rid,)) = existing {
        sqlx::query("DELETE FROM social.chat_message_reactions WHERE id = $1")
            .bind(rid)
            .execute(&state.db)
            .await?;
        "removed"
    } else {
        sqlx::query(
            "INSERT INTO social.chat_message_reactions (message_id, user_id, emoji, created_at) \
             VALUES ($1, $2, $3, $4)",
        )
        .bind(message_id)
        .bind(me)
        .bind(&emoji)
        .bind(utcnow())
        .execute(&state.db)
        .await?;
        "added"
    };
    let reactions = reactions_for(&state, &[message_id]).await?;
    let empty: Vec<Value> = Vec::new();
    Ok(Json(json!({
        "message_id": message_id,
        "channel_id": msg.channel_id,
        "action": action,
        "emoji": emoji,
        "user_id": me,
        "reactions": reactions.get(&message_id).unwrap_or(&empty),
    })))
}

/// POST /api/chat/messages/{message_id}/pin -> toggle_pin
async fn toggle_pin(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, SOCIAL_CHAT)?;
    let mut p = Params::new(None);
    let message_id = p.path_int("message_id", &raw_id);
    p.finish()?;
    let message_id = narrow_i32(message_id.expect("validated"));
    let me = user.user.id;

    let msg = message_row(&state, message_id).await?;
    let Some(msg) = msg else {
        return Err(ApiError::bad_request("Message not found"));
    };
    if msg.deleted_at.is_some() {
        return Err(ApiError::bad_request("Cannot pin a deleted message"));
    }
    match member_role(&state, msg.channel_id, me).await? {
        Some(role) if role == "owner" || role == "admin" => {}
        Some(_) => {
            return Err(ApiError::bad_request(
                "Only admins and owners can pin messages",
            ));
        }
        None => {
            return Err(ApiError::bad_request(
                "You are not a member of this channel",
            ));
        }
    }
    let pinned = !msg.is_pinned.unwrap_or(false);
    sqlx::query("UPDATE social.chat_messages SET is_pinned = $1 WHERE id = $2")
        .bind(pinned)
        .bind(message_id)
        .execute(&state.db)
        .await?;
    Ok(Json(json!({
        "message_id": message_id,
        "channel_id": msg.channel_id,
        "is_pinned": pinned,
    })))
}

// ----- Pinned / search / giphy -----

/// GET /api/chat/channels/{channel_id}/pinned -> get_pinned_messages
async fn get_pinned_messages(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, SOCIAL_CHAT)?;
    let mut p = Params::new(None);
    let channel_id = p.path_int("channel_id", &raw_id);
    p.finish()?;
    let channel_id = narrow_i32(channel_id.expect("validated"));
    let me = user.user.id;

    if member_role(&state, channel_id, me).await?.is_none() {
        return Err(ApiError::forbidden("You are not a member of this channel"));
    }
    let sql = "SELECT m.id, m.channel_id, m.sender_id, u.display_name AS sender_name, \
         u.is_superuser AS sender_is_superuser, m.content, m.media_url, m.reply_to_id, \
         m.is_pinned, m.edited_at, m.deleted_at, m.created_at \
         FROM social.chat_messages m JOIN auth.users u ON u.id = m.sender_id \
         WHERE m.channel_id = $1 AND m.is_pinned IS TRUE AND m.deleted_at IS NULL \
         ORDER BY m.created_at DESC";
    let rows: Vec<MessageRow> = sqlx::query_as::<_, MessageRow>(sql)
        .bind(channel_id)
        .fetch_all(&state.db)
        .await?;
    let ids: Vec<i32> = rows.iter().map(|m| m.id).collect();
    let reaction_map = reactions_for(&state, &ids).await?;
    let mut out = Vec::with_capacity(rows.len());
    for m in &rows {
        let reply = match m.reply_to_id {
            Some(rid) => reply_preview(&state, rid).await?,
            None => None,
        };
        let empty: Vec<Value> = Vec::new();
        out.push(message_dict(m, reaction_map.get(&m.id).unwrap_or(&empty), reply, true).await);
    }
    Ok(Json(Value::Array(out)))
}

/// GET /api/chat/search -> search_messages
async fn search_messages(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    require_permission(&user, SOCIAL_CHAT)?;
    let mut p = Params::new(query.as_deref());
    // Signature order: q, channel_id, limit.
    let q = p.query_req_str("q", 2, 200);
    let channel_id = p.query_opt_int("channel_id");
    let limit = p.query_int("limit", 30, Some(1), Some(50));
    p.finish()?;
    let q = q.expect("validated");
    let channel_id: Option<i32> = channel_id.map(narrow_i32);
    let me = user.user.id;

    // Escape ILIKE wildcards exactly like Python.
    let pattern = q.replace('%', "\\%").replace('_', "\\_");
    let channel_ids: Vec<i32> = match channel_id {
        Some(cid) => {
            if member_role(&state, cid, me).await?.is_none() {
                return Err(ApiError::bad_request(
                    "You are not a member of this channel",
                ));
            }
            vec![cid]
        }
        None => {
            let rows: Vec<(i32,)> = sqlx::query_as(
                "SELECT channel_id FROM social.chat_channel_members WHERE user_id = $1",
            )
            .bind(me)
            .fetch_all(&state.db)
            .await?;
            rows.into_iter().map(|(c,)| c).collect()
        }
    };
    if channel_ids.is_empty() {
        return Ok(Json(Value::Array(Vec::new())));
    }
    let rows: Vec<MessageRow> = sqlx::query_as::<_, MessageRow>(
        "SELECT m.id, m.channel_id, m.sender_id, u.display_name AS sender_name, \
         u.is_superuser AS sender_is_superuser, m.content, m.media_url, m.reply_to_id, \
         m.is_pinned, m.edited_at, m.deleted_at, m.created_at \
         FROM social.chat_messages m JOIN auth.users u ON u.id = m.sender_id \
         WHERE m.channel_id = ANY($1) AND m.deleted_at IS NULL AND m.content ILIKE '%' || $2 || '%' \
         ORDER BY m.created_at DESC LIMIT $3",
    )
    .bind(&channel_ids)
    .bind(&pattern)
    .bind(limit as i32)
    .fetch_all(&state.db)
    .await?;

    let unique_channels: Vec<i32> = {
        let mut seen = std::collections::HashSet::new();
        rows.iter()
            .map(|m| m.channel_id)
            .filter(|c| seen.insert(*c))
            .collect()
    };
    let ch_rows: Vec<ChannelRow> = if unique_channels.is_empty() {
        Vec::new()
    } else {
        sqlx::query_as("SELECT id, type, name FROM social.chat_channels WHERE id = ANY($1)")
            .bind(&unique_channels)
            .fetch_all(&state.db)
            .await?
    };
    let ch_map: std::collections::HashMap<i32, ChannelRow> =
        ch_rows.into_iter().map(|c| (c.id, c)).collect();

    let ids: Vec<i32> = rows.iter().map(|m| m.id).collect();
    let reaction_map = reactions_for(&state, &ids).await?;
    let mut out = Vec::with_capacity(rows.len());
    for m in &rows {
        let reply = match (m.reply_to_id, m.deleted_at.is_none()) {
            (Some(rid), true) => reply_preview(&state, rid).await?,
            _ => None,
        };
        let empty: Vec<Value> = Vec::new();
        let mut d = message_dict(m, reaction_map.get(&m.id).unwrap_or(&empty), reply, true).await;
        match ch_map.get(&m.channel_id) {
            Some(ch) => {
                d["channel_name"] = ch.name.clone().map(Value::String).unwrap_or(Value::Null);
                d["channel_type"] = Value::String(ch.kind.clone());
            }
            None => {
                d["channel_name"] = Value::Null;
                d["channel_type"] = Value::Null;
            }
        }
        out.push(d);
    }
    Ok(Json(Value::Array(out)))
}

async fn giphy_proxy(
    path: &str,
    query: &[(String, String)],
    api_key: &str,
) -> ApiResult<Json<Value>> {
    let mut url =
        reqwest::Url::parse(&format!("https://api.giphy.com{path}")).map_err(ApiError::internal)?;
    url.query_pairs_mut().append_pair("api_key", api_key);
    for (k, v) in query {
        url.query_pairs_mut().append_pair(k, v);
    }
    let client = reqwest::Client::builder()
        .timeout(std::time::Duration::from_secs(10))
        .build()
        .map_err(ApiError::internal)?;
    let resp = client.get(url).send().await.map_err(ApiError::internal)?;
    let status = resp.status();
    if !status.is_success() {
        return Err(ApiError::internal(format!("giphy upstream {status}")));
    }
    let body: Value = resp.json().await.map_err(ApiError::internal)?;
    Ok(Json(body))
}

/// GET /api/chat/giphy/search -> giphy_search
async fn giphy_search(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    require_permission(&user, SOCIAL_CHAT)?;
    let mut p = Params::new(query.as_deref());
    let q = p.query_req_str("q", 1, 50);
    let limit = p.query_int("limit", 20, Some(1), Some(50));
    let offset = p.query_int("offset", 0, Some(0), None);
    p.finish()?;
    let (q, limit, offset) = (q.expect("validated"), limit, offset);
    if state.settings.giphy_api_key.is_empty() {
        return Err(ApiError::new(
            axum::http::StatusCode::SERVICE_UNAVAILABLE,
            "Giphy not configured",
        ));
    }
    giphy_proxy(
        "/v1/gifs/search",
        &[
            ("q".to_string(), q),
            ("limit".to_string(), limit.to_string()),
            ("offset".to_string(), offset.to_string()),
            ("rating".to_string(), "pg-13".to_string()),
        ],
        &state.settings.giphy_api_key,
    )
    .await
}

/// GET /api/chat/giphy/trending -> giphy_trending
async fn giphy_trending(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    require_permission(&user, SOCIAL_CHAT)?;
    let mut p = Params::new(query.as_deref());
    let limit = p.query_int("limit", 20, Some(1), Some(50));
    p.finish()?;
    if state.settings.giphy_api_key.is_empty() {
        return Err(ApiError::new(
            axum::http::StatusCode::SERVICE_UNAVAILABLE,
            "Giphy not configured",
        ));
    }
    giphy_proxy(
        "/v1/gifs/trending",
        &[
            ("limit".to_string(), limit.to_string()),
            ("rating".to_string(), "pg-13".to_string()),
        ],
        &state.settings.giphy_api_key,
    )
    .await
}
