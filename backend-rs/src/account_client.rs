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
    T: exchange::Transport,
    F: FnOnce() -> ApiResult<T>,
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
    let transport = make_transport()?;
    let url = format!(
        "{}/api/v3/brokerage/market/products/{product_id}/ticker",
        exchange::BASE_URL
    );
    let (status, ticker) = transport
        .send("GET", &url, &Default::default(), None)
        .await
        .map_err(ApiError::internal)?;
    if !(200..300).contains(&status) {
        // Python negative-caches only a 404; a 429/5xx must stay retryable.
        if status == 404 {
            cache.mark_not_found(key, portfolio_cache::NEGATIVE_TTL);
        }
        return Err(ApiError::internal(format!(
            "public ticker {product_id} HTTP {status}"
        )));
    }
    let price = exchange::ticker_mid_price(&ticker)
        .or_else(|| exchange::ticker_trade_price(&ticker))
        .ok_or_else(|| {
            ApiError::internal(format!(
                "Invalid/missing price for {product_id}; refusing to return 0.0"
            ))
        })?;
    cache.set(key, price, portfolio_cache::PRICE_TTL);
    Ok(price)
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
        let seen = Arc::new(Mutex::new(Vec::new()));
        let t = Recorded(Mutex::new(script), seen.clone());
        let res = public_mid_price_via(|| Ok(t), pid).await;
        let calls = seen.lock().unwrap().clone();
        (res, calls)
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
    async fn public_price_404_is_negative_cached_but_429_stays_retryable() {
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

        let (res, _) = price_with("RATA-USD", vec![(429, json!({}))]).await;
        assert!(res.is_err());
        let (res, calls) = price_with(
            "RATA-USD",
            vec![(200, json!({"best_bid": "2", "best_ask": "4"}))],
        )
        .await;
        assert_eq!(res.unwrap(), 3.0);
        assert_eq!(calls.len(), 1);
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
}
