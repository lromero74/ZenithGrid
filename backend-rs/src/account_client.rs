//! One place that turns an `accounts` row into "what can talk to the
//! exchange for THIS account". Routes used to each assume "every non-paper
//! account is Coinbase", which would sign another exchange's credentials as
//! Coinbase (or silently return `{}`).
//!
//! Decision table (first match wins; mirrors Python's
//! `get_exchange_client_for_account` / `_build_cex_client`, except that an
//! unknown exchange string is `Unsupported` here instead of falling through
//! to Coinbase):
//!
//! | row                                                  | variant                     |
//! |------------------------------------------------------|-----------------------------|
//! | `is_paper_trading` true (any type/exchange)          | `Paper`                     |
//! | `type != "cex"` (dex, unknown)                       | `Unsupported(type)`         |
//! | `type == "cex"`, exchange not NULL/""/"coinbase"     | `Unsupported(exchange)`     |
//! | cex, exchange NULL/""/"coinbase", usable credentials | `Coinbase(client)`          |
//! | cex, exchange NULL/""/"coinbase", no credentials     | `MissingCredentials`        |
//!
//! No client is cached here: every client is built for exactly the account
//! it is resolved for (credentials read by that account's id, client tagged
//! with that id), so nothing is shared across accounts or users.

use serde_json::Value;
use sqlx::PgPool;

use crate::AppState;
use crate::error::{ApiError, ApiResult};
use crate::exchange::{self, CoinbaseClient, Credentials, ReqwestTransport};
use crate::portfolio_cache;

/// Serializes tests that drive the process-global price gate (cooldown
/// state is global by design, so gate tests must not run concurrently).
#[cfg(test)]
pub(crate) static PRICE_GATE_TEST_LOCK: tokio::sync::Mutex<()> = tokio::sync::Mutex::const_new(());

/// The facts about an account row the resolver needs.
#[derive(Debug, Clone)]
pub struct AccountRef<'a> {
    pub id: i32,
    pub account_type: &'a str,
    pub exchange: Option<&'a str>,
    pub is_paper_trading: bool,
}

/// What can serve exchange calls for one account.
pub enum AccountClient {
    /// Paper account: balances live in the DB (`paper_balances`), prices are
    /// public market data. No signed client exists.
    Paper,
    /// Live Coinbase account with usable credentials, scoped to its id.
    Coinbase(CoinbaseClient<ReqwestTransport>),
    /// Coinbase account whose key name/secret are absent or empty.
    MissingCredentials,
    /// Not a Coinbase CEX (dex, bybit, mt5_bridge, propguard, unknown): the
    /// string is the offending type or exchange. Never treated as Coinbase.
    Unsupported(String),
}

/// Which backend an account row selects, before credentials are looked at.
#[derive(Debug, PartialEq, Eq)]
pub enum AccountKind {
    Paper,
    Coinbase,
    Unsupported(String),
}

/// Pure row -> kind decision (see the table in the module docs).
pub fn classify(a: &AccountRef<'_>) -> AccountKind {
    if a.is_paper_trading {
        return AccountKind::Paper;
    }
    if a.account_type != "cex" {
        return AccountKind::Unsupported(a.account_type.to_string());
    }
    match a.exchange {
        None | Some("") | Some("coinbase") => AccountKind::Coinbase,
        Some(other) => AccountKind::Unsupported(other.to_string()),
    }
}

/// Decrypt a stored credential (Fernet tokens start `gAAAAA`; anything else
/// is plaintext); empty/absent -> `None`.
pub(crate) fn maybe_decrypt(
    val: &Option<String>,
    encryption_key: &str,
) -> ApiResult<Option<String>> {
    let Some(v) = val else {
        return Ok(None);
    };
    if v.is_empty() {
        return Ok(None);
    }
    if v.starts_with("gAAAAA") {
        return Ok(Some(crate::routes::mfa::decrypt_value(v, encryption_key)?));
    }
    Ok(Some(v.clone()))
}

/// Build the variant for `a` from already-loaded raw credential columns
/// (no DB, no network). `resolve` is this plus the credential read.
pub(crate) fn build(
    a: &AccountRef<'_>,
    key_name: &Option<String>,
    private_key: &Option<String>,
    encryption_key: &str,
) -> ApiResult<AccountClient> {
    match classify(a) {
        AccountKind::Paper => Ok(AccountClient::Paper),
        AccountKind::Unsupported(what) => Ok(AccountClient::Unsupported(what)),
        AccountKind::Coinbase => {
            let credentials = Credentials::detect(
                maybe_decrypt(key_name, encryption_key)?,
                maybe_decrypt(private_key, encryption_key)?,
                None,
                None,
            );
            let Some(credentials) = credentials else {
                return Ok(AccountClient::MissingCredentials);
            };
            let http = crate::stream::service::http_client().map_err(ApiError::internal)?;
            Ok(AccountClient::Coinbase(CoinbaseClient::new(
                credentials,
                Some(a.id),
                ReqwestTransport { client: http },
            )))
        }
    }
}

/// Resolve the client for ONE account. Credentials are read by `a.id` only
/// (and only when the row is a Coinbase CEX).
pub async fn resolve(state: &AppState, a: &AccountRef<'_>) -> ApiResult<AccountClient> {
    if classify(a) != AccountKind::Coinbase {
        return build(a, &None, &None, &state.settings.encryption_key);
    }
    let creds: Option<(Option<String>, Option<String>)> =
        sqlx::query_as("SELECT api_key_name, api_private_key FROM trading.accounts WHERE id = $1")
            .bind(a.id)
            .fetch_optional(&state.db as &PgPool)
            .await?;
    let (key_name, private_key) = creds.unwrap_or((None, None));
    build(a, &key_name, &private_key, &state.settings.encryption_key)
}

/// Public (unsigned) product catalog through the shared 1h
/// `public_all_products` cache (mirrors `public_market_data.list_products`).
/// Global market data: identical for every account, so not account-keyed.
/// `bypass` forces a fresh fetch like Python's `bypass_cache`.
pub async fn public_products(bypass: bool) -> ApiResult<Vec<Value>> {
    let cache = portfolio_cache::global();
    let key = portfolio_cache::products_key();
    if !bypass && let Some(Value::Array(cached)) = cache.get_body(&key) {
        return Ok(cached);
    }
    let http = crate::stream::service::http_client().map_err(ApiError::internal)?;
    let products = crate::stream::service::fetch_products(&http, exchange::BASE_URL)
        .await
        .map_err(ApiError::internal)?;
    if !bypass {
        cache.set_body(
            &key,
            Value::Array(products.clone()),
            portfolio_cache::PRODUCTS_TTL,
        );
    }
    Ok(products)
}

/// Process-global gate for physical public ticker fetches — the Rust
/// counterpart of the bounds Python's `_public_request` pacer gives
/// `get_ticker` (and therefore `get_current_price`): at most
/// `MAX_PHYSICAL_IN_FLIGHT` fetches in flight, emissions paced
/// `DEFAULT_INTERVAL` apart, a 429 anywhere puts every new fetch on a
/// `DEFAULT_COOLDOWN` cooldown, and concurrent misses for the same
/// product share one fetch (Python's single-flight `get_or_fetch`).
/// Without it, the decision-29 portfolio fallback's `join_all` fan-out
/// fired one unpaced send per bulk-missing symbol, duplicated sends
/// across simultaneous refreshes, and retried straight through a 429.
mod price_gate {
    use std::collections::HashMap;
    use std::future::Future;
    use std::pin::Pin;
    use std::sync::{Arc, LazyLock, Mutex, RwLock};
    use std::time::{Duration, Instant};

    use futures_util::FutureExt;
    use tokio::sync::{OwnedSemaphorePermit, Semaphore};

    /// Mirror of `PUBLIC_REQUEST_MAX_PHYSICAL_IN_FLIGHT` (Python).
    pub const MAX_PHYSICAL_IN_FLIGHT: usize = 4;
    /// Mirror of `PUBLIC_REQUEST_MIN_INTERVAL_SECONDS` (Python).
    pub const DEFAULT_INTERVAL: Duration = Duration::from_millis(200);
    /// Mirror of `PUBLIC_RATE_LIMIT_COOLDOWN_SECONDS` (Python).
    pub const DEFAULT_COOLDOWN: Duration = Duration::from_secs(60);

    type SharedFetch =
        futures_util::future::Shared<Pin<Box<dyn Future<Output = Result<f64, String>> + Send>>>;

    #[derive(Default)]
    struct Pacer {
        last_emission: Option<Instant>,
        cooldown_until: Option<Instant>,
    }

    struct Gate {
        semaphore: Arc<Semaphore>,
        pacer: Mutex<Pacer>,
        in_flight: Mutex<HashMap<String, Arc<SharedFetch>>>,
        interval: Duration,
        cooldown: Duration,
    }

    impl Gate {
        fn new(interval: Duration, cooldown: Duration) -> Self {
            Gate {
                semaphore: Arc::new(Semaphore::new(MAX_PHYSICAL_IN_FLIGHT)),
                pacer: Mutex::new(Pacer::default()),
                in_flight: Mutex::new(HashMap::new()),
                interval,
                cooldown,
            }
        }
    }

    static GATE: LazyLock<RwLock<Arc<Gate>>> =
        LazyLock::new(|| RwLock::new(Arc::new(Gate::new(DEFAULT_INTERVAL, DEFAULT_COOLDOWN))));

    fn current() -> Arc<Gate> {
        GATE.read().unwrap().clone()
    }

    /// Test hook: swap in a fresh gate with the given pacing/cooldown so
    /// tests can observe cooldown expiry without real 60s sleeps.
    #[cfg(test)]
    pub fn reset_for_test(interval: Duration, cooldown: Duration) {
        *GATE.write().unwrap() = Arc::new(Gate::new(interval, cooldown));
    }

    /// Removes a creator's in-flight entry when the creator's
    /// `shared` call ends — by settling or by being dropped — so the
    /// entry, and the fetch future it pins (semaphore permit
    /// included), can never outlive the call that created it.
    struct EntryCleanup {
        gate: Arc<Gate>,
        product_id: String,
        shared: Arc<SharedFetch>,
    }

    impl Drop for EntryCleanup {
        fn drop(&mut self) {
            let Ok(mut map) = self.gate.in_flight.lock() else {
                return;
            };
            if map
                .get(&self.product_id)
                .is_some_and(|existing| Arc::ptr_eq(existing, &self.shared))
            {
                map.remove(&self.product_id);
            }
        }
    }

    /// Run `fetch` for `product_id`, sharing one in-flight execution
    /// across concurrent callers (single-flight, like Python's
    /// `get_or_fetch`): the first caller's fetch runs, followers await
    /// the same outcome. The creator holds the entry through an
    /// [`EntryCleanup`] guard, so the entry is removed when the
    /// creator's call settles OR when the creator is dropped mid-await
    /// (request timeout/cancel): a cancelled creator can neither
    /// strand the entry — later callers would await a fetch nobody
    /// drives, and the fetch's semaphore permit would never be
    /// released — nor leave a settled result parked in the map past
    /// the price cache's TTL. Whoever drives the fetch to completion,
    /// its result lives only in the price cache (and errors only in
    /// the designed 404 negative cache). One corner widens: if the
    /// creator is dropped while a follower still drives the fetch, a
    /// new caller starts a second fetch for the product instead of
    /// joining the orphaned one; the semaphore and pacer still bound
    /// the upstream cost.
    pub async fn shared<F, Fut>(product_id: &str, fetch: F) -> Result<f64, String>
    where
        F: FnOnce() -> Fut,
        Fut: Future<Output = Result<f64, String>> + Send + 'static,
    {
        let gate = current();
        let (shared, creator) = {
            let mut map = gate.in_flight.lock().unwrap();
            if let Some(existing) = map.get(product_id) {
                (existing.clone(), false)
            } else {
                let fut: Pin<Box<dyn Future<Output = Result<f64, String>> + Send>> =
                    Box::pin(fetch());
                let shared: SharedFetch = fut.shared();
                let arc = Arc::new(shared);
                map.insert(product_id.to_string(), arc.clone());
                (arc, true)
            }
        };
        let _cleanup = creator.then(|| EntryCleanup {
            gate: gate.clone(),
            product_id: product_id.to_string(),
            shared: shared.clone(),
        });
        (*shared).clone().await
    }

    /// Gate one physical fetch: fail fast while a 429 cooldown is
    /// active (no upstream send at all), cap concurrent fetches at
    /// `MAX_PHYSICAL_IN_FLIGHT`, and pace emissions at least
    /// `interval` apart by reserving the emission slot up front
    /// (Python's ordinary-reservation model; a cancelled waiter leaves
    /// its slot stamped, wasting at most one interval). The cooldown
    /// is re-checked after the pacing wait, like Python's emission
    /// loop, so a 429 that lands while this fetch queues still blocks
    /// it. Deliberate divergence from Python: on 429 Python sleeps out
    /// the cooldown inside the request and retries once; here the
    /// fetch fails fast and the NEXT refresh after the cooldown
    /// succeeds — the call-volume protection is identical, only the
    /// latency shape differs.
    pub async fn acquire(product_id: &str) -> Result<OwnedSemaphorePermit, String> {
        let gate = current();
        let cooling = |pacer: &Pacer| {
            pacer
                .cooldown_until
                .is_some_and(|until| Instant::now() < until)
        };
        {
            let pacer = gate.pacer.lock().unwrap();
            if cooling(&pacer) {
                return Err(format!(
                    "public ticker {product_id} rate-limited (429 cooldown in effect)"
                ));
            }
        }
        let permit = gate
            .semaphore
            .clone()
            .acquire_owned()
            .await
            .map_err(|_| "public price gate closed".to_string())?;
        let emission = {
            let mut pacer = gate.pacer.lock().unwrap();
            let now = Instant::now();
            let slot = match pacer.last_emission {
                Some(t) if t + gate.interval > now => t + gate.interval,
                _ => now,
            };
            pacer.last_emission = Some(slot);
            slot
        };
        let wait = emission.saturating_duration_since(Instant::now());
        if wait > Duration::ZERO {
            tokio::time::sleep(wait).await;
        }
        {
            let pacer = gate.pacer.lock().unwrap();
            if cooling(&pacer) {
                return Err(format!(
                    "public ticker {product_id} rate-limited (429 cooldown in effect)"
                ));
            }
        }
        Ok(permit)
    }

    /// Record a physical 429: every new fetch cools down until
    /// `cooldown` from now (Python sets the same process-global
    /// deadline in `_public_request`).
    pub fn note_rate_limited() {
        let gate = current();
        let mut pacer = gate.pacer.lock().unwrap();
        let until = Instant::now() + gate.cooldown;
        if pacer.cooldown_until.is_none_or(|u| u < until) {
            pacer.cooldown_until = Some(until);
        }
    }
}

/// Unauthenticated public ticker mid-price, through the shared `price_`
/// cache (mirrors `public_endpoints.get_current_price` over
/// `public_market_data.get_ticker`): stable pairs resolve to 1.0 with no
/// upstream call, a 404 is negative-cached, mid-price falls back to the most
/// recent trade, and any failure is an error (Python's unhandled 500).
pub async fn public_mid_price(product_id: &str) -> ApiResult<f64> {
    public_mid_price_via(
        || {
            let client = crate::stream::service::http_client().map_err(ApiError::internal)?;
            Ok(ReqwestTransport { client })
        },
        product_id,
    )
    .await
}

/// [`public_mid_price`] over an injectable transport. `make_transport` runs
/// only on a cache miss, so a hit never builds an HTTP client.
pub(crate) async fn public_mid_price_via<T, F>(
    make_transport: F,
    product_id: &str,
) -> ApiResult<f64>
where
    T: exchange::Transport + 'static,
    F: FnOnce() -> ApiResult<T> + Send + 'static,
{
    if let Some(stable) = exchange::stable_pair_price(product_id) {
        return Ok(stable);
    }
    let cache = portfolio_cache::global();
    let key = portfolio_cache::price_key(product_id);
    if cache.is_not_found(&key) {
        return Err(ApiError::internal(format!(
            "public ticker {product_id} not found (negative cached)"
        )));
    }
    if let Some(cached) = cache.get(&key) {
        return Ok(cached);
    }
    // Cache miss: the physical fetch runs through the shared price
    // gate (single-flight + bounded, paced emissions + 429 cooldown),
    // so a fan-out of misses cannot multiply upstream ticker calls.
    let pid = product_id.to_string();
    let outcome = price_gate::shared(product_id, move || async move {
        let _permit = price_gate::acquire(&pid).await?;
        let transport = make_transport().map_err(|e| format!("{e:?}"))?;
        let url = format!(
            "{}/api/v3/brokerage/market/products/{pid}/ticker",
            exchange::BASE_URL
        );
        let (status, ticker) = transport
            .send("GET", &url, &Default::default(), None)
            .await
            .map_err(|e| e.to_string())?;
        if status == 429 {
            price_gate::note_rate_limited();
        }
        if !(200..300).contains(&status) {
            // Python negative-caches only a 404; a 429/5xx must stay retryable.
            if status == 404 {
                cache.mark_not_found(key, portfolio_cache::NEGATIVE_TTL);
            }
            return Err(format!("public ticker {pid} HTTP {status}"));
        }
        let price = exchange::ticker_mid_price(&ticker)
            .or_else(|| exchange::ticker_trade_price(&ticker))
            .ok_or_else(|| format!("Invalid/missing price for {pid}; refusing to return 0.0"))?;
        cache.set(key, price, portfolio_cache::PRICE_TTL);
        Ok(price)
    })
    .await;
    outcome.map_err(ApiError::internal)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn acct<'a>(
        id: i32,
        account_type: &'a str,
        exchange: Option<&'a str>,
        paper: bool,
    ) -> AccountRef<'a> {
        AccountRef {
            id,
            account_type,
            exchange,
            is_paper_trading: paper,
        }
    }

    fn some(s: &str) -> Option<String> {
        Some(s.to_string())
    }

    #[test]
    fn paper_row_is_paper_even_with_credentials_or_odd_exchange() {
        let a = acct(1, "cex", Some("coinbase"), true);
        assert!(matches!(
            build(&a, &some("k"), &some("s"), "").unwrap(),
            AccountClient::Paper
        ));
        let b = acct(2, "dex", Some("bybit"), true);
        assert!(matches!(
            build(&b, &None, &None, "").unwrap(),
            AccountClient::Paper
        ));
    }

    #[test]
    fn coinbase_with_credentials_is_coinbase_scoped_to_its_id() {
        let a = acct(42, "cex", Some("coinbase"), false);
        match build(&a, &some("organizations/o/apiKeys/k"), &some("secret"), "").unwrap() {
            AccountClient::Coinbase(c) => assert_eq!(c.account_id, Some(42)),
            _ => panic!("expected Coinbase"),
        }
    }

    #[test]
    fn null_or_empty_exchange_cex_is_coinbase_like_python() {
        for ex in [None, Some("")] {
            let a = acct(3, "cex", ex, false);
            assert!(matches!(
                build(&a, &some("k"), &some("s"), "").unwrap(),
                AccountClient::Coinbase(_)
            ));
            assert!(matches!(
                build(&a, &None, &None, "").unwrap(),
                AccountClient::MissingCredentials
            ));
        }
    }

    #[test]
    fn coinbase_without_credentials_is_missing_credentials() {
        let a = acct(4, "cex", Some("coinbase"), false);
        for (k, s) in [
            (None, None),
            (some(""), some("")),
            (some("k"), None),
            (None, some("s")),
        ] {
            assert!(matches!(
                build(&a, &k, &s, "").unwrap(),
                AccountClient::MissingCredentials
            ));
        }
    }

    #[test]
    fn dex_is_unsupported_even_with_credentials() {
        let a = acct(5, "dex", None, false);
        match build(&a, &some("k"), &some("s"), "").unwrap() {
            AccountClient::Unsupported(w) => assert_eq!(w, "dex"),
            _ => panic!("expected Unsupported"),
        }
    }

    #[test]
    fn other_exchanges_are_unsupported_never_coinbase() {
        for ex in [
            "bybit",
            "mt5_bridge",
            "mt5",
            "propguard",
            "kraken",
            "Coinbase",
        ] {
            let a = acct(6, "cex", Some(ex), false);
            match build(&a, &some("k"), &some("s"), "").unwrap() {
                AccountClient::Unsupported(w) => assert_eq!(w, ex),
                _ => panic!("{ex} must be Unsupported"),
            }
        }
    }

    #[test]
    fn unknown_account_type_is_unsupported() {
        let a = acct(7, "futures", Some("coinbase"), false);
        assert_eq!(classify(&a), AccountKind::Unsupported("futures".into()));
    }

    #[test]
    fn two_accounts_never_share_a_client_or_cache_key() {
        let a = acct(10, "cex", Some("coinbase"), false);
        let b = acct(11, "cex", Some("coinbase"), false);
        let (ca, cb) = (
            build(&a, &some("ka"), &some("sa"), "").unwrap(),
            build(&b, &some("kb"), &some("sb"), "").unwrap(),
        );
        match (ca, cb) {
            (AccountClient::Coinbase(x), AccountClient::Coinbase(y)) => {
                assert_eq!(x.account_id, Some(10));
                assert_eq!(y.account_id, Some(11));
            }
            _ => panic!("expected two Coinbase clients"),
        }
        // Per-account balance cache keys carry the account id.
        assert_ne!(
            portfolio_cache::balance_key("USD", 10),
            portfolio_cache::balance_key("USD", 11)
        );
        // The resolver output depends only on the given row: a missing-creds
        // account stays MissingCredentials regardless of another's creds.
        assert!(matches!(
            build(&b, &None, &None, "").unwrap(),
            AccountClient::MissingCredentials
        ));
    }

    use serde_json::json;
    use std::collections::HashMap;
    use std::sync::{Arc, Mutex};

    /// Recorded-response transport: pops one scripted reply per call.
    struct Recorded(Mutex<Vec<(u16, Value)>>, Arc<Mutex<Vec<String>>>);

    impl exchange::Transport for Recorded {
        async fn send(
            &self,
            method: &str,
            url: &str,
            _headers: &HashMap<String, String>,
            _body: Option<&str>,
        ) -> Result<(u16, Value), exchange::ExchangeError> {
            self.1.lock().unwrap().push(format!("{method} {url}"));
            let mut s = self.0.lock().unwrap();
            if s.is_empty() {
                return Err(exchange::ExchangeError::Local("script exhausted".into()));
            }
            Ok(s.remove(0))
        }
    }

    async fn price_with(pid: &str, script: Vec<(u16, Value)>) -> (ApiResult<f64>, Vec<String>) {
        // Serialized against the gate tests: the price gate is
        // process-global, so an unrelated test's fetch must not land
        // inside a gate test's cooldown window (and vice versa).
        let _guard = PRICE_GATE_TEST_LOCK.lock().await;
        let seen = Arc::new(Mutex::new(Vec::new()));
        let t = Recorded(Mutex::new(script), seen.clone());
        let res = public_mid_price_via(|| Ok(t), pid).await;
        let calls = seen.lock().unwrap().clone();
        (res, calls)
    }

    /// Cloneable counting transport shared across concurrent callers:
    /// records every send, the peak in-flight count, and answers from a
    /// FIFO script after an artificial delay.
    #[derive(Clone, Default)]
    struct Counting {
        script: Arc<Mutex<std::collections::VecDeque<(u16, Value)>>>,
        calls: Arc<Mutex<Vec<String>>>,
        in_flight: Arc<Mutex<(usize, usize)>>,
        delay_ms: u64,
    }

    impl Counting {
        fn new(delay_ms: u64, script: Vec<(u16, Value)>) -> Self {
            Counting {
                script: Arc::new(Mutex::new(script.into())),
                delay_ms,
                ..Default::default()
            }
        }
        fn sends(&self) -> usize {
            self.calls.lock().unwrap().len()
        }
        fn max_in_flight(&self) -> usize {
            self.in_flight.lock().unwrap().1
        }
    }

    impl exchange::Transport for Counting {
        async fn send(
            &self,
            method: &str,
            url: &str,
            _headers: &HashMap<String, String>,
            _body: Option<&str>,
        ) -> Result<(u16, Value), exchange::ExchangeError> {
            {
                let mut f = self.in_flight.lock().unwrap();
                f.0 += 1;
                f.1 = f.1.max(f.0);
            }
            self.calls.lock().unwrap().push(format!("{method} {url}"));
            if self.delay_ms > 0 {
                tokio::time::sleep(std::time::Duration::from_millis(self.delay_ms)).await;
            }
            let reply = self.script.lock().unwrap().pop_front();
            {
                let mut f = self.in_flight.lock().unwrap();
                f.0 -= 1;
            }
            reply.ok_or_else(|| exchange::ExchangeError::Local("script exhausted".into()))
        }
    }

    async fn price_with_shared(pid: &str, t: &Counting) -> ApiResult<f64> {
        let t = t.clone();
        public_mid_price_via(|| Ok(t), pid).await
    }

    // Each test uses its own product id: the price cache is process-global.

    #[tokio::test]
    async fn public_price_is_mid_of_bid_ask_then_served_from_cache() {
        let ticker = json!({"best_bid": "100", "best_ask": "102"});
        let (res, calls) = price_with("MIDA-USD", vec![(200, ticker)]).await;
        assert_eq!(res.unwrap(), 101.0);
        assert_eq!(
            calls,
            vec!["GET https://api.coinbase.com/api/v3/brokerage/market/products/MIDA-USD/ticker"]
        );
        // Second read: cache hit, so an empty script (would error) is never used.
        let (again, calls) = price_with("MIDA-USD", vec![]).await;
        assert_eq!(again.unwrap(), 101.0);
        assert!(calls.is_empty());
    }

    #[tokio::test]
    async fn public_price_falls_back_to_latest_trade_without_bid_ask() {
        let ticker = json!({"best_bid": "0", "best_ask": "", "trades": [{"price": "7.5"}]});
        let (res, _) = price_with("TRDA-USD", vec![(200, ticker)]).await;
        assert_eq!(res.unwrap(), 7.5);
    }

    #[tokio::test]
    async fn public_price_without_any_price_is_an_error_and_not_cached() {
        let (res, _) = price_with("NOPA-USD", vec![(200, json!({"trades": []}))]).await;
        assert_eq!(
            res.unwrap_err().status,
            axum::http::StatusCode::INTERNAL_SERVER_ERROR
        );
        let (retry, calls) = price_with(
            "NOPA-USD",
            vec![(200, json!({"best_bid": "1", "best_ask": "3"}))],
        )
        .await;
        assert_eq!(retry.unwrap(), 2.0);
        assert_eq!(calls.len(), 1);
    }

    #[tokio::test]
    async fn public_price_stable_pair_is_one_with_no_upstream_call() {
        let (res, calls) = price_with("USDC-USD", vec![]).await;
        assert_eq!(res.unwrap(), 1.0);
        assert!(calls.is_empty());
    }

    #[tokio::test]
    async fn public_price_404_is_negative_cached() {
        let (res, calls) = price_with("GONA-USD", vec![(404, json!({}))]).await;
        assert!(res.is_err());
        assert_eq!(calls.len(), 1);
        // Negative cached: no second upstream call at all.
        let (res, calls) = price_with(
            "GONA-USD",
            vec![(200, json!({"best_bid": "1", "best_ask": "1"}))],
        )
        .await;
        assert!(res.is_err());
        assert!(calls.is_empty());
    }

    #[tokio::test]
    async fn public_price_429_enters_global_cooldown_and_blocks_new_fetches() {
        // One 429 anywhere puts EVERY new ticker fetch on cooldown
        // (Python's `_public_request` sets a process-global cooldown on
        // 429): during the cooldown a fetch fails fast with NO upstream
        // send, for the rate-limited product and for any other product.
        let _guard = PRICE_GATE_TEST_LOCK.lock().await;
        price_gate::reset_for_test(
            std::time::Duration::from_millis(10),
            std::time::Duration::from_millis(300),
        );
        let t = Counting::new(
            0,
            vec![
                (429, json!({})),
                (200, json!({"best_bid": "2", "best_ask": "4"})),
            ],
        );
        let res = price_with_shared("RATA-USD", &t).await;
        assert!(res.is_err());
        assert_eq!(t.sends(), 1);
        // Same product, transport would now answer 200: still refused,
        // and crucially no second send happened.
        let res = price_with_shared("RATA-USD", &t).await;
        assert!(res.is_err());
        assert_eq!(t.sends(), 1);
        // A different product is equally on cooldown (global, not per-key).
        let res = price_with_shared("RATB-USD", &t).await;
        assert!(res.is_err());
        assert_eq!(t.sends(), 1);
        // After the cooldown lapses the fetch goes upstream again.
        tokio::time::sleep(std::time::Duration::from_millis(350)).await;
        let res = price_with_shared("RATA-USD", &t).await;
        assert_eq!(res.unwrap(), 3.0);
        assert_eq!(t.sends(), 2);
        price_gate::reset_for_test(price_gate::DEFAULT_INTERVAL, price_gate::DEFAULT_COOLDOWN);
    }

    #[tokio::test]
    async fn public_price_concurrent_same_product_shares_one_fetch() {
        // Single-flight (Python's `api_cache.get_or_fetch`): three
        // concurrent misses for the same product produce ONE send.
        let _guard = PRICE_GATE_TEST_LOCK.lock().await;
        let t = Counting::new(
            100,
            vec![(200, json!({"best_bid": "10", "best_ask": "12"}))],
        );
        let (a, b, c) = tokio::join!(
            price_with_shared("DEDA-USD", &t),
            price_with_shared("DEDA-USD", &t),
            price_with_shared("DEDA-USD", &t),
        );
        assert_eq!(a.unwrap(), 11.0);
        assert_eq!(b.unwrap(), 11.0);
        assert_eq!(c.unwrap(), 11.0);
        assert_eq!(t.sends(), 1);
    }

    #[tokio::test]
    async fn public_price_fanout_is_bounded_and_paced() {
        // Eight distinct products at once (the portfolio fallback's
        // join_all shape): every one is fetched, but physical sends are
        // capped at 4 in flight and paced 200ms apart, like Python's
        // `_public_request` pool (MAX_PHYSICAL_IN_FLIGHT / MIN_INTERVAL).
        let _guard = PRICE_GATE_TEST_LOCK.lock().await;
        let script: Vec<(u16, Value)> = (0..8)
            .map(|_| (200, json!({"best_bid": "1", "best_ask": "3"})))
            .collect();
        let t = Counting::new(30, script);
        let started = std::time::Instant::now();
        let mut futs = Vec::new();
        for i in 0..8 {
            let pid = format!("FAN{i}-USD");
            let tc = t.clone();
            futs.push(async move { price_with_shared(&pid, &tc).await });
        }
        let results = futures_util::future::join_all(futs).await;
        let elapsed = started.elapsed();
        for r in results {
            assert_eq!(r.unwrap(), 2.0);
        }
        assert_eq!(t.sends(), 8);
        assert!(
            t.max_in_flight() <= 4,
            "max in-flight {} exceeds the bound of 4",
            t.max_in_flight()
        );
        // 8 emissions at >=200ms spacing: the last starts >=1.4s after
        // the first. 1.2s leaves scheduling slack.
        assert!(
            elapsed >= std::time::Duration::from_millis(1200),
            "fan-out finished in {elapsed:?}; emissions were not paced"
        );
    }

    #[tokio::test]
    async fn public_price_transport_failure_is_an_error_not_cached() {
        let (res, _) = price_with("NETA-USD", vec![]).await;
        assert!(res.is_err());
        let (res, _) = price_with(
            "NETA-USD",
            vec![(200, json!({"best_bid": "5", "best_ask": "5"}))],
        )
        .await;
        assert_eq!(res.unwrap(), 5.0);
    }

    use std::future::Future;
    use std::pin::Pin;

    /// A price-gate fetch with production's shape — permit first,
    /// then the "send" — that blocks until the test opens the release
    /// channel, so a test can cancel callers while a fetch is
    /// mid-flight. `started` counts fetches that hold a permit.
    fn blocking_gate_fetch(
        pid: String,
        release: tokio::sync::watch::Sender<bool>,
        started: Arc<Mutex<usize>>,
        outcome: Result<f64, String>,
    ) -> impl FnOnce() -> Pin<Box<dyn Future<Output = Result<f64, String>> + Send>> {
        let mut rx = release.subscribe();
        move || {
            Box::pin(async move {
                let _permit = price_gate::acquire(&pid).await?;
                *started.lock().unwrap() += 1;
                let _ = rx.wait_for(|open| *open).await;
                outcome
            })
        }
    }

    async fn wait_started(started: &Arc<Mutex<usize>>, n: usize) {
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(10);
        while *started.lock().unwrap() < n {
            assert!(
                std::time::Instant::now() < deadline,
                "blocked fetches did not start"
            );
            tokio::task::yield_now().await;
        }
    }

    /// Let a just-spawned follower run until it has attached to the
    /// in-flight entry (its first poll runs synchronously to the
    /// shared await, so a handful of yields is ample).
    async fn let_follower_attach() {
        for _ in 0..10 {
            tokio::task::yield_now().await;
        }
    }

    #[tokio::test]
    async fn price_gate_cancelled_creators_free_permits_and_entries() {
        // Regression: the in-flight entry was removed only by the
        // creator after its own await settled, so a creator cancelled
        // mid-fetch (request dropped / timed out) stranded the entry
        // and the fetch's semaphore permit — the shared future is
        // never polled again — and four abandoned lookups exhausted
        // the gate, stalling every unrelated price indefinitely.
        let _guard = PRICE_GATE_TEST_LOCK.lock().await;
        price_gate::reset_for_test(
            std::time::Duration::from_millis(1),
            std::time::Duration::from_secs(60),
        );
        let (release, _) = tokio::sync::watch::channel(false);
        let started = Arc::new(Mutex::new(0usize));
        let mut creators = Vec::new();
        for i in 0..4 {
            let pid = format!("CNX{i}-USD");
            let fetch = blocking_gate_fetch(pid.clone(), release.clone(), started.clone(), Ok(1.0));
            creators.push(tokio::spawn(async move {
                price_gate::shared(&pid, fetch).await
            }));
        }
        wait_started(&started, 4).await;
        for c in &creators {
            c.abort();
        }
        // Releasing the blocked sends cannot rescue the abandoned
        // futures (nobody polls them); the permits must already be
        // free, so this unrelated lookup completes.
        let _ = release.send(true);
        tokio::time::sleep(std::time::Duration::from_millis(50)).await;
        let fifth = tokio::time::timeout(
            std::time::Duration::from_secs(5),
            price_gate::shared("CNX9-USD", || async {
                let _permit = price_gate::acquire("CNX9-USD").await?;
                Ok(9.0)
            }),
        )
        .await
        .expect("fifth lookup stalled: cancelled creators leaked gate permits");
        assert_eq!(fifth.unwrap(), 9.0);
        // An abandoned product starts a fresh fetch instead of
        // re-attaching to the stranded entry.
        let ran = Arc::new(Mutex::new(0usize));
        let ran2 = ran.clone();
        let again = price_gate::shared("CNX0-USD", move || async move {
            *ran2.lock().unwrap() += 1;
            Ok(5.0)
        })
        .await;
        assert_eq!(again.unwrap(), 5.0);
        assert_eq!(*ran.lock().unwrap(), 1);
        price_gate::reset_for_test(price_gate::DEFAULT_INTERVAL, price_gate::DEFAULT_COOLDOWN);
    }

    #[tokio::test]
    async fn price_gate_follower_survives_creator_cancellation() {
        // The creator is cancelled mid-fetch while a follower awaits
        // the same shared fetch: the follower still receives the
        // result, and the entry is released — a later lookup starts
        // fresh instead of being served the retained result.
        let _guard = PRICE_GATE_TEST_LOCK.lock().await;
        price_gate::reset_for_test(
            std::time::Duration::from_millis(1),
            std::time::Duration::from_secs(60),
        );
        let (release, _) = tokio::sync::watch::channel(false);
        let started = Arc::new(Mutex::new(0usize));
        let pid = "FLW-USD";
        let creator = tokio::spawn(price_gate::shared(
            pid,
            blocking_gate_fetch(pid.to_string(), release.clone(), started.clone(), Ok(42.0)),
        ));
        wait_started(&started, 1).await;
        let follower_fetch_calls = Arc::new(Mutex::new(0usize));
        let ffc = follower_fetch_calls.clone();
        let follower = tokio::spawn(price_gate::shared(pid, move || async move {
            *ffc.lock().unwrap() += 1;
            Ok(43.0)
        }));
        let_follower_attach().await;
        creator.abort();
        let _ = release.send(true);
        let got = tokio::time::timeout(std::time::Duration::from_secs(5), follower)
            .await
            .expect("follower stalled after creator cancellation")
            .unwrap();
        assert_eq!(got.unwrap(), 42.0);
        // Single-flight held: the follower's own fetch never ran.
        assert_eq!(*follower_fetch_calls.lock().unwrap(), 0);
        assert_eq!(*started.lock().unwrap(), 1);
        // Entry released: a fresh lookup runs a new fetch.
        let ran = Arc::new(Mutex::new(0usize));
        let ran2 = ran.clone();
        let fresh = price_gate::shared(pid, move || async move {
            *ran2.lock().unwrap() += 1;
            Ok(7.0)
        })
        .await;
        assert_eq!(fresh.unwrap(), 7.0);
        assert_eq!(*ran.lock().unwrap(), 1);
        price_gate::reset_for_test(price_gate::DEFAULT_INTERVAL, price_gate::DEFAULT_COOLDOWN);
    }

    #[tokio::test]
    async fn price_gate_error_result_is_not_retained_after_creator_cancellation() {
        // Errors live only in the designed negative cache (404s,
        // inside the fetch): when the creator is cancelled and a
        // follower drives the fetch to an error, a later lookup must
        // fetch again rather than be served the retained error from
        // the in-flight map.
        let _guard = PRICE_GATE_TEST_LOCK.lock().await;
        price_gate::reset_for_test(
            std::time::Duration::from_millis(1),
            std::time::Duration::from_secs(60),
        );
        let (release, _) = tokio::sync::watch::channel(false);
        let started = Arc::new(Mutex::new(0usize));
        let pid = "GER-USD";
        let creator = tokio::spawn(price_gate::shared(
            pid,
            blocking_gate_fetch(
                pid.to_string(),
                release.clone(),
                started.clone(),
                Err("boom".to_string()),
            ),
        ));
        wait_started(&started, 1).await;
        let follower = tokio::spawn(price_gate::shared(pid, || async { Ok(43.0) }));
        let_follower_attach().await;
        creator.abort();
        let _ = release.send(true);
        let got = tokio::time::timeout(std::time::Duration::from_secs(5), follower)
            .await
            .expect("follower stalled after creator cancellation")
            .unwrap();
        assert_eq!(got.unwrap_err(), "boom");
        let ran = Arc::new(Mutex::new(0usize));
        let ran2 = ran.clone();
        let fresh = price_gate::shared(pid, move || async move {
            *ran2.lock().unwrap() += 1;
            Ok(3.0)
        })
        .await;
        assert_eq!(fresh.unwrap(), 3.0);
        assert_eq!(*ran.lock().unwrap(), 1);
        price_gate::reset_for_test(price_gate::DEFAULT_INTERVAL, price_gate::DEFAULT_COOLDOWN);
    }

    /// Transport whose sends block until the test opens the release
    /// channel, then answer from a FIFO script; counts sends.
    #[derive(Clone)]
    struct Gated {
        script: Arc<Mutex<std::collections::VecDeque<(u16, Value)>>>,
        sends: Arc<Mutex<usize>>,
        started: Arc<Mutex<usize>>,
        release: tokio::sync::watch::Sender<bool>,
    }

    impl Gated {
        fn new(release: &tokio::sync::watch::Sender<bool>, script: Vec<(u16, Value)>) -> Self {
            Gated {
                script: Arc::new(Mutex::new(script.into())),
                sends: Arc::new(Mutex::new(0)),
                started: Arc::new(Mutex::new(0)),
                release: release.clone(),
            }
        }
        fn sends(&self) -> usize {
            *self.sends.lock().unwrap()
        }
    }

    impl exchange::Transport for Gated {
        async fn send(
            &self,
            _method: &str,
            _url: &str,
            _headers: &HashMap<String, String>,
            _body: Option<&str>,
        ) -> Result<(u16, Value), exchange::ExchangeError> {
            *self.started.lock().unwrap() += 1;
            *self.sends.lock().unwrap() += 1;
            let mut rx = self.release.subscribe();
            let _ = rx.wait_for(|open| *open).await;
            self.script
                .lock()
                .unwrap()
                .pop_front()
                .ok_or_else(|| exchange::ExchangeError::Local("script exhausted".into()))
        }
    }

    #[tokio::test]
    async fn public_price_follower_completed_fetch_is_not_served_past_ttl() {
        // A follower completes the fetch after the creator was
        // cancelled: the price is cached for its normal TTL, but once
        // that cache entry is gone (TTL expiry, simulated here by
        // deleting the entry — the state expiry leaves behind) a
        // fresh lookup must go upstream again; the in-flight map
        // must not keep serving the settled result.
        let _guard = PRICE_GATE_TEST_LOCK.lock().await;
        price_gate::reset_for_test(
            std::time::Duration::from_millis(1),
            std::time::Duration::from_secs(60),
        );
        let (release, _) = tokio::sync::watch::channel(false);
        let pid = "TTL-USD";
        let first = Gated::new(
            &release,
            vec![(200, json!({"best_bid": "10", "best_ask": "12"}))],
        );
        let t1 = first.clone();
        let creator = tokio::spawn(async move { public_mid_price_via(|| Ok(t1), pid).await });
        wait_started(&first.started, 1).await;
        let second = Gated::new(&release, vec![]);
        let t2 = second.clone();
        let follower = tokio::spawn(async move { public_mid_price_via(|| Ok(t2), pid).await });
        let_follower_attach().await;
        creator.abort();
        let _ = release.send(true);
        let got = tokio::time::timeout(std::time::Duration::from_secs(5), follower)
            .await
            .expect("follower stalled after creator cancellation")
            .unwrap();
        assert_eq!(got.unwrap(), 11.0);
        assert_eq!(first.sends(), 1);
        assert_eq!(second.sends(), 0);
        // The price-cache TTL lapses.
        portfolio_cache::global().delete(&portfolio_cache::price_key(pid));
        // A fresh lookup goes upstream again and sees the new price.
        let third = Gated::new(
            &release,
            vec![(200, json!({"best_bid": "20", "best_ask": "22"}))],
        );
        let t3 = third.clone();
        let res = public_mid_price_via(|| Ok(t3), pid).await;
        assert_eq!(res.unwrap(), 21.0);
        assert_eq!(third.sends(), 1);
        price_gate::reset_for_test(price_gate::DEFAULT_INTERVAL, price_gate::DEFAULT_COOLDOWN);
    }
}
