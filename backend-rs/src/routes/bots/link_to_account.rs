//! POST /api/bots/{bot_id}/link-to-account (`link_bot_to_account` in bot_link_router.py and
//! `clone_bot_to_account(link=True)` in bot_link_service.py): create a linked config twin of a bot
//! on another account.
//!
//! The twin is stopped, holds no reserved capital, never gets the source's wallet private key or
//! webhook secret (a fresh webhook token is issued only when the source had one), and joins the
//! source's link group (created on the SOURCE when it has none). Nothing here trades or calls an
//! exchange.
//!
//! Ownership (CLAUDE.md rule 12): the caller needs write access to the source bot and to the
//! target account (owner, or active manager membership), and the twin belongs to the TARGET
//! account's owner, not the caller (an ownerless target account falls back to the caller). Bot
//! names are unique per owner, across all of the owner's accounts.
//!
//! Source row, group, name search, twin and trading pairs are written in ONE transaction: a
//! failure at any step (409 too many copies, an unstorable pair) leaves no twin and no new group.
//! The response is built after the commit, exactly like Python, so a legacy source whose twin
//! cannot pass `BotResponse` validation (NULL name / strategy_type, a pair list holding non-strings)
//! is a 500 with the twin kept.
//!
//! Known, deliberate difference: a `product_ids` JSON value that is not a list (string, number,
//! object) is something no route can store; Python iterates a string's characters or an object's
//! keys (or raises on a number). This port refuses it with a 500 instead of inventing pairs.

use std::collections::HashSet;

use axum::Json;
use axum::body::Bytes;
use axum::extract::{Path, State};
use axum::http::StatusCode;
use axum::response::{IntoResponse, Response};
use serde_json::{Value, json};
use sqlx::PgConnection;

use super::sync_preview::{SYNC_BOT_COLUMNS, SyncBot};
use super::{
    BOT_COLUMNS, BOTS_WRITE, BotRow, add_bot_link_metadata, bot_response, id_i32, load_bot_links,
    new_webhook_token, with_default_quote, writable_bot,
};
use crate::AppState;
use crate::access::manager_account_ids;
use crate::auth::{CurrentUser, require_permission};
use crate::error::{ApiError, ApiResult};
use crate::jbody::{self, Errors};
use crate::pyfmt::py_truthy;
use crate::pytime::utcnow;
use crate::routes::reports::sync_to_linked::ensure_live_ack;

/// `unique_copied_name`'s `max_len`.
const MAX_NAME_LEN: usize = 200;
/// `range(1, 10000)` in `unique_copied_name`.
const MAX_COPY_ATTEMPTS: u32 = 9999;
/// SQLAlchemy column defaults fire for an explicit `None`: `Bot.product_id`'s default.
const DEFAULT_PRODUCT_ID: &str = "ETH-BTC";
/// ...and `Bot.check_interval_seconds`'s.
const DEFAULT_CHECK_INTERVAL_SECONDS: i32 = 300;

/// `BotLinkRequest`: `target_account_id` (required), `acknowledge_live_risk` (pydantic field order).
struct LinkBody {
    target_account_id: i64,
    acknowledge: bool,
}

fn parse_body(errors: &mut Errors, raw: &[u8]) -> Option<LinkBody> {
    let obj = jbody::parse_object(raw, errors)?;
    let target_account_id = jbody::req_int(errors, &obj, &obj, "target_account_id", None, None);
    let acknowledge = jbody::opt_bool_default(errors, &obj, "acknowledge_live_risk", false);
    Some(LinkBody {
        target_account_id: target_account_id?,
        acknowledge: acknowledge?,
    })
}

/// The target account columns the checks and the twin need.
#[derive(sqlx::FromRow)]
struct TargetAccount {
    id: i32,
    user_id: Option<i32>,
    is_active: Option<bool>,
}

/// The source row as `clone_bot_to_account` reads it: the synced config plus name, link group and
/// webhook token. The wallet private key is never selected.
#[derive(sqlx::FromRow)]
struct LinkSource {
    #[sqlx(flatten)]
    config: SyncBot,
    name: Option<String>,
    link_group_id: Option<String>,
    webhook_token: Option<String>,
}

/// POST /api/bots/{bot_id}/link-to-account (link_bot_to_account) -> 201.
pub(super) async fn link_bot_to_account(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_bot_id): Path<String>,
    body: Bytes,
) -> ApiResult<Response> {
    require_permission(&user, BOTS_WRITE)?;
    let mut errors = Errors::default();
    let bot_id = jbody::path_int_param(&mut errors, "bot_id", &raw_bot_id);
    let body = parse_body(&mut errors, &body);
    errors.finish()?;
    let (bot_id, body) = (bot_id.expect("validated"), body.expect("validated"));

    let source = writable_bot(&state, user.user.id, bot_id)
        .await?
        .ok_or_else(|| ApiError::not_found("Bot not found"))?;
    // Only accounts the caller may WRITE (owned, or active manager membership): an observer, an
    // expired manager, another user's account and a superuser without a membership are all 404.
    let writable = manager_account_ids(&state.db, user.user.id).await?;
    let target: TargetAccount = sqlx::query_as(
        "SELECT id, user_id, is_active FROM trading.accounts WHERE id = $1 AND id = ANY($2)",
    )
    .bind(id_i32(body.target_account_id)?)
    .bind(&writable)
    .fetch_optional(&state.db)
    .await?
    .ok_or_else(|| ApiError::not_found("Target account not found or not accessible"))?;
    if source.account_id == Some(target.id) {
        return Err(ApiError::bad_request(
            "Target account must be different from source account",
        ));
    }
    if !target.is_active.unwrap_or(false) {
        return Err(ApiError::bad_request("Target account is inactive"));
    }
    let write_uid = target.user_id.unwrap_or(user.user.id);

    let mut tx = state.db.begin().await?;
    ensure_live_ack(&mut tx, &[Some(target.id)], body.acknowledge).await?;
    let twin = clone_bot_to_account(&mut tx, source.id, target.id, write_uid).await?;
    tx.commit().await?;
    tracing::info!(
        "Linked bot {} to account {} as bot {}",
        source.id,
        target.id,
        twin.id
    );

    // `BotResponse.product_ids` is `Optional[List[str]]`: a pair list holding anything but strings
    // (falsy junk the junction insert skipped) fails that validation AFTER the commit, so Python
    // answers 500 and the twin stays.
    if let Some(Value::Array(items)) = &twin.product_ids
        && items.iter().any(|item| !item.is_string())
    {
        return Err(ApiError::internal("bot row failed BotResponse validation"));
    }

    // `_bot_link_response` validates the bare ORM row: schema-default position counts and the
    // "BTC" default quote currency; the webhook secret is revealed (fresh issuance).
    let links = load_bot_links(&state.db, std::slice::from_ref(&twin)).await?;
    let response = with_default_quote(bot_response(&twin, &[], 0, 0, 0, 0, true, None)?);
    Ok((
        StatusCode::CREATED,
        Json(add_bot_link_metadata(response, &twin, &links)),
    )
        .into_response())
}

/// `clone_bot_to_account(link=True)`: lock the source, give it a link group when it has none, and
/// insert the twin (stopped, zeroed) with its trading-pair rows. Runs inside the caller's
/// transaction.
async fn clone_bot_to_account(
    conn: &mut PgConnection,
    source_id: i32,
    target_account_id: i32,
    write_uid: i32,
) -> ApiResult<BotRow> {
    // Locked so two concurrent links of an ungrouped source cannot each mint a different group.
    let source: LinkSource = sqlx::query_as(&format!(
        "SELECT {SYNC_BOT_COLUMNS}, name, link_group_id, webhook_token \
         FROM trading.bots WHERE id = $1 FOR UPDATE"
    ))
    .bind(source_id)
    .fetch_one(&mut *conn)
    .await?;
    let now = utcnow();

    // An empty group string is falsy in Python: it counts as no group.
    let group = match source.link_group_id.as_deref().filter(|g| !g.is_empty()) {
        Some(group) => group.to_string(),
        None => {
            let group = uuid::Uuid::new_v4().simple().to_string();
            sqlx::query(
                "UPDATE trading.bots SET link_group_id = $2, updated_at = $3 WHERE id = $1",
            )
            .bind(source.config.id)
            .bind(&group)
            .bind(now)
            .execute(&mut *conn)
            .await?;
            group
        }
    };

    let existing: Vec<(Option<String>,)> =
        sqlx::query_as("SELECT name FROM trading.bots WHERE user_id = $1")
            .bind(write_uid)
            .fetch_all(&mut *conn)
            .await?;
    let name = copied_name(
        source.name.as_deref(),
        &existing.into_iter().map(|(name,)| name).collect::<Vec<_>>(),
    )?;
    let (product_ids, pairs) = twin_pairs(&source.config)?;

    let cfg = &source.config;
    // A fresh secret only when the source had a (non-empty) one; never the source's.
    let webhook_token = source
        .webhook_token
        .as_deref()
        .filter(|token| !token.is_empty())
        .map(|_| new_webhook_token());
    // `clone_bot_to_account` copies the config and leaves every runtime / secret column at its
    // default: the wallet private key stays NULL, reserved balances 0, stopped. Python column
    // defaults fire for None (check interval, pair, exchange, budget flags).
    let twin: BotRow = sqlx::query_as(&format!(
        "INSERT INTO trading.bots (name, description, user_id, account_id, strategy_type, \
         strategy_config, product_id, product_ids, split_budget_across_pairs, budget_percentage, \
         exchange_type, market_type, chain_id, dex_router, rpc_url, wallet_address, \
         check_interval_seconds, bot_rebalancer_enabled, bot_rebalancer_target_pct, \
         webhook_token, reserved_btc_balance, reserved_usd_balance, reserved_usd_for_longs, \
         reserved_btc_for_shorts, is_active, seasonality_paused, total_running_seconds, \
         created_at, updated_at, link_group_id) \
         VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18, \
         $19, $20, 0.0, 0.0, 0.0, 0.0, FALSE, FALSE, 0.0, $21, $21, $22) \
         RETURNING {BOT_COLUMNS}"
    ))
    .bind(&name)
    .bind(&cfg.description)
    .bind(write_uid)
    .bind(target_account_id)
    .bind(&cfg.strategy_type)
    .bind(match &cfg.strategy_config {
        Some(config @ Value::Object(_)) => config.clone(),
        _ => json!({}),
    })
    .bind(cfg.product_id.as_deref().unwrap_or(DEFAULT_PRODUCT_ID))
    .bind(Value::Array(product_ids))
    .bind(cfg.split_budget_across_pairs.unwrap_or(false))
    .bind(cfg.budget_percentage.unwrap_or(0.0))
    .bind(cfg.exchange_type.as_deref().unwrap_or("cex"))
    .bind(
        cfg.market_type
            .as_deref()
            .filter(|market| !market.is_empty())
            .unwrap_or("spot"),
    )
    .bind(cfg.chain_id)
    .bind(&cfg.dex_router)
    .bind(&cfg.rpc_url)
    .bind(&cfg.wallet_address)
    .bind(
        cfg.check_interval_seconds
            .unwrap_or(DEFAULT_CHECK_INTERVAL_SECONDS),
    )
    .bind(cfg.bot_rebalancer_enabled)
    .bind(cfg.bot_rebalancer_target_pct)
    .bind(webhook_token)
    .bind(now)
    .bind(&group)
    .fetch_one(&mut *conn)
    .await?;

    for pair in &pairs {
        sqlx::query(
            "INSERT INTO trading.bot_products (bot_id, product_id, created_at) VALUES ($1, $2, $3)",
        )
        .bind(twin.id)
        .bind(pair)
        .bind(now)
        .execute(&mut *conn)
        .await?;
    }
    Ok(twin)
}

/// The twin's name from the owner's existing names (`NULL` names included). A NULL-named source
/// keeps its NULL name unless the owner already has a NULL-named bot, where Python's
/// `base_name[:n]` raises: the unhandled 500.
fn copied_name(base: Option<&str>, existing: &[Option<String>]) -> ApiResult<Option<String>> {
    match base {
        Some(base) => {
            let taken: HashSet<&str> = existing.iter().flatten().map(String::as_str).collect();
            unique_copied_name(base, &taken).map(Some)
        }
        None if existing.iter().any(Option::is_none) => {
            Err(ApiError::internal("cannot suffix a NULL bot name"))
        }
        None => Ok(None),
    }
}

/// `unique_copied_name` (report_link_service.py): keep `base_name` when unused, else append
/// ` (Copy)` / ` (Copy N)`, truncating the base so the result stays within 200 characters
/// (characters, not bytes). 409 after 9999 attempts.
pub(crate) fn unique_copied_name(base_name: &str, existing: &HashSet<&str>) -> ApiResult<String> {
    if !existing.contains(base_name) {
        return Ok(base_name.to_string());
    }
    for idx in 1..=MAX_COPY_ATTEMPTS {
        let suffix = if idx == 1 {
            " (Copy)".to_string()
        } else {
            format!(" (Copy {idx})")
        };
        let keep = MAX_NAME_LEN - suffix.chars().count();
        let candidate = format!(
            "{}{suffix}",
            base_name.chars().take(keep).collect::<String>()
        );
        if !existing.contains(candidate.as_str()) {
            return Ok(candidate);
        }
    }
    Err(ApiError::new(
        StatusCode::CONFLICT,
        "Too many copies on target account",
    ))
}

/// The twin's `product_ids` JSON list (the source's list as is, `[]` when falsy) and the trading
/// pairs to put in its junction table: the truthy entries of that list, or the single `product_id`
/// when the list is EMPTY (a list of blanks is not empty, so it gets no fallback). A truthy
/// non-string entry cannot be stored: Python's insert raises, the unhandled 500.
fn twin_pairs(source: &SyncBot) -> ApiResult<(Vec<Value>, Vec<String>)> {
    let items = match &source.product_ids {
        None => Vec::new(),
        Some(value) if !py_truthy(value) => Vec::new(),
        Some(Value::Array(items)) => items.clone(),
        Some(_) => return Err(ApiError::internal("unsupported product_ids")),
    };
    let mut pairs = Vec::new();
    if items.is_empty()
        && let Some(pair) = source.product_id.as_deref().filter(|pair| !pair.is_empty())
    {
        pairs.push(pair.to_string());
    }
    for item in items.iter().filter(|item| py_truthy(item)) {
        match item {
            Value::String(pair) => pairs.push(pair.clone()),
            _ => return Err(ApiError::internal("unstorable trading pair")),
        }
    }
    Ok((items, pairs))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn taken<'a>(names: &[&'a str]) -> HashSet<&'a str> {
        names.iter().copied().collect()
    }

    #[test]
    fn unused_name_is_kept_and_taken_names_count_up() {
        assert_eq!(unique_copied_name("A", &taken(&["B"])).unwrap(), "A");
        assert_eq!(unique_copied_name("A", &taken(&["A"])).unwrap(), "A (Copy)");
        assert_eq!(
            unique_copied_name("A", &taken(&["A", "A (Copy)"])).unwrap(),
            "A (Copy 2)"
        );
        assert_eq!(
            unique_copied_name("A", &taken(&["A", "A (Copy)", "A (Copy 2)"])).unwrap(),
            "A (Copy 3)"
        );
        // The suffix is matched exactly: a gap is filled.
        assert_eq!(
            unique_copied_name("A", &taken(&["A", "A (Copy 2)"])).unwrap(),
            "A (Copy)"
        );
    }

    #[test]
    fn long_names_are_truncated_by_characters_to_200() {
        let base = "\u{e9}".repeat(198);
        let got = unique_copied_name(&base, &taken(&[&base])).unwrap();
        assert_eq!(got.chars().count(), 200);
        assert_eq!(got, format!("{} (Copy)", "\u{e9}".repeat(193)));
        // (Copy 10) is longer: the kept base shrinks with it.
        let mut names = vec![base.clone(), got];
        let many: Vec<String> = (2..10)
            .map(|i| format!("{} (Copy {i})", "\u{e9}".repeat(191)))
            .collect();
        names.extend(many);
        let set: HashSet<&str> = names.iter().map(String::as_str).collect();
        assert_eq!(
            unique_copied_name(&base, &set).unwrap(),
            format!("{} (Copy 10)", "\u{e9}".repeat(190))
        );
    }

    #[test]
    fn too_many_copies_is_409() {
        let mut names = vec!["A".to_string(), "A (Copy)".to_string()];
        names.extend((2..=MAX_COPY_ATTEMPTS).map(|i| format!("A (Copy {i})")));
        let set: HashSet<&str> = names.iter().map(String::as_str).collect();
        let err = unique_copied_name("A", &set).unwrap_err();
        assert_eq!(err.status, StatusCode::CONFLICT);
        // One slot free at the very end is still found.
        let mut fewer = names.clone();
        fewer.pop();
        let set: HashSet<&str> = fewer.iter().map(String::as_str).collect();
        assert_eq!(
            unique_copied_name("A", &set).unwrap(),
            format!("A (Copy {MAX_COPY_ATTEMPTS})")
        );
    }

    #[test]
    fn null_names_follow_python() {
        let some = |s: &str| Some(s.to_string());
        assert_eq!(copied_name(None, &[some("x")]).unwrap(), None);
        assert!(copied_name(None, &[some("x"), None]).is_err());
        assert_eq!(
            copied_name(Some("x"), &[some("x"), None]).unwrap(),
            some("x (Copy)")
        );
    }

    fn source(product_ids: Option<Value>, product_id: Option<&str>) -> SyncBot {
        SyncBot {
            id: 1,
            account_id: None,
            description: None,
            strategy_type: None,
            strategy_config: None,
            product_id: product_id.map(str::to_string),
            product_ids,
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

    #[test]
    fn pairs_fall_back_to_product_id_only_for_an_empty_list() {
        let pairs = |s: SyncBot| twin_pairs(&s).unwrap();
        assert_eq!(
            pairs(source(Some(json!(["ETH-USD", "BTC-USD"])), Some("X-USD"))),
            (
                vec![json!("ETH-USD"), json!("BTC-USD")],
                vec!["ETH-USD".into(), "BTC-USD".into()]
            )
        );
        assert_eq!(
            pairs(source(None, Some("SOL-USD"))),
            (vec![], vec!["SOL-USD".into()])
        );
        assert_eq!(
            pairs(source(Some(json!([])), Some("SOL-USD"))),
            (vec![], vec!["SOL-USD".into()])
        );
        assert_eq!(
            pairs(source(Some(Value::Null), Some("SOL-USD"))),
            (vec![], vec!["SOL-USD".into()])
        );
        assert_eq!(pairs(source(None, Some(""))), (vec![], vec![]));
        assert_eq!(pairs(source(None, None)), (vec![], vec![]));
        // A list holding only blanks is not empty: no fallback, blanks stay in the JSON only.
        assert_eq!(
            pairs(source(Some(json!([""])), Some("X-USD"))),
            (vec![json!("")], vec![])
        );
        assert_eq!(
            pairs(source(Some(json!(["", "SOL-USD"])), None)),
            (vec![json!(""), json!("SOL-USD")], vec!["SOL-USD".into()])
        );
    }

    #[test]
    fn unstorable_pairs_are_refused() {
        assert!(twin_pairs(&source(Some(json!([1])), None)).is_err());
        assert!(twin_pairs(&source(Some(json!("ETH-USD")), None)).is_err());
        // Falsy non-strings are skipped like Python's `if pid:`.
        assert_eq!(
            twin_pairs(&source(Some(json!([0, null, false, "A-B"])), None))
                .unwrap()
                .1,
            vec!["A-B".to_string()]
        );
    }
}
