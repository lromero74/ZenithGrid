//! Port of app/routers/tournament_router.py: multiplayer tournaments
//! (POST/GET /api/tournaments, detail, join, leave, start, archive,
//! vote-delete, standings).

use axum::body::Bytes;
use axum::extract::{Path, State};
use axum::http::StatusCode;
use axum::routing::{get, post};
use axum::{Json, Router};
use chrono::NaiveDateTime;
use serde_json::{Value, json};

use crate::AppState;
use crate::auth::{CurrentUser, require_permission};
use crate::error::{ApiError, ApiResult};
use crate::jbody::{self, Errors};
use crate::pytime::{opt_iso, utcnow};

pub const GAMES_MULTIPLAYER: &str = "games:multiplayer";

pub fn router() -> Router<AppState> {
    Router::new()
        .route(
            "/api/tournaments",
            get(list_tournaments).post(create_tournament),
        )
        .route(
            "/api/tournaments/{tournament_id}",
            get(get_tournament_detail),
        )
        .route(
            "/api/tournaments/{tournament_id}/join",
            post(join_tournament),
        )
        .route(
            "/api/tournaments/{tournament_id}/leave",
            post(leave_tournament),
        )
        .route(
            "/api/tournaments/{tournament_id}/start",
            post(start_tournament),
        )
        .route(
            "/api/tournaments/{tournament_id}/archive",
            post(archive_tournament),
        )
        .route(
            "/api/tournaments/{tournament_id}/vote-delete",
            post(vote_delete_tournament),
        )
        .route(
            "/api/tournaments/{tournament_id}/standings",
            get(get_tournament_standings),
        )
}

#[derive(sqlx::FromRow)]
struct TournamentRow {
    id: i32,
    name: String,
    creator_id: i32,
    game_ids: Value,
    config: Option<Value>,
    status: Option<String>,
    created_at: Option<NaiveDateTime>,
    started_at: Option<NaiveDateTime>,
    finished_at: Option<NaiveDateTime>,
}

const TOURNAMENT_COLUMNS: &str = "id, name, creator_id, game_ids, config, status, \
     created_at, started_at, finished_at";

fn status_of(t: &TournamentRow) -> &str {
    t.status.as_deref().unwrap_or("pending")
}

async fn fetch_tournament(state: &AppState, id: i64) -> ApiResult<TournamentRow> {
    let Ok(tid) = i32::try_from(id) else {
        return Err(ApiError::not_found("Tournament not found"));
    };
    let row: Option<TournamentRow> = sqlx::query_as(&format!(
        "SELECT {TOURNAMENT_COLUMNS} FROM social.tournaments WHERE id = $1"
    ))
    .bind(tid)
    .fetch_optional(&state.db)
    .await?;
    row.ok_or_else(|| ApiError::not_found("Tournament not found"))
}

async fn is_participant(state: &AppState, tournament_id: i32, user_id: i32) -> ApiResult<bool> {
    let id: Option<i32> = sqlx::query_scalar(
        "SELECT id FROM social.tournament_players WHERE tournament_id = $1 AND user_id = $2",
    )
    .bind(tournament_id)
    .bind(user_id)
    .fetch_optional(&state.db)
    .await?;
    Ok(id.is_some())
}

/// POST /api/tournaments (create_tournament) -> 200, creator auto-enrolled.
async fn create_tournament(
    State(state): State<AppState>,
    user: CurrentUser,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, GAMES_MULTIPLAYER)?;
    let mut errors = Errors::default();
    let obj = jbody::parse_object(&body, &mut errors);
    let (name, game_ids, config) = match &obj {
        None => (None, None, None),
        Some(o) => {
            let whole = o.clone();
            (
                jbody::req_str_constrained(
                    &mut errors,
                    o,
                    &whole,
                    "name",
                    Some(1),
                    Some(100),
                    None,
                ),
                jbody::req_list_of_str_min(&mut errors, o, &whole, "game_ids", 1),
                jbody::opt_dict(&mut errors, o, "config"),
            )
        }
    };
    errors.finish()?;
    let (name, game_ids, config) = (
        name.expect("validated"),
        game_ids.expect("validated"),
        config.expect("validated"),
    );

    let game_ids_json = Value::Array(game_ids.into_iter().map(Value::String).collect());
    let row: TournamentRow = sqlx::query_as(&format!(
        "INSERT INTO social.tournaments (name, creator_id, game_ids, config, status, created_at) \
         VALUES ($1, $2, $3, $4, 'pending', $5) RETURNING {TOURNAMENT_COLUMNS}"
    ))
    .bind(&name)
    .bind(user.user.id)
    .bind(&game_ids_json)
    .bind(config.map(Value::Object))
    .bind(utcnow())
    .fetch_one(&state.db)
    .await?;

    sqlx::query(
        "INSERT INTO social.tournament_players (tournament_id, user_id, total_score, archived, joined_at) \
         VALUES ($1, $2, 0, FALSE, $3)",
    )
    .bind(row.id)
    .bind(user.user.id)
    .bind(utcnow())
    .execute(&state.db)
    .await?;

    Ok(Json(json!({
        "id": row.id,
        "name": row.name,
        "creator_id": row.creator_id,
        "game_ids": row.game_ids,
        "config": row.config.clone().unwrap_or(Value::Null),
        "status": status_of(&row),
        "created_at": opt_iso(&row.created_at),
    })))
}

/// GET /api/tournaments (list_tournaments): joined, non-archived, newest first.
async fn list_tournaments(
    State(state): State<AppState>,
    user: CurrentUser,
) -> ApiResult<Json<Value>> {
    require_permission(&user, GAMES_MULTIPLAYER)?;
    #[derive(sqlx::FromRow)]
    struct ListRow {
        id: i32,
        name: String,
        creator_id: i32,
        creator_name: Option<String>,
        game_ids: Value,
        status: Option<String>,
        created_at: Option<NaiveDateTime>,
        started_at: Option<NaiveDateTime>,
    }
    let rows: Vec<ListRow> = sqlx::query_as(
        "SELECT t.id, t.name, t.creator_id, u.display_name AS creator_name, t.game_ids, \
         t.status, t.created_at, t.started_at FROM social.tournaments t \
         JOIN auth.users u ON u.id = t.creator_id \
         JOIN social.tournament_players p ON p.tournament_id = t.id \
         WHERE p.user_id = $1 AND p.archived IS FALSE ORDER BY t.created_at DESC",
    )
    .bind(user.user.id)
    .fetch_all(&state.db)
    .await?;

    let ids: Vec<i32> = rows.iter().map(|r| r.id).collect();
    let mut counts: std::collections::HashMap<i32, i64> = std::collections::HashMap::new();
    if !ids.is_empty() {
        let pairs: Vec<(i32, i64)> = sqlx::query_as(
            "SELECT tournament_id, count(*) FROM social.tournament_players \
             WHERE tournament_id = ANY($1) GROUP BY tournament_id",
        )
        .bind(&ids)
        .fetch_all(&state.db)
        .await?;
        for (tid, cnt) in pairs {
            counts.insert(tid, cnt);
        }
    }

    Ok(Json(Value::Array(
        rows.iter()
            .map(|r| {
                json!({
                    "id": r.id,
                    "name": r.name,
                    "creator_id": r.creator_id,
                    "creator_name": r.creator_name,
                    "game_ids": r.game_ids,
                    "status": r.status.as_deref().unwrap_or("pending"),
                    "player_count": counts.get(&r.id).copied().unwrap_or(0),
                    "created_at": opt_iso(&r.created_at),
                    "started_at": opt_iso(&r.started_at),
                })
            })
            .collect(),
    )))
}

/// GET /api/tournaments/{tournament_id}: 404, then 403 for non-participants.
async fn get_tournament_detail(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, GAMES_MULTIPLAYER)?;
    let mut errors = Errors::default();
    let tournament_id = jbody::path_int_param(&mut errors, "tournament_id", &raw_id);
    errors.finish()?;
    let tournament = fetch_tournament(&state, tournament_id.expect("validated")).await?;

    if !is_participant(&state, tournament.id, user.user.id).await? {
        return Err(ApiError::forbidden("Not a participant in this tournament"));
    }

    #[derive(sqlx::FromRow)]
    struct PlayerRow {
        user_id: i32,
        display_name: Option<String>,
        total_score: Option<i32>,
        placement: Option<i32>,
        joined_at: Option<NaiveDateTime>,
    }
    let players: Vec<PlayerRow> = sqlx::query_as(
        "SELECT p.user_id, u.display_name, p.total_score, p.placement, p.joined_at \
         FROM social.tournament_players p JOIN auth.users u ON u.id = p.user_id \
         WHERE p.tournament_id = $1 ORDER BY p.total_score DESC",
    )
    .bind(tournament.id)
    .fetch_all(&state.db)
    .await?;

    Ok(Json(json!({
        "id": tournament.id,
        "name": tournament.name,
        "creator_id": tournament.creator_id,
        "creator_name": creator_name(&state, tournament.creator_id).await?,
        "game_ids": tournament.game_ids,
        "config": tournament.config.clone().unwrap_or(Value::Null),
        "status": status_of(&tournament),
        "player_count": players.len(),
        "created_at": opt_iso(&tournament.created_at),
        "started_at": opt_iso(&tournament.started_at),
        "finished_at": opt_iso(&tournament.finished_at),
        "players": players.iter().map(|p| json!({
            "user_id": p.user_id,
            "display_name": p.display_name,
            "total_score": p.total_score.unwrap_or(0),
            "placement": p.placement,
            "joined_at": opt_iso(&p.joined_at),
        })).collect::<Vec<_>>(),
    })))
}

async fn creator_name(state: &AppState, creator_id: i32) -> ApiResult<Option<String>> {
    let name: Option<String> =
        sqlx::query_scalar("SELECT display_name FROM auth.users WHERE id = $1")
            .bind(creator_id)
            .fetch_optional(&state.db)
            .await?;
    Ok(name)
}

fn path_id(errors: &mut Errors, raw: &str) -> Option<i64> {
    jbody::path_int_param(errors, "tournament_id", raw)
}

/// POST /api/tournaments/{tournament_id}/join.
async fn join_tournament(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, GAMES_MULTIPLAYER)?;
    let mut errors = Errors::default();
    let tournament_id = path_id(&mut errors, &raw_id);
    errors.finish()?;
    let tournament = fetch_tournament(&state, tournament_id.expect("validated")).await?;

    if status_of(&tournament) != "pending" {
        return Err(ApiError::bad_request(
            "Cannot join a tournament that has already started",
        ));
    }
    if is_participant(&state, tournament.id, user.user.id).await? {
        return Err(ApiError {
            status: StatusCode::CONFLICT,
            detail: Value::String("Already joined this tournament".into()),
            bearer_challenge: false,
            retry_after: None,
        });
    }
    sqlx::query(
        "INSERT INTO social.tournament_players (tournament_id, user_id, total_score, archived, joined_at) \
         VALUES ($1, $2, 0, FALSE, $3)",
    )
    .bind(tournament.id)
    .bind(user.user.id)
    .bind(utcnow())
    .execute(&state.db)
    .await?;
    Ok(Json(
        json!({"status": "joined", "tournament_id": tournament.id}),
    ))
}

/// POST /api/tournaments/{tournament_id}/leave.
async fn leave_tournament(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, GAMES_MULTIPLAYER)?;
    let mut errors = Errors::default();
    let tournament_id = path_id(&mut errors, &raw_id);
    errors.finish()?;
    let tournament = fetch_tournament(&state, tournament_id.expect("validated")).await?;

    if status_of(&tournament) != "pending" {
        return Err(ApiError::bad_request(
            "Cannot leave a tournament that has already started",
        ));
    }
    let deleted = sqlx::query(
        "DELETE FROM social.tournament_players WHERE tournament_id = $1 AND user_id = $2",
    )
    .bind(tournament.id)
    .bind(user.user.id)
    .execute(&state.db)
    .await?;
    if deleted.rows_affected() == 0 {
        return Err(ApiError::not_found("Not joined in this tournament"));
    }
    Ok(Json(
        json!({"status": "left", "tournament_id": tournament.id}),
    ))
}

/// POST /api/tournaments/{tournament_id}/start (creator only, >= 2 players).
async fn start_tournament(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, GAMES_MULTIPLAYER)?;
    let mut errors = Errors::default();
    let tournament_id = path_id(&mut errors, &raw_id);
    errors.finish()?;
    let tournament = fetch_tournament(&state, tournament_id.expect("validated")).await?;

    if tournament.creator_id != user.user.id {
        return Err(ApiError::forbidden(
            "Only the tournament creator can start it",
        ));
    }
    if status_of(&tournament) != "pending" {
        return Err(ApiError::bad_request("Tournament is not in pending state"));
    }
    let count: i64 = sqlx::query_scalar(
        "SELECT count(*) FROM social.tournament_players WHERE tournament_id = $1",
    )
    .bind(tournament.id)
    .fetch_one(&state.db)
    .await?;
    if count < 2 {
        return Err(ApiError::bad_request("Need at least 2 players to start"));
    }
    let started_at = utcnow();
    sqlx::query("UPDATE social.tournaments SET status = 'active', started_at = $1 WHERE id = $2")
        .bind(started_at)
        .bind(tournament.id)
        .execute(&state.db)
        .await?;
    Ok(Json(json!({
        "id": tournament.id,
        "status": "active",
        "started_at": crate::pytime::isoformat(&started_at),
    })))
}

/// POST /api/tournaments/{tournament_id}/archive (hide from own list).
async fn archive_tournament(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, GAMES_MULTIPLAYER)?;
    let mut errors = Errors::default();
    let tournament_id = path_id(&mut errors, &raw_id);
    errors.finish()?;
    let tournament_id = tournament_id.expect("validated");
    let Ok(tid) = i32::try_from(tournament_id) else {
        return Err(ApiError::not_found("Not a participant in this tournament"));
    };

    let updated = sqlx::query(
        "UPDATE social.tournament_players SET archived = TRUE \
         WHERE tournament_id = $1 AND user_id = $2",
    )
    .bind(tid)
    .bind(user.user.id)
    .execute(&state.db)
    .await?;
    if updated.rows_affected() == 0 {
        return Err(ApiError::not_found("Not a participant in this tournament"));
    }
    Ok(Json(json!({"status": "archived", "tournament_id": tid})))
}

/// POST /api/tournaments/{tournament_id}/vote-delete (majority deletes).
async fn vote_delete_tournament(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, GAMES_MULTIPLAYER)?;
    let mut errors = Errors::default();
    let tournament_id = path_id(&mut errors, &raw_id);
    errors.finish()?;
    let tournament = fetch_tournament(&state, tournament_id.expect("validated")).await?;

    if !is_participant(&state, tournament.id, user.user.id).await? {
        return Err(ApiError::not_found("Not a participant in this tournament"));
    }
    let existing: Option<i32> = sqlx::query_scalar(
        "SELECT id FROM social.tournament_delete_votes WHERE tournament_id = $1 AND user_id = $2",
    )
    .bind(tournament.id)
    .bind(user.user.id)
    .fetch_optional(&state.db)
    .await?;
    if existing.is_some() {
        return Err(ApiError {
            status: StatusCode::CONFLICT,
            detail: Value::String("Already voted to delete".into()),
            bearer_challenge: false,
            retry_after: None,
        });
    }
    sqlx::query(
        "INSERT INTO social.tournament_delete_votes (tournament_id, user_id, voted_at) \
         VALUES ($1, $2, $3)",
    )
    .bind(tournament.id)
    .bind(user.user.id)
    .bind(utcnow())
    .execute(&state.db)
    .await?;

    let votes: i64 = sqlx::query_scalar(
        "SELECT count(*) FROM social.tournament_delete_votes WHERE tournament_id = $1",
    )
    .bind(tournament.id)
    .fetch_one(&state.db)
    .await?;
    let players: i64 = sqlx::query_scalar(
        "SELECT count(*) FROM social.tournament_players WHERE tournament_id = $1",
    )
    .bind(tournament.id)
    .fetch_one(&state.db)
    .await?;
    let needed = players / 2 + 1;
    if votes >= needed {
        sqlx::query("DELETE FROM social.tournament_delete_votes WHERE tournament_id = $1")
            .bind(tournament.id)
            .execute(&state.db)
            .await?;
        sqlx::query("DELETE FROM social.tournament_players WHERE tournament_id = $1")
            .bind(tournament.id)
            .execute(&state.db)
            .await?;
        sqlx::query("DELETE FROM social.tournaments WHERE id = $1")
            .bind(tournament.id)
            .execute(&state.db)
            .await?;
        return Ok(Json(
            json!({"votes": votes, "needed": needed, "deleted": true}),
        ));
    }
    Ok(Json(
        json!({"votes": votes, "needed": needed, "deleted": false}),
    ))
}

/// GET /api/tournaments/{tournament_id}/standings (participants only).
async fn get_tournament_standings(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, GAMES_MULTIPLAYER)?;
    let mut errors = Errors::default();
    let tournament_id = path_id(&mut errors, &raw_id);
    errors.finish()?;
    let tournament = fetch_tournament(&state, tournament_id.expect("validated")).await?;

    if !is_participant(&state, tournament.id, user.user.id).await? {
        return Err(ApiError::forbidden("Not a participant in this tournament"));
    }
    #[derive(sqlx::FromRow)]
    struct StandingRow {
        user_id: i32,
        display_name: Option<String>,
        total_score: Option<i32>,
        placement: Option<i32>,
    }
    let rows: Vec<StandingRow> = sqlx::query_as(
        "SELECT p.user_id, u.display_name, p.total_score, p.placement \
         FROM social.tournament_players p JOIN auth.users u ON u.id = p.user_id \
         WHERE p.tournament_id = $1 ORDER BY p.total_score DESC",
    )
    .bind(tournament.id)
    .fetch_all(&state.db)
    .await?;
    Ok(Json(Value::Array(
        rows.iter()
            .enumerate()
            .map(|(idx, r)| {
                json!({
                    "rank": idx + 1,
                    "user_id": r.user_id,
                    "display_name": r.display_name,
                    "total_score": r.total_score.unwrap_or(0),
                    "placement": r.placement,
                })
            })
            .collect(),
    )))
}
