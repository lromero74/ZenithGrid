//! Read path of app/services/soft_block_service.py for the realized-pnl
//! `by_pair=1` branch: bottom-N pair rankings by 30d realized USD PnL.
//!
//! Worst-first ascending, ties by product_id ascending; pairs with zero
//! in-window closes are absent. Only the read path lives here — the buy
//! gate and config writes are not part of this port.

use std::collections::HashSet;

use chrono::Duration;
use serde_json::{Value, json};
use sqlx::Row;

use crate::AppState;
use crate::error::ApiResult;
use crate::pyfmt::{no_neg_zero, py_round};
use crate::pytime::utcnow;

/// Rolling window (days) for pair rankings. Mirrors SOFT_BLOCK_WINDOW_DAYS.
pub const SOFT_BLOCK_WINDOW_DAYS: i64 = 30;

pub struct PairRank {
    pub product_id: String,
    pub pnl_usd: f64,
    pub rank: i64,
}

/// Worst-first pair rankings. Mirrors `get_pair_rankings`.
pub async fn pair_rankings(db: &sqlx::PgPool, account_id: i64) -> ApiResult<Vec<PairRank>> {
    let cutoff = utcnow() - Duration::days(SOFT_BLOCK_WINDOW_DAYS);
    let rows = sqlx::query(
        "SELECT product_id, COALESCE(SUM(profit_usd), 0.0) AS pnl_usd \
         FROM trading.positions \
         WHERE status = 'closed' AND closed_at IS NOT NULL \
         AND closed_at >= $1 AND account_id = $2 \
         GROUP BY product_id",
    )
    .bind(cutoff)
    .bind(account_id)
    .fetch_all(db)
    .await?;
    let mut ranks: Vec<PairRank> = rows
        .iter()
        .filter_map(|row| {
            let product_id: Option<String> = row.try_get("product_id").unwrap_or(None);
            let product_id = product_id.filter(|s| !s.is_empty())?;
            let pnl: f64 = row.try_get("pnl_usd").unwrap_or(0.0);
            // Python's `or 0.0` normalizes -0.0 to 0.0 before sorting.
            Some(PairRank {
                product_id,
                pnl_usd: no_neg_zero(pnl),
                rank: 0,
            })
        })
        .collect();
    ranks.sort_by(|a, b| {
        a.pnl_usd
            .total_cmp(&b.pnl_usd)
            .then_with(|| a.product_id.cmp(&b.product_id))
    });
    for (i, rank) in ranks.iter_mut().enumerate() {
        rank.rank = i as i64 + 1;
    }
    Ok(ranks)
}

struct SoftBlockConfig {
    enabled: bool,
    n: i64,
}

/// The account's soft-block config row, or None when never set.
/// Mirrors `get_soft_block_config`.
async fn soft_block_config(
    db: &sqlx::PgPool,
    account_id: i64,
) -> ApiResult<Option<SoftBlockConfig>> {
    let row: Option<(bool, i32)> =
        sqlx::query_as("SELECT enabled, n FROM trading.soft_block_config WHERE account_id = $1")
            .bind(account_id)
            .fetch_optional(db)
            .await?;
    Ok(row.map(|(enabled, n)| SoftBlockConfig {
        enabled,
        n: n as i64,
    }))
}

/// Bottom-N blocked pair ids for one account. Mirrors
/// `get_soft_blocked_pairs`: empty when no config row exists, when disabled,
/// or when N=0 (off). Errors propagate — the rebalancer caller fails open to
/// an empty set, exactly like the Python inner fail-open.
pub async fn blocked_product_ids(db: &sqlx::PgPool, account_id: i64) -> ApiResult<HashSet<String>> {
    let cfg = soft_block_config(db, account_id).await?;
    match cfg {
        Some(c) if c.enabled && c.n > 0 => {
            let rankings = pair_rankings(db, account_id).await?;
            Ok(rankings
                .into_iter()
                .take(c.n as usize)
                .map(|r| r.product_id)
                .collect())
        }
        _ => Ok(HashSet::new()),
    }
}

/// The `by_pair=1` response shape. Mirrors the router branch: `blocked` is
/// the configured bottom-N only when a config exists AND is enabled AND
/// n > 0, otherwise every pair is unblocked.
pub async fn realized_by_pair(state: &AppState, account_id: i64) -> ApiResult<Value> {
    let rankings = pair_rankings(&state.db, account_id).await?;
    let cfg = soft_block_config(&state.db, account_id).await?;
    let (enabled, n) = match &cfg {
        Some(c) => (c.enabled, c.n),
        None => (false, 0),
    };
    let blocked: std::collections::HashSet<&str> = if enabled && n > 0 {
        rankings
            .iter()
            .take(n as usize)
            .map(|r| r.product_id.as_str())
            .collect()
    } else {
        std::collections::HashSet::new()
    };
    let pairs: Vec<Value> = rankings
        .iter()
        .map(|r| {
            json!({
                "product_id": r.product_id,
                "pnl_usd": py_round(no_neg_zero(r.pnl_usd), 2),
                "rank": r.rank,
                "blocked": blocked.contains(r.product_id.as_str()),
            })
        })
        .collect();
    Ok(json!({
        "account_id": account_id,
        "enabled": enabled,
        "n": n,
        "window_days": SOFT_BLOCK_WINDOW_DAYS,
        "pairs": pairs,
    }))
}
