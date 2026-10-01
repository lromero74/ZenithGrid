//! Port of app/routers/game_history_router.py — the full game-history
//! surface: GET /api/game-history, GET /api/game-history/scores,
//! PUT /api/game-history/scores/{game_id}, GET
//! /api/game-history/user/{user_id}, PUT /api/game-history/visibility, and
//! GET /api/game-history/{game_result_id}.
//!
//! Fidelity notes (checked against the Python source):
//! - Dependency order is permission-first: a caller without
//!   `games:multiplayer` gets 403 even with an invalid path/query/body, and
//!   401 (bad auth) beats everything — the opposite of the donations
//!   confirm/reject routes, whose signatures put the path id first.
//! - `update_game_score` takes a bare `dict` body: missing/`null` is a 422
//!   `missing` on `["body"]`, non-objects a 422 `dict_type`. `score` follows
//!   `isinstance(score, (int, float))`: bools count (`int(True) == 1`),
//!   floats truncate toward zero, strings/`None`/missing are a 400
//!   `"score required"`. Huge scores 500 at the int4 bind (reports.rs
//!   `i32col` convention); a non-string `score_type` 500s in Python
//!   (asyncpg `varchar = integer` operator error) so it 500s here too.
//! - Visibility values are a 3-variant `StrEnum`: any other JSON value
//!   (including numbers) is a 422 `enum` error, also inside
//!   `game_overrides` (loc `["body", "game_overrides", key]`).
//! - Unknown `default_visibility` strings already in the table match no
//!   Python branch and read as allowed; the same fallthrough applies here.
//! - Detail hides non-participants behind the same 404 as a missing row.

use std::collections::HashMap;

use axum::body::Bytes;
use axum::extract::{Path, RawQuery, State};
use axum::routing::{get, put};
use axum::{Json, Router};
use chrono::NaiveDateTime;
use serde_json::{Map, Value, json};

use crate::AppState;
use crate::auth::{CurrentUser, require_permission};
use crate::error::{ApiError, ApiResult};
use crate::jbody::{self, Errors};
use crate::params::{Params, i32col};
use crate::pytime::{isoformat, opt_iso, utcnow};

pub const GAMES_MULTIPLAYER: &str = "games:multiplayer";

pub fn router() -> Router<AppState> {
    Router::new()
        .route("/api/game-history", get(list_own_game_history))
        .route("/api/game-history/scores", get(get_game_scores))
        .route("/api/game-history/scores/{game_id}", put(update_game_score))
        .route(
            "/api/game-history/user/{user_id}",
            get(view_user_game_history),
        )
        .route("/api/game-history/visibility", put(update_visibility))
        .route(
            "/api/game-history/{game_result_id}",
            get(get_game_result_detail),
        )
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

/// Python `int(score)` for a JSON number/bool: bools are ints, floats
/// truncate toward zero, and anything out of i64 range saturates so the
/// int4 bind 500s exactly like asyncpg. Strings, null, and missing are not
/// numbers at all — the caller turns those into the 400.
fn py_score_int(v: &Value) -> Option<i64> {
    match v {
        Value::Bool(b) => Some(i64::from(*b)),
        Value::Number(n) => {
            if let Some(i) = n.as_i64() {
                Some(i)
            } else if let Some(u) = n.as_u64() {
                Some(i64::try_from(u).unwrap_or(i64::MAX))
            } else {
                // Big ints decode as f64, like Python floats: `int()`
                // truncates, overflow raises (a 500 either way).
                n.as_f64().map(|f| {
                    if f.is_finite() {
                        f.trunc() as i64
                    } else {
                        i64::MAX
                    }
                })
            }
        }
        _ => None,
    }
}

/// PUT /api/game-history/scores/{game_id} (update_game_score):
/// authenticated-only; creates the (user, game, score_type) row or keeps /
/// improves the stored best (`fastest_time` minimizes, everything else
/// maximizes).
async fn update_game_score(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(game_id): Path<String>,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    // Bare `dict` body (not a BaseModel): non-object JSON is `dict_type`,
    // not `model_attributes_type` — so this parses locally instead of
    // using `jbody::parse_object`.
    let mut errors = Errors::default();
    let obj: Option<Map<String, Value>> = if body.is_empty() {
        errors.body_missing();
        None
    } else {
        match serde_json::from_slice::<Value>(&body) {
            Ok(Value::Object(m)) => Some(m),
            Ok(Value::Null) => {
                errors.body_missing();
                None
            }
            Ok(other) => {
                errors.push(json!({"type": "dict_type", "loc": ["body"],
                    "msg": "Input should be a valid dictionary", "input": other}));
                None
            }
            Err(e) => {
                errors.push(json!({
                    "type": "json_invalid", "loc": ["body", e.line()],
                    "msg": "JSON decode error", "input": {},
                    "ctx": {"error": e.to_string()},
                }));
                None
            }
        }
    };
    let Some(ref o) = obj else {
        return match errors.finish() {
            Err(e) => Err(e),
            Ok(()) => Err(ApiError::internal("body error")),
        };
    };
    let Some(score) = o.get("score").and_then(py_score_int) else {
        return Err(ApiError::bad_request("score required"));
    };
    // `body.get("score_type", "high_score")` with no validation: a
    // non-string reaches asyncpg, which 500s on the varchar bind.
    let score_type: Option<String> = match o.get("score_type") {
        None => Some("high_score".to_string()),
        Some(Value::String(s)) => Some(s.clone()),
        Some(_) => return Err(ApiError::internal("invalid score_type")),
    };
    let score = i32col(score)?;

    let existing: Option<(i32,)> = sqlx::query_as(
        "SELECT score FROM social.game_high_scores \
         WHERE user_id = $1 AND game_id = $2 AND score_type = $3",
    )
    .bind(user.user.id)
    .bind(&game_id)
    .bind(score_type.as_deref())
    .fetch_optional(&state.db)
    .await?;

    // For fastest_time, lower is better.
    let is_better = match existing {
        Some((prev,)) if score_type.as_deref() == Some("fastest_time") => score < prev,
        Some((prev,)) => score > prev,
        None => true,
    };

    if let Some((prev,)) = existing {
        if !is_better {
            return Ok(Json(
                json!({"game_id": game_id, "score": prev, "updated": false}),
            ));
        }
        sqlx::query(
            "UPDATE social.game_high_scores SET score = $1, updated_at = $2 \
             WHERE user_id = $3 AND game_id = $4 AND score_type = $5",
        )
        .bind(score)
        .bind(utcnow())
        .bind(user.user.id)
        .bind(&game_id)
        .bind(score_type.as_deref())
        .execute(&state.db)
        .await?;
        return Ok(Json(
            json!({"game_id": game_id, "score": score, "updated": true}),
        ));
    }

    sqlx::query(
        "INSERT INTO social.game_high_scores (user_id, game_id, score, score_type) \
         VALUES ($1, $2, $3, $4)",
    )
    .bind(user.user.id)
    .bind(&game_id)
    .bind(score)
    .bind(score_type.as_deref())
    .execute(&state.db)
    .await?;
    Ok(Json(
        json!({"game_id": game_id, "score": score, "updated": true}),
    ))
}

/// `_check_visibility_access`: 403 unless the viewer may see `target_id`'s
/// history under their stored (or default `all_friends`) visibility.
async fn check_visibility_access(
    state: &AppState,
    viewer_id: i32,
    target_id: i32,
) -> ApiResult<()> {
    let vis: Option<(Option<String>,)> = sqlx::query_as(
        "SELECT default_visibility FROM social.game_history_visibility WHERE user_id = $1",
    )
    .bind(target_id)
    .fetch_optional(&state.db)
    .await?;
    let visibility = vis
        .and_then(|(v,)| v)
        .unwrap_or_else(|| "all_friends".to_string());

    if visibility == "private" {
        return Err(ApiError::forbidden("This user's game history is private"));
    }
    if visibility == "all_friends" {
        let friend: Option<(i32,)> = sqlx::query_as(
            "SELECT id FROM social.friendships WHERE user_id = $1 AND friend_id = $2",
        )
        .bind(viewer_id)
        .bind(target_id)
        .fetch_optional(&state.db)
        .await?;
        if friend.is_none() {
            return Err(ApiError::forbidden(
                "You must be friends to view this user's game history",
            ));
        }
    } else if visibility == "opponents_only" {
        let opponent: Option<(i32,)> = sqlx::query_as(
            "SELECT id FROM social.game_result_players WHERE user_id = $1 AND game_result_id IN \
             (SELECT game_result_id FROM social.game_result_players WHERE user_id = $2)",
        )
        .bind(viewer_id)
        .bind(target_id)
        .fetch_optional(&state.db)
        .await?;
        if opponent.is_none() {
            return Err(ApiError::forbidden(
                "You must have played against this user to view their history",
            ));
        }
    }
    Ok(())
}

/// GET /api/game-history/user/{user_id} (view_user_game_history): another
/// user's history behind their visibility gate (own history skips it).
async fn view_user_game_history(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    require_permission(&user, GAMES_MULTIPLAYER)?;
    let mut p = Params::new(query.as_deref());
    let target = p.path_int("user_id", &raw_id);
    // Python: `if game_id:` — an empty string is falsy, same as absent.
    let game_id = p.query_opt_str("game_id").filter(|s| !s.is_empty());
    let limit = p.query_int("limit", 20, Some(1), Some(100));
    let offset = p.query_int("offset", 0, Some(0), None);
    p.finish()?;
    // Huge ids 500 at the integer-column bind (asyncpg int4 overflow in
    // Python) — never saturate (reports.rs `i32col` convention).
    let target_id = i32col(target.expect("validated"))?;

    // The target must be an active user.
    let target_row: Option<(i32,)> =
        sqlx::query_as("SELECT id FROM auth.users WHERE id = $1 AND is_active IS TRUE")
            .bind(target_id)
            .fetch_optional(&state.db)
            .await?;
    if target_row.is_none() {
        return Err(ApiError::not_found("User not found"));
    }

    if target_id != user.user.id {
        check_visibility_access(&state, user.user.id, target_id).await?;
    }

    build_game_history_response(&state, target_id, game_id.as_deref(), limit, offset).await
}

const VISIBILITY_EXPECTED: &str = "'all_friends', 'opponents_only' or 'private'";

/// One `VisibilityOption` value: any JSON value outside the three variants
/// (including numbers) is a pydantic `enum` error.
fn parse_visibility_value(errors: &mut Errors, loc: Vec<Value>, v: &Value) -> Option<String> {
    match v {
        Value::String(s) if s == "all_friends" || s == "opponents_only" || s == "private" => {
            Some(s.clone())
        }
        _ => {
            errors.push(json!({"type": "enum", "loc": loc,
                "msg": format!("Input should be {VISIBILITY_EXPECTED}"),
                "input": v, "ctx": {"expected": VISIBILITY_EXPECTED}}));
            None
        }
    }
}

/// PUT /api/game-history/visibility (update_visibility): upsert the caller's
/// own row and echo it back.
async fn update_visibility(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, GAMES_MULTIPLAYER)?;
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let Some(ref o) = obj else {
        return match errors.finish() {
            Err(e) => Err(e),
            Ok(()) => Err(ApiError::internal("body error")),
        };
    };
    let default_visibility = if let Some(v) = o.get("default_visibility") {
        parse_visibility_value(
            &mut errors,
            vec![json!("body"), json!("default_visibility")],
            v,
        )
    } else {
        errors.push(
            json!({"type": "missing", "loc": ["body", "default_visibility"],
            "msg": "Field required", "input": o}),
        );
        None
    };
    // `Optional[dict[str, VisibilityOption]]`: absent and null both mean
    // None; a non-object is `dict_type`; each value is enum-validated.
    let game_overrides: Option<Option<Map<String, Value>>> = match o.get("game_overrides") {
        None | Some(Value::Null) => Some(None),
        Some(Value::Object(m)) => {
            let mut ok = true;
            for (k, v) in m {
                if parse_visibility_value(
                    &mut errors,
                    vec![json!("body"), json!("game_overrides"), json!(k)],
                    v,
                )
                .is_none()
                {
                    ok = false;
                }
            }
            if ok { Some(Some(m.clone())) } else { None }
        }
        Some(v) => {
            errors.push(
                json!({"type": "dict_type", "loc": ["body", "game_overrides"],
                "msg": "Input should be a valid dictionary", "input": v}),
            );
            None
        }
    };
    errors.finish()?;
    let default_visibility = default_visibility.expect("validated");
    let game_overrides = game_overrides.expect("validated");

    let existing: Option<(i32,)> =
        sqlx::query_as("SELECT id FROM social.game_history_visibility WHERE user_id = $1")
            .bind(user.user.id)
            .fetch_optional(&state.db)
            .await?;
    let overrides_json = game_overrides.clone().map(Value::Object);
    if existing.is_some() {
        sqlx::query(
            "UPDATE social.game_history_visibility \
             SET default_visibility = $1, game_overrides = $2 WHERE user_id = $3",
        )
        .bind(&default_visibility)
        .bind(overrides_json.clone())
        .bind(user.user.id)
        .execute(&state.db)
        .await?;
    } else {
        sqlx::query(
            "INSERT INTO social.game_history_visibility (user_id, default_visibility, game_overrides) \
             VALUES ($1, $2, $3)",
        )
        .bind(user.user.id)
        .bind(&default_visibility)
        .bind(overrides_json.clone())
        .execute(&state.db)
        .await?;
    }

    Ok(Json(json!({
        "default_visibility": default_visibility,
        "game_overrides": overrides_json,
    })))
}

#[derive(sqlx::FromRow)]
struct GameDetailRow {
    id: i32,
    room_id: String,
    game_id: String,
    mode: String,
    started_at: NaiveDateTime,
    finished_at: Option<NaiveDateTime>,
    result_data: Option<Value>,
    tournament_id: Option<i32>,
}

#[derive(sqlx::FromRow)]
struct DetailPlayerRow {
    user_id: i32,
    display_name: Option<String>,
    placement: Option<i32>,
    score: Option<i32>,
    is_winner: Option<bool>,
    stats: Option<Value>,
}

/// GET /api/game-history/{game_result_id} (get_game_result_detail):
/// participants only — anyone else gets the same 404 as a missing row.
async fn get_game_result_detail(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, GAMES_MULTIPLAYER)?;
    let mut p = Params::new(None);
    let result_id = p.path_int("game_result_id", &raw_id);
    p.finish()?;
    // Huge ids 500 at the integer-column bind (asyncpg int4 overflow in
    // Python) — never saturate (reports.rs `i32col` convention).
    let result_id = i32col(result_id.expect("validated"))?;

    let game: Option<GameDetailRow> = sqlx::query_as(
        "SELECT id, room_id, game_id, mode, started_at, finished_at, result_data, tournament_id \
         FROM social.game_results WHERE id = $1",
    )
    .bind(result_id)
    .fetch_optional(&state.db)
    .await?;
    let Some(game) = game else {
        return Err(ApiError::not_found("Game result not found"));
    };

    let participant: Option<(i32,)> = sqlx::query_as(
        "SELECT id FROM social.game_result_players WHERE game_result_id = $1 AND user_id = $2",
    )
    .bind(result_id)
    .bind(user.user.id)
    .fetch_optional(&state.db)
    .await?;
    if participant.is_none() {
        return Err(ApiError::not_found("Game result not found"));
    }

    // Python: `.order_by(GameResultPlayer.placement)` (ASC, Postgres NULLS
    // LAST default) over an inner join to users.
    let players: Vec<DetailPlayerRow> = sqlx::query_as(
        "SELECT p.user_id, u.display_name, p.placement, p.score, p.is_winner, p.stats \
         FROM social.game_result_players p JOIN auth.users u ON u.id = p.user_id \
         WHERE p.game_result_id = $1 ORDER BY p.placement ASC",
    )
    .bind(result_id)
    .fetch_all(&state.db)
    .await?;

    let players: Vec<Value> = players
        .iter()
        .map(|pl| {
            json!({
                "user_id": pl.user_id,
                "display_name": pl.display_name,
                "placement": pl.placement,
                "score": pl.score,
                "is_winner": pl.is_winner,
                "stats": pl.stats,
            })
        })
        .collect();

    Ok(Json(json!({
        "id": game.id,
        "room_id": game.room_id,
        "game_id": game.game_id,
        "mode": game.mode,
        "started_at": isoformat(&game.started_at),
        "finished_at": opt_iso(&game.finished_at),
        "result_data": game.result_data,
        "tournament_id": game.tournament_id,
        "players": players,
    })))
}
