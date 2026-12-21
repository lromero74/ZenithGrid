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
use std::future::Future;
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
/// Quiet time between consecutive network probes inside one handler call.
/// Coinbase's public product endpoint shares an IP rate bucket with the stream
/// and a cold dead-product cache fires one probe per held absent product.
const PROBE_SPACING: Duration = Duration::from_millis(400);
/// Pause before the single retry of a 429 that carries no usable `Retry-After`.
const RATE_LIMIT_DEFAULT_PAUSE: Duration = Duration::from_secs(1);
/// Longest pause honored from a `Retry-After` header.
const RATE_LIMIT_MAX_PAUSE: Duration = Duration::from_secs(2);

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

/// Raw HTTP answer from the public product endpoint, before interpretation.
struct ProductAnswer {
    status: u16,
    body: String,
    /// Raw `Retry-After` header text, if the answer carried one.
    retry_after: Option<String>,
}

/// How long to pause before retrying a 429: the `Retry-After` header when it
/// is a whole number of seconds, else the default, never above the cap.
fn rate_limit_pause(retry_after: Option<&str>) -> Duration {
    retry_after
        .and_then(|v| v.trim().parse::<u64>().ok())
        .map_or(RATE_LIMIT_DEFAULT_PAUSE, Duration::from_secs)
        .min(RATE_LIMIT_MAX_PAUSE)
}

/// Spaces the network probes of ONE handler call. Answers that need no
/// network (cached dead, stable synthetic) never go through it.
#[derive(Default)]
struct ProbePacer {
    probed: bool,
}

impl ProbePacer {
    /// Call right before a network request: every request after the first in
    /// this handler call waits `PROBE_SPACING` first.
    async fn wait_turn(&mut self) {
        if self.probed {
            tokio::time::sleep(PROBE_SPACING).await;
        }
        self.probed = true;
    }
}

/// Answers that need no network: stable pairs short-circuit, and a
/// proven-dead id fails before any HTTP. Mirrors `public_market_data.get_product`.
fn local_product_answer(product_id: &str) -> Option<ApiResult<Value>> {
    if let Some(synthetic) = stable_synthetic(product_id) {
        return Some(Ok(synthetic));
    }
    if dead_kind(product_id).is_some() {
        return Some(Err(ApiError::internal(format!(
            "product {product_id} proven dead (cached)"
        ))));
    }
    None
}

/// Interpret one raw answer: a success clears the dead record, and only dead
/// answers are recorded. Everything else (429, 5xx, ...) just fails.
fn interpret_answer(product_id: &str, answer: &ProductAnswer) -> ApiResult<Value> {
    if !(200..300).contains(&answer.status) {
        if let Some(kind) = is_dead_answer(answer.status, &answer.body, product_id) {
            note_dead(product_id, kind);
        }
        return Err(ApiError::internal(format!(
            "public product {product_id} HTTP {}",
            answer.status
        )));
    }
    let value: Value = serde_json::from_str(&answer.body).map_err(ApiError::internal)?;
    clear_dead(product_id);
    Ok(value)
}

/// Unsigned per-product probe. `fetch` performs ONE HTTP request; it is a
/// parameter so pacing and retry are testable without a network. A 429 is
/// retried once after a short pause; a 429 that persists is just a failure
/// (never recorded dead), so the caller treats the product as unknown.
/// Mirrors `public_market_data.get_product`, which Python additionally
/// paces through its shared client.
async fn probe_public_product<F, Fut>(
    product_id: &str,
    pacer: &mut ProbePacer,
    mut fetch: F,
) -> ApiResult<Value>
where
    F: FnMut() -> Fut,
    Fut: Future<Output = ApiResult<ProductAnswer>>,
{
    if let Some(local) = local_product_answer(product_id) {
        return local;
    }
    pacer.wait_turn().await;
    let mut answer = fetch().await?;
    if answer.status == 429 {
        tokio::time::sleep(rate_limit_pause(answer.retry_after.as_deref())).await;
        answer = fetch().await?;
    }
    interpret_answer(product_id, &answer)
}

/// The real single request against Coinbase's public product endpoint.
async fn request_public_product(product_id: String) -> ApiResult<ProductAnswer> {
    let client = crate::stream::service::http_client().map_err(ApiError::internal)?;
    let url = format!(
        "{}/api/v3/brokerage/market/products/{product_id}",
        exchange::BASE_URL
    );
    let resp = client.get(&url).send().await.map_err(ApiError::internal)?;
    let status = resp.status().as_u16();
    let retry_after = resp
        .headers()
        .get(reqwest::header::RETRY_AFTER)
        .and_then(|v| v.to_str().ok())
        .map(str::to_string);
    let body = resp.text().await.map_err(ApiError::internal)?;
    Ok(ProductAnswer {
        status,
        body,
        retry_after,
    })
}

/// Verdicts for the held products missing from the catalog: returns the
/// proven-dead ones (key -> reason). Unverifiable ones stay unflagged.
async fn verify_absent_products<F, Fut>(absent: &[String], mut fetch: F) -> HashMap<String, String>
where
    F: FnMut(String) -> Fut,
    Fut: Future<Output = ApiResult<ProductAnswer>>,
{
    let mut pacer = ProbePacer::default();
    let mut verified_dead: HashMap<String, String> = HashMap::new();
    let mut new_verifications = 0usize;
    for product_id in absent {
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
        match probe_public_product(product_id, &mut pacer, || fetch(product_id.clone())).await {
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
    verified_dead
}

/// One flagged-position entry. `kind` is "dead" only for a proven-dead
/// product; a catalog-listed bad status is "paused" (the market may resume,
/// e.g. after a maintenance window). Mirrors the Python response model.
fn flag_entry(position_id: i32, product_id: &str, reason: &str, kind: &str) -> Value {
    let mut obj = Map::new();
    obj.insert("position_id".to_string(), json!(position_id));
    obj.insert("product_id".to_string(), json!(product_id));
    obj.insert("reason".to_string(), json!(reason));
    obj.insert("kind".to_string(), json!(kind));
    Value::Object(obj)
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
    let verified_dead = verify_absent_products(&absent, request_public_product).await;
    let mut result = vec![];
    for (id, pid) in &coinbase {
        match listed.get(&pid.to_uppercase()) {
            None => {
                if let Some(reason) = verified_dead.get(&pid.to_uppercase()) {
                    result.push(flag_entry(*id, pid, reason, "dead"));
                }
            }
            Some(product) => {
                if let Some(reason) = reason_for_listed(product) {
                    result.push(flag_entry(*id, pid, &reason, "paused"));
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
    fn flag_entry_carries_kind() {
        let dead = flag_entry(7, "GRT-BTC", "gone", "dead");
        assert_eq!(dead["position_id"], json!(7));
        assert_eq!(dead["product_id"], json!("GRT-BTC"));
        assert_eq!(dead["reason"], json!("gone"));
        assert_eq!(dead["kind"], json!("dead"));
        let paused = flag_entry(8, "BTC-USDC", "offline", "paused");
        assert_eq!(paused["kind"], json!("paused"));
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

    // ---- pacing and 429 retry (offline: scripted fetch + tokio paused clock) ----

    use std::cell::RefCell;
    use tokio::time::Instant as TokioInstant;

    const DEAD_404: &str =
        r#"{"error":"NOT_FOUND","message":"ProductID \"{ID}\" could not be found"}"#;

    fn raw(status: u16, body: &str, retry_after: Option<&str>) -> ApiResult<ProductAnswer> {
        Ok(ProductAnswer {
            status,
            body: body.to_string(),
            retry_after: retry_after.map(str::to_string),
        })
    }

    fn alive() -> ApiResult<ProductAnswer> {
        raw(200, r#"{"status":"online"}"#, None)
    }

    fn dead_404(id: &str) -> ApiResult<ProductAnswer> {
        raw(404, &DEAD_404.replace("{ID}", id), None)
    }

    /// A scripted exchange: per-product queues of answers, plus the paused-clock
    /// instant of every request. An unscripted request is a test bug -> panic.
    struct FakeExchange {
        scripts: RefCell<HashMap<String, VecDeque<ApiResult<ProductAnswer>>>>,
        calls: RefCell<Vec<(String, TokioInstant)>>,
    }

    impl FakeExchange {
        fn new(scripts: Vec<(&str, Vec<ApiResult<ProductAnswer>>)>) -> Self {
            FakeExchange {
                scripts: RefCell::new(
                    scripts
                        .into_iter()
                        .map(|(id, answers)| (id.to_string(), answers.into()))
                        .collect(),
                ),
                calls: RefCell::new(vec![]),
            }
        }

        async fn fetch(&self, product_id: String) -> ApiResult<ProductAnswer> {
            self.calls
                .borrow_mut()
                .push((product_id.clone(), TokioInstant::now()));
            self.scripts
                .borrow_mut()
                .get_mut(&product_id)
                .and_then(|queue| queue.pop_front())
                .unwrap_or_else(|| panic!("unscripted request for {product_id}"))
        }

        fn call_count(&self) -> usize {
            self.calls.borrow().len()
        }

        /// Offsets of every request from `t0`, in call order.
        fn offsets(&self, t0: TokioInstant) -> Vec<Duration> {
            self.calls.borrow().iter().map(|(_, t)| *t - t0).collect()
        }

        fn unconsumed(&self, product_id: &str) -> usize {
            self.scripts
                .borrow()
                .get(product_id)
                .map_or(0, VecDeque::len)
        }
    }

    /// The paused clock advances to the timer deadline (rounded up to a
    /// millisecond tick), so compare with a small tolerance instead of `==`.
    fn assert_gap(actual: Duration, expected: Duration) {
        assert!(
            actual >= expected && actual < expected + Duration::from_millis(5),
            "expected a gap of {expected:?}, got {actual:?}"
        );
    }

    #[test]
    fn rate_limit_pause_honors_whole_second_retry_after_capped() {
        assert_eq!(rate_limit_pause(None), Duration::from_secs(1));
        assert_eq!(rate_limit_pause(Some("2")), Duration::from_secs(2));
        assert_eq!(rate_limit_pause(Some(" 2 ")), Duration::from_secs(2));
        assert_eq!(rate_limit_pause(Some("30")), Duration::from_secs(2));
        assert_eq!(rate_limit_pause(Some("")), Duration::from_secs(1));
        assert_eq!(rate_limit_pause(Some("-1")), Duration::from_secs(1));
        assert_eq!(
            rate_limit_pause(Some("Wed, 21 Oct 2026 07:28:00 GMT")),
            Duration::from_secs(1)
        );
    }

    #[tokio::test(start_paused = true)]
    async fn network_probes_are_spaced_and_the_first_does_not_wait() {
        let absent: Vec<String> = ["PACE1A-USD", "PACE1B-USD", "PACE1C-USD"]
            .map(String::from)
            .to_vec();
        let ex = FakeExchange::new(vec![
            ("PACE1A-USD", vec![alive()]),
            ("PACE1B-USD", vec![alive()]),
            ("PACE1C-USD", vec![alive()]),
        ]);
        let t0 = TokioInstant::now();
        let dead = verify_absent_products(&absent, |id| ex.fetch(id)).await;
        assert!(dead.is_empty());
        let at = ex.offsets(t0);
        assert_eq!(at.len(), 3);
        assert_eq!(at[0], Duration::ZERO, "the first probe must not wait");
        assert_gap(at[1] - at[0], PROBE_SPACING);
        assert_gap(at[2] - at[1], PROBE_SPACING);
    }

    #[tokio::test(start_paused = true)]
    async fn cached_dead_and_synthetic_answers_do_not_wait() {
        note_dead("PACE2DEAD-USD", "not_found");
        let absent: Vec<String> = ["PACE2A-USD", "USDS-USD", "PACE2DEAD-USD", "PACE2B-USD"]
            .map(String::from)
            .to_vec();
        let ex = FakeExchange::new(vec![
            ("PACE2A-USD", vec![alive()]),
            ("PACE2B-USD", vec![alive()]),
        ]);
        let t0 = TokioInstant::now();
        let dead = verify_absent_products(&absent, |id| ex.fetch(id)).await;
        // Only the two real products hit the network, one spacing apart; the
        // synthetic stable pair and the cached-dead id added no waiting.
        let at = ex.offsets(t0);
        assert_eq!(at.len(), 2);
        assert_eq!(at[0], Duration::ZERO);
        assert_gap(at[1], PROBE_SPACING);
        assert_eq!(TokioInstant::now() - t0, at[1]);
        assert!(dead["PACE2DEAD-USD"].contains("(not_found)"));
    }

    #[tokio::test(start_paused = true)]
    async fn local_answers_never_wait_even_after_a_network_probe() {
        note_dead("PACE3DEAD-USD", "invalid_argument");
        let mut pacer = ProbePacer::default();
        let ex = FakeExchange::new(vec![("PACE3A-USD", vec![alive()])]);
        probe_public_product("PACE3A-USD", &mut pacer, || ex.fetch("PACE3A-USD".into()))
            .await
            .expect("alive");
        let before = TokioInstant::now();
        let synthetic =
            probe_public_product("DAI-USD", &mut pacer, || ex.fetch("DAI-USD".into())).await;
        let cached_dead = probe_public_product("PACE3DEAD-USD", &mut pacer, || {
            ex.fetch("PACE3DEAD-USD".into())
        })
        .await;
        assert_eq!(TokioInstant::now() - before, Duration::ZERO);
        assert_eq!(synthetic.expect("stable pair")["status"], json!("online"));
        assert!(cached_dead.is_err());
        assert_eq!(
            ex.call_count(),
            1,
            "local answers must not reach the network"
        );
    }

    #[tokio::test(start_paused = true)]
    async fn a_429_is_retried_once_after_the_default_pause() {
        let mut pacer = ProbePacer::default();
        let ex = FakeExchange::new(vec![("PACE4-USD", vec![raw(429, "{}", None), alive()])]);
        let t0 = TokioInstant::now();
        let got = probe_public_product("PACE4-USD", &mut pacer, || ex.fetch("PACE4-USD".into()))
            .await
            .expect("the retry succeeds");
        assert_eq!(got["status"], json!("online"));
        let at = ex.offsets(t0);
        assert_eq!(at.len(), 2);
        assert_gap(at[1] - at[0], RATE_LIMIT_DEFAULT_PAUSE);
    }

    #[tokio::test(start_paused = true)]
    async fn retry_after_header_sets_the_pause_and_is_capped() {
        for (id, header, expected) in [
            ("PACE5A-USD", "2", Duration::from_secs(2)),
            ("PACE5B-USD", "30", RATE_LIMIT_MAX_PAUSE),
        ] {
            let mut pacer = ProbePacer::default();
            let ex = FakeExchange::new(vec![(id, vec![raw(429, "{}", Some(header)), alive()])]);
            let t0 = TokioInstant::now();
            probe_public_product(id, &mut pacer, || ex.fetch(id.into()))
                .await
                .expect("the retry succeeds");
            let at = ex.offsets(t0);
            assert_gap(at[1] - at[0], expected);
        }
    }

    #[tokio::test(start_paused = true)]
    async fn a_persistent_429_is_not_retried_again_and_is_not_dead() {
        let mut pacer = ProbePacer::default();
        let ex = FakeExchange::new(vec![(
            "PACE6-USD",
            vec![raw(429, "{}", None), raw(429, "{}", None), alive()],
        )]);
        let got =
            probe_public_product("PACE6-USD", &mut pacer, || ex.fetch("PACE6-USD".into())).await;
        assert!(got.is_err(), "a persisting 429 fails open (unknown)");
        assert_eq!(ex.call_count(), 2, "exactly one retry");
        assert_eq!(ex.unconsumed("PACE6-USD"), 1);
        assert_eq!(
            dead_kind("PACE6-USD"),
            None,
            "429 never proves a product dead"
        );
    }

    #[tokio::test(start_paused = true)]
    async fn a_dead_404_is_recorded_and_not_retried() {
        let mut pacer = ProbePacer::default();
        let ex = FakeExchange::new(vec![("PACE7-USD", vec![dead_404("PACE7-USD"), alive()])]);
        let got =
            probe_public_product("PACE7-USD", &mut pacer, || ex.fetch("PACE7-USD".into())).await;
        assert!(got.is_err());
        assert_eq!(ex.call_count(), 1);
        assert_eq!(dead_kind("PACE7-USD").as_deref(), Some("not_found"));
    }

    #[tokio::test(start_paused = true)]
    async fn a_dead_answer_after_the_retry_is_still_recorded() {
        let mut pacer = ProbePacer::default();
        let ex = FakeExchange::new(vec![(
            "PACE8-USD",
            vec![raw(429, "{}", None), dead_404("PACE8-USD")],
        )]);
        let got =
            probe_public_product("PACE8-USD", &mut pacer, || ex.fetch("PACE8-USD".into())).await;
        assert!(got.is_err());
        assert_eq!(ex.call_count(), 2);
        assert_eq!(dead_kind("PACE8-USD").as_deref(), Some("not_found"));
    }

    #[tokio::test(start_paused = true)]
    async fn other_failures_are_not_retried() {
        let mut pacer = ProbePacer::default();
        let ex = FakeExchange::new(vec![
            ("PACE9A-USD", vec![raw(500, "boom", None), alive()]),
            (
                "PACE9B-USD",
                vec![Err(ApiError::internal("transport down")), alive()],
            ),
        ]);
        for id in ["PACE9A-USD", "PACE9B-USD"] {
            let got = probe_public_product(id, &mut pacer, || ex.fetch(id.into())).await;
            assert!(got.is_err());
        }
        assert_eq!(ex.call_count(), 2, "5xx and transport errors get no retry");
    }

    #[tokio::test(start_paused = true)]
    async fn a_throttled_product_stays_unflagged_and_does_not_block_later_ones() {
        let absent: Vec<String> = ["PACE10A-USD", "PACE10B-USD"].map(String::from).to_vec();
        let ex = FakeExchange::new(vec![
            (
                "PACE10A-USD",
                vec![raw(429, "{}", None), raw(429, "{}", None)],
            ),
            ("PACE10B-USD", vec![dead_404("PACE10B-USD")]),
        ]);
        let t0 = TokioInstant::now();
        let dead = verify_absent_products(&absent, |id| ex.fetch(id)).await;
        assert_eq!(dead.len(), 1);
        assert!(dead["PACE10B-USD"].contains("is no longer available (not_found)"));
        let at = ex.offsets(t0);
        assert_eq!(at.len(), 3);
        assert_gap(at[1] - at[0], RATE_LIMIT_DEFAULT_PAUSE);
        assert_gap(at[2] - at[1], PROBE_SPACING);
    }

    #[tokio::test(start_paused = true)]
    async fn verification_stays_bounded_by_the_verify_limit() {
        let ids: Vec<String> = (0..ABSENT_VERIFY_LIMIT + 5)
            .map(|i| format!("PACE11N{i:02}-USD"))
            .collect();
        let scripts = ids.iter().map(|id| (id.as_str(), vec![alive()])).collect();
        let ex = FakeExchange::new(scripts);
        verify_absent_products(&ids, |id| ex.fetch(id)).await;
        assert_eq!(ex.call_count(), ABSENT_VERIFY_LIMIT);
    }
}
