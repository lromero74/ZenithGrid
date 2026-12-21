//! POST /api/bots/{bot_id}/sync-to-linked (`sync_bot_to_linked`, `resolve_bot_sync_targets` and
//! `sync_bot_config` in bot_link_router.py / bot_link_service.py): push this bot's config
//! (BOT_SYNC_FIELDS plus its trading pairs) to the siblings in its link group.
//!
//! Config only, never trading: the enabled/paused state, reserved balances, positions, orders,
//! P&L, secrets and every runtime column stay exactly as they are. Nothing here calls an
//! exchange. Siblings are the SAME owner's bots of the group on accounts the caller may WRITE
//! (rule 12); they are locked `FOR UPDATE` in one transaction, so that one statement's
//! owner/group/write filter is the only thing deciding which rows get written.

use std::collections::BTreeSet;

use axum::Json;
use axum::body::Bytes;
use axum::extract::{Path, State};
use serde_json::{Map, Value, json};
use sqlx::PgConnection;

use super::sync_preview::{SYNC_BOT_COLUMNS, SyncBot, canonical_pairs};
use super::{BOTS_WRITE, add_bot_link_metadata, bot_response, load_bot_links, writable_bot};
use crate::AppState;
use crate::access::manager_account_ids;
use crate::auth::{CurrentUser, require_permission};
use crate::error::{ApiError, ApiResult};
use crate::jbody::{self, Errors};
use crate::pytime::utcnow;
use crate::routes::reports::sync_preview::Scope;
use crate::routes::reports::sync_to_linked::{body_scope, ensure_live_ack, python_json_write};

/// `BotSyncRequest`: `target_bot_id`, `target_account_id`, `acknowledge_live_risk`, `scope`
/// (pydantic field order).
struct BotSyncBody {
    target_bot_id: Option<i64>,
    target_account_id: Option<i64>,
    acknowledge: bool,
    scope: Scope,
}

fn parse_body(errors: &mut Errors, raw: &[u8]) -> Option<BotSyncBody> {
    let obj: Map<String, Value> = jbody::parse_object(raw, errors)?;
    let target_bot_id = jbody::opt_int_present(errors, &obj, "target_bot_id", None, None);
    let target_account_id = jbody::opt_int_present(errors, &obj, "target_account_id", None, None);
    let acknowledge = jbody::opt_bool_default(errors, &obj, "acknowledge_live_risk", false);
    let scope = body_scope(errors, &obj);
    Some(BotSyncBody {
        target_bot_id: target_bot_id?,
        target_account_id: target_account_id?,
        acknowledge: acknowledge?,
        scope: scope?,
    })
}

/// POST /api/bots/{bot_id}/sync-to-linked (sync_bot_to_linked).
pub(super) async fn sync_bot_to_linked(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
    body: Bytes,
) -> ApiResult<Json<Value>> {
    require_permission(&user, BOTS_WRITE)?;
    let mut errors = Errors::default();
    let bot_id = jbody::path_int_param(&mut errors, "bot_id", &raw_bot_id);
    let body = parse_body(&mut errors, &body);
    errors.finish()?;
    let (bot_id, body) = (bot_id.expect("validated"), body.expect("validated"));
    // Bots have no item set apart from the definition: refused before any lookup.
    if body.scope == Scope::Items {
        return Err(ApiError::bad_request(
            "Bots have no items to sync: scope must be 'all' or 'definition'",
        ));
    }

    let source_row = writable_bot(&state, user.user.id, bot_id)
        .await?
        .ok_or_else(|| ApiError::not_found("Bot not found"))?;
    let Some(group) = source_row
        .link_group_id
        .as_deref()
        .filter(|group| !group.is_empty())
    else {
        return Err(ApiError::bad_request("Bot is not linked to any group"));
    };

    let mut tx = state.db.begin().await?;
    let source: SyncBot = sqlx::query_as(&format!(
        "SELECT {SYNC_BOT_COLUMNS} FROM trading.bots WHERE id = $1"
    ))
    .bind(source_row.id)
    .fetch_one(&mut *tx)
    .await?;
    let writable = manager_account_ids(&state.db, user.user.id).await?;
    // `Bot.user_id == source.user_id` is `IS NULL` for an ownerless legacy row, so those group
    // with each other (and the write filter still applies to every one of them).
    let siblings: Vec<SyncBot> = sqlx::query_as(&format!(
        "SELECT {SYNC_BOT_COLUMNS} FROM trading.bots \
         WHERE link_group_id = $1 AND user_id IS NOT DISTINCT FROM $2 AND id <> $3 \
         AND (user_id = $4 OR account_id = ANY($5)) ORDER BY id FOR UPDATE"
    ))
    .bind(group)
    .bind(source_row.user_id)
    .bind(source.id)
    .bind(user.user.id)
    .bind(&writable)
    .fetch_all(&mut *tx)
    .await?;
    let targets = resolve_targets(&siblings, &body)?;
    let accounts: Vec<Option<i32>> = targets.iter().map(|bot| bot.account_id).collect();
    ensure_live_ack(&mut tx, &accounts, body.acknowledge).await?;

    let source_junction: Vec<(String,)> = sqlx::query_as(
        "SELECT product_id FROM trading.bot_products WHERE bot_id = $1 AND NOT deselected",
    )
    .bind(source.id)
    .fetch_all(&mut *tx)
    .await?;
    let pairs = source_pairs(
        &source,
        &source_junction.into_iter().map(|(pair,)| pair).collect(),
    )?;
    let now = utcnow();
    for sibling in &targets {
        write_bot_config(&mut tx, &source, sibling, now).await?;
        reconcile_pairs(&mut tx, sibling.id, &pairs, now).await?;
    }
    // Heal the source's stored mirror too: junction rows beyond its own
    // selected set would otherwise keep reading as drift forever.
    reconcile_pairs(&mut tx, source.id, &pairs, now).await?;
    tx.commit().await?;

    let synced: Vec<i32> = targets.iter().map(|bot| bot.id).collect();
    // The refreshed source, through the same write-scoped lookup as the request's own.
    let bot = writable_bot(&state, user.user.id, i64::from(source_row.id))
        .await?
        .ok_or_else(|| ApiError::not_found("Bot not found"))?;
    // `_bot_link_response` validates the bare ORM row (see unlink): schema-default position
    // counts and the "BTC" default quote currency.
    let links = load_bot_links(&state.db, std::slice::from_ref(&bot)).await?;
    let mut response = bot_response(&bot, &[], 0, 0, 0, 0, false, None)?;
    response["quote_currency"] = json!("BTC");
    let mut response = add_bot_link_metadata(response, &bot, &links);
    response["synced_bot_ids"] = json!(synced);
    Ok(Json(response))
}

/// `resolve_bot_sync_targets` over the writable same-owner siblings: `target_bot_id` wins over
/// `target_account_id` (which must host exactly one), else every sibling.
fn resolve_targets<'a>(siblings: &'a [SyncBot], body: &BotSyncBody) -> ApiResult<Vec<&'a SyncBot>> {
    if let Some(target) = body.target_bot_id {
        let chosen: Vec<&SyncBot> = siblings
            .iter()
            .filter(|bot| i64::from(bot.id) == target)
            .collect();
        if chosen.is_empty() {
            return Err(ApiError::not_found(
                "Target bot not found in this link group or not writable",
            ));
        }
        return Ok(chosen);
    }
    if let Some(account) = body.target_account_id {
        let chosen: Vec<&SyncBot> = siblings
            .iter()
            .filter(|bot| bot.account_id.is_some_and(|id| i64::from(id) == account))
            .collect();
        return match chosen.len() {
            0 => Err(ApiError::not_found("No linked bot on the target account")),
            1 => Ok(chosen),
            _ => Err(ApiError::bad_request(
                "Multiple linked bots on target account — pick target_bot_id",
            )),
        };
    }
    Ok(siblings.iter().collect())
}

/// The pairs the siblings must end up with: the source's canonical
/// selected set (`canonical_pairs` — `product_ids` authoritative,
/// junction rows only as the legacy fallback). A pair Postgres could
/// not store (not a string) is the unhandled 500 Python's insert raises.
fn source_pairs(source: &SyncBot, junction: &BTreeSet<String>) -> ApiResult<BTreeSet<String>> {
    if let Some(Value::Array(items)) = &source.product_ids {
        for item in items {
            if !item.is_string() {
                return Err(ApiError::internal("unstorable trading pair"));
            }
        }
    } else if let Some(value) = &source.product_ids
        && !value.is_null()
    {
        return Err(ApiError::internal("unsupported product_ids"));
    }
    Ok(canonical_pairs(
        &source.product_ids,
        &source.product_id,
        junction,
    ))
}

/// BOT_SYNC_FIELDS onto one sibling. Nothing else is written but `updated_at`.
async fn write_bot_config(
    conn: &mut PgConnection,
    source: &SyncBot,
    sibling: &SyncBot,
    now: chrono::NaiveDateTime,
) -> ApiResult<()> {
    sqlx::query(
        "UPDATE trading.bots SET description = $2, strategy_type = $3, strategy_config = $4, \
         product_id = $5, product_ids = $6, split_budget_across_pairs = $7, \
         budget_percentage = $8, exchange_type = $9, market_type = $10, chain_id = $11, \
         dex_router = $12, rpc_url = $13, wallet_address = $14, check_interval_seconds = $15, \
         bot_rebalancer_enabled = $16, bot_rebalancer_target_pct = $17, updated_at = $18 \
         WHERE id = $1",
    )
    .bind(sibling.id)
    .bind(&source.description)
    .bind(&source.strategy_type)
    .bind(python_json_write(
        &source.strategy_config,
        &sibling.strategy_config,
    ))
    .bind(&source.product_id)
    .bind(python_json_write(&source.product_ids, &sibling.product_ids))
    .bind(source.split_budget_across_pairs)
    // A rebalancer-managed budget is recomputed from the synced anchor
    // (bot_rebalancer_target_pct); copying the live value only churns.
    .bind(if source.bot_rebalancer_enabled {
        sibling.budget_percentage
    } else {
        source.budget_percentage
    })
    .bind(&source.exchange_type)
    .bind(&source.market_type)
    .bind(source.chain_id)
    .bind(&source.dex_router)
    .bind(&source.rpc_url)
    .bind(&source.wallet_address)
    .bind(source.check_interval_seconds)
    .bind(source.bot_rebalancer_enabled)
    .bind(source.bot_rebalancer_target_pct)
    .bind(now)
    .execute(conn)
    .await?;
    Ok(())
}

/// The sibling's selected junction rows become exactly `wanted`: rows
/// beyond it flip to deselected (the deselection memory that stops the
/// pair monitor resurrecting them), missing ones are inserted in
/// sorted order, pairs it already has keep their row.
async fn reconcile_pairs(
    conn: &mut PgConnection,
    bot_id: i32,
    wanted: &BTreeSet<String>,
    now: chrono::NaiveDateTime,
) -> ApiResult<()> {
    let existing: Vec<(String,)> =
        sqlx::query_as("SELECT product_id FROM trading.bot_products WHERE bot_id = $1")
            .bind(bot_id)
            .fetch_all(&mut *conn)
            .await?;
    let existing: BTreeSet<String> = existing.into_iter().map(|(pair,)| pair).collect();
    let wanted_list: Vec<&str> = wanted.iter().map(String::as_str).collect();
    sqlx::query(
        "UPDATE trading.bot_products SET deselected = NOT (product_id = ANY($2)) \
         WHERE bot_id = $1",
    )
    .bind(bot_id)
    .bind(&wanted_list)
    .execute(&mut *conn)
    .await?;
    for pair in wanted.difference(&existing) {
        sqlx::query(
            "INSERT INTO trading.bot_products (bot_id, product_id, created_at) VALUES ($1, $2, $3)",
        )
        .bind(bot_id)
        .bind(pair)
        .bind(now)
        .execute(&mut *conn)
        .await?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn bot(id: i32, account_id: Option<i32>) -> SyncBot {
        SyncBot {
            id,
            account_id,
            description: None,
            strategy_type: None,
            strategy_config: None,
            product_id: None,
            product_ids: None,
            split_budget_across_pairs: None,
            budget_percentage: None,
            exchange_type: None,
            market_type: None,
            chain_id: None,
            dex_router: None,
            rpc_url: None,
            wallet_address: None,
            check_interval_seconds: None,
            bot_rebalancer_enabled: false,
            bot_rebalancer_target_pct: 0.0,
        }
    }

    fn body(bot_id: Option<i64>, account_id: Option<i64>) -> BotSyncBody {
        BotSyncBody {
            target_bot_id: bot_id,
            target_account_id: account_id,
            acknowledge: false,
            scope: Scope::All,
        }
    }

    #[test]
    fn target_bot_id_wins_over_target_account_id_and_zero_is_not_absent() {
        let siblings = [bot(1, Some(7)), bot(2, Some(7)), bot(3, Some(8))];
        let ids = |targets: Vec<&SyncBot>| targets.iter().map(|b| b.id).collect::<Vec<_>>();
        assert_eq!(
            ids(resolve_targets(&siblings, &body(None, None)).unwrap()),
            [1, 2, 3]
        );
        assert_eq!(
            ids(resolve_targets(&siblings, &body(Some(2), Some(8))).unwrap()),
            [2]
        );
        assert_eq!(
            ids(resolve_targets(&siblings, &body(None, Some(8))).unwrap()),
            [3]
        );
        assert!(resolve_targets(&siblings, &body(None, Some(7))).is_err());
        assert!(resolve_targets(&siblings, &body(Some(0), None)).is_err());
        assert!(resolve_targets(&siblings, &body(None, Some(0))).is_err());
    }

    #[test]
    fn pairs_come_from_selected_set_then_legacy_fallbacks() {
        let mut source = bot(1, None);
        source.product_id = Some("SOL-USD".into());
        let empty = BTreeSet::new();
        let pairs = |s: &SyncBot, j: &BTreeSet<String>| {
            source_pairs(s, j).unwrap().into_iter().collect::<Vec<_>>()
        };
        assert_eq!(pairs(&source, &empty), ["SOL-USD"]);
        source.product_ids = Some(json!([]));
        assert_eq!(pairs(&source, &empty), ["SOL-USD"]);
        source.product_ids = Some(json!(["ETH-USD", "BTC-USD", "ETH-USD"]));
        assert_eq!(pairs(&source, &empty), ["BTC-USD", "ETH-USD"]);
        // Stored junction rows beyond the selected set are not config.
        let superset: BTreeSet<String> = ["BTC-USD", "ETH-USD", "GRASS-USDC"]
            .iter()
            .map(|p| p.to_string())
            .collect();
        assert_eq!(pairs(&source, &superset), ["BTC-USD", "ETH-USD"]);
        // Legacy bot with no selected list: junction rows are the set.
        source.product_ids = None;
        source.product_id = None;
        assert_eq!(
            pairs(&source, &superset),
            ["BTC-USD", "ETH-USD", "GRASS-USDC"]
        );
        source.product_ids = Some(json!([1]));
        assert!(source_pairs(&source, &empty).is_err());
        source.product_ids = None;
        source.product_id = Some(String::new());
        assert!(pairs(&source, &empty).is_empty());
    }
}
