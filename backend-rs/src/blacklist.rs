//! Port of app/services/coin_category_filter.py: the one authoritative
//! blacklist/category resolution (category_of, category_from_reason,
//! resolve_blacklist_entries).

use std::collections::HashMap;

pub const VALID_CATEGORIES: [&str; 6] = [
    "APPROVED",
    "BORDERLINE",
    "QUESTIONABLE",
    "MEME",
    "BLACKLISTED",
    "DELIST_RISK",
];

#[derive(Debug, Clone, sqlx::FromRow)]
pub struct BlacklistRow {
    pub id: i32,
    pub user_id: Option<i32>,
    pub symbol: Option<String>,
    pub reason: Option<String>,
    pub exchange: Option<String>,
}

pub fn category_of(reason: Option<&str>) -> Option<&'static str> {
    let reason = reason.filter(|r| !r.is_empty())?;
    VALID_CATEGORIES
        .iter()
        .find(|c| reason.starts_with(&format!("[{c}]")))
        .copied()
}

pub fn category_from_reason(reason: Option<&str>) -> &'static str {
    category_of(reason).unwrap_or("BLACKLISTED")
}

fn stamped(row: &BlacklistRow) -> bool {
    row.exchange
        .as_deref()
        .is_some_and(|e| !e.trim().is_empty())
}

fn applies(row: &BlacklistRow, exchange: &str) -> bool {
    match row.exchange.as_deref().map(str::trim) {
        None | Some("") => true,
        Some(e) => e.eq_ignore_ascii_case(exchange.trim()),
    }
}

fn precedence(row: &BlacklistRow) -> (bool, bool, i32) {
    (row.user_id.is_some(), stamped(row), row.id)
}

/// The one effective row per symbol for an exchange view.
pub fn resolve<'a>(rows: &'a [BlacklistRow], exchange: &str) -> HashMap<&'a str, &'a BlacklistRow> {
    let mut best: HashMap<&str, &BlacklistRow> = HashMap::new();
    for row in rows {
        let Some(symbol) = row.symbol.as_deref() else {
            continue;
        };
        if !applies(row, exchange) {
            continue;
        }
        match best.get(symbol) {
            Some(current) if precedence(current) >= precedence(row) => {}
            _ => {
                best.insert(symbol, row);
            }
        }
    }
    best
}

/// `get_account_exchange` normalization: lower/strip, default "coinbase".
pub fn normalize_exchange(name: Option<&str>) -> String {
    let e = name.unwrap_or_default().trim().to_lowercase();
    if e.is_empty() {
        "coinbase".to_string()
    } else {
        e
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn row(
        id: i32,
        symbol: &str,
        reason: &str,
        user_id: Option<i32>,
        exchange: Option<&str>,
    ) -> BlacklistRow {
        BlacklistRow {
            id,
            user_id,
            symbol: Some(symbol.into()),
            reason: Some(reason.into()),
            exchange: exchange.map(Into::into),
        }
    }

    #[test]
    fn categories() {
        assert_eq!(category_from_reason(Some("[DELIST_RISK] x")), "DELIST_RISK");
        assert_eq!(category_from_reason(Some("rug")), "BLACKLISTED");
        assert_eq!(category_from_reason(None), "BLACKLISTED");
        assert_eq!(category_of(Some("")), None);
    }

    #[test]
    fn precedence_and_scope_independent_of_order() {
        let mut rows = vec![
            row(3, "ETH", "[MEME] mine", Some(7), None),
            row(2, "ETH", "[DELIST_RISK] cb", None, Some("coinbase")),
            row(1, "ETH", "[APPROVED] global", None, None),
            row(5, "SOL", "[DELIST_RISK] bn", None, Some("binance")),
            row(4, "SOL", "[APPROVED] global", None, None),
            row(9, "ADA", "[BORDERLINE] newer", None, None),
            row(6, "ADA", "[APPROVED] old", None, None),
        ];
        for _ in 0..2 {
            let r = resolve(&rows, "coinbase");
            assert_eq!(r["ETH"].id, 3);
            assert_eq!(r["SOL"].id, 4);
            assert_eq!(r["ADA"].id, 9);
            assert_eq!(resolve(&rows, "binance")["SOL"].id, 5);
            rows.reverse();
        }
    }
}
