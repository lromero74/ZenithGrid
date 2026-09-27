//! Port of app/routers/game_history_router.py — GET /api/game-history and
//! GET /api/game-history/scores only. The visibility/other-user/detail
//! endpoints in that router are not ported yet.

use std::collections::HashMap;

use axum::extract::{RawQuery, State};
use axum::routing::get;
use axum::{Json, Router};
use chrono::NaiveDateTime;
use serde_json::{Map, Value, json};

use crate::AppState;
use crate::auth::{CurrentUser, require_permission};
use crate::error::ApiResult;
use crate::params::Params;
use crate::pytime::opt_iso;

pub const GAMES_MULTIPLAYER: &str = "games:multiplayer";

pub fn router() -> Router<AppState> {
    Router::new()
        .route("/api/game-history", get(list_own_game_history))
        .route("/api/game-history/scores", get(get_game_scores))
}

#[derive(sqlx::FromRow)]
struct GameResultRow {
    id: i32,
    game_id: String,
    mode: String,
    started_at: Option<NaiveDateTime>,
    finished_at: Option<NaiveDateTime>,
    tournament_id: Option<i32>,
}

#[derive(sqlx::FromRow)]
struct PlayerRow {
    game_result_id: i32,
    user_id: i32,
    score: Option<i32>,
    is_winner: Option<bool>,
    display_name: Option<String>,
}

/// GET /api/game-history (list_own_game_history)
async fn list_own_game_history(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    require_permission(&user, GAMES_MULTIPLAYER)?;
    let mut p = Params::new(query.as_deref());
    // Python: `if game_id:` — an empty string is falsy, same as absent.
    let game_id = p.query_opt_str("game_id").filter(|s| !s.is_empty());
    let limit = p.query_int("limit", 20, Some(1), Some(100));
    let offset = p.query_int("offset", 0, Some(0), None);
    p.finish()?;

    build_game_history_response(&state, user.user.id, game_id.as_deref(), limit, offset).await
}

/// `_build_game_history_response`: paginated list of games `user_id`
/// participated in, with user-centric computed fields.
async fn build_game_history_response(
    state: &AppState,
    user_id: i32,
    game_id: Option<&str>,
    limit: i64,
    offset: i64,
) -> ApiResult<Json<Value>> {
    let total: i64 = if let Some(gid) = game_id {
        sqlx::query_scalar(
            "SELECT count(*) FROM social.game_results r WHERE r.id IN \
             (SELECT game_result_id FROM social.game_result_players WHERE user_id = $1) \
             AND r.game_id = $2",
        )
        .bind(user_id)
        .bind(gid)
        .fetch_one(&state.db)
        .await?
    } else {
        sqlx::query_scalar(
            "SELECT count(*) FROM social.game_results r WHERE r.id IN \
             (SELECT game_result_id FROM social.game_result_players WHERE user_id = $1)",
        )
        .bind(user_id)
        .fetch_one(&state.db)
        .await?
    };

    // Python: .order_by(desc(GameResult.finished_at), desc(GameResult.id)) —
    // no explicit NULLS ordering, so this relies on Postgres's DESC default
    // (NULLS FIRST).
    let games: Vec<GameResultRow> = if let Some(gid) = game_id {
        sqlx::query_as(
            "SELECT r.id, r.game_id, r.mode, r.started_at, r.finished_at, r.tournament_id \
             FROM social.game_results r WHERE r.id IN \
             (SELECT game_result_id FROM social.game_result_players WHERE user_id = $1) \
             AND r.game_id = $2 \
             ORDER BY r.finished_at DESC, r.id DESC LIMIT $3 OFFSET $4",
        )
        .bind(user_id)
        .bind(gid)
        .bind(limit)
        .bind(offset)
        .fetch_all(&state.db)
        .await?
    } else {
        sqlx::query_as(
            "SELECT r.id, r.game_id, r.mode, r.started_at, r.finished_at, r.tournament_id \
             FROM social.game_results r WHERE r.id IN \
             (SELECT game_result_id FROM social.game_result_players WHERE user_id = $1) \
             ORDER BY r.finished_at DESC, r.id DESC LIMIT $2 OFFSET $3",
        )
        .bind(user_id)
        .bind(limit)
        .bind(offset)
        .fetch_all(&state.db)
        .await?
    };

    let ids: Vec<i32> = games.iter().map(|g| g.id).collect();
    let players: Vec<PlayerRow> = if ids.is_empty() {
        vec![]
    } else {
        sqlx::query_as(
            "SELECT p.game_result_id, p.user_id, p.score, p.is_winner, u.display_name \
             FROM social.game_result_players p JOIN auth.users u ON u.id = p.user_id \
             WHERE p.game_result_id = ANY($1)",
        )
        .bind(&ids)
        .fetch_all(&state.db)
        .await?
    };

    let mut by_game: HashMap<i32, Vec<&PlayerRow>> = HashMap::new();
    for p in &players {
        by_game.entry(p.game_result_id).or_default().push(p);
    }

    let mut items = Vec::with_capacity(games.len());
    for g in &games {
        let mut my_result = "draw".to_string();
        let mut my_score: Option<i32> = None;
        let mut opponent_names: Vec<Value> = Vec::new();
        if let Some(ps) = by_game.get(&g.id) {
            for p in ps {
                if p.user_id == user_id {
                    my_score = p.score;
                    if p.is_winner.unwrap_or(false) {
                        my_result = "win".to_string();
                    }
                } else {
                    let name = p
                        .display_name
                        .clone()
                        .unwrap_or_else(|| format!("User {}", p.user_id));
                    opponent_names.push(json!(name));
                    if p.is_winner.unwrap_or(false) {
                        my_result = "loss".to_string();
                    }
                }
            }
        }

        let duration_seconds = match (g.started_at, g.finished_at) {
            (Some(s), Some(f)) => Some((f - s).num_seconds()),
            _ => None,
        };

        items.push(json!({
            "id": g.id,
            "game_id": g.game_id,
            "mode": g.mode,
            "result": my_result,
            "score": my_score,
            "opponent_names": opponent_names,
            "finished_at": opt_iso(&g.finished_at),
            "duration_seconds": duration_seconds,
            "tournament_id": g.tournament_id,
        }));
    }

    let page_num = if limit > 0 { offset / limit + 1 } else { 1 };
    let total_pages = if limit > 0 {
        std::cmp::max(1, (total + limit - 1) / limit)
    } else {
        1
    };

    Ok(Json(json!({
        "items": items,
        "total": total,
        "page": page_num,
        "page_size": limit,
        "total_pages": total_pages,
    })))
}

#[derive(sqlx::FromRow)]
struct ScoreRow {
    game_id: String,
    score: i32,
    score_type: String,
}

/// GET /api/game-history/scores (get_game_scores): dict keyed by game_id,
/// authenticated-only (no permission beyond a valid, active user).
async fn get_game_scores(
    State(state): State<AppState>,
    user: CurrentUser,
) -> ApiResult<Json<Value>> {
    let rows: Vec<ScoreRow> = sqlx::query_as(
        "SELECT game_id, score, score_type FROM social.game_high_scores WHERE user_id = $1",
    )
    .bind(user.user.id)
    .fetch_all(&state.db)
    .await?;

    let mut out = Map::new();
    for row in rows {
        out.insert(
            row.game_id,
            json!({"score": row.score, "score_type": row.score_type}),
        );
    }
    Ok(Json(Value::Object(out)))
}
