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

/// The bot's selected trading-pair set (`canonical_bot_pairs` in
/// bot_link_service.py): `product_ids` is authoritative and junction rows
/// beyond it (stored-but-unchecked pairs) are not config. Legacy bots
/// with no selected list fall back to junction rows quote-matched
/// against `product_id`, like `Bot.get_trading_pairs`.
pub(super) fn canonical_pairs(
    product_ids: &Option<Value>,
    product_id: &Option<String>,
    junction: &BTreeSet<String>,
) -> BTreeSet<String> {
    let selected: BTreeSet<String> = match product_ids {
        Some(Value::Array(items)) => items
            .iter()
            .filter_map(|item| item.as_str())
            .filter(|pair| !pair.is_empty())
            .map(str::to_string)
            .collect(),
        _ => BTreeSet::new(),
    };
    if !selected.is_empty() {
        return selected;
    }
    let anchor = product_id.as_deref().filter(|pair| !pair.is_empty());
    if !junction.is_empty() {
        if let Some(anchor) = anchor {
            let quote = |pair: &str| {
                pair.rsplit('-')
                    .next()
                    .map(str::to_uppercase)
                    .filter(|q| !q.is_empty())
            };
            let matching: BTreeSet<String> = junction
                .iter()
                .filter(|pair| quote(pair) == quote(anchor))
                .cloned()
                .collect();
            if !matching.is_empty() {
                return matching;
            }
            return BTreeSet::from([anchor.to_string()]);
        }
        return junction.clone();
    }
    anchor.map_or_else(BTreeSet::new, |pair| BTreeSet::from([pair.to_string()]))
}

/// strategy_config keys the budget calculator derives from the account
/// aggregate x budget_percentage (DERIVED_SIZING_KEYS in
/// bot_link_service.py). Per-account outputs, not user config: linked
/// twins legitimately store different values under
/// auto_calculate_order_sizes, so drift compare drops them.
const DERIVED_SIZING_KEYS: [&str; 3] = ["base_order_size", "safety_order_size", "base_order_type"];

pub(super) fn normalized_strategy_config(config: &Option<Value>) -> Value {
    // Mirrors normalized_strategy_config in bot_link_service.py: a
    // missing/non-object config normalizes to the empty object.
    let Some(Value::Object(map)) = config else {
        return Value::Object(Map::new());
    };
    // Python truthiness (bot_link_service.py): any present value other
    // than false/null counts as on; the form writes a real boolean.
    let auto_calc = map
        .get("auto_calculate_order_sizes")
        .is_some_and(|v| v.as_bool().unwrap_or(!v.is_null()));
    if !auto_calc {
        return Value::Object(map.clone());
    }
    Value::Object(
        map.iter()
            .filter(|(k, _)| !DERIVED_SIZING_KEYS.contains(&k.as_str()))
            .map(|(k, v)| (k.clone(), v.clone()))
            .collect(),
    )
}

// BOT_SYNC_FIELDS in bot_link_service.py. A JSON NULL and SQL NULL are both None.
// `product_ids` carries the canonical selected set, never the raw column.
pub(super) fn bot_fields(b: &SyncBot, canonical: &BTreeSet<String>) -> Fields {
    vec![
        ("description", json!(b.description)),
        ("strategy_type", json!(b.strategy_type)),
        (
            "strategy_config",
            normalized_strategy_config(&b.strategy_config),
        ),
        ("product_id", json!(b.product_id)),
        ("product_ids", json!(canonical.iter().collect::<Vec<_>>())),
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
        "SELECT bot_id, product_id FROM trading.bot_products \
         WHERE bot_id = ANY($1) AND NOT deselected",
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
    let source_pairs = canonical_pairs(
        &source.product_ids,
        &source.product_id,
        products.get(&source.id).unwrap_or(&empty),
    );
    let source_fields = bot_fields(&source, &source_pairs);
    // A rebalancer-managed budget is recomputed from the synced anchor
    // (bot_rebalancer_target_pct); post-sync the sibling is managed too.
    let skip: &[&str] = if source.bot_rebalancer_enabled {
        &["budget_percentage"]
    } else {
        &[]
    };
    let mut out = Map::new();
    for s in &siblings {
        let sibling_pairs = canonical_pairs(
            &s.product_ids,
            &s.product_id,
            products.get(&s.id).unwrap_or(&empty),
        );
        let diffs = field_diffs(&source_fields, &bot_fields(s, &sibling_pairs), skip);
        let added: Vec<&String> = source_pairs.difference(&sibling_pairs).collect();
        let removed: Vec<&String> = sibling_pairs.difference(&source_pairs).collect();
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

#[cfg(test)]
mod tests {
    use super::*;

    fn set(pairs: &[&str]) -> BTreeSet<String> {
        pairs.iter().map(|p| p.to_string()).collect()
    }

    #[test]
    fn selected_set_wins_over_stored_junction_superset() {
        // MACD regression: junction carries stored-but-unchecked pairs
        // beyond the selected product_ids; they are not config.
        let json = Some(json!(["ETH-BTC", "SOL-USD"]));
        let junction = set(&["ETH-BTC", "SOL-USD", "GRASS-USDC"]);
        assert_eq!(
            canonical_pairs(&json, &Some("ETH-BTC".into()), &junction),
            set(&["ETH-BTC", "SOL-USD"])
        );
    }

    #[test]
    fn derived_sizing_keys_normalized_under_auto_calculate() {
        // MACD regression (Dec 16 2026): the budget calculator derives
        // base/safety sizes per account, so linked twins store different
        // values minutes after a clean push. Under auto-calculate they
        // are outputs, not config, and must not read as drift.
        let a = Some(json!({
            "auto_calculate_order_sizes": true, "base_order_type": "fixed",
            "base_order_size": 1, "safety_order_size": 1, "max_safety_orders": 5,
        }));
        let b = Some(json!({
            "auto_calculate_order_sizes": true, "base_order_type": "fixed",
            "base_order_size": 2.5432617250656584,
            "safety_order_size": 2.5432617250656584, "max_safety_orders": 5,
        }));
        assert_eq!(
            normalized_strategy_config(&a),
            normalized_strategy_config(&b)
        );

        // User-owned params still differ; auto-calc off keeps sizes.
        let c = Some(json!({
            "auto_calculate_order_sizes": true, "base_order_size": 1,
            "thin_book_exit_mode": "limit_ladder",
        }));
        assert_ne!(
            normalized_strategy_config(&a),
            normalized_strategy_config(&c)
        );
        let manual = Some(json!({"base_order_size": 2.5}));
        assert_eq!(
            normalized_strategy_config(&manual),
            json!({"base_order_size": 2.5})
        );
        assert_eq!(normalized_strategy_config(&None), json!({}));
    }

    #[test]
    fn legacy_junction_fallback_quote_matched() {
        let junction = set(&["BTC-USD", "BTC-USDC", "ETH-USDC"]);
        assert_eq!(
            canonical_pairs(&Some(json!([])), &Some("BTC-USDC".into()), &junction),
            set(&["BTC-USDC", "ETH-USDC"])
        );
        assert_eq!(canonical_pairs(&None, &None, &junction), junction);
        assert_eq!(
            canonical_pairs(&None, &Some("SOL-USD".into()), &BTreeSet::new()),
            set(&["SOL-USD"])
        );
        assert!(canonical_pairs(&None, &None, &BTreeSet::new()).is_empty());
    }
}
