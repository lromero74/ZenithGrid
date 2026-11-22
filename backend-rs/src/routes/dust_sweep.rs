//! Pure core of `GET /api/accounts/{account_id}/dust-sweep-settings`
//! (mirrors `accounts_query_router.get_dust_sweep_settings`). The handler in
//! `accounts.rs` does access checks and DB reads; everything that shapes the
//! dust list lives here so it can be tested against recorded responses.
//!
//! Python swallows every failure while building the list (balances, prices,
//! locked amounts): the route still answers 200 with whatever was built, so
//! the helpers here return empty/partial results instead of errors.

use std::sync::LazyLock;
use std::time::Duration;

use serde_json::{Value, json};

use crate::exchange::{self, CoinbaseClient, Transport};
use crate::portfolio_cache;
use crate::pyfmt::py_round;

/// `TARGET_CURRENCIES` in accounts_query_router (never swept as dust).
const TARGET_CURRENCIES: [&str; 5] = ["USD", "BTC", "ETH", "USDC", "USDT"];
/// Cap on price lookups (Python: `[:40]`).
const MAX_ALTCOINS: usize = 40;
/// `_TTL_DUST_SWEEP_SECONDS` in services/account/account_cache.py.
const RESPONSE_TTL: Duration = Duration::from_secs(60);

/// Per-account response cache for live accounts, keyed by account id only
/// (never user id: the body holds no per-user data, and access is checked
/// before the cache is consulted).
pub static RESPONSE_CACHE: LazyLock<exchange::FeeCache> =
    LazyLock::new(|| exchange::FeeCache::with_ttl(RESPONSE_TTL));

/// Insertion-ordered coin balances (Python dict order breaks sort ties).
pub type Balances = Vec<(String, f64)>;

fn set_balance(out: &mut Balances, coin: &str, amount: f64) {
    match out.iter_mut().find(|(c, _)| c == coin) {
        Some(slot) => slot.1 = amount,
        None => out.push((coin.to_string(), amount)),
    }
}

/// Python `float(x)` over a JSON value (number or numeric string).
pub(crate) fn py_float(v: &Value) -> Option<f64> {
    match v {
        Value::Number(n) => n.as_f64(),
        Value::Bool(b) => Some(f64::from(u8::from(*b))),
        Value::String(s) => s.trim().parse::<f64>().ok(),
        _ => None,
    }
}

/// Live balances from a Coinbase accounts list: `available_balance.value > 0`
/// per currency. Any malformed row aborts the whole loop (Python's single
/// `except Exception` leaves `balances = {}`).
pub fn live_balances(accounts: &[Value]) -> Balances {
    let mut out = Balances::new();
    for acct in accounts {
        let Some(obj) = acct.as_object() else {
            return Balances::new();
        };
        let currency = match obj.get("currency") {
            None => "",
            Some(Value::String(s)) => s.as_str(),
            Some(_) => return Balances::new(),
        };
        let available = match obj.get("available_balance") {
            None => 0.0,
            Some(Value::Object(b)) => match b.get("value") {
                None => 0.0,
                Some(v) => match py_float(v) {
                    Some(f) => f,
                    None => return Balances::new(),
                },
            },
            Some(_) => return Balances::new(),
        };
        if available > 0.0 {
            set_balance(&mut out, currency, available);
        }
    }
    out
}

/// Paper balances (`json.loads(account.paper_balances)`). `None` means the
/// outer `try` in Python failed (bad JSON, non-object, non-numeric value),
/// which leaves the dust list empty.
pub fn paper_balances(raw: Option<&str>) -> Option<Balances> {
    let Some(raw) = raw.filter(|s| !s.is_empty()) else {
        return Some(Balances::new());
    };
    let Value::Object(map) = serde_json::from_str::<Value>(raw).ok()? else {
        return None;
    };
    let mut out = Balances::new();
    for (coin, v) in &map {
        match v {
            Value::Number(_) | Value::Bool(_) => set_balance(&mut out, coin, py_float(v)?),
            _ => return None,
        }
    }
    Some(out)
}

/// `sum_locked_base_amounts` over `(product_id, total_base_acquired)` rows of
/// open positions of ONE account.
pub fn locked_base_amounts(rows: &[(Option<String>, Option<f64>)]) -> Balances {
    let mut locked = Balances::new();
    for (product_id, acquired) in rows {
        let (Some(pid), Some(amount)) = (product_id.as_deref(), acquired) else {
            continue;
        };
        if pid.is_empty() || *amount == 0.0 {
            continue;
        }
        let base = pid.split('-').next().unwrap_or("");
        let total = locked.iter().find(|(c, _)| c == base).map_or(0.0, |s| s.1);
        set_balance(&mut locked, base, total + amount);
    }
    locked
}

/// `subtract_locked_amounts`: keep coins whose free amount stays positive.
pub fn subtract_locked(balances: &Balances, locked: &Balances) -> Balances {
    balances
        .iter()
        .filter_map(|(coin, amount)| {
            let held = locked.iter().find(|(c, _)| c == coin).map_or(0.0, |s| s.1);
            let free = amount - held;
            (free > 0.0).then(|| (coin.clone(), free))
        })
        .collect()
}

/// `{product_id: price}` from a products catalog (Python's `bulk_prices`).
/// `None` when any row has a non-numeric price (the dict comprehension
/// raises, which Python swallows).
pub fn bulk_prices(products: &[Value]) -> Option<Vec<(String, f64)>> {
    let mut out: Vec<(String, f64)> = Vec::new();
    for p in products {
        let pid = p
            .get("product_id")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string();
        let price = match p.get("price") {
            None | Some(Value::Null) => 0.0,
            Some(Value::String(s)) if s.is_empty() => 0.0,
            Some(v) => py_float(v)?,
        };
        match out.iter_mut().find(|(k, _)| *k == pid) {
            Some(slot) => slot.1 = price,
            None => out.push((pid, price)),
        }
    }
    Some(out)
}

/// Altcoins to price: non-target coins with a positive balance, largest
/// first (stable, like Python's `sorted(..., reverse=True)`), capped at 40.
pub fn altcoins(balances: &Balances) -> Vec<(String, f64)> {
    let mut coins: Vec<(String, f64)> = balances
        .iter()
        .filter(|(c, a)| !TARGET_CURRENCIES.contains(&c.as_str()) && *a > 0.0)
        .cloned()
        .collect();
    coins.sort_by(|a, b| b.1.total_cmp(&a.1));
    coins.truncate(MAX_ALTCOINS);
    coins
}

/// Dust rows (`coin`, `amount`, `usd_value`) above the USD threshold, sorted
/// by value descending. `prices` is the bulk `{pair: price}` list.
pub fn dust_positions(
    coins: &[(String, f64)],
    prices: &[(String, f64)],
    threshold: f64,
) -> Vec<Value> {
    let mut rows: Vec<(f64, Value)> = Vec::new();
    for (coin, amount) in coins {
        let pair = format!("{coin}-USD");
        let price = prices.iter().find(|(k, _)| *k == pair).map_or(0.0, |s| s.1);
        if price <= 0.0 {
            continue;
        }
        let usd_value = amount * price;
        if usd_value >= threshold {
            let rounded = py_round(usd_value, 2);
            rows.push((
                rounded,
                json!({"coin": coin, "amount": py_round(*amount, 8), "usd_value": rounded}),
            ));
        }
    }
    rows.sort_by(|a, b| b.0.total_cmp(&a.0));
    rows.into_iter().map(|r| r.1).collect()
}

/// Accounts list through the account-scoped `accounts_list_{id}` cache
/// (mirrors `account_balance_api.get_accounts`, 60s).
pub async fn cached_accounts_list<T: Transport>(
    client: &CoinbaseClient<T>,
    account_id: i32,
) -> Result<Vec<Value>, exchange::ExchangeError> {
    let cache = portfolio_cache::global();
    let key = portfolio_cache::accounts_list_key(account_id);
    if let Some(Value::Array(cached)) = cache.get_body(&key) {
        return Ok(cached);
    }
    let accounts = client.list_accounts().await?;
    cache.set_body(
        &key,
        Value::Array(accounts.clone()),
        portfolio_cache::BALANCE_TTL,
    );
    Ok(accounts)
}

/// Live balances for the account, or empty on any failure (Python logs and
/// continues with `{}`).
pub async fn fetch_live_balances<T: Transport>(
    client: &CoinbaseClient<T>,
    account_id: i32,
) -> Balances {
    match cached_accounts_list(client, account_id).await {
        Ok(accounts) => live_balances(&accounts),
        Err(e) => {
            tracing::warn!("dust-sweep: failed to load balances for account {account_id}: {e}");
            Balances::new()
        }
    }
}

/// Final response body (`enabled` / `threshold_usd` use Python's `or`).
pub fn response_body(
    enabled: Option<bool>,
    threshold: Option<f64>,
    last_sweep_at: Value,
    positions: Vec<Value>,
) -> Value {
    json!({
        "enabled": enabled.unwrap_or(false),
        "threshold_usd": threshold.filter(|t| *t != 0.0).unwrap_or(5.0),
        "last_sweep_at": last_sweep_at,
        "dust_positions": positions,
    })
}

/// Effective threshold (`account.dust_sweep_threshold_usd or 5.0`).
pub fn effective_threshold(threshold: Option<f64>) -> f64 {
    threshold.filter(|t| *t != 0.0).unwrap_or(5.0)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::HashMap;
    use std::sync::Mutex;

    type Seen = std::sync::Arc<Mutex<Vec<String>>>;
    struct Scripted(Mutex<Vec<(u16, Value)>>, Seen);

    impl Transport for Scripted {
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

    fn client(account_id: i32, script: Vec<(u16, Value)>) -> (CoinbaseClient<Scripted>, Seen) {
        let seen: Seen = Seen::default();
        let creds = exchange::Credentials::Hmac {
            api_key: "k".into(),
            api_secret: "s".into(),
        };
        let c = CoinbaseClient::new(
            creds,
            Some(account_id),
            Scripted(Mutex::new(script), seen.clone()),
        );
        (c, seen)
    }

    fn b(items: &[(&str, f64)]) -> Balances {
        items.iter().map(|(c, a)| (c.to_string(), *a)).collect()
    }

    #[test]
    fn live_balances_keep_only_positive_available() {
        let accounts = vec![
            json!({"currency": "ADA", "available_balance": {"value": "12.5"}}),
            json!({"currency": "DOGE", "available_balance": {"value": "0"}}),
            json!({"currency": "SOL", "available_balance": {"value": 3}}),
            json!({"currency": "XRP"}),
        ];
        assert_eq!(live_balances(&accounts), b(&[("ADA", 12.5), ("SOL", 3.0)]));
    }

    #[test]
    fn live_balances_malformed_row_empties_everything() {
        let accounts = vec![
            json!({"currency": "ADA", "available_balance": {"value": "1"}}),
            json!({"currency": "BAD", "available_balance": {"value": "abc"}}),
        ];
        assert!(live_balances(&accounts).is_empty());
        assert!(live_balances(&[json!("x")]).is_empty());
    }

    #[test]
    fn paper_balances_edge_cases() {
        assert_eq!(paper_balances(None), Some(vec![]));
        assert_eq!(paper_balances(Some("")), Some(vec![]));
        assert_eq!(
            paper_balances(Some("{\"ADA\": 5, \"BTC\": 1.5}")),
            Some(b(&[("ADA", 5.0), ("BTC", 1.5)]))
        );
        assert_eq!(paper_balances(Some("not json")), None);
        assert_eq!(paper_balances(Some("[1]")), None);
        assert_eq!(paper_balances(Some("{\"ADA\": \"5\"}")), None);
    }

    #[test]
    fn locked_amounts_sum_per_base_and_subtract() {
        let rows = vec![
            (Some("ADA-USD".to_string()), Some(10.0)),
            (Some("ADA-BTC".to_string()), Some(5.0)),
            (Some("SOL-USD".to_string()), Some(0.0)),
            (None, Some(9.0)),
            (Some("DOGE-USD".to_string()), None),
        ];
        let locked = locked_base_amounts(&rows);
        assert_eq!(locked, b(&[("ADA", 15.0)]));
        let free = subtract_locked(
            &b(&[("ADA", 20.0), ("SOL", 4.0), ("DOGE", 1.0)]),
            &b(&[("ADA", 15.0), ("DOGE", 1.0)]),
        );
        assert_eq!(free, b(&[("ADA", 5.0), ("SOL", 4.0)]));
    }

    #[test]
    fn dust_rows_threshold_round_sort_and_skip_unpriced() {
        let coins = altcoins(&b(&[
            ("ADA", 100.0),
            ("USD", 50.0),
            ("SOL", 2.0),
            ("NOPRICE", 9.0),
            ("TINY", 1.0),
        ]));
        assert_eq!(coins[0].0, "ADA");
        assert!(coins.iter().all(|c| c.0 != "USD"));
        let prices = bulk_prices(&[
            json!({"product_id": "ADA-USD", "price": "0.5"}),
            json!({"product_id": "SOL-USD", "price": "20"}),
            json!({"product_id": "TINY-USD", "price": "0.001"}),
        ])
        .unwrap();
        let rows = dust_positions(&coins, &prices, 5.0);
        assert_eq!(
            rows,
            vec![
                json!({"coin": "ADA", "amount": 100.0, "usd_value": 50.0}),
                json!({"coin": "SOL", "amount": 2.0, "usd_value": 40.0}),
            ]
        );
    }

    #[test]
    fn altcoins_capped_at_forty_largest() {
        let many: Balances = (0..50)
            .map(|i| (format!("C{i}"), f64::from(i) + 1.0))
            .collect();
        let picked = altcoins(&many);
        assert_eq!(picked.len(), 40);
        assert_eq!(picked[0].0, "C49");
    }

    #[test]
    fn bulk_prices_non_numeric_price_fails_whole_catalog() {
        assert!(bulk_prices(&[json!({"product_id": "A-USD", "price": "x"})]).is_none());
        assert_eq!(
            bulk_prices(&[json!({"product_id": "A-USD", "price": ""})]).unwrap(),
            vec![("A-USD".to_string(), 0.0)]
        );
    }

    #[test]
    fn body_uses_python_or_defaults() {
        let body = response_body(None, Some(0.0), Value::Null, vec![]);
        assert_eq!(body["enabled"], json!(false));
        assert_eq!(body["threshold_usd"], json!(5.0));
        assert_eq!(effective_threshold(Some(12.5)), 12.5);
    }

    #[tokio::test]
    async fn live_fetch_is_cached_per_account_and_failure_is_empty() {
        let page =
            |v: &str| json!({"accounts": [{"currency": "ADA", "available_balance": {"value": v}}]});
        // Account 9101 and 9102 (same user in practice) never share entries.
        let (c1, seen1) = client(9101, vec![(200, page("1")), (200, json!({"accounts": []}))]);
        let (c2, _seen2) = client(9102, vec![(200, page("2")), (200, json!({"accounts": []}))]);
        assert_eq!(fetch_live_balances(&c1, 9101).await, b(&[("ADA", 1.0)]));
        assert_eq!(fetch_live_balances(&c2, 9102).await, b(&[("ADA", 2.0)]));
        // Second read of each is served from its own cache entry.
        assert_eq!(fetch_live_balances(&c1, 9101).await, b(&[("ADA", 1.0)]));
        assert_eq!(seen1.lock().unwrap().len(), 1);
        assert_eq!(fetch_live_balances(&c2, 9102).await, b(&[("ADA", 2.0)]));
        portfolio_cache::global().invalidate_account(9101);
        portfolio_cache::global().invalidate_account(9102);
        // Failure (script exhausted) degrades to empty, nothing cached.
        let (broken, _s) = client(9103, vec![]);
        assert!(fetch_live_balances(&broken, 9103).await.is_empty());
        assert!(
            portfolio_cache::global()
                .get_body(&portfolio_cache::accounts_list_key(9103))
                .is_none()
        );
    }

    #[test]
    fn response_cache_is_keyed_by_account_id() {
        RESPONSE_CACHE.put(9201, json!({"a": 1}));
        assert_eq!(RESPONSE_CACHE.get(9201), Some(json!({"a": 1})));
        assert_eq!(RESPONSE_CACHE.get(9202), None);
        RESPONSE_CACHE.clear(Some(9201));
    }

    #[test]
    fn accounts_list_key_includes_account_id() {
        assert_ne!(
            portfolio_cache::accounts_list_key(1),
            portfolio_cache::accounts_list_key(2)
        );
    }
}
