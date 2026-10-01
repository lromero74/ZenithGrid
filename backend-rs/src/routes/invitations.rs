//! Port of the `/api/invitations/*` endpoints in
//! app/accounts_routers/account_sharing_router.py (user-scoped inbound
//! invitation operations backed by services/account/account_sharing_service.py).
//!
//! The account-scoped `/api/accounts/{id}/sharing/*` endpoints belong to a
//! sibling port and are not touched here. Every token-state failure collapses
//! to the generic 400, exactly like Python.

use axum::extract::{Path, State};
use axum::routing::{get, post};
use axum::{Json, Router};
use chrono::NaiveDateTime;
use serde_json::{Value, json};

use crate::AppState;
use crate::auth::CurrentUser;
use crate::error::{ApiError, ApiResult};
use crate::pytime::{opt_iso, utcnow};
use crate::ratelimit::check_user_rate_limit;

/// Generic token error: concrete states (expired, declined, email mismatch)
/// intentionally collapse to avoid leaking token state to enumeration.
const INVITATION_ERROR: &str = "Invalid or expired invitation.";

pub fn router() -> Router<AppState> {
    Router::new()
        .route("/api/invitations/pending", get(list_pending))
        .route("/api/invitations/preview/{token}", get(preview))
        .route("/api/invitations/{token}/accept", post(accept))
        .route("/api/invitations/{token}/decline", post(decline))
}

#[derive(sqlx::FromRow)]
struct InvitationRow {
    id: i32,
    account_id: i32,
    invited_email: String,
    invited_by_user_id: i32,
    role: String,
    token: String,
    expires_at: NaiveDateTime,
    accepted_at: Option<NaiveDateTime>,
    declined_at: Option<NaiveDateTime>,
    revoked_at: Option<NaiveDateTime>,
}

const INVITATION_COLUMNS: &str = "id, account_id, invited_email, invited_by_user_id, \
    role, token, expires_at, accepted_at, declined_at, revoked_at";

impl InvitationRow {
    fn is_pending(&self, now: &NaiveDateTime) -> bool {
        self.accepted_at.is_none()
            && self.declined_at.is_none()
            && self.revoked_at.is_none()
            && self.expires_at > *now
    }
}

async fn pending_invitation(state: &AppState, token: &str) -> ApiResult<Option<InvitationRow>> {
    Ok(sqlx::query_as::<_, InvitationRow>(&format!(
        "SELECT {INVITATION_COLUMNS} FROM auth.account_invitations WHERE token = $1"
    ))
    .bind(token)
    .fetch_optional(&state.db)
    .await?)
}

async fn account_display_name(state: &AppState, account_id: i32) -> ApiResult<String> {
    let row: Option<(Option<String>, Option<String>)> =
        sqlx::query_as("SELECT name, type FROM trading.accounts WHERE id = $1")
            .bind(account_id)
            .fetch_optional(&state.db)
            .await?;
    Ok(match row {
        Some((name, kind)) => {
            let label = if kind.as_deref() == Some("cex") {
                "CEX"
            } else {
                "DEX"
            };
            format!("{} ({label})", name.unwrap_or_default())
        }
        None => "Unknown Account".to_string(),
    })
}

async fn inviter_display(state: &AppState, user_id: i32) -> ApiResult<String> {
    let row: Option<(Option<String>, String)> =
        sqlx::query_as("SELECT display_name, email FROM auth.users WHERE id = $1")
            .bind(user_id)
            .fetch_optional(&state.db)
            .await?;
    Ok(match row {
        Some((display, email)) => display.unwrap_or(email),
        None => "Unknown".to_string(),
    })
}

async fn log_event(
    state: &AppState,
    account_id: i32,
    actor_user_id: i32,
    event_type: &str,
    new_role: Option<&str>,
    notes: Option<&str>,
) -> ApiResult<()> {
    sqlx::query(
        "INSERT INTO auth.account_membership_events \
         (account_id, actor_user_id, target_user_id, event_type, old_role, new_role, notes, created_at) \
         VALUES ($1, $2, NULL, $3, NULL, $4, $5, $6)",
    )
    .bind(account_id)
    .bind(actor_user_id)
    .bind(event_type)
    .bind(new_role)
    .bind(notes)
    .bind(utcnow())
    .execute(&state.db)
    .await?;
    Ok(())
}

/// GET /api/invitations/pending -> list_pending_invitations_for_user
async fn list_pending(State(state): State<AppState>, user: CurrentUser) -> ApiResult<Json<Value>> {
    let normalized = user.user.email.to_lowercase().trim().to_string();
    let now = utcnow();
    let rows: Vec<InvitationRow> = sqlx::query_as::<_, InvitationRow>(&format!(
        "SELECT {INVITATION_COLUMNS} FROM auth.account_invitations \
         WHERE invited_email = $1 AND accepted_at IS NULL AND declined_at IS NULL \
         AND revoked_at IS NULL AND expires_at > $2"
    ))
    .bind(&normalized)
    .bind(now)
    .fetch_all(&state.db)
    .await?;
    let mut out = Vec::with_capacity(rows.len());
    for inv in rows {
        out.push(json!({
            "token": inv.token,
            "account_name": account_display_name(&state, inv.account_id).await?,
            "invited_by": inviter_display(&state, inv.invited_by_user_id).await?,
            "role": inv.role,
            "expires_at": opt_iso(&Some(inv.expires_at)),
        }));
    }
    Ok(Json(Value::Array(out)))
}

/// GET /api/invitations/preview/{token} -> preview_invitation
async fn preview(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(token): Path<String>,
) -> ApiResult<Json<Value>> {
    check_user_rate_limit(
        user.user.id,
        "invitation_action",
        30,
        3600.0,
        "Too many requests. Please try again later.",
    )?;
    let now = utcnow();
    let inv = pending_invitation(&state, &token).await?;
    let Some(inv) = inv.filter(|i| i.is_pending(&now)) else {
        return Err(ApiError::bad_request(INVITATION_ERROR));
    };
    if inv.invited_email.to_lowercase() != user.user.email.to_lowercase() {
        return Err(ApiError::bad_request(INVITATION_ERROR));
    }
    Ok(Json(json!({
        "invitation_id": inv.id,
        "account_name": account_display_name(&state, inv.account_id).await?,
        "invited_by": inviter_display(&state, inv.invited_by_user_id).await?,
        "role": inv.role,
        "expires_at": opt_iso(&Some(inv.expires_at)),
    })))
}

/// POST /api/invitations/{token}/accept -> accept_invitation
async fn accept(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(token): Path<String>,
) -> ApiResult<Json<Value>> {
    check_user_rate_limit(
        user.user.id,
        "invitation_action",
        30,
        3600.0,
        "Too many requests. Please try again later.",
    )?;
    let now = utcnow();
    let inv = pending_invitation(&state, &token).await?;
    let Some(inv) = inv.filter(|i| i.is_pending(&now)) else {
        return Err(ApiError::bad_request(INVITATION_ERROR));
    };
    if inv.invited_email.to_lowercase() != user.user.email.to_lowercase() {
        return Err(ApiError::bad_request(INVITATION_ERROR));
    }
    sqlx::query(
        "INSERT INTO auth.account_memberships \
         (account_id, user_id, role, invited_by_user_id, joined_at, expires_at) \
         VALUES ($1, $2, $3, $4, $5, NULL)",
    )
    .bind(inv.account_id)
    .bind(user.user.id)
    .bind(&inv.role)
    .bind(inv.invited_by_user_id)
    .bind(utcnow())
    .execute(&state.db)
    .await?;
    sqlx::query("UPDATE auth.account_invitations SET accepted_at = $1 WHERE id = $2")
        .bind(utcnow())
        .bind(inv.id)
        .execute(&state.db)
        .await?;
    log_event(
        &state,
        inv.account_id,
        user.user.id,
        "accepted",
        Some(&inv.role),
        None,
    )
    .await?;
    Ok(Json(json!({
        "message": "Invitation accepted. Welcome to the account!",
        "role": inv.role,
    })))
}

/// POST /api/invitations/{token}/decline -> decline_invitation
async fn decline(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(token): Path<String>,
) -> ApiResult<Json<Value>> {
    check_user_rate_limit(
        user.user.id,
        "invitation_action",
        30,
        3600.0,
        "Too many requests. Please try again later.",
    )?;
    let now = utcnow();
    let inv = pending_invitation(&state, &token).await?;
    let Some(inv) = inv.filter(|i| i.is_pending(&now)) else {
        return Err(ApiError::bad_request(INVITATION_ERROR));
    };
    if inv.invited_email.to_lowercase() != user.user.email.to_lowercase() {
        return Err(ApiError::bad_request(INVITATION_ERROR));
    }
    sqlx::query("UPDATE auth.account_invitations SET declined_at = $1 WHERE id = $2")
        .bind(utcnow())
        .bind(inv.id)
        .execute(&state.db)
        .await?;
    log_event(
        &state,
        inv.account_id,
        user.user.id,
        "declined",
        Some(&inv.role),
        None,
    )
    .await?;
    Ok(Json(json!({"message": "Invitation declined"})))
}
