//! Link status for bot list and detail responses.

use std::collections::{BTreeSet, HashMap};

use serde_json::{Value, json};
use sqlx::PgPool;

use super::BotRow;
use super::sync_preview::{SYNC_BOT_COLUMNS, SyncBot, bot_fields, canonical_pairs};
use crate::error::ApiResult;
use crate::routes::reports::sync_preview::py_eq;

type BotLinks = HashMap<(i32, String), (Vec<i32>, bool)>;

#[derive(sqlx::FromRow)]
struct LinkBotRow {
    user_id: i32,
    link_group_id: String,
    #[sqlx(flatten)]
    bot: SyncBot,
}

/// Batch lookup for the exact owner/group pairs in the authorized response.
/// Account-filtered lists still include metadata for siblings on other accounts.
///
/// `in_sync` compares BOT_SYNC_FIELDS with `product_ids` as the canonical
/// selected set (junction rows beyond it are stored mirror, not config)
/// and skips `budget_percentage` between rebalancer-managed bots, whose
/// live budget is recomputed from the synced target anchor.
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

    // Runtime state and wallet private keys are never selected.
    let rows: Vec<LinkBotRow> = sqlx::query_as(&format!(
        "SELECT b.user_id, b.link_group_id, {SYNC_BOT_COLUMNS} FROM trading.bots b \
         JOIN unnest($1::integer[], $2::text[]) AS requested(user_id, link_group_id) \
           ON b.link_group_id = requested.link_group_id \
           AND b.user_id = requested.user_id"
    ))
    .bind(&owners)
    .bind(&groups)
    .fetch_all(db)
    .await?;

    let ids: Vec<i32> = rows.iter().map(|row| row.bot.id).collect();
    let pairs: Vec<(i32, String)> = sqlx::query_as(
        "SELECT bot_id, product_id FROM trading.bot_products \
         WHERE bot_id = ANY($1) AND NOT deselected",
    )
    .bind(&ids)
    .fetch_all(db)
    .await?;
    let mut junction: HashMap<i32, BTreeSet<String>> = HashMap::new();
    for (bot, product) in pairs {
        junction.entry(bot).or_default().insert(product);
    }

    let empty = BTreeSet::new();
    let mut by_group: HashMap<(i32, String), Vec<&LinkBotRow>> = HashMap::new();
    for row in &rows {
        by_group
            .entry((row.user_id, row.link_group_id.clone()))
            .or_default()
            .push(row);
    }

    let fields_of = |row: &LinkBotRow| {
        bot_fields(
            &row.bot,
            &canonical_pairs(
                &row.bot.product_ids,
                &row.bot.product_id,
                junction.get(&row.bot.id).unwrap_or(&empty),
            ),
        )
    };

    let mut out: BotLinks = HashMap::new();
    for (key, members) in by_group {
        let accounts: Vec<i32> = members
            .iter()
            .filter_map(|row| row.bot.account_id)
            .collect::<BTreeSet<_>>()
            .into_iter()
            .collect();
        let first = fields_of(members[0]);
        let in_sync = members.iter().skip(1).all(|row| {
            fields_of(row)
                .iter()
                .zip(&first)
                .all(|((name, value), (_, base))| {
                    (*name == "budget_percentage"
                        && row.bot.bot_rebalancer_enabled
                        && members[0].bot.bot_rebalancer_enabled)
                        || py_eq(value, base)
                })
        });
        out.insert(key, (accounts, in_sync));
    }
    Ok(out)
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
