//! Port of app/services/account/account_access.py (multi-user account access).

use sqlx::PgPool;

use crate::error::ApiError;

/// Accounts the user can read (any role): owned, or an active (non-expired)
/// membership. `accessible_account_ids`.
pub async fn accessible_account_ids(db: &PgPool, user_id: i32) -> Result<Vec<i32>, ApiError> {
    let rows: Vec<(i32,)> = sqlx::query_as(
        "SELECT a.id FROM trading.accounts a WHERE a.user_id = $1 OR a.id IN ( \
           SELECT m.account_id FROM auth.account_memberships m \
           WHERE m.user_id = $1 AND (m.expires_at IS NULL \
             OR m.expires_at > (now() AT TIME ZONE 'utc')))",
    )
    .bind(user_id)
    .fetch_all(db)
    .await?;
    Ok(rows.into_iter().map(|(id,)| id).collect())
}

/// Accounts the user can write to: owned, or an active manager membership.
/// `manager_account_ids` (gates mutating bot/automation endpoints).
pub async fn manager_account_ids(db: &PgPool, user_id: i32) -> Result<Vec<i32>, ApiError> {
    let rows: Vec<(i32,)> = sqlx::query_as(
        "SELECT a.id FROM trading.accounts a WHERE a.user_id = $1 OR a.id IN ( \
           SELECT m.account_id FROM auth.account_memberships m \
           WHERE m.user_id = $1 AND m.role = 'manager' AND (m.expires_at IS NULL \
             OR m.expires_at > (now() AT TIME ZONE 'utc')))",
    )
    .bind(user_id)
    .fetch_all(db)
    .await?;
    Ok(rows.into_iter().map(|(id,)| id).collect())
}

/// Accounts the user owns (`owned_account_ids`).
pub async fn owned_account_ids(db: &PgPool, user_id: i32) -> Result<Vec<i32>, ApiError> {
    let rows: Vec<(i32,)> = sqlx::query_as("SELECT id FROM trading.accounts WHERE user_id = $1")
        .bind(user_id)
        .fetch_all(db)
        .await?;
    Ok(rows.into_iter().map(|(id,)| id).collect())
}

/// `wealth_account_ids`: a pinned account must be accessible (else the
/// caller's PermissionError -> 403); unpinned = owned accounts only.
pub async fn wealth_account_ids(
    db: &PgPool,
    user_id: i32,
    account_id: Option<i64>,
) -> Result<Option<Vec<i32>>, ApiError> {
    match account_id {
        Some(id) => {
            let accessible = accessible_account_ids(db, user_id).await?;
            Ok(i32::try_from(id)
                .ok()
                .filter(|id| accessible.contains(id))
                .map(|id| vec![id]))
        }
        None => Ok(Some(owned_account_ids(db, user_id).await?)),
    }
}
