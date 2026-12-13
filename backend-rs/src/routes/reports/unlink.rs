//! POST /api/reports/goals/{goal_id}/unlink and
//! POST /api/reports/schedules/{schedule_id}/unlink (`unlink_goal` /
//! `unlink_schedule` in report_link_service.py), plus the owner-scoped
//! singleton cleanup the bot unlink route shares.
//!
//! The browser's hover-delta cache that v3.68.2 clears after an unlink lives
//! in the frontend (`clearCachedDeltas`); the backend has no preview cache to
//! invalidate, so nothing else happens here.

use axum::Json;
use axum::extract::{Path, State};
use chrono::NaiveDateTime;
use serde_json::Value;
use sqlx::PgConnection;

use super::{
    GOAL_COLUMNS, GoalRow, REPORTS_WRITE, SCHEDULE_COLUMNS, ScheduleRow, get_writable_goal,
    get_writable_schedule, goal_to_dict, path_int, schedule_goal_ids, schedule_to_dict,
};
use crate::AppState;
use crate::auth::{CurrentUser, require_permission};
use crate::error::ApiResult;
use crate::jbody::Errors;
use crate::pytime::utcnow;

/// Link-group tables the unlink routes detach rows from. The name is spliced
/// into SQL, so it is a closed set of literals, never request data.
#[derive(Clone, Copy)]
pub(crate) enum LinkTable {
    Bots,
    Goals,
    Schedules,
}

impl LinkTable {
    fn name(self) -> &'static str {
        match self {
            Self::Bots => "trading.bots",
            Self::Goals => "reporting.report_goals",
            Self::Schedules => "reporting.report_schedules",
        }
    }
}

/// `cleanup_singleton_*_group`: after a row leaves `group`, detach the row
/// left behind when it is the only one remaining. Returns its id if it was
/// detached (goals also detach that row's expense items).
///
/// Scoped to `owner_id` (CLAUDE.md rule 12): only the owner's rows count and
/// only the owner's lone survivor is written. Python counts every row of the
/// group across owners and would also detach another user's survivor.
/// `updated_at` is set explicitly because SQLAlchemy's `onupdate` bumps it on
/// every row Python writes.
pub(crate) async fn detach_lone_survivor(
    conn: &mut PgConnection,
    table: LinkTable,
    group: &str,
    owner_id: i32,
    now: NaiveDateTime,
) -> ApiResult<Option<i32>> {
    let t = table.name();
    let survivor: Option<(i32,)> = sqlx::query_as(&format!(
        "UPDATE {t} SET link_group_id = NULL, updated_at = $3 \
         WHERE link_group_id = $1 AND user_id = $2 \
           AND (SELECT count(*) FROM {t} WHERE link_group_id = $1 AND user_id = $2) = 1 \
         RETURNING id"
    ))
    .bind(group)
    .bind(owner_id)
    .bind(now)
    .fetch_optional(conn)
    .await?;
    Ok(survivor.map(|(id,)| id))
}

/// `UPDATE expense_items SET link_group_id = NULL` for one goal. Python runs
/// this unconditionally, so it also rewrites the items of an unlinked goal.
async fn detach_goal_items(
    conn: &mut PgConnection,
    goal_id: i32,
    now: NaiveDateTime,
) -> ApiResult<()> {
    sqlx::query(
        "UPDATE reporting.expense_items SET link_group_id = NULL, updated_at = $2 \
         WHERE goal_id = $1",
    )
    .bind(goal_id)
    .bind(now)
    .execute(conn)
    .await?;
    Ok(())
}

/// POST /api/reports/goals/{goal_id}/unlink
pub(super) async fn unlink_goal(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, REPORTS_WRITE)?;
    let mut errors = Errors::default();
    let goal_id = path_int(&mut errors, "goal_id", &raw_id);
    errors.finish()?;
    let mut goal = get_writable_goal(&state.db, goal_id.expect("validated"), &user).await?;

    let now = utcnow();
    let old_group = goal.link_group_id.clone();
    let mut tx = state.db.begin().await?;
    // The goal row is only written when it was actually in a group, but its
    // items are always rewritten (Python's UPDATE is unconditional).
    if old_group.is_some() {
        goal = sqlx::query_as::<_, GoalRow>(&format!(
            "UPDATE reporting.report_goals SET link_group_id = NULL, updated_at = $2 \
             WHERE id = $1 RETURNING {GOAL_COLUMNS}"
        ))
        .bind(goal.id)
        .bind(now)
        .fetch_one(&mut *tx)
        .await?;
    }
    detach_goal_items(&mut tx, goal.id, now).await?;
    if let Some(group) = old_group.filter(|group| !group.is_empty())
        && let Some(survivor) =
            detach_lone_survivor(&mut tx, LinkTable::Goals, &group, goal.user_id, now).await?
    {
        detach_goal_items(&mut tx, survivor, now).await?;
    }
    tx.commit().await?;
    // The goal is ungrouped now: no linked accounts, trivially in sync.
    Ok(Json(goal_to_dict(&goal, None, None)?))
}

/// POST /api/reports/schedules/{schedule_id}/unlink
pub(super) async fn unlink_schedule(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
) -> ApiResult<Json<Value>> {
    require_permission(&user, REPORTS_WRITE)?;
    let mut errors = Errors::default();
    let schedule_id = path_int(&mut errors, "schedule_id", &raw_id);
    errors.finish()?;
    let (mut schedule, _) =
        get_writable_schedule(&state.db, schedule_id.expect("validated"), &user).await?;

    let now = utcnow();
    let mut tx = state.db.begin().await?;
    if let Some(group) = schedule.link_group_id.clone() {
        schedule = sqlx::query_as::<_, ScheduleRow>(&format!(
            "UPDATE reporting.report_schedules SET link_group_id = NULL, updated_at = $2 \
             WHERE id = $1 RETURNING {SCHEDULE_COLUMNS}"
        ))
        .bind(schedule.id)
        .bind(now)
        .fetch_one(&mut *tx)
        .await?;
        if !group.is_empty() {
            detach_lone_survivor(&mut tx, LinkTable::Schedules, &group, schedule.user_id, now)
                .await?;
        }
    }
    tx.commit().await?;
    let goal_ids = schedule_goal_ids(&state.db, schedule.id).await?;
    Ok(Json(schedule_to_dict(&schedule, goal_ids, None)))
}
