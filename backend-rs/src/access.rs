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
