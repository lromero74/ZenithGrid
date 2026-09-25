//! Port of app/bot_routers/ (bot CRUD, logs, stats...).

use axum::extract::{Path, RawQuery, State};
use axum::routing::get;
use axum::{Json, Router};
use chrono::NaiveDateTime;
use serde_json::{Value, json};

use crate::AppState;
use crate::access::accessible_account_ids;
use crate::auth::CurrentUser;
use crate::error::{ApiError, ApiResult};
use crate::params::Params;
use crate::pytime::opt_iso;

pub fn router() -> Router<AppState> {
    Router::new().route("/api/bots/{bot_id}/logs", get(ai_bot_logs))
}

#[derive(sqlx::FromRow)]
struct AiBotLogRow {
    id: i32,
    bot_id: Option<i32>,
    timestamp: Option<NaiveDateTime>,
    thinking: Option<String>,
    decision: Option<String>,
    confidence: Option<f64>,
    current_price: Option<f64>,
    position_status: Option<String>,
    product_id: Option<String>,
    context: Option<Value>,
}

/// Bot readable by the user: owns it, or can access its account.
async fn readable_bot_exists(state: &AppState, user_id: i32, bot_id: i64) -> ApiResult<bool> {
    let Ok(bot_id) = i32::try_from(bot_id) else {
        return Ok(false);
    };
    let accounts = accessible_account_ids(&state.db, user_id).await?;
    let row: Option<(i32,)> = sqlx::query_as(
        "SELECT id FROM trading.bots WHERE id = $1 AND (user_id = $2 OR account_id = ANY($3))",
    )
    .bind(bot_id)
    .bind(user_id)
    .bind(&accounts)
    .fetch_optional(&state.db)
    .await?;
    Ok(row.is_some())
}

/// GET /api/bots/{bot_id}/logs (bot_ai_logs_router.get_ai_bot_logs)
async fn ai_bot_logs(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    let limit = p.query_int("limit", 50, Some(1), Some(1000));
    let offset = p.query_int("offset", 0, Some(0), None);
    let product_id = p.query_opt_str("product_id");
    let position_id = p.query_opt_int("position_id");
    let since = p.query_opt_datetime("since");
    p.finish()?;
    let bot_id = bot_id.expect("validated");

    if !readable_bot_exists(&state, user.user.id, bot_id).await? {
        return Err(ApiError::not_found("Bot not found"));
    }

    let mut sql = String::from(
        "SELECT id, bot_id, timestamp, thinking, decision, confidence, current_price, \
         position_status, product_id, context FROM system.ai_bot_logs WHERE bot_id = $1",
    );
    let mut n = 1;
    let product_id = product_id.filter(|s| !s.is_empty());
    if product_id.is_some() {
        n += 1;
        sql.push_str(&format!(" AND product_id = ${n}"));
    }
    if position_id.is_some() {
        n += 1;
        sql.push_str(&format!(" AND position_id = ${n}"));
    }
    if since.is_some() {
        n += 1;
        sql.push_str(&format!(" AND timestamp >= ${n}"));
    }
    sql.push_str(&format!(
        " ORDER BY timestamp DESC LIMIT ${} OFFSET ${}",
        n + 1,
        n + 2
    ));

    let mut q = sqlx::query_as::<_, AiBotLogRow>(&sql).bind(bot_id as i32);
    if let Some(pid) = &product_id {
        q = q.bind(pid);
    }
    if let Some(pos) = position_id {
        q = q.bind(i32::try_from(pos).unwrap_or(i32::MAX));
    }
    if let Some(s) = since {
        q = q.bind(s);
    }
    let rows = q.bind(limit).bind(offset).fetch_all(&state.db).await?;

    Ok(Json(Value::Array(
        rows.into_iter()
            .map(|r| {
                json!({
                    "id": r.id,
                    "bot_id": r.bot_id,
                    "timestamp": opt_iso(&r.timestamp),
                    "thinking": r.thinking,
                    "decision": r.decision,
                    "confidence": r.confidence,
                    "current_price": r.current_price,
                    "position_status": r.position_status,
                    "product_id": r.product_id,
                    "context": r.context,
                })
            })
            .collect(),
    )))
}
