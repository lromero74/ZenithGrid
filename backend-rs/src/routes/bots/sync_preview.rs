//! GET /api/bots/{bot_id}/sync-preview: read-only preview of what a manual
//! sync-to-linked would change per sibling (bot_sync_diff in
//! bot_link_service.py). Compares BOT_SYNC_FIELDS plus the trading-pair set.

use std::collections::{BTreeSet, HashMap};

use axum::Json;
use axum::extract::{Path, RawQuery, State};
use serde_json::{Map, Value, json};

use super::readable_bot;
use crate::AppState;
use crate::access::accessible_account_ids;
use crate::auth::CurrentUser;
use crate::error::{ApiError, ApiResult};
use crate::params::Params;
use crate::routes::reports::sync_preview::{
    Fields, Scope, account_display_name, field_diffs, finish_with_scope, sibling_account_names,
};

#[derive(sqlx::FromRow)]
pub(super) struct SyncBot {
    pub(super) id: i32,
    pub(super) account_id: Option<i32>,
    pub(super) description: Option<String>,
    pub(super) strategy_type: Option<String>,
    pub(super) strategy_config: Option<Value>,
    pub(super) product_id: Option<String>,
    pub(super) product_ids: Option<Value>,
    pub(super) split_budget_across_pairs: Option<bool>,
    pub(super) budget_percentage: Option<f64>,
    pub(super) exchange_type: Option<String>,
    pub(super) market_type: Option<String>,
    pub(super) chain_id: Option<i32>,
    pub(super) dex_router: Option<String>,
    pub(super) rpc_url: Option<String>,
    pub(super) wallet_address: Option<String>,
    pub(super) check_interval_seconds: Option<i32>,
    pub(super) bot_rebalancer_enabled: bool,
    pub(super) bot_rebalancer_target_pct: f64,
}

// Runtime state, secrets (wallet private key) and trading state are never selected.
pub(super) const SYNC_BOT_COLUMNS: &str = "id, account_id, description, strategy_type, strategy_config, \
     product_id, product_ids, split_budget_across_pairs, budget_percentage, exchange_type, \
     market_type, chain_id, dex_router, rpc_url, wallet_address, check_interval_seconds, \
     bot_rebalancer_enabled, bot_rebalancer_target_pct";

// BOT_SYNC_FIELDS in bot_link_service.py. A JSON NULL and SQL NULL are both None.
fn bot_fields(b: &SyncBot) -> Fields {
    let json_or_null = |v: &Option<Value>| v.clone().unwrap_or(Value::Null);
    vec![
        ("description", json!(b.description)),
        ("strategy_type", json!(b.strategy_type)),
        ("strategy_config", json_or_null(&b.strategy_config)),
        ("product_id", json!(b.product_id)),
        ("product_ids", json_or_null(&b.product_ids)),
        (
            "split_budget_across_pairs",
            json!(b.split_budget_across_pairs),
        ),
        ("budget_percentage", json!(b.budget_percentage)),
        ("exchange_type", json!(b.exchange_type)),
        ("market_type", json!(b.market_type)),
        ("chain_id", json!(b.chain_id)),
        ("dex_router", json!(b.dex_router)),
        ("rpc_url", json!(b.rpc_url)),
        ("wallet_address", json!(b.wallet_address)),
        ("check_interval_seconds", json!(b.check_interval_seconds)),
        ("bot_rebalancer_enabled", json!(b.bot_rebalancer_enabled)),
        (
            "bot_rebalancer_target_pct",
            json!(b.bot_rebalancer_target_pct),
        ),
    ]
}

/// GET /api/bots/{bot_id}/sync-preview (bot_sync_preview).
pub(super) async fn bot_sync_preview(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let bot_id = p.path_int("bot_id", &raw_bot_id);
    let target = p.query_opt_int("target_bot_id");
    let raw_scope = p.query_opt_str("scope");
    let scope = finish_with_scope(p, raw_scope)?;
    let bot_id = bot_id.expect("validated");
    if scope == Scope::Items {
        return Err(ApiError::bad_request(
            "Bots have no items to sync: scope must be 'all' or 'definition'",
        ));
    }

    let source_row = readable_bot(&state, user.user.id, bot_id)
        .await?
        .ok_or_else(|| ApiError::not_found("Bot not found"))?;
    let Some(group) = source_row
        .link_group_id
        .as_deref()
        .filter(|g| !g.is_empty())
    else {
        return Err(ApiError::bad_request("Bot is not linked to any group"));
    };
    // Read-scoped rows only: a sibling on an account the viewer cannot read
    // must not appear, and siblings must share the source's owner.
    let readable = accessible_account_ids(&state.db, user.user.id).await?;
    let source: SyncBot = sqlx::query_as(&format!(
        "SELECT {SYNC_BOT_COLUMNS} FROM trading.bots WHERE id = $1"
    ))
    .bind(source_row.id)
    .fetch_one(&state.db)
    .await?;
    let mut siblings: Vec<SyncBot> = sqlx::query_as(&format!(
        "SELECT {SYNC_BOT_COLUMNS} FROM trading.bots \
         WHERE link_group_id = $1 AND user_id = $2 AND id <> $3 \
         AND (user_id = $4 OR account_id = ANY($5)) ORDER BY id"
    ))
    .bind(group)
    .bind(source_row.user_id)
    .bind(source.id)
    .bind(user.user.id)
    .bind(&readable)
    .fetch_all(&state.db)
    .await?;
    if let Some(target) = target {
        siblings.retain(|s| i64::from(s.id) == target);
        if siblings.is_empty() {
            return Err(ApiError::not_found(
                "Target bot not found in this link group",
            ));
        }
    }

    let mut ids: Vec<i32> = siblings.iter().map(|s| s.id).collect();
    ids.push(source.id);
    let pairs: Vec<(i32, String)> = sqlx::query_as(
        "SELECT bot_id, product_id FROM trading.bot_products WHERE bot_id = ANY($1)",
    )
    .bind(&ids)
    .fetch_all(&state.db)
    .await?;
    let mut products: HashMap<i32, BTreeSet<String>> = HashMap::new();
    for (bot, product) in pairs {
        products.entry(bot).or_default().insert(product);
    }
    let names = sibling_account_names(
        &state.db,
        &siblings.iter().map(|s| s.account_id).collect::<Vec<_>>(),
    )
    .await?;
    let empty = BTreeSet::new();
    let source_products = products.get(&source.id).unwrap_or(&empty);
    let source_fields = bot_fields(&source);
    let mut out = Map::new();
    for s in &siblings {
        let sibling_products = products.get(&s.id).unwrap_or(&empty);
        let diffs = field_diffs(&source_fields, &bot_fields(s), &[]);
        let added: Vec<&String> = source_products.difference(sibling_products).collect();
        let removed: Vec<&String> = sibling_products.difference(source_products).collect();
        let in_sync = diffs.is_empty() && added.is_empty() && removed.is_empty();
        out.insert(
            s.id.to_string(),
            json!({
                "in_sync": in_sync,
                "field_diffs": diffs,
                "added_pairs": added,
                "removed_pairs": removed,
                "sibling_account_id": s.account_id,
                "sibling_account_name": account_display_name(s.account_id, &names),
            }),
        );
    }
    Ok(Json(Value::Object(out)))
}
