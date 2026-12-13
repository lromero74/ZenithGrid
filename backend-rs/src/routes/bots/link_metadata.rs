//! Link status for bot list and detail responses.

use std::collections::{BTreeSet, HashMap};

use serde_json::{Value, json};
use sqlx::PgPool;

use super::BotRow;
use crate::error::ApiResult;

type BotLinks = HashMap<(i32, String), (Vec<i32>, bool)>;

/// Batch lookup for the exact owner/group pairs in the authorized response.
/// Account-filtered lists still include metadata for siblings on other accounts.
pub(super) async fn load_bot_links(db: &PgPool, bots: &[BotRow]) -> ApiResult<BotLinks> {
    let (owners, groups): (Vec<_>, Vec<_>) = bots
        .iter()
        .filter_map(|bot| {
            let group = bot
                .link_group_id
                .as_deref()
                .filter(|group| !group.is_empty())?;
            Some((bot.user_id?, group))
        })
        .collect::<BTreeSet<_>>()
        .into_iter()
        .unzip();
    if groups.is_empty() {
        return Ok(HashMap::new());
    }

    // Compare only BOT_SYNC_FIELDS in bot_link_service.py and the sorted
    // junction rows. Runtime state and wallet private keys are never selected.
    let rows = sqlx::query_as::<_, (i32, String, Vec<i32>, bool)>(
        "SELECT b.user_id, b.link_group_id,
                array_remove(array_agg(DISTINCT b.account_id ORDER BY b.account_id), NULL),
                count(DISTINCT ROW(
                    b.description, b.strategy_type,
                    coalesce(b.strategy_config::jsonb, 'null'::jsonb),
                    b.product_id, coalesce(b.product_ids::jsonb, 'null'::jsonb),
                    b.split_budget_across_pairs, b.budget_percentage, b.exchange_type,
                    b.market_type, b.chain_id, b.dex_router, b.rpc_url, b.wallet_address,
                    b.check_interval_seconds, b.bot_rebalancer_enabled, b.bot_rebalancer_target_pct,
                    ARRAY(SELECT p.product_id FROM trading.bot_products p
                          WHERE p.bot_id = b.id ORDER BY p.product_id)
                )) = 1
         FROM trading.bots b
         JOIN unnest($1::integer[], $2::text[]) AS requested(user_id, link_group_id)
           ON b.link_group_id = requested.link_group_id
           AND b.user_id = requested.user_id
         GROUP BY b.user_id, b.link_group_id",
    )
    .bind(&owners)
    .bind(&groups)
    .fetch_all(db)
    .await?;

    Ok(rows
        .into_iter()
        .map(|(owner_id, group, accounts, in_sync)| ((owner_id, group), (accounts, in_sync)))
        .collect())
}

pub(super) fn add_bot_link_metadata(mut response: Value, bot: &BotRow, links: &BotLinks) -> Value {
    let group = bot
        .link_group_id
        .as_deref()
        .filter(|group| !group.is_empty());
    let (accounts, in_sync) = match (bot.user_id, group) {
        (Some(owner_id), Some(group)) => links
            .get(&(owner_id, group.to_owned()))
            .map_or((&[][..], true), |(accounts, in_sync)| {
                (accounts.as_slice(), *in_sync)
            }),
        // An ownerless legacy row cannot authorize sibling reads.
        (None, Some(_)) => (bot.account_id.as_slice(), true),
        (_, None) => (&[][..], true),
    };
    response["linked_account_ids"] = json!(accounts);
    response["in_sync"] = json!(in_sync);
    response
}
