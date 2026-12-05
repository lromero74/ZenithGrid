//! In-process portfolio price/balance cache, mirroring Python's `api_cache`
//! (`SimpleCache`) semantics exactly: same key formats, same TTLs, same
//! invalidation lists. Like Python's module-global `api_cache`, the instance
//! is process-local (`global()`); cross-process coherence is bounded by the
//! TTLs on both sides. `account_id` is always part of scoped keys — there is
//! no unscoped/`"none"` key (cross-account rule).
//!
//! Disabled entirely when `ZENITH_PORTFOLIO_CACHE_OFF=1` (parity hermeticity:
//! the suite drives trades then reads through one long-lived server process,
//! so any caching would serve stale fixture values).

use std::collections::HashMap;
use std::future::Future;
use std::sync::{LazyLock, OnceLock, RwLock};
use std::time::{Duration, Instant};

/// Mirror of `BALANCE_CACHE_TTL` (60s) in backend/app/constants.py.
pub const BALANCE_TTL: Duration = Duration::from_secs(60);
/// Mirror of `PRICE_CACHE_TTL` (60s) in backend/app/constants.py.
pub const PRICE_TTL: Duration = Duration::from_secs(60);
/// Mirror of `NEGATIVE_CACHE_TTL` (300s) in backend/app/constants.py.
pub const NEGATIVE_TTL: Duration = Duration::from_secs(300);
/// Mirror of `AGGREGATE_VALUE_CACHE_TTL` (300s) in backend/app/constants.py.
pub const AGGREGATE_TTL: Duration = Duration::from_secs(300);
/// Mirror of the 25s `api_cache` TTL for `portfolio_acct_{id}` in
/// portfolio_fetch_service.py (the *portfolio* route's per-account response).
/// NOT the aggregate-value route's TTL: Python caches that route's values for
/// `AGGREGATE_VALUE_CACHE_TTL` instead (see `aggregate_ttl`) and has no
/// response-level cache for it at all. Wiring this 25s TTL onto
/// `/api/account/aggregate-value` was the live-parity DIFF (Rust re-fetched
/// while Python served its 300s-cached aggregate).
pub const PORTFOLIO_ACCT_TTL: Duration = Duration::from_secs(25);

/// Mirror of the per-account portfolio-response key in
/// portfolio_fetch_service.py. The value is this backend's own response body
/// (like Python's disk cache storing Python's response); key format and TTL
/// are what mirror Python. Currently only exercised by tests — the Rust port
/// does not serve `GET /api/account/portfolio` yet, and this key must NOT be
/// used for `GET /api/account/aggregate-value` (different Python route, no
/// response cache).
pub fn portfolio_acct_key(account_id: i32) -> String {
    format!("portfolio_acct_{account_id}")
}

/// Mirror of `POSITIONS_SUMMARY_CACHE_TTL_SECONDS` (20.0) in
/// position_query_router.py (pinned by a unit test that reads the source).
pub const POSITIONS_SUMMARY_TTL: Duration = Duration::from_secs(20);

/// Mirror of the `(user_id, account_id)` key of Python's
/// `_positions_summary_cache` (GET /api/positions/page-summary). Scoped by
/// both user and account; there is no unscoped key.
pub fn positions_summary_key(user_id: i32, account_id: i32) -> String {
    format!("positions_summary_{user_id}_{account_id}")
}

/// Mirror of the 3600s TTL on `public_market_data.list_products` (a literal
/// `ttl_seconds=3600` in Python, pinned here beside its key).
pub const PRODUCTS_TTL: Duration = Duration::from_secs(3600);

/// Mirror of Python's global `public_all_products` catalog key.
/// Deliberately account-free (same precedent as the account-free `price_`
/// keys): the product catalog is identical for every account, so scoping it
/// per account would only duplicate one shared value under N keys.
pub fn products_key() -> String {
    "public_all_products".to_string()
}

/// Mirror of the 600s TTL on the `unique_coins` result in
/// `market_data_router.get_unique_coins`.
pub const COINS_TTL: Duration = Duration::from_secs(600);

/// Mirror of Python's global `unique_coins` result key. Global market data
/// like the catalog it derives from: identical for every account and
/// every caller, so no account scoping.
pub fn coins_key() -> String {
    "unique_coins".to_string()
}

/// Env switch that disables the cache process-wide (parity/test only).
pub const CACHE_OFF_ENV: &str = "ZENITH_PORTFOLIO_CACHE_OFF";

/// Mirror of `accounts_list_{account_id}` in account_balance_api.py.
pub fn accounts_list_key(account_id: i32) -> String {
    format!("accounts_list_{account_id}")
}

/// Mirror of `balance_{currency}_{acct_suffix}` in account_balance_api.py.
/// `account_id` is mandatory: callers must always pass the scoped account.
pub fn balance_key(currency: &str, account_id: i32) -> String {
    format!("balance_{}_{}", currency.to_lowercase(), account_id)
}

/// Mirror of `price_{product_id}` in public_market_data.py. Prices are global
/// market data (same value for every account), so — like Python — the key
/// carries no account scope.
pub fn price_key(product_id: &str) -> String {
    format!("price_{product_id}")
}

/// Mirror of `aggregate_btc_{acct_suffix}` in account_balance_api.py.
pub fn aggregate_btc_key(account_id: i32) -> String {
    format!("aggregate_btc_{account_id}")
}

/// Mirror of `aggregate_usd_{acct_suffix}` in account_balance_api.py.
pub fn aggregate_usd_key(account_id: i32) -> String {
    format!("aggregate_usd_{account_id}")
}

/// Mirror of `aggregate_quote_{quote.lower()}_{account_id}` in
/// `account_balance_api.calculate_market_budget`.
pub fn aggregate_quote_key(quote: &str, account_id: i32) -> String {
    format!("aggregate_quote_{}_{}", quote.to_lowercase(), account_id)
}

/// The TTL every aggregate-value cache entry uses: Python's
/// `AGGREGATE_VALUE_CACHE_TTL` (see `AGGREGATE_TTL` above). The single source
/// of truth for the `/api/account/aggregate-value` route — callers must not
/// pass a TTL of their own, and
/// `tests::aggregate_cache_ttl_matches_python_constant` pins it to
/// `backend/app/constants.py`.
pub fn aggregate_ttl() -> Duration {
    AGGREGATE_TTL
}

struct Entry {
    value: f64,
    expires_at: Instant,
}

struct BodyEntry {
    value: serde_json::Value,
    expires_at: Instant,
}

pub struct PortfolioCache {
    values: RwLock<HashMap<String, Entry>>,
    bodies: RwLock<HashMap<String, BodyEntry>>,
    negative: RwLock<HashMap<String, Instant>>,
}

impl PortfolioCache {
    pub fn new() -> Self {
        Self {
            values: RwLock::new(HashMap::new()),
            bodies: RwLock::new(HashMap::new()),
            negative: RwLock::new(HashMap::new()),
        }
    }

    /// Response-body variant of the cache-aside read, for Python's
    /// response-level caches (the `portfolio_acct_{id}` 25s portfolio
    /// response). Unused until that route is ported; the aggregate-value route
    /// caches its values, not its body — use `get_or_fetch_aggregate`.
    /// Error-free by construction: bodies are computed, not fetched, so there
    /// is nothing to propagate.
    pub fn get_body(&self, key: &str) -> Option<serde_json::Value> {
        if Self::disabled() {
            return None;
        }
        let bodies = self.bodies.read().ok()?;
        let entry = bodies.get(key)?;
        if Instant::now() >= entry.expires_at {
            return None;
        }
        Some(entry.value.clone())
    }

    pub fn set_body(&self, key: &str, value: serde_json::Value, ttl: Duration) {
        if Self::disabled() {
            return;
        }
        if let Ok(mut bodies) = self.bodies.write() {
            bodies.insert(
                key.to_string(),
                BodyEntry {
                    value,
                    expires_at: Instant::now() + ttl,
                },
            );
        }
    }

    /// Pure env plumbing (unit-testable): any value other than unset/empty
    /// disables the cache.
    pub fn disabled_by_env(var: Option<&str>) -> bool {
        matches!(var, Some(v) if !v.is_empty() && v != "0")
    }

    fn disabled() -> bool {
        static OFF: OnceLock<bool> = OnceLock::new();
        *OFF.get_or_init(|| Self::disabled_by_env(std::env::var(CACHE_OFF_ENV).ok().as_deref()))
    }

    pub fn get(&self, key: &str) -> Option<f64> {
        if Self::disabled() {
            return None;
        }
        let values = self.values.read().ok()?;
        let entry = values.get(key)?;
        if Instant::now() >= entry.expires_at {
            return None;
        }
        Some(entry.value)
    }

    pub fn set(&self, key: String, value: f64, ttl: Duration) {
        if Self::disabled() {
            return;
        }
        if let Ok(mut values) = self.values.write() {
            values.insert(
                key,
                Entry {
                    value,
                    expires_at: Instant::now() + ttl,
                },
            );
        }
    }

    pub fn delete(&self, key: &str) {
        if let Ok(mut values) = self.values.write() {
            values.remove(key);
        }
        if let Ok(mut bodies) = self.bodies.write() {
            bodies.remove(key);
        }
    }

    /// Mirror of `SimpleCache.delete_prefix` (covers the negative set too,
    /// plus response bodies: invalidation must drop every representation).
    pub fn delete_prefix(&self, prefix: &str) {
        if let Ok(mut values) = self.values.write() {
            values.retain(|k, _| !k.starts_with(prefix));
        }
        if let Ok(mut bodies) = self.bodies.write() {
            bodies.retain(|k, _| !k.starts_with(prefix));
        }
        if let Ok(mut negative) = self.negative.write() {
            negative.retain(|k, _| !k.starts_with(prefix));
        }
    }

    /// Mirror of `SimpleCache.mark_not_found`.
    pub fn mark_not_found(&self, key: String, ttl: Duration) {
        if Self::disabled() {
            return;
        }
        if let Ok(mut negative) = self.negative.write() {
            negative.insert(key, Instant::now() + ttl);
        }
    }

    /// Mirror of `SimpleCache.is_not_found` (lazily drops expired verdicts).
    pub fn is_not_found(&self, key: &str) -> bool {
        if Self::disabled() {
            return false;
        }
        let mut negative = match self.negative.write() {
            Ok(guard) => guard,
            Err(_) => return false,
        };
        match negative.get(key) {
            Some(expires_at) if Instant::now() < *expires_at => true,
            Some(_) => {
                negative.remove(key);
                false
            }
            None => false,
        }
    }

    /// Cache-aside read: serve the entry when present and fresh, otherwise run
    /// `fetch`, store the value, and return it. Fetch errors propagate and
    /// store nothing (mirrors Python's get-then-set call pattern).
    pub async fn get_or_fetch<F, Fut, E>(
        &self,
        key: &str,
        ttl: Duration,
        fetch: F,
    ) -> Result<f64, E>
    where
        F: FnOnce() -> Fut,
        Fut: Future<Output = Result<f64, E>>,
    {
        if let Some(value) = self.get(key) {
            return Ok(value);
        }
        let value = fetch().await?;
        self.set(key.to_string(), value, ttl);
        Ok(value)
    }

    /// `get_or_fetch` where the fetch decides whether its value is cacheable
    /// (mirrors Python reads that only `api_cache.set` on a successful find).
    pub async fn get_or_fetch_cacheable<F, Fut, E>(
        &self,
        key: &str,
        ttl: Duration,
        fetch: F,
    ) -> Result<f64, E>
    where
        F: FnOnce() -> Fut,
        Fut: Future<Output = Result<(f64, bool), E>>,
    {
        if let Some(value) = self.get(key) {
            return Ok(value);
        }
        let (value, cacheable) = fetch().await?;
        if cacheable {
            self.set(key.to_string(), value, ttl);
        }
        Ok(value)
    }

    /// Cache-aside for one aggregate value (`aggregate_btc_`,
    /// `aggregate_usd_`, `aggregate_quote_*`) with Python's
    /// `AGGREGATE_VALUE_CACHE_TTL`. Fetch errors propagate and store nothing,
    /// exactly like Python's get-then-set pattern (whose callers turn the error
    /// into the 0.0 fallback).
    pub async fn get_or_fetch_aggregate<F, Fut, E>(&self, key: &str, fetch: F) -> Result<f64, E>
    where
        F: FnOnce() -> Fut,
        Fut: Future<Output = Result<f64, E>>,
    {
        self.get_or_fetch(key, aggregate_ttl(), fetch).await
    }

    /// Mirror of `account_balance_api.invalidate_balance_cache(account_id)`:
    /// the exact delete list, account-scoped (plus the shared
    /// `aggregate_quote_` / `portfolio_response` prefixes Python clears).
    pub fn invalidate_account(&self, account_id: i32) {
        let suffix = account_id.to_string();
        for key in [
            format!("balance_btc_{suffix}"),
            format!("balance_eth_{suffix}"),
            format!("balance_usd_{suffix}"),
            format!("balance_usdc_{suffix}"),
            format!("balance_usdt_{suffix}"),
            format!("accounts_list_{suffix}"),
            format!("aggregate_btc_{suffix}"),
            format!("aggregate_usd_{suffix}"),
        ] {
            self.delete(&key);
        }
        self.delete_prefix("aggregate_quote_");
        self.delete("portfolio_response");
        self.delete_prefix("portfolio_response_");
    }

    /// Mirror of `invalidate_balance_cache(account_id=None)`: clear every
    /// account's scoped balance/aggregate keys at once. Global market data
    /// (`price_`) is untouched — exactly like Python's account-less branch,
    /// which clears only the `balance_` / `accounts_list_` / `aggregate_`
    /// prefixes plus the portfolio-response keys. A trade never moves the
    /// market, so prices stay cached.
    pub fn invalidate_all(&self) {
        self.delete_prefix("balance_");
        self.delete_prefix("accounts_list_");
        self.delete_prefix("aggregate_");
        self.delete("portfolio_response");
        self.delete_prefix("portfolio_response_");
    }
}

impl Default for PortfolioCache {
    fn default() -> Self {
        Self::new()
    }
}

static GLOBAL: LazyLock<PortfolioCache> = LazyLock::new(PortfolioCache::new);

/// Process-global cache (mirrors Python's module-global `api_cache`).
pub fn global() -> &'static PortfolioCache {
    &GLOBAL
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Read one int constant out of the Python source of truth
    /// (`backend/app/constants.py`) instead of copying its value, so the two
    /// sides cannot drift silently.
    fn python_constant(name: &str) -> i64 {
        let path =
            std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../backend/app/constants.py");
        let text = std::fs::read_to_string(&path)
            .unwrap_or_else(|e| panic!("cannot read {}: {e}", path.display()));
        for line in text.lines() {
            let code = line.split('#').next().unwrap_or("").trim();
            let Some((lhs, rhs)) = code.split_once('=') else {
                continue;
            };
            if lhs.trim() == name {
                return rhs
                    .trim()
                    .parse()
                    .unwrap_or_else(|_| panic!("{name} is not an int literal: {line}"));
            }
        }
        panic!("{name} not found in {}", path.display());
    }

    #[test]
    fn aggregate_cache_ttl_matches_python_constant() {
        // Rust pinned to Python's `AGGREGATE_VALUE_CACHE_TTL` (the aggregate
        // value cache Python uses for `calculate_aggregate_btc_value` /
        // `calculate_aggregate_usd_value` / `calculate_market_budget`).
        assert_eq!(
            aggregate_ttl().as_secs() as i64,
            python_constant("AGGREGATE_VALUE_CACHE_TTL")
        );
        // Regression guard: this route used to cache for the 25s
        // `PORTFOLIO_ACCT_TTL` (Python's *portfolio* response cache), which
        // made Rust re-fetch while Python served its 300s-cached aggregate
        // (live-parity DIFF on GET /api/account/aggregate-value).
        assert_ne!(aggregate_ttl(), Duration::from_secs(25));
    }

    #[test]
    fn positions_summary_cache_matches_python() {
        // Python: POSITIONS_SUMMARY_CACHE_TTL_SECONDS = 20.0 in
        // position_query_router.py, keyed (user_id, account_id).
        let path = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../backend/app/position_routers/position_query_router.py");
        let text = std::fs::read_to_string(&path).expect("read python router");
        let line = text
            .lines()
            .find(|l| l.starts_with("POSITIONS_SUMMARY_CACHE_TTL_SECONDS"))
            .expect("python constant");
        let secs: f64 = line.split('=').nth(1).unwrap().trim().parse().unwrap();
        assert_eq!(POSITIONS_SUMMARY_TTL, Duration::from_secs_f64(secs));
        // Scoped by BOTH user and account: a second account of the same user
        // and the same account id under another user never share an entry.
        assert_eq!(positions_summary_key(3, 7), "positions_summary_3_7");
        assert_ne!(positions_summary_key(3, 7), positions_summary_key(3, 8));
        assert_ne!(positions_summary_key(3, 7), positions_summary_key(4, 7));
        assert_ne!(positions_summary_key(1, 23), positions_summary_key(12, 3));
    }

    #[test]
    fn aggregate_keys_match_python_formats() {
        assert_eq!(aggregate_btc_key(7), "aggregate_btc_7");
        assert_eq!(aggregate_usd_key(7), "aggregate_usd_7");
        assert_eq!(aggregate_quote_key("USD", 7), "aggregate_quote_usd_7");
        assert_eq!(aggregate_quote_key("BTC", 7), "aggregate_quote_btc_7");
        // Account-scoped: a second account (same user or a different user)
        // never shares an entry.
        assert_ne!(aggregate_usd_key(7), aggregate_usd_key(8));
        assert_ne!(aggregate_btc_key(7), aggregate_btc_key(8));
        assert_ne!(aggregate_quote_key("USD", 7), aggregate_quote_key("USD", 8));
    }

    #[tokio::test]
    async fn aggregate_value_is_stable_within_ttl() {
        // Two successive aggregate-value reads inside the TTL return the
        // identical cached value (Python's behaviour: the second call is
        // served from `api_cache` without re-pricing).
        use std::sync::atomic::{AtomicUsize, Ordering};
        let cache = PortfolioCache::new();
        let calls = AtomicUsize::new(0);
        let key = aggregate_usd_key(7);
        let first = cache
            .get_or_fetch_aggregate(&key, || async {
                calls.fetch_add(1, Ordering::SeqCst);
                Ok::<f64, ()>(100.0)
            })
            .await
            .unwrap();
        let second = cache
            .get_or_fetch_aggregate(&key, || async {
                calls.fetch_add(1, Ordering::SeqCst);
                Ok::<f64, ()>(999.0)
            })
            .await
            .unwrap();
        assert_eq!((first, second), (100.0, 100.0));
        assert_eq!(calls.load(Ordering::SeqCst), 1);
    }

    #[test]
    fn invalidate_account_clears_aggregate_keys_like_python() {
        // Mirror of `invalidate_balance_cache(account_id)`: that account's
        // aggregate_btc_/aggregate_usd_ keys, plus the *global*
        // `aggregate_quote_` prefix Python clears (so other accounts' per-quote
        // budgets go too), and nothing outside that list.
        let cache = PortfolioCache::new();
        cache.set(aggregate_btc_key(7), 1.0, AGGREGATE_TTL);
        cache.set(aggregate_usd_key(7), 2.0, AGGREGATE_TTL);
        cache.set(aggregate_quote_key("USD", 7), 3.0, AGGREGATE_TTL);
        cache.set(aggregate_quote_key("USD", 8), 4.0, AGGREGATE_TTL);
        cache.set(aggregate_usd_key(8), 5.0, AGGREGATE_TTL);
        cache.invalidate_account(7);
        assert_eq!(cache.get(&aggregate_btc_key(7)), None);
        assert_eq!(cache.get(&aggregate_usd_key(7)), None);
        assert_eq!(cache.get(&aggregate_quote_key("USD", 7)), None);
        assert_eq!(cache.get(&aggregate_quote_key("USD", 8)), None);
        assert_eq!(cache.get(&aggregate_usd_key(8)), Some(5.0));
    }

    #[test]
    fn keys_are_account_scoped() {
        assert_eq!(balance_key("BTC", 7), "balance_btc_7");
        assert_eq!(balance_key("USDC", 7), "balance_usdc_7");
        assert_ne!(balance_key("BTC", 7), balance_key("BTC", 8));
        assert_eq!(price_key("BTC-USD"), "price_BTC-USD");
        assert_eq!(aggregate_btc_key(7), "aggregate_btc_7");
        assert_eq!(aggregate_usd_key(7), "aggregate_usd_7");
    }

    #[test]
    fn set_get_roundtrip() {
        let cache = PortfolioCache::new();
        assert_eq!(cache.get("balance_btc_7"), None);
        cache.set("balance_btc_7".to_string(), 1.5, BALANCE_TTL);
        assert_eq!(cache.get("balance_btc_7"), Some(1.5));
    }

    #[test]
    fn entries_expire() {
        let cache = PortfolioCache::new();
        cache.set("k".to_string(), 2.0, Duration::from_millis(50));
        assert_eq!(cache.get("k"), Some(2.0));
        std::thread::sleep(Duration::from_millis(150));
        assert_eq!(cache.get("k"), None);
    }

    #[test]
    fn delete_prefix_covers_values_and_negative() {
        let cache = PortfolioCache::new();
        cache.set("aggregate_quote_usd_7".to_string(), 1.0, AGGREGATE_TTL);
        cache.set("balance_btc_7".to_string(), 2.0, BALANCE_TTL);
        cache.mark_not_found("aggregate_quote_eur_7".to_string(), NEGATIVE_TTL);
        cache.delete_prefix("aggregate_quote_");
        assert_eq!(cache.get("aggregate_quote_usd_7"), None);
        assert!(!cache.is_not_found("aggregate_quote_eur_7"));
        assert_eq!(cache.get("balance_btc_7"), Some(2.0));
    }

    #[test]
    fn negative_cache_honored_then_expires() {
        let cache = PortfolioCache::new();
        assert!(!cache.is_not_found("price_X-USD"));
        cache.mark_not_found("price_X-USD".to_string(), Duration::from_millis(50));
        assert!(cache.is_not_found("price_X-USD"));
        std::thread::sleep(Duration::from_millis(150));
        assert!(!cache.is_not_found("price_X-USD"));
    }

    #[test]
    fn invalidate_account_clears_only_that_account() {
        let cache = PortfolioCache::new();
        cache.set(balance_key("BTC", 7), 1.0, BALANCE_TTL);
        cache.set(balance_key("BTC", 8), 8.0, BALANCE_TTL);
        cache.set(price_key("BTC-USD"), 64000.0, PRICE_TTL);
        cache.set("aggregate_quote_usd_7".to_string(), 5.0, AGGREGATE_TTL);
        cache.invalidate_account(7);
        assert_eq!(cache.get(&balance_key("BTC", 7)), None);
        assert_eq!(cache.get(&balance_key("BTC", 8)), Some(8.0));
        assert_eq!(cache.get(&price_key("BTC-USD")), Some(64000.0));
        assert_eq!(cache.get("aggregate_quote_usd_7"), None);
    }

    #[tokio::test]
    async fn get_or_fetch_serves_cached_without_refetch() {
        use std::sync::atomic::{AtomicUsize, Ordering};
        let cache = PortfolioCache::new();
        let calls = AtomicUsize::new(0);
        let first = cache
            .get_or_fetch("balance_btc_7", BALANCE_TTL, || async {
                calls.fetch_add(1, Ordering::SeqCst);
                Ok::<f64, ()>(3.0)
            })
            .await
            .unwrap();
        let second = cache
            .get_or_fetch("balance_btc_7", BALANCE_TTL, || async {
                calls.fetch_add(1, Ordering::SeqCst);
                Ok::<f64, ()>(9.0)
            })
            .await
            .unwrap();
        assert_eq!((first, second), (3.0, 3.0));
        assert_eq!(calls.load(Ordering::SeqCst), 1);
    }

    #[tokio::test]
    async fn get_or_fetch_cacheable_skips_uncacheable_values() {
        let cache = PortfolioCache::new();
        let miss = cache
            .get_or_fetch_cacheable("balance_eth_7", BALANCE_TTL, || async {
                Ok::<_, ()>((0.0, false))
            })
            .await;
        assert_eq!(miss, Ok(0.0));
        assert_eq!(cache.get("balance_eth_7"), None);
        let hit = cache
            .get_or_fetch_cacheable("balance_eth_7", BALANCE_TTL, || async {
                Ok::<_, ()>((1.5, true))
            })
            .await;
        assert_eq!(hit, Ok(1.5));
        assert_eq!(cache.get("balance_eth_7"), Some(1.5));
    }

    #[tokio::test]
    async fn get_or_fetch_propagates_fetch_errors_uncached() {
        let cache = PortfolioCache::new();
        let err = cache
            .get_or_fetch("balance_btc_7", BALANCE_TTL, || async {
                Err::<f64, &str>("boom")
            })
            .await;
        assert_eq!(err, Err("boom"));
        assert_eq!(cache.get("balance_btc_7"), None);
    }

    #[test]
    fn response_body_roundtrip_and_expiry() {
        use serde_json::json;
        let cache = PortfolioCache::new();
        let key = portfolio_acct_key(7);
        assert_eq!(key, "portfolio_acct_7");
        assert_eq!(cache.get_body(&key), None);
        cache.set_body(
            &key,
            json!({"total_usd_value": 100.0}),
            Duration::from_millis(50),
        );
        assert_eq!(
            cache.get_body(&key),
            Some(json!({"total_usd_value": 100.0}))
        );
        std::thread::sleep(Duration::from_millis(150));
        assert_eq!(cache.get_body(&key), None);
    }

    #[test]
    fn env_switch_parsing() {
        assert!(!PortfolioCache::disabled_by_env(None));
        assert!(!PortfolioCache::disabled_by_env(Some("")));
        assert!(!PortfolioCache::disabled_by_env(Some("0")));
        assert!(PortfolioCache::disabled_by_env(Some("1")));
    }

    #[test]
    fn invalidate_account_clears_cached_bodies() {
        // `invalidate_account` promises to drop cached portfolio responses
        // too — bodies live in a separate map, so a values-only delete would
        // keep serving the pre-trade response.
        use serde_json::json;
        let cache = PortfolioCache::new();
        cache.set_body(
            "portfolio_response",
            json!({"total_usd_value": 100.0}),
            PORTFOLIO_ACCT_TTL,
        );
        cache.set_body(
            "portfolio_response_7",
            json!({"total_usd_value": 50.0}),
            PORTFOLIO_ACCT_TTL,
        );
        cache.invalidate_account(7);
        assert_eq!(cache.get_body("portfolio_response"), None);
        assert_eq!(cache.get_body("portfolio_response_7"), None);
    }

    #[test]
    fn invalidate_all_clears_every_account_like_python_none() {
        // Mirror of `invalidate_balance_cache(account_id=None)`: every
        // account's scoped balance/aggregate keys go, while global market
        // data (`price_`) is untouched — a trade never moves the market.
        let cache = PortfolioCache::new();
        cache.set(balance_key("BTC", 7), 1.0, BALANCE_TTL);
        cache.set(balance_key("BTC", 8), 8.0, BALANCE_TTL);
        cache.set(aggregate_usd_key(7), 2.0, AGGREGATE_TTL);
        cache.set(aggregate_usd_key(8), 5.0, AGGREGATE_TTL);
        cache.set(aggregate_quote_key("USD", 8), 4.0, AGGREGATE_TTL);
        cache.set(price_key("BTC-USD"), 64000.0, PRICE_TTL);
        cache.invalidate_all();
        assert_eq!(cache.get(&balance_key("BTC", 7)), None);
        assert_eq!(cache.get(&balance_key("BTC", 8)), None);
        assert_eq!(cache.get(&aggregate_usd_key(7)), None);
        assert_eq!(cache.get(&aggregate_usd_key(8)), None);
        assert_eq!(cache.get(&aggregate_quote_key("USD", 8)), None);
        assert_eq!(cache.get(&price_key("BTC-USD")), Some(64000.0));
    }

    #[test]
    fn products_key_and_ttl_match_python_catalog_cache() {
        // Pins the `list_products` parity: Python caches the catalog 1h
        // under the global `public_all_products` key
        // (`public_market_data.list_products`). Global by design — the
        // catalog is identical for every account (same precedent as the
        // account-free `price_` keys).
        assert_eq!(products_key(), "public_all_products");
        assert_eq!(PRODUCTS_TTL, Duration::from_secs(3600));
    }
}
