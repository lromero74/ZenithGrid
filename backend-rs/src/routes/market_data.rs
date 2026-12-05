//! Public market price reads from `market_data_router.py`:
//! `GET /api/ticker/{product_id}`, `GET /api/prices/batch`,
//! `GET /api/market/btc-usd-price`, `GET /api/market/eth-usd-price`.
//!
//! Python's `get_coinbase` dependency picks the price source: system
//! credentials (`COINBASE_API_KEY`/`SECRET`, always HMAC when passed
//! explicitly) read the legacy last-trade `price` from the authenticated
//! ticker; otherwise the public client reads the unauthenticated mid-price.
//! Both sources already exist in Rust (`CoinbaseClient::current_price` and
//! `account_client::public_mid_price`); this module only chooses between them
//! and shapes the responses. Public data caches are global by product (never
//! account-keyed), exactly like Python's `price_` and `public_all_products`.
//!
//! Not ported here: `/api/candles` (cache + gap fill + synthetic intervals),
//! `/api/products` and `/api/coins` (filtering/categorisation services),
//! `/api/orderbook/{product_id}` (level-2 book shaping).

use std::future::Future;

use axum::body::Bytes;
use axum::extract::{Path, RawQuery, State};
use axum::http::{HeaderMap, Method};
use axum::response::IntoResponse;
use axum::routing::get;
use axum::{Json, Router};
use serde_json::{Map, Value, json};

use crate::AppState;
use crate::account_client;
use crate::auth::CurrentUser;
use crate::config::Settings;
use crate::error::{ApiError, ApiResult};
use crate::exchange::{CoinbaseClient, Credentials, ReqwestTransport};
use crate::params::Params;
use crate::pytime::{isoformat, utcnow};
use crate::routes::dust_sweep::py_float;
use crate::stream::models::is_valid_product_id;

/// `MAX_BATCH_TICKER_FALLBACK`: per-product fallback fan-out cap.
const MAX_BATCH_TICKER_FALLBACK: usize = 20;
/// `MAX_BATCH_PRODUCTS`: products accepted per request.
const MAX_BATCH_PRODUCTS: usize = 200;

pub fn router() -> Router<AppState> {
    Router::new()
        .route("/api/ticker/{product_id}", get(get_ticker))
        .route("/api/prices/batch", get(get_prices_batch))
        .route("/api/market/btc-usd-price", get(get_btc_usd_price))
        .route("/api/market/eth-usd-price", get(get_eth_usd_price))
        .route("/api/products", get(get_products))
        .route("/api/coins", get(get_unique_coins))
}

/// What `get_coinbase` resolved to.
enum PriceSource {
    /// System HMAC credentials: last-trade price from the signed ticker.
    Hmac(CoinbaseClient<ReqwestTransport>),
    /// No system credentials: public mid-price.
    Public,
}

/// `get_coinbase`: system credentials first (both key and secret truthy),
/// else the public client. System-level, never tied to a user or account.
fn price_source(settings: &Settings) -> ApiResult<PriceSource> {
    price_source_for(&settings.coinbase_api_key, &settings.coinbase_api_secret)
}

fn price_source_for(api_key: &str, api_secret: &str) -> ApiResult<PriceSource> {
    let creds = Credentials::detect(
        None,
        None,
        Some(api_key.to_string()),
        Some(api_secret.to_string()),
    );
    let Some(creds) = creds else {
        return Ok(PriceSource::Public);
    };
    let http = crate::stream::service::http_client().map_err(ApiError::internal)?;
    Ok(PriceSource::Hmac(CoinbaseClient::new(
        creds,
        None,
        ReqwestTransport { client: http },
    )))
}

impl PriceSource {
    /// `coinbase.get_current_price(product_id)`.
    async fn price(&self, product_id: &str) -> ApiResult<f64> {
        match self {
            PriceSource::Hmac(client) => client
                .current_price(product_id)
                .await
                .map_err(ApiError::internal),
            PriceSource::Public => account_client::public_mid_price(product_id).await,
        }
    }
}

/// `utcnow().isoformat()`.
fn now_iso() -> String {
    isoformat(&utcnow())
}

/// GET /api/ticker/{product_id}
async fn get_ticker(
    State(state): State<AppState>,
    Path(product_id): Path<String>,
) -> ApiResult<Json<Value>> {
    if !is_valid_product_id(&product_id) {
        return Err(ApiError::bad_request("Invalid product_id"));
    }
    let price = price_source(&state.settings)?.price(&product_id).await?;
    Ok(Json(
        json!({"product_id": product_id, "price": price, "time": now_iso()}),
    ))
}

async fn usd_price(state: &AppState, product_id: &str) -> ApiResult<Json<Value>> {
    let price = price_source(&state.settings)?.price(product_id).await?;
    Ok(Json(json!({"price": price, "time": now_iso()})))
}

/// GET /api/market/btc-usd-price
async fn get_btc_usd_price(State(state): State<AppState>) -> ApiResult<Json<Value>> {
    usd_price(&state, "BTC-USD").await
}

/// GET /api/market/eth-usd-price
async fn get_eth_usd_price(State(state): State<AppState>) -> ApiResult<Json<Value>> {
    usd_price(&state, "ETH-USD").await
}

/// `list(dict.fromkeys(p.strip() for p in products.split(",") if p.strip()))`.
fn parse_products(raw: &str) -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    for item in raw.split(',') {
        let item = item.trim();
        if !item.is_empty() && !out.iter().any(|p| p == item) {
            out.push(item.to_string());
        }
    }
    out
}

/// `bulk_prices_for_products`: prices from the (cached) public product list,
/// in catalog order, skipping missing/zero/non-numeric/non-positive prices.
/// A failed catalog fetch (`None`) yields no prices, like Python's `{}`.
fn bulk_prices(product_list: &[String], catalog: Option<&[Value]>) -> Map<String, Value> {
    let mut prices = Map::new();
    for p in catalog.unwrap_or_default() {
        let Some(pid) = p.get("product_id").and_then(Value::as_str) else {
            continue;
        };
        if pid.is_empty() || !product_list.iter().any(|w| w == pid) {
            continue;
        }
        let Some(raw) = p.get("price") else { continue };
        if raw.is_null() || raw.as_str() == Some("") || raw.as_str() == Some("0") {
            continue;
        }
        let Some(price) = py_float(raw) else { continue };
        if price > 0.0 {
            prices.insert(pid.to_string(), json!(price));
        }
    }
    prices
}

/// Bulk prices, then a per-product fallback (first
/// `MAX_BATCH_TICKER_FALLBACK` missing ones, run concurrently, failures
/// swallowed) merged in request order.
async fn batch_prices<F, Fut>(
    product_list: &[String],
    catalog: Option<&[Value]>,
    fetch: F,
) -> Map<String, Value>
where
    F: Fn(String) -> Fut,
    Fut: Future<Output = Option<f64>>,
{
    let mut prices = bulk_prices(product_list, catalog);
    let missing: Vec<String> = product_list
        .iter()
        .filter(|p| !prices.contains_key(p.as_str()))
        .take(MAX_BATCH_TICKER_FALLBACK)
        .cloned()
        .collect();
    let results = futures_util::future::join_all(missing.iter().map(|p| fetch(p.clone()))).await;
    for (pid, price) in missing.into_iter().zip(results) {
        if let Some(price) = price {
            prices.insert(pid, json!(price));
        }
    }
    prices
}

/// GET /api/prices/batch
async fn get_prices_batch(
    State(state): State<AppState>,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let mut p = Params::new(query.as_deref());
    let products = p.query_req_str("products", 0, usize::MAX);
    p.finish()?;
    let product_list = parse_products(&products.unwrap_or_default());
    if product_list.is_empty() {
        return Err(ApiError::bad_request("No products specified"));
    }
    if product_list.len() > MAX_BATCH_PRODUCTS {
        return Err(ApiError::bad_request(format!(
            "Too many products requested (max {MAX_BATCH_PRODUCTS})"
        )));
    }
    if let Some(bad) = product_list.iter().find(|p| !is_valid_product_id(p)) {
        return Err(ApiError::bad_request(format!("Invalid product_id: {bad}")));
    }
    let source = price_source(&state.settings)?;
    let catalog = account_client::public_products(false).await.ok();
    let prices = batch_prices(&product_list, catalog.as_deref(), |pid| {
        let source = &source;
        async move { source.price(&pid).await.ok() }
    })
    .await;
    Ok(Json(json!({"prices": prices, "time": now_iso()})))
}

/// Tradeable quote currencies, mirroring `_TRADEABLE_QUOTES` in
/// `market_data_router.py`.
const TRADEABLE_QUOTES: [&str; 5] = ["USD", "USDC", "BTC", "USDT", "ETH"];

/// First non-empty string field, mirroring `product.get(a, "") or product.get(b, "")`.
fn nonempty_field<'a>(obj: &'a Map<String, Value>, primary: &str, fallback: &str) -> &'a str {
    for key in [primary, fallback] {
        if let Some(Value::String(s)) = obj.get(key)
            && !s.is_empty()
        {
            return s;
        }
    }
    ""
}

/// Sort key port of the `/api/products` `sort_key`: BTC-USD first, then
/// USD / USDC / USDT / ETH groups alphabetically, then BTC pairs.
fn product_sort_key(product_id: &str, quote_currency: &str) -> String {
    if product_id == "BTC-USD" {
        return "0".to_string();
    }
    let group = match quote_currency {
        "USD" => "1",
        "USDC" => "2",
        "USDT" => "3",
        "ETH" => "4",
        _ => "5",
    };
    format!("{group}_{product_id}")
}

/// Port of the `/api/products` filter/shape/sort: online (`online` /
/// `Trading`) tradeable-quote products shaped to
/// product_id/base_currency/quote_currency/display_name.
fn shape_products(products: &[Value]) -> Vec<Value> {
    let mut out: Vec<Value> = products
        .iter()
        .filter_map(|product| {
            let obj = product.as_object()?;
            let product_id = obj.get("product_id")?.as_str()?;
            let status = obj.get("status").and_then(Value::as_str).unwrap_or("");
            if status != "online" && status != "Trading" {
                return None;
            }
            let (_base, quote) = product_id.rsplit_once('-')?;
            if !TRADEABLE_QUOTES.contains(&quote) {
                return None;
            }
            let base_currency =
                nonempty_field(obj, "base_currency_id", "base_currency").to_string();
            let quote_currency =
                nonempty_field(obj, "quote_currency_id", "quote_currency").to_string();
            // `product.get("display_name", product_id)`: the default
            // applies only when the key is missing, not when empty.
            let display_name = match obj.get("display_name") {
                Some(Value::String(s)) => s.clone(),
                Some(other) if !other.is_null() => other.to_string(),
                _ => product_id.to_string(),
            };
            Some(json!({
                "product_id": product_id,
                "base_currency": base_currency,
                "quote_currency": quote_currency,
                "display_name": display_name,
            }))
        })
        .collect();
    out.sort_by(|a, b| {
        let ka = product_sort_key(
            a["product_id"].as_str().unwrap_or(""),
            a["quote_currency"].as_str().unwrap_or(""),
        );
        let kb = product_sort_key(
            b["product_id"].as_str().unwrap_or(""),
            b["quote_currency"].as_str().unwrap_or(""),
        );
        ka.cmp(&kb)
    });
    out
}

/// One account row for scoping: id, kind, exchange and paper flag feed
/// `AccountRef` for per-account client resolution (same columns as the
/// balances route reads).
#[derive(Debug, sqlx::FromRow)]
struct ProductAccountRow {
    id: i32,
    #[sqlx(rename = "type")]
    account_type: String,
    exchange: Option<String>,
    is_paper_trading: Option<bool>,
}

fn product_account_ref(a: &ProductAccountRow) -> crate::account_client::AccountRef<'_> {
    crate::account_client::AccountRef {
        id: a.id,
        account_type: &a.account_type,
        exchange: a.exchange.as_deref(),
        is_paper_trading: a.is_paper_trading == Some(true),
    }
}

/// System-wide catalog: signed client when system credentials exist, else
/// the public catalog (mirrors `get_coinbase`).
async fn system_products(state: &AppState, force_refresh: bool) -> ApiResult<Vec<Value>> {
    match price_source(&state.settings)? {
        PriceSource::Hmac(client) => client
            .list_products(force_refresh)
            .await
            .map_err(ApiError::internal),
        PriceSource::Public => account_client::public_products(force_refresh).await,
    }
}

/// `GET /api/products` — port of `market_data_router.get_products`.
/// Account leg (rule 12: the account must be accessible, else 404) uses the
/// per-account exchange client with fallback to the system client exactly
/// like Python; the system leg uses the system client. Only tradeable
/// (online / Trading) USD/USDC/USDT/ETH/BTC-quoted products are shaped,
/// BTC-USD first, then alphabetically per quote group.
async fn get_products(
    State(state): State<AppState>,
    user: CurrentUser,
    method: Method,
    headers: HeaderMap,
    RawQuery(query): RawQuery,
    body: Bytes,
) -> ApiResult<axum::response::Response> {
    let mut p = Params::new(query.as_deref());
    let account_id = p.query_opt_int("account_id");
    let force_refresh = p.query_bool("force_refresh", false);
    p.finish()?;
    let account_id = match account_id {
        None => None,
        Some(raw) => {
            Some(i32::try_from(raw).map_err(|_| ApiError::not_found("Account not found"))?)
        }
    };
    let raw_query = query.as_deref().unwrap_or("");
    let forward_path = if raw_query.is_empty() {
        "/api/products".to_string()
    } else {
        format!("/api/products?{raw_query}")
    };
    let products = match account_id {
        Some(id) => {
            let accessible_ids =
                crate::access::accessible_account_ids(&state.db, user.user.id).await?;
            if !accessible_ids.contains(&id) {
                return Err(ApiError::not_found("Account not found"));
            }
            let row: Option<ProductAccountRow> = sqlx::query_as(
                "SELECT a.id, a.type, a.exchange, a.is_paper_trading \
                 FROM trading.accounts a WHERE a.id = $1",
            )
            .bind(id)
            .fetch_optional(&state.db)
            .await?;
            let Some(row) = row else {
                return Err(ApiError::not_found("Account not found"));
            };
            match crate::account_client::resolve(&state, &product_account_ref(&row)).await? {
                crate::account_client::AccountClient::Coinbase(client) => client
                    .list_products(force_refresh)
                    .await
                    .map_err(ApiError::internal)?,
                // Paper accounts and missing credentials fall back to the
                // system catalog exactly like Python (falsy client branch).
                // A real but unrunnable backend fails closed: serving the
                // wrong exchange's catalog would be silent divergence.
                crate::account_client::AccountClient::Paper
                | crate::account_client::AccountClient::MissingCredentials => {
                    system_products(&state, force_refresh).await?
                }
                // No Rust client exists for this backend (Bybit/MT5/DEX):
                // delegate verbatim to Python exactly like the portfolio
                // route does, so a flip can never 501 a real account's
                // picker. nginx has no per-account split and no 501
                // fallback, so this arm is the only safe shape.
                crate::account_client::AccountClient::Unsupported(_) => {
                    return crate::delegate::delegate_to_python(
                        &method,
                        &forward_path,
                        &headers,
                        body,
                    )
                    .await;
                }
            }
        }
        None => system_products(&state, force_refresh).await?,
    };
    let shaped = shape_products(&products);
    Ok(Json(json!({"products": shaped, "count": shaped.len()})).into_response())
}

/// One grouped coin: symbol, the quotes it trades on, and the product
/// ids, in first-seen order — mirroring `get_unique_coins`.
#[derive(serde::Serialize)]
struct CoinGroup<'a> {
    symbol: &'a str,
    markets: Vec<&'a str>,
    product_ids: Vec<&'a str>,
}

/// Port of the `GET /api/coins` grouping: online-only, tradeable-quote
/// products grouped by `base_currency_id` (no fallback, exactly like
/// Python), skipping BTC/BTC, groups sorted by symbol.
fn group_coins<'a>(products: &'a [Value]) -> Vec<CoinGroup<'a>> {
    let mut order: Vec<&str> = Vec::new();
    let mut groups: std::collections::HashMap<&str, CoinGroup<'a>> =
        std::collections::HashMap::new();
    for product in products {
        let obj = match product.as_object() {
            Some(o) => o,
            None => continue,
        };
        if obj.get("status").and_then(Value::as_str) != Some("online") {
            continue;
        }
        let product_id = match obj.get("product_id").and_then(Value::as_str) {
            Some(p) if !p.is_empty() => p,
            _ => continue,
        };
        // Quote gates (must be a known non-empty quote); the base may
        // be empty exactly like Python (only `quote` filters).
        let (_base, quote) = match product_id.rsplit_once('-') {
            Some((_, q)) if !q.is_empty() => ("", q),
            _ => continue,
        };
        if !TRADEABLE_QUOTES.contains(&quote) {
            continue;
        }
        // Missing base groups under "" exactly like Python (a null
        // value is skipped: Python would key it None, which no consumer
        // handles).
        let symbol = match obj.get("base_currency_id") {
            Some(Value::String(bc)) => bc.as_str(),
            Some(_) => continue,
            None => "",
        };
        if symbol == "BTC" && quote == "BTC" {
            continue;
        }
        let entry = groups.entry(symbol).or_insert_with(|| {
            order.push(symbol);
            CoinGroup {
                symbol,
                markets: Vec::new(),
                product_ids: Vec::new(),
            }
        });
        entry.markets.push(quote);
        entry.product_ids.push(product_id);
    }
    let mut out: Vec<CoinGroup> = order.into_iter().filter_map(|s| groups.remove(s)).collect();
    out.sort_by(|a, b| a.symbol.cmp(b.symbol));
    out
}

/// `GET /api/coins` — port of `market_data_router.get_unique_coins`.
/// No auth (the Python route takes none) and no account scoping: the
/// system catalog feeds every caller. The shaped result caches 600s under
/// `unique_coins`, exactly like Python.
async fn get_unique_coins(State(state): State<AppState>) -> ApiResult<Json<Value>> {
    let cache = crate::portfolio_cache::global();
    let key = crate::portfolio_cache::coins_key();
    if let Some(cached) = cache.get_body(&key) {
        return Ok(Json(cached));
    }
    let products = system_products(&state, false).await?;
    let coins: Vec<Value> = group_coins(&products)
        .into_iter()
        .map(|g| {
            json!({
                "symbol": g.symbol,
                "markets": g.markets,
                "product_ids": g.product_ids,
            })
        })
        .collect();
    let body = json!({"coins": coins, "count": coins.len()});
    cache.set_body(&key, body.clone(), crate::portfolio_cache::COINS_TTL);
    Ok(Json(body))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn list(items: &[&str]) -> Vec<String> {
        items.iter().map(|s| s.to_string()).collect()
    }

    fn catalog() -> Vec<Value> {
        vec![
            json!({"product_id": "ETH-BTC", "price": "0.05"}),
            json!({"product_id": "BTC-USD", "price": "65000.5"}),
            json!({"product_id": "ZERO-USD", "price": "0"}),
            json!({"product_id": "EMPTY-USD", "price": ""}),
            json!({"product_id": "NULL-USD", "price": null}),
            json!({"product_id": "NEG-USD", "price": "-1"}),
            json!({"product_id": "BAD-USD", "price": "abc"}),
            json!({"product_id": "NUM-USD", "price": 2.5}),
            json!({"price": "9"}),
        ]
    }

    #[test]
    fn products_are_stripped_deduped_and_blank_free() {
        assert_eq!(
            parse_products(" ETH-BTC, ,BTC-USD,ETH-BTC,"),
            list(&["ETH-BTC", "BTC-USD"])
        );
        assert!(parse_products(" , ,").is_empty());
        assert!(parse_products("").is_empty());
    }

    #[test]
    fn bulk_prices_follow_catalog_order_and_skip_unusable_prices() {
        let wanted = list(&[
            "BTC-USD",
            "ETH-BTC",
            "ZERO-USD",
            "EMPTY-USD",
            "NULL-USD",
            "NEG-USD",
            "BAD-USD",
            "NUM-USD",
            "GONE-USD",
        ]);
        let prices = bulk_prices(&wanted, Some(&catalog()));
        let keys: Vec<&String> = prices.keys().collect();
        // Catalog order (ETH-BTC first), not request order.
        assert_eq!(keys, vec!["ETH-BTC", "BTC-USD", "NUM-USD"]);
        assert_eq!(prices["BTC-USD"], json!(65000.5));
        assert_eq!(prices["NUM-USD"], json!(2.5));
    }

    #[test]
    fn bulk_prices_empty_when_catalog_failed() {
        assert!(bulk_prices(&list(&["BTC-USD"]), None).is_empty());
    }

    #[tokio::test]
    async fn fallback_fills_only_missing_in_request_order_after_bulk() {
        let wanted = list(&["NEW-USD", "BTC-USD", "DEAD-USD", "ETH-BTC"]);
        let prices = batch_prices(&wanted, Some(&catalog()), |pid| async move {
            match pid.as_str() {
                "NEW-USD" => Some(3.0),
                _ => None,
            }
        })
        .await;
        let keys: Vec<&String> = prices.keys().collect();
        assert_eq!(keys, vec!["ETH-BTC", "BTC-USD", "NEW-USD"]);
        assert_eq!(prices["NEW-USD"], json!(3.0));
    }

    #[tokio::test]
    async fn fallback_is_capped_and_never_called_for_bulk_hits() {
        let wanted: Vec<String> = (0..30).map(|i| format!("A{i}-USD")).collect();
        let calls = std::sync::Mutex::new(Vec::new());
        let calls_ref = &calls;
        let prices = batch_prices(&wanted, None, |pid| async move {
            calls_ref.lock().unwrap().push(pid);
            Some(1.0)
        })
        .await;
        assert_eq!(prices.len(), MAX_BATCH_TICKER_FALLBACK);
        let seen = calls.lock().unwrap().clone();
        assert_eq!(seen, wanted[..MAX_BATCH_TICKER_FALLBACK].to_vec());

        let all_known = list(&["BTC-USD"]);
        let calls2 = std::sync::Mutex::new(0);
        let calls2_ref = &calls2;
        let hit = batch_prices(&all_known, Some(&catalog()), |_| async move {
            *calls2_ref.lock().unwrap() += 1;
            None
        })
        .await;
        assert_eq!(hit.len(), 1);
        assert_eq!(*calls2.lock().unwrap(), 0);
    }

    #[test]
    fn shape_products_filters_shapes_and_sorts() {
        // Coinbase-style (suffixed ids), Bybit-style (plain names),
        // offline/unknown statuses, non-tradeable quotes, malformed ids.
        let catalog = vec![
            json!({"product_id": "ETH-USD", "status": "online", "base_currency_id": "ETH", "quote_currency_id": "USD", "display_name": "ETH/USD"}),
            json!({"product_id": "BTC-USD", "status": "online", "base_currency_id": "BTC", "quote_currency_id": "USD"}),
            json!({"product_id": "SOL-USDT", "status": "online", "base_currency_id": "SOL", "quote_currency_id": "USDT", "display_name": "SOL/USDT"}),
            json!({"product_id": "AVAX-ETH", "status": "Trading", "base_currency": "AVAX", "quote_currency": "ETH"}),
            json!({"product_id": "DOGE-BTC", "status": "Trading", "base_currency": "DOGE", "quote_currency": "BTC", "display_name": ""}),
            json!({"product_id": "XLM-USDC", "status": "online", "base_currency_id": "XLM", "quote_currency_id": "USDC"}),
            json!({"product_id": "XRP-USD", "status": "offline", "base_currency_id": "XRP", "quote_currency_id": "USD"}),
            json!({"product_id": "LTC-EUR", "status": "online", "base_currency_id": "LTC", "quote_currency_id": "EUR"}),
            json!({"product_id": "MALFORMED", "status": "online"}),
            json!({"status": "online"}),
        ];
        let shaped = shape_products(&catalog);
        let ids: Vec<&str> = shaped
            .iter()
            .map(|i| i["product_id"].as_str().unwrap())
            .collect();
        // BTC-USD first, then USD, USDT, ETH groups, then BTC pairs;
        // offline, EUR-quoted, malformed and id-less rows are dropped.
        assert_eq!(
            ids,
            vec![
                "BTC-USD", "ETH-USD", "XLM-USDC", "SOL-USDT", "AVAX-ETH", "DOGE-BTC"
            ]
        );
        assert_eq!(shaped[1]["display_name"], "ETH/USD");
        // Empty display_name stays empty (Python only defaults on missing).
        assert_eq!(shaped[5]["display_name"], "");
        // Missing display_name falls back to the product id.
        assert_eq!(shaped[2]["display_name"], "XLM-USDC");
        // Plain Bybit-style names are honored as-is.
        assert_eq!(shaped[4]["base_currency"], "AVAX");
        assert_eq!(shaped[0]["base_currency"], "BTC");
    }

    #[test]
    fn group_coins_groups_sorts_and_skips() {
        // Bybit-style plain names, offline rows, non-tradeable quotes,
        // the BTC/BTC skip, and missing ids mirror the Python gate order.
        let catalog = vec![
            json!({"product_id": "ETH-USD", "status": "online", "base_currency_id": "ETH", "quote_currency_id": "USD"}),
            json!({"product_id": "BTC-USD", "status": "online", "base_currency_id": "BTC", "quote_currency_id": "USD"}),
            json!({"product_id": "ETH-BTC", "status": "online", "base_currency_id": "ETH", "quote_currency_id": "BTC"}),
            json!({"product_id": "BTC-BTC", "status": "online", "base_currency_id": "BTC", "quote_currency_id": "BTC"}),
            json!({"product_id": "SOL-USDT", "status": "Trading", "base_currency_id": "SOL", "quote_currency_id": "USDT"}),
            json!({"product_id": "XRP-USD", "status": "offline", "base_currency_id": "XRP", "quote_currency_id": "USD"}),
            json!({"product_id": "LTC-EUR", "status": "online", "base_currency_id": "LTC", "quote_currency_id": "EUR"}),
            json!({"product_id": "AVAX-USD", "status": "online"}),
            json!({"status": "online"}),
        ];
        let grouped = group_coins(&catalog);
        let symbols: Vec<&str> = grouped.iter().map(|g| g.symbol).collect();
        // Sorted by symbol; offline/Trading/EUR-quoted/missing-id rows
        // dropped; BTC/BTC skipped while BTC/USD stays. A missing
        // base_currency_id groups under "" exactly like Python.
        assert_eq!(symbols, vec!["", "BTC", "ETH"]);
        // The BTC/BTC row is skipped: the BTC group holds only BTC-USD.
        let btc = grouped.iter().find(|g| g.symbol == "BTC").unwrap();
        assert_eq!(btc.markets, vec!["USD"]);
        assert_eq!(btc.product_ids, vec!["BTC-USD"]);
        let eth = grouped.iter().find(|g| g.symbol == "ETH").unwrap();
        assert_eq!(eth.markets, vec!["USD", "BTC"]);
        assert_eq!(eth.product_ids, vec!["ETH-USD", "ETH-BTC"]);
        let empty = grouped.iter().find(|g| g.symbol.is_empty()).unwrap();
        assert_eq!(empty.markets, vec!["USD"]);
        assert_eq!(empty.product_ids, vec!["AVAX-USD"]);
    }

    #[test]
    fn system_credentials_pick_hmac_else_public() {
        assert!(matches!(
            price_source_for("", "").unwrap(),
            PriceSource::Public
        ));
        assert!(
            matches!(price_source_for("k", "").unwrap(), PriceSource::Public),
            "key without secret is not usable"
        );
        match price_source_for("k", "s").unwrap() {
            PriceSource::Hmac(c) => {
                assert_eq!(c.auth_type(), crate::exchange::AuthType::Hmac);
                assert_eq!(c.account_id, None);
            }
            PriceSource::Public => panic!("system key+secret must select the signed client"),
        }
    }
}
