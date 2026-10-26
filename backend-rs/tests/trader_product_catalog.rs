//! Parity tests for the pure product-catalog validator ported from
//! backend/app/services/monitors/delisted_pair_monitor.py
//! (TradingPairMonitor.get_available_products, is_stable_pair, and the
//! EXCLUDED_PAIRS / STABLE_PAIRS constants). Python tests they mirror:
//! test_delisted_pair_monitor.py::TestExcludedPairs, the
//! trading_disabled / status fixtures, and is_stable_pair cross-pair handling.

use serde_json::json;
use std::collections::HashSet;

use zenith::trader_product_catalog::{
    CatalogError, ProductCatalog, STABLE_PAIRS, is_product_tradeable, is_stable_pair,
};

fn builtin() -> HashSet<String> {
    STABLE_PAIRS.iter().map(|s| s.to_string()).collect()
}

fn none() -> HashSet<String> {
    HashSet::new()
}

// ── STABLE_PAIRS constant (EXCLUDED_PAIRS parity) ──────────────────────────

#[test]
fn stablecoins_and_wrapped_pairs_are_in_builtin_set() {
    // Python: test_stablecoins_excluded / test_wrapped_tokens_excluded
    for p in ["USDC-USD", "USDT-USD", "DAI-USD", "WBTC-BTC", "CBBTC-BTC"] {
        assert!(
            STABLE_PAIRS.contains(&p),
            "{p} must be a builtin stable pair"
        );
    }
}

#[test]
fn normal_pairs_not_in_builtin_set() {
    // Python: test_normal_pairs_not_excluded
    for p in ["ETH-BTC", "SOL-USD", "BTC-USD"] {
        assert!(
            !STABLE_PAIRS.contains(&p),
            "{p} must not be a builtin stable pair"
        );
    }
}

// ── is_stable_pair ──────────────────────────────────────────────────────────

#[test]
fn explicit_stable_pair_is_stable_happy_path() {
    assert!(is_stable_pair("USDC-USD", &builtin()));
}

#[test]
fn cross_stablecoin_pair_is_stable_even_when_not_listed() {
    // Python: both legs in _STABLECOIN_TICKERS (DAI-USDC, USDT-USDC).
    assert!(is_stable_pair("DAI-USDC", &none()));
    assert!(is_stable_pair("USDT-USDC", &none()));
    assert!(is_stable_pair("EURC-USDC", &none()));
}

#[test]
fn non_stable_pair_is_not_stable_edge() {
    assert!(!is_stable_pair("ETH-BTC", &builtin()));
    assert!(!is_stable_pair("SOL-USD", &none()));
    // Only one leg is a stablecoin: not a stable pair.
    assert!(!is_stable_pair("USDC-BTC", &none()));
}

#[test]
fn malformed_pair_without_dash_is_not_stable_failure() {
    // Python split("-", 1) yields one part -> no cross-pair match.
    assert!(!is_stable_pair("USDC", &none()));
    // Three parts: base "USDC", quote "USD-X" is not a ticker.
    assert!(!is_stable_pair("USDC-USD-X", &none()));
}

#[test]
fn runtime_detected_pair_is_honoured_when_passed_in() {
    // Python mutates module-level STABLE_PAIRS at runtime; the port takes the
    // live set as an argument, so a newly detected pair is respected.
    let mut set = none();
    set.insert("NEWUSD-USD".to_string());
    assert!(is_stable_pair("NEWUSD-USD", &set));
    assert!(!is_stable_pair("NEWUSD-USD", &none()));
}

// ── per-product tradeability (get_available_products loop body) ─────────────

#[test]
fn online_product_is_available_happy_path() {
    let p = json!({"product_id": "ETH-BTC", "trading_disabled": false, "status": "online"});
    assert_eq!(
        is_product_tradeable(&p, &builtin()),
        Ok(Some("ETH-BTC".to_string()))
    );
}

#[test]
fn trading_disabled_product_is_skipped() {
    // Python: test_trading_disabled_pairs_filtered_out
    let p = json!({"product_id": "DEAD-BTC", "trading_disabled": true, "status": "online"});
    assert_eq!(is_product_tradeable(&p, &none()), Ok(None));
}

#[test]
fn trading_disabled_uses_python_truthiness() {
    // Python `if product.get("trading_disabled", False):` - truthy non-bool skips.
    let truthy = json!({"product_id": "A-BTC", "trading_disabled": "yes"});
    assert_eq!(is_product_tradeable(&truthy, &none()), Ok(None));
    let falsy_null = json!({"product_id": "A-BTC", "trading_disabled": null});
    assert_eq!(
        is_product_tradeable(&falsy_null, &none()),
        Ok(Some("A-BTC".to_string()))
    );
    let falsy_zero = json!({"product_id": "A-BTC", "trading_disabled": 0});
    assert_eq!(
        is_product_tradeable(&falsy_zero, &none()),
        Ok(Some("A-BTC".to_string()))
    );
}

#[test]
fn non_online_status_is_skipped_case_insensitively() {
    // Python: status.lower() != "online" -> skip; "ONLINE" is accepted.
    let delisted = json!({"product_id": "OLD-BTC", "status": "delisted"});
    assert_eq!(is_product_tradeable(&delisted, &none()), Ok(None));
    let upper = json!({"product_id": "UP-BTC", "status": "ONLINE"});
    assert_eq!(
        is_product_tradeable(&upper, &none()),
        Ok(Some("UP-BTC".to_string()))
    );
}

#[test]
fn missing_or_empty_status_is_accepted() {
    // Python: `status = product.get("status", "").lower()`; `if status and ...`.
    let missing = json!({"product_id": "M-BTC"});
    assert_eq!(
        is_product_tradeable(&missing, &none()),
        Ok(Some("M-BTC".to_string()))
    );
    let empty = json!({"product_id": "E-BTC", "status": ""});
    assert_eq!(
        is_product_tradeable(&empty, &none()),
        Ok(Some("E-BTC".to_string()))
    );
}

#[test]
fn excluded_stable_product_is_skipped() {
    // Python: `if product_id in EXCLUDED_PAIRS: continue` (explicit set only).
    let p = json!({"product_id": "USDC-USD", "status": "online"});
    assert_eq!(is_product_tradeable(&p, &builtin()), Ok(None));
    // Cross-pairs are NOT excluded here: EXCLUDED_PAIRS is the explicit set.
    let cross = json!({"product_id": "DAI-USDC", "status": "online"});
    assert_eq!(
        is_product_tradeable(&cross, &builtin()),
        Ok(Some("DAI-USDC".to_string()))
    );
}

#[test]
fn missing_or_falsy_product_id_is_skipped() {
    // Python: `if not product_id: continue`.
    assert_eq!(
        is_product_tradeable(&json!({"status": "online"}), &none()),
        Ok(None)
    );
    assert_eq!(
        is_product_tradeable(&json!({"product_id": ""}), &none()),
        Ok(None)
    );
}

#[test]
fn non_string_status_is_a_catalog_error_failure() {
    // Python: None.lower() / 5.lower() raises inside the try, failing the whole fetch.
    let null_status = json!({"product_id": "X-BTC", "status": null});
    assert!(matches!(
        is_product_tradeable(&null_status, &none()),
        Err(CatalogError::NonStringField { field: "status" })
    ));
    let num_status = json!({"product_id": "X-BTC", "status": 1});
    assert!(is_product_tradeable(&num_status, &none()).is_err());
}

#[test]
fn non_string_truthy_product_id_is_a_catalog_error_failure() {
    let p = json!({"product_id": 42, "status": "online"});
    assert!(matches!(
        is_product_tradeable(&p, &none()),
        Err(CatalogError::NonStringField {
            field: "product_id"
        })
    ));
}

#[test]
fn status_is_not_read_for_skipped_excluded_product() {
    // Python checks excluded/trading_disabled BEFORE status.lower(), so a
    // non-string status on an excluded product does not error.
    let p = json!({"product_id": "USDC-USD", "status": null});
    assert_eq!(is_product_tradeable(&p, &builtin()), Ok(None));
}

// ── ProductCatalog (available / btc / usd categorisation + pre-trade check) ─

#[test]
fn catalog_categorises_btc_and_usd_pairs() {
    let products = vec![
        json!({"product_id": "ETH-BTC", "status": "online"}),
        json!({"product_id": "SOL-USD", "status": "online"}),
        json!({"product_id": "ETH-EUR", "status": "online"}),
        json!({"product_id": "DEAD-USD", "trading_disabled": true}),
    ];
    let cat = ProductCatalog::from_products(&products, &none()).unwrap();
    assert!(cat.available.contains("ETH-BTC"));
    assert!(
        cat.available.contains("ETH-EUR"),
        "available includes every quote"
    );
    assert_eq!(cat.btc_pairs, HashSet::from(["ETH-BTC".to_string()]));
    assert_eq!(cat.usd_pairs, HashSet::from(["SOL-USD".to_string()]));
    assert_eq!(cat.available.len(), 3);
}

#[test]
fn catalog_authorize_gates_a_product_before_trading() {
    let products = vec![json!({"product_id": "ETH-BTC", "status": "online"})];
    let cat = ProductCatalog::validated(&products, &none()).unwrap();
    assert!(cat.authorize("ETH-BTC"));
    // Delisted / unknown products must be rejected before any order.
    assert!(!cat.authorize("RONIN-USD"));
    assert!(!cat.authorize(""));
}

#[test]
fn catalog_propagates_first_bad_product_error() {
    let products = vec![
        json!({"product_id": "ETH-BTC", "status": "online"}),
        json!({"product_id": "BAD-BTC", "status": null}),
    ];
    assert!(ProductCatalog::from_products(&products, &none()).is_err());
}

#[test]
fn empty_listing_has_no_authority_to_authorize_anything() {
    // Python check_and_sync_pairs aborts on an empty available set
    // ("Could not fetch available products") before any bot is touched.
    assert_eq!(
        ProductCatalog::validated(&[], &none()).unwrap_err(),
        CatalogError::EmptyCatalog
    );
}

#[test]
fn validated_catalog_authorizes_online_listed_pair() {
    let listing = vec![json!({"product_id": "BTC-USD", "status": "online"})];
    let v = ProductCatalog::validated(&listing, &none()).unwrap();
    assert!(v.authorize("BTC-USD"));
}

#[test]
fn validated_catalog_refuses_product_missing_from_listing() {
    let listing = vec![json!({"product_id": "BTC-USD", "status": "online"})];
    let v = ProductCatalog::validated(&listing, &none()).unwrap();
    // Delisted or never-listed products fail closed.
    assert!(!v.authorize("RONIN-USD"));
}

#[test]
fn validated_catalog_refuses_trading_disabled_and_non_online_listed_products() {
    let listing = vec![
        json!({"product_id": "BTC-USD", "status": "online"}),
        json!({"product_id": "ETH-USD", "status": "online", "trading_disabled": true}),
        json!({"product_id": "SOL-USD", "status": "delisted"}),
    ];
    let v = ProductCatalog::validated(&listing, &none()).unwrap();
    assert!(v.authorize("BTC-USD"));
    assert!(!v.authorize("ETH-USD"));
    assert!(!v.authorize("SOL-USD"));
}

#[test]
fn validated_catalog_refuses_excluded_stable_pair_even_when_listed() {
    let listing = vec![
        json!({"product_id": "USDC-USD", "status": "online"}),
        json!({"product_id": "BTC-USD", "status": "online"}),
    ];
    let v = ProductCatalog::validated(&listing, &builtin()).unwrap();
    assert!(!v.authorize("USDC-USD"));
    assert!(v.authorize("BTC-USD"));
}

#[test]
fn validated_catalog_fails_whole_listing_on_malformed_product() {
    // One malformed product aborts the whole validation, as the Python try-block does.
    let listing = vec![
        json!({"product_id": "BTC-USD", "status": "online"}),
        json!({"product_id": "ETH-USD", "status": 7}),
    ];
    assert_eq!(
        ProductCatalog::validated(&listing, &none()).unwrap_err(),
        CatalogError::NonStringField { field: "status" }
    );
}

#[test]
fn validated_catalog_fails_when_every_product_is_excluded() {
    // Nothing enabled remains, so the catalog is empty and must not authorize.
    let listing = vec![json!({"product_id": "USDC-USD", "status": "online"})];
    assert_eq!(
        ProductCatalog::validated(&listing, &builtin()).unwrap_err(),
        CatalogError::EmptyCatalog
    );
}
