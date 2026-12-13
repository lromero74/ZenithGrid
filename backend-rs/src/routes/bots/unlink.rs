//! POST /api/bots/{bot_id}/unlink (`unlink_bot` in bot_link_service.py):
//! detach a bot from its link group, siblings untouched except that a lone
//! survivor of the owner's group is detached too.
//!
//! The browser's hover-delta cache that v3.68.2 clears after an unlink lives
//! in the frontend (`clearCachedDeltas`); the backend has no preview cache to
//! invalidate, so nothing else happens here.

use std::collections::HashMap;

use axum::Json;
use axum::extract::{Path, State};
use serde_json::{Value, json};

use super::{BOT_COLUMNS, BOTS_WRITE, BotRow, add_bot_link_metadata, bot_response, writable_bot};
use crate::AppState;
use crate::auth::{CurrentUser, require_permission};
use crate::error::{ApiError, ApiResult};
use crate::params::Params;
use crate::pytime::utcnow;
use crate::routes::reports::unlink::{LinkTable, detach_lone_survivor};

/// POST /api/bots/{bot_id}/unlink (unlink_bot_endpoint).
pub(super) async fn unlink_bot(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, BOTS_WRITE)?;
    let mut p = Params::new(None);
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    p.finish()?;
    let mut bot = writable_bot(&state, user.user.id, bot_id.expect("validated"))
        .await?
        .ok_or_else(|| ApiError::not_found("Bot not found"))?;

    let now = utcnow();
    let old_group = bot.link_group_id.clone();
    let mut tx = state.db.begin().await?;
    // An already-unlinked bot is not written at all (and keeps its updated_at).
    if old_group.is_some() {
        bot = sqlx::query_as::<_, BotRow>(&format!(
            "UPDATE trading.bots SET link_group_id = NULL, updated_at = $2 \
             WHERE id = $1 RETURNING {BOT_COLUMNS}"
        ))
        .bind(bot.id)
        .bind(now)
        .fetch_one(&mut *tx)
        .await?;
    }
    // An ownerless legacy row has no owner to scope the survivor lookup to.
    if let (Some(group), Some(owner_id)) =
        (old_group.filter(|group| !group.is_empty()), bot.user_id)
    {
        detach_lone_survivor(&mut tx, LinkTable::Bots, &group, owner_id, now).await?;
    }
    tx.commit().await?;

    // `_bot_link_response` validates the bare ORM row, so the position counts
    // are the schema defaults and the quote currency is the "BTC" default,
    // not the pair-derived value `get_bot` sets. The bot is ungrouped now:
    // no linked accounts, trivially in sync.
    let mut response = bot_response(&bot, &[], 0, 0, 0, 0, false, None)?;
    response["quote_currency"] = json!("BTC");
    Ok(Json(add_bot_link_metadata(response, &bot, &HashMap::new())))
}
