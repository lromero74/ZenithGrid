//! GET /api/untradable-positions ->
//! `position_routers/untradable_positions_router.get_untradable_positions`:
//! open Coinbase positions whose product can no longer be traded.
//!
//! Fail-open everywhere upstream is involved: a failed/empty public catalog
//! yields `[]`, unverifiable absent products stay unflagged, and only a
//! proven-dead product (400/404 dead answer) or a catalog-listed bad status
//! produces a reason. No signed client is used (public catalog + public
//! product endpoint, like Python).

use std::collections::{HashMap, VecDeque};
use std::sync::{Mutex, OnceLock};
use std::time::{Duration, Instant};

use axum::response::Json;
use axum::routing::get;
use axum::{Router, extract::State};
use regex::Regex;
use serde_json::{Map, Value, json};

use crate::AppState;
use crate::access::manager_account_ids;
use crate::auth::CurrentUser;
use crate::error::{ApiError, ApiResult};
use crate::{account_client, exchange};

const ABSENT_ALIVE_TTL: Duration = Duration::from_secs(300);
const ABSENT_UNKNOWN_TTL: Duration = Duration::from_secs(60);
const ABSENT_CACHE_LIMIT: usize = 512;
const ABSENT_VERIFY_LIMIT: usize = 20;
const DEAD_PRODUCT_TTL: Duration = Duration::from_secs(3600);
const DELISTED_PRODUCT_BODY: &str = "valid product_id is required";

/// Proven-dead products: (kind, expiry). Mirrors
/// `public_market_data.{is_product_dead,note_product_dead,clear_product_dead}`.
fn dead_cache() -> &'static Mutex<HashMap<String, (String, Instant)>> {
    static DEAD: OnceLock<Mutex<HashMap<String, (String, Instant)>>> = OnceLock::new();
    DEAD.get_or_init(|| Mutex::new(HashMap::new()))
}

fn dead_kind(product_id: &str) -> Option<String> {
    let mut cache = dead_cache().lock().unwrap_or_else(|e| e.into_inner());
    match cache.get(product_id) {
        Some((kind, expiry)) if *expiry > Instant::now() => Some(kind.clone()),
        Some(_) => {
            cache.remove(product_id);
            None
        }
        None => None,
    }
}

fn note_dead(product_id: &str, kind: &str) {
    if let Ok(mut cache) = dead_cache().lock() {
        cache.insert(
            product_id.to_string(),
            (kind.to_string(), Instant::now() + DEAD_PRODUCT_TTL),
        );
    }
}

fn clear_dead(product_id: &str) {
    if let Ok(mut cache) = dead_cache().lock() {
        cache.remove(product_id);
    }
}

/// Whether an HTTP answer proves THIS product itself is retired. Mirrors
/// `_is_dead_product_answer`: 400 only with the exact delisted-product text;
/// 404 only with a JSON NOT_FOUND body carrying a known retired phrasing for
/// this product id (id bounded both sides, so ETH-USD never matches inside
/// WETH-USD). Anything else fails open.
fn is_dead_answer(status: u16, body: &str, product_id: &str) -> Option<&'static str> {
    if status == 400 {
        return if body == DELISTED_PRODUCT_BODY {
            Some("invalid_argument")
        } else {
            None
        };
    }
    if status != 404 {
        return None;
    }
    let payload: Value = serde_json::from_str(body).ok()?;
    if payload.get("error")?.as_str()? != "NOT_FOUND" {
        return None;
    }
    // (?i): the Python matcher is case-insensitive. Rust's regex crate has
    // no look-around, so the id-bounding (ETH-USD must not match inside
    // WETH-USD) is done by capturing the id greedily and comparing exactly.
    static P1: OnceLock<Regex> = OnceLock::new();
    static P2: OnceLock<Regex> = OnceLock::new();
    let p1 = P1.get_or_init(|| {
        Regex::new(
            r#"(?i)(?:^|[^A-Za-z0-9-])productid\s+"?([A-Za-z0-9-]+)"?\s+could\s+not\s+be\s+found"#,
        )
        .expect("retired-product phrasing 1")
    });
    let p2 = P2.get_or_init(|| {
        Regex::new(r"(?i)(?:^|[^A-Za-z0-9-])product\s+([A-Za-z0-9-]+)\s+not\s+supported")
            .expect("retired-product phrasing 2")
    });
    let want = product_id.to_uppercase();
    for key in ["error_details", "message"] {
        if let Some(text) = payload.get(key).and_then(|v| v.as_str()) {
            for re in [p1, p2] {
                for cap in re.captures_iter(text) {
                    if cap
                        .get(1)
                        .is_some_and(|m| m.as_str().to_uppercase() == want)
                    {
                        return Some("not_found");
                    }
                }
            }
        }
    }
    None
}

/// Absent-product verdicts: (verdict, expiry) in insertion order, bounded.
/// Mirrors the process-wide `_catalog_absent_product_verdicts` OrderedDict.
struct AbsentCache {
    map: HashMap<String, (String, Instant)>,
    order: VecDeque<String>,
}

impl AbsentCache {
    fn global() -> &'static Mutex<AbsentCache> {
        static ABSENT: OnceLock<Mutex<AbsentCache>> = OnceLock::new();
        ABSENT.get_or_init(|| {
            Mutex::new(AbsentCache {
                map: HashMap::new(),
                order: VecDeque::new(),
            })
        })
    }

    fn touch(order: &mut VecDeque<String>, key: &str) {
        order.retain(|k| k != key);
        order.push_back(key.to_string());
    }

    /// Drop expired entries, then return the live verdict (refreshing its
    /// recency), if any.
    fn get_valid(key: &str) -> Option<String> {
        let Ok(mut cache) = Self::global().lock() else {
            return None;
        };
        let now = Instant::now();
        let expired: Vec<String> = cache
            .map
            .iter()
            .filter(|(_, (_, exp))| *exp <= now)
            .map(|(k, _)| k.clone())
            .collect();
        for k in expired {
            cache.map.remove(&k);
            cache.order.retain(|o| o != &k);
        }
        if let Some((verdict, exp)) = cache.map.get(key)
            && *exp > now
        {
            let verdict = verdict.clone();
            Self::touch(&mut cache.order, key);
            return Some(verdict);
        }
        None
    }

    fn insert(key: &str, verdict: &str, expires_at: Instant) {
        let Ok(mut cache) = Self::global().lock() else {
            return;
        };
        cache
            .map
            .insert(key.to_string(), (verdict.to_string(), expires_at));
        Self::touch(&mut cache.order, key);
        while cache.map.len() > ABSENT_CACHE_LIMIT {
            if let Some(oldest) = cache.order.pop_front() {
                cache.map.remove(&oldest);
            } else {
                break;
            }
        }
    }
}

/// Stable-pair short-circuit of `get_product`: USD-equivalent pairs need no
/// ticker and report online-but-restricted (so they flag as restricted,
/// exactly like Python's synthetic product).
fn stable_synthetic(product_id: &str) -> Option<Value> {
    exchange::stable_pair_price(product_id)?;
    let mut parts = product_id.splitn(2, '-');
    let base = parts.next().unwrap_or_default();
    let quote = parts.next().unwrap_or_default();
    Some(json!({
        "product_id": product_id,
        "base_currency_id": base,
        "quote_currency_id": quote,
        "price": "1.0",
        "status": "online",
        "trading_disabled": true,
    }))
}

/// Reason for a catalog-listed product, if it cannot be traded. Mirrors the
/// per-product branch of the Python loop.
fn reason_for_listed(product: &Value) -> Option<String> {
    let status = product
        .get("status")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .trim();
    let disabled: Vec<&str> = ["cancel_only", "view_only", "trading_disabled"]
        .into_iter()
        .filter(|f| product.get(f).and_then(|v| v.as_bool()) == Some(true))
        .collect();
    if status.to_lowercase() != "online" {
        Some(format!(
            "Coinbase product status is {}.",
            if status.is_empty() { "unknown" } else { status }
        ))
    } else if !disabled.is_empty() {
        Some(format!(
            "Coinbase product is restricted: {}.",
            disabled.join(", ")
        ))
    } else {
        None
    }
}

/// Unsigned per-product fetch. Mirrors `public_market_data.get_product`:
/// stable pairs short-circuit, a proven-dead id raises before any HTTP, a
/// success clears the dead record, and only dead answers are recorded.
async fn fetch_public_product(product_id: &str) -> ApiResult<Value> {
    if let Some(synthetic) = stable_synthetic(product_id) {
        return Ok(synthetic);
    }
    if dead_kind(product_id).is_some() {
        return Err(ApiError::internal(format!(
            "product {product_id} proven dead (cached)"
        )));
    }
    let client = crate::stream::service::http_client().map_err(ApiError::internal)?;
    let url = format!(
        "{}/api/v3/brokerage/market/products/{product_id}",
        exchange::BASE_URL
    );
    let resp = client.get(&url).send().await.map_err(ApiError::internal)?;
    let status = resp.status().as_u16();
    let body = resp.text().await.map_err(ApiError::internal)?;
    if !(200..300).contains(&status) {
        if let Some(kind) = is_dead_answer(status, &body, product_id) {
            note_dead(product_id, kind);
        }
        return Err(ApiError::internal(format!(
            "public product {product_id} HTTP {status}"
        )));
    }
    let value: Value = serde_json::from_str(&body).map_err(ApiError::internal)?;
    clear_dead(product_id);
    Ok(value)
}

/// One position+account row: (id, product_id, account_type, exchange).
type PositionRow = (i32, Option<String>, Option<String>, Option<String>);

/// GET /api/untradable-positions -> untradable_positions_router.
/// Returns owned/manager-accessible open Coinbase positions that cannot be
/// traded. The cached public catalog is authoritative only when non-empty;
/// missing/error data fails open, so an outage never flags anything.
async fn get_untradable_positions(
    State(state): State<AppState>,
    user: CurrentUser,
) -> ApiResult<Json<Value>> {
    let account_ids = manager_account_ids(&state.db, user.user.id).await?;
    if account_ids.is_empty() {
        return Ok(Json(json!([])));
    }
    let rows: Vec<PositionRow> = sqlx::query_as(
        "SELECT positions.id, positions.product_id, accounts.type, accounts.exchange \
         FROM trading.positions JOIN trading.accounts ON accounts.id = positions.account_id \
         WHERE positions.account_id = ANY($1) AND positions.status = 'open' \
         ORDER BY positions.id",
    )
    .bind(&account_ids)
    .fetch_all(&state.db)
    .await?;
    if rows.is_empty() {
        return Ok(Json(json!([])));
    }
    let mut coinbase: Vec<(i32, String)> = vec![];
    for (id, product_id, account_type, account_exchange) in &rows {
        let Some(pid) = product_id else {
            continue;
        };
        if pid.trim().is_empty() {
            continue;
        }
        // Paper CEX accounts mirror Coinbase markets. Scope from this joined
        // row: NULL exchange maps to Coinbase and would incorrectly include
        // DEX accounts.
        if account_type.as_deref().unwrap_or("").trim().to_lowercase() != "cex" {
            continue;
        }
        match account_exchange
            .as_deref()
            .unwrap_or("")
            .trim()
            .to_lowercase()
            .as_str()
        {
            "" | "coinbase" | "paper" => coinbase.push((*id, pid.trim().to_string())),
            _ => {}
        }
    }
    if coinbase.is_empty() {
        return Ok(Json(json!([])));
    }
    let catalog = match account_client::public_products(false).await {
        Ok(products) if !products.is_empty() => products,
        _ => return Ok(Json(json!([]))),
    };
    let mut listed: HashMap<String, &Value> = HashMap::new();
    for product in &catalog {
        let Some(obj) = product.as_object() else {
            continue;
        };
        let pid = obj
            .get("product_id")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .trim()
            .to_uppercase();
        if !pid.is_empty() {
            listed.insert(pid, product);
        }
    }
    if listed.is_empty() {
        return Ok(Json(json!([])));
    }
    // Absent held products only: present ones are judged from the catalog.
    let mut absent: Vec<String> = vec![];
    for (_, pid) in &coinbase {
        if !listed.contains_key(&pid.to_uppercase()) && !absent.contains(pid) {
            absent.push(pid.clone());
        }
    }
    let mut verified_dead: HashMap<String, String> = HashMap::new();
    let mut new_verifications = 0usize;
    for product_id in &absent {
        let key = product_id.to_uppercase();
        if let Some(kind) = dead_kind(&key) {
            verified_dead.insert(
                key,
                format!("Coinbase confirmed {product_id} is no longer available ({kind})."),
            );
            continue;
        }
        if AbsentCache::get_valid(&key).is_some() {
            continue;
        }
        if new_verifications >= ABSENT_VERIFY_LIMIT {
            continue;
        }
        new_verifications += 1;
        let now = Instant::now();
        match fetch_public_product(product_id).await {
            Err(_) => {
                if let Some(kind) = dead_kind(&key) {
                    verified_dead.insert(
                        key,
                        format!("Coinbase confirmed {product_id} is no longer available ({kind})."),
                    );
                } else {
                    AbsentCache::insert(&key, "unknown", now + ABSENT_UNKNOWN_TTL);
                }
            }
            Ok(_) => {
                AbsentCache::insert(&key, "alive", now + ABSENT_ALIVE_TTL);
            }
        }
    }
    let mut result = vec![];
    for (id, pid) in &coinbase {
        match listed.get(&pid.to_uppercase()) {
            None => {
                if let Some(reason) = verified_dead.get(&pid.to_uppercase()) {
                    let mut obj = Map::new();
                    obj.insert("position_id".to_string(), json!(id));
                    obj.insert("product_id".to_string(), json!(pid));
                    obj.insert("reason".to_string(), json!(reason));
                    result.push(Value::Object(obj));
                }
            }
            Some(product) => {
                if let Some(reason) = reason_for_listed(product) {
                    let mut obj = Map::new();
                    obj.insert("position_id".to_string(), json!(id));
                    obj.insert("product_id".to_string(), json!(pid));
                    obj.insert("reason".to_string(), json!(reason));
                    result.push(Value::Object(obj));
                }
            }
        }
    }
    Ok(Json(Value::Array(result)))
}

pub fn router() -> Router<AppState> {
    Router::new().route("/api/untradable-positions", get(get_untradable_positions))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn dead_answer_needs_exact_400_body() {
        assert_eq!(
            is_dead_answer(400, "valid product_id is required", "ETH-USD"),
            Some("invalid_argument")
        );
        assert_eq!(is_dead_answer(400, "something else", "ETH-USD"), None);
        assert_eq!(is_dead_answer(400, "", "ETH-USD"), None);
    }

    #[test]
    fn dead_answer_parses_retired_404_phrasings() {
        let yes1 = r#"{"error":"NOT_FOUND","message":"ProductID \"MIDA-USD\" could not be found"}"#;
        assert_eq!(is_dead_answer(404, yes1, "MIDA-USD"), Some("not_found"));
        let yes2 = r#"{"error":"NOT_FOUND","error_details":"Product MIDA-USD not supported"}"#;
        assert_eq!(is_dead_answer(404, yes2, "MIDA-USD"), Some("not_found"));
        // Id bounded both sides: WETH-USD must not match ETH-USD.
        let wrapped = r#"{"error":"NOT_FOUND","message":"Product WETH-USD not supported"}"#;
        assert_eq!(is_dead_answer(404, wrapped, "ETH-USD"), None);
        assert_eq!(is_dead_answer(404, wrapped, "WETH-USD"), Some("not_found"));
    }

    #[test]
    fn dead_answer_fails_open() {
        assert_eq!(is_dead_answer(429, "{}", "ETH-USD"), None);
        assert_eq!(is_dead_answer(500, "boom", "ETH-USD"), None);
        assert_eq!(is_dead_answer(404, "not json", "ETH-USD"), None);
        assert_eq!(is_dead_answer(404, r#"{"error":"OTHER"}"#, "ETH-USD"), None);
        assert_eq!(
            is_dead_answer(
                404,
                r#"{"error":"NOT_FOUND","message":"Candles for BTC-USD not found"}"#,
                "BTC-USD"
            ),
            None
        );
    }

    #[test]
    fn listed_reason_shapes() {
        assert_eq!(reason_for_listed(&json!({"status": "online"})), None);
        assert_eq!(
            reason_for_listed(&json!({"status": "delisted"})),
            Some("Coinbase product status is delisted.".to_string())
        );
        assert_eq!(
            reason_for_listed(&json!({})),
            Some("Coinbase product status is unknown.".to_string())
        );
        assert_eq!(
            reason_for_listed(
                &json!({"status": "online", "cancel_only": true, "trading_disabled": true})
            ),
            Some("Coinbase product is restricted: cancel_only, trading_disabled.".to_string())
        );
        assert_eq!(
            reason_for_listed(&json!({"status": "online", "view_only": false})),
            None
        );
    }

    #[test]
    fn stable_pair_short_circuits_restricted() {
        let p = stable_synthetic("USDC-USD").expect("stable");
        assert_eq!(p["status"], json!("online"));
        assert_eq!(
            reason_for_listed(&p),
            Some("Coinbase product is restricted: trading_disabled.".to_string())
        );
        assert_eq!(stable_synthetic("ETH-USD"), None);
        assert_eq!(stable_synthetic("USDC"), None);
    }

    #[test]
    fn absent_cache_evicts_oldest_at_limit() {
        for i in 0..ABSENT_CACHE_LIMIT + 5 {
            let k = format!("P{i:04}-USD");
            AbsentCache::insert(&k, "alive", Instant::now() + ABSENT_UNKNOWN_TTL);
        }
        let cache = AbsentCache::global().lock().unwrap();
        assert_eq!(cache.map.len(), ABSENT_CACHE_LIMIT);
        assert!(!cache.map.contains_key("P0000-USD"));
        assert!(
            cache
                .map
                .contains_key(&format!("P{:04}-USD", ABSENT_CACHE_LIMIT + 4))
        );
    }
}
