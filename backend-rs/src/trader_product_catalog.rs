//! Pure exchange product-catalog validation: the stateless part of
//! backend/app/services/monitors/delisted_pair_monitor.py
//! (`TradingPairMonitor.get_available_products`, `is_stable_pair`,
//! `EXCLUDED_PAIRS` / `STABLE_PAIRS`).
//!
//! No I/O and no module-level state. Python mutates `STABLE_PAIRS` at runtime
//! via `detect_stable_pairs`; here the caller passes the live set in, so the
//! runtime-detected pairs are respected without a global.

use crate::pyfmt::py_truthy;
use serde_json::Value;
use std::collections::HashSet;

/// Hardcoded seed of Python `STABLE_PAIRS` (also `EXCLUDED_PAIRS`).
pub const STABLE_PAIRS: &[&str] = &[
    "USDC-USD",
    "USDT-USD",
    "DAI-USD",
    "GUSD-USD",
    "PAX-USD",
    "BUSD-USD",
    "USDP-USD",
    "PYUSD-USD",
    "EURC-USD",
    "EURT-USD",
    "USDS-USD",
    "USD1-USD",
    "WBTC-BTC",
    "CBBTC-BTC",
    "WETH-ETH",
    "CBETH-ETH",
    "LSETH-ETH",
    "MSOL-SOL",
    "JITOSOL-SOL",
];

/// Python `_STABLECOIN_TICKERS`: a pair where both legs are in this list is stable.
const STABLECOIN_TICKERS: &[&str] = &[
    "USD", "USDC", "USDT", "DAI", "GUSD", "PAX", "BUSD", "USDP", "PYUSD", "EURC", "EURT", "USDS",
    "USD1",
];

/// A product field had a type Python would fail on (`.lower()` / `.endswith()`),
/// which aborts the whole catalog fetch.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum CatalogError {
    NonStringField {
        field: &'static str,
    },
    /// Python `check_and_sync_pairs`: an empty available set aborts before any sync.
    EmptyCatalog,
}

/// Python `is_stable_pair`: explicit stable set, or a stable-vs-stable cross pair.
pub fn is_stable_pair(product_id: &str, stable_pairs: &HashSet<String>) -> bool {
    if stable_pairs.contains(product_id) {
        return true;
    }
    let mut parts = product_id.splitn(2, '-');
    match (parts.next(), parts.next()) {
        (Some(base), Some(quote)) => {
            STABLECOIN_TICKERS.contains(&base) && STABLECOIN_TICKERS.contains(&quote)
        }
        _ => false,
    }
}

/// One product from the exchange listing, in the same check order as the
/// Python loop body. `Ok(Some(id))` means the product enters the available set;
/// `Ok(None)` means it is skipped; `Err` means Python would have raised.
pub fn is_product_tradeable(
    product: &Value,
    excluded: &HashSet<String>,
) -> Result<Option<String>, CatalogError> {
    // `if not product_id: continue`
    let raw_id = match product.get("product_id") {
        Some(v) if py_truthy(v) => v,
        _ => return Ok(None),
    };
    // `if product_id in EXCLUDED_PAIRS` (a non-string is never a member)
    if raw_id.as_str().is_some_and(|id| excluded.contains(id)) {
        return Ok(None);
    }
    // `if product.get("trading_disabled", False): continue`
    if product.get("trading_disabled").is_some_and(py_truthy) {
        return Ok(None);
    }
    // `status = product.get("status", "").lower()`; `if status and status != "online"`
    let status = match product.get("status") {
        None => String::new(),
        Some(Value::String(s)) => s.to_lowercase(),
        Some(_) => return Err(CatalogError::NonStringField { field: "status" }),
    };
    if !status.is_empty() && status != "online" {
        return Ok(None);
    }
    match raw_id.as_str() {
        Some(id) => Ok(Some(id.to_string())),
        None => Err(CatalogError::NonStringField {
            field: "product_id",
        }),
    }
}

/// Python `available` / `btc_pairs` / `usd_pairs` built by `get_available_products`.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct ProductCatalog {
    pub available: HashSet<String>,
    pub btc_pairs: HashSet<String>,
    pub usd_pairs: HashSet<String>,
}

impl ProductCatalog {
    /// Build the catalog from a raw product listing. Any malformed product
    /// fails the whole build, as the Python `try` block does.
    pub fn from_products(
        products: &[Value],
        excluded: &HashSet<String>,
    ) -> Result<Self, CatalogError> {
        let mut catalog = Self::default();
        for product in products {
            let Some(id) = is_product_tradeable(product, excluded)? else {
                continue;
            };
            if id.ends_with("-BTC") {
                catalog.btc_pairs.insert(id.clone());
            } else if id.ends_with("-USD") {
                catalog.usd_pairs.insert(id.clone());
            }
            catalog.available.insert(id);
        }
        Ok(catalog)
    }

    /// Validate the full listing before it may authorize anything: a listing
    /// that is malformed or leaves no enabled product is refused outright.
    pub fn validated(
        products: &[Value],
        excluded: &HashSet<String>,
    ) -> Result<ValidatedCatalog, CatalogError> {
        let catalog = Self::from_products(products, excluded)?;
        if catalog.available.is_empty() {
            return Err(CatalogError::EmptyCatalog);
        }
        Ok(ValidatedCatalog(catalog))
    }
}

/// A catalog that passed full validation. Only `ProductCatalog::validated` can
/// construct it, so execution authority cannot come from an unchecked listing.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ValidatedCatalog(ProductCatalog);

impl ValidatedCatalog {
    /// Pre-trade gate: a product may be traded only if it is in the validated catalog.
    pub fn authorize(&self, product_id: &str) -> bool {
        self.0.available.contains(product_id)
    }
}
