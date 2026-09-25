//! Port of app/routers/chat_router.py (+ services/chat/chat_service.py).

use axum::extract::State;
use axum::routing::get;
use axum::{Json, Router};
use serde_json::{Map, Value, json};

use crate::AppState;
use crate::auth::{CurrentUser, require_permission};
use crate::error::ApiResult;

pub const SOCIAL_CHAT: &str = "social:chat";

pub fn router() -> Router<AppState> {
    Router::new().route("/api/chat/unread", get(unread_counts))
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
