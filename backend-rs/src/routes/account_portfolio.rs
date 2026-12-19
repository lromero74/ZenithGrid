//! Port of `GET /api/accounts/{account_id}/portfolio` (T1 of the per-account
//! signed-client read batch).
//!
//! Branching mirrors `account_service.get_portfolio_for_account` exactly:
//! paper accounts build from stored balances with public prices, live
//! Coinbase CEX accounts build from the portfolio breakdown plus open
//! positions/bots/closed-PnL, and every other kind (DEX, bybit, mt5_bridge,
//! unknown) is delegated to Python verbatim — never signed as Coinbase.
//! A missing or inaccessible account is a 404 `"Not found"`, exactly like
//! Python's `NotFoundError` default message.
//!
//! Caching mirrors Python's two layers with the same keys and TTL: a
//! 25-second in-memory entry plus the shared on-disk
//! `backend/.portfolio_cache/acct_{id}.json` (120 s max age, `_saved_at`
//! envelope). Both backends read and write the same files, so a warm cache
//! is identical whichever backend filled it. `force_fresh` skips the reads
//! but still writes, exactly like Python.
//!
//! The holdings math (`_build_portfolio_holdings`, PnL, balance breakdown)
//! is a pure port of `portfolio_calculations.py`; every `or 0.0` fallback
//! and every bare attribute access (None -> the same 500 Python raises on
//! `None` arithmetic) is preserved. `float(x)` conversions accept ints,
//! floats, digit strings, and bools like CPython, and fail like Python
//! otherwise.

use std::collections::{HashMap, HashSet};
use std::sync::{LazyLock, Mutex};
use std::time::{Duration, Instant};

use axum::body::Bytes;
use axum::extract::{Path, RawQuery, State};
use axum::http::{HeaderMap, Method};
use axum::response::IntoResponse;
use axum::routing::get;
use axum::{Json, Router};
use chrono::Utc;
use serde_json::{Map, Value, json};

use crate::AppState;
use crate::account_client;
use crate::auth::CurrentUser;
use crate::delegate::delegate_to_python;
use crate::error::{ApiError, ApiResult};
use crate::params::Params;

pub fn router() -> Router<AppState> {
    Router::new()
        .route(
            "/api/accounts/{account_id}/portfolio",
            get(get_account_portfolio),
        )
        .route("/api/account/portfolio", get(get_user_portfolio))
}

#[derive(sqlx::FromRow, Debug, Clone, Default)]
struct AccountRow {
    id: i32,
    name: String,
    #[sqlx(rename = "type")]
    account_type: String,
    is_paper_trading: Option<bool>,
    exchange: Option<String>,
    api_key_name: Option<String>,
    api_private_key: Option<String>,
    paper_balances: Option<String>,
}

/// GET /api/accounts/{account_id}/portfolio — port of
/// `accounts_query_router.get_account_portfolio`.
#[allow(clippy::too_many_lines)]
async fn get_account_portfolio(
    State(state): State<AppState>,
    user: CurrentUser,
    Path(raw_id): Path<String>,
    RawQuery(query): RawQuery,
    headers: HeaderMap,
    method: Method,
    body: Bytes,
) -> ApiResult<axum::response::Response> {
    let mut p = Params::new(query.as_deref());
    let account_id = p.path_int("account_id", &raw_id);
    let force_fresh = match p.query_map().get("force_fresh") {
        None => false,
        Some(raw) => crate::jbody::parse_lax_bool(&Value::String(raw.clone()))
            .map_err(|_| quality_422_bool("force_fresh", raw))?,
    };
    let include_details = match p.query_map().get("include_details") {
        None => true,
        Some(raw) => crate::jbody::parse_lax_bool(&Value::String(raw.clone()))
            .map_err(|_| quality_422_bool("include_details", raw))?,
    };
    p.finish()?;
    let account_id = account_id.ok_or_else(|| ApiError::internal("validated"))?;
    let account_id =
        i32::try_from(account_id).map_err(|_| ApiError::internal("integer out of range"))?;

    // Owner or active member, exactly like Python. Missing -> 404 "Not found".
    let account: Option<AccountRow> = sqlx::query_as(
        "SELECT a.id, a.name, a.type, a.is_paper_trading, a.exchange, a.api_key_name, a.api_private_key, a.paper_balances \
         FROM trading.accounts a WHERE a.id = $1 AND (a.user_id = $2 OR a.id IN ( \
         SELECT m.account_id FROM auth.account_memberships m WHERE m.user_id = $2 \
         AND (m.expires_at IS NULL OR m.expires_at > (now() AT TIME ZONE 'utc'))))",
    )
    .bind(account_id)
    .bind(user.user.id)
    .fetch_all(&state.db)
    .await?
    .into_iter()
    .next();
    let account = account.ok_or_else(|| ApiError::not_found("Not found"))?;
    let raw_query = query.as_deref().unwrap_or("");
    let forward_path = if raw_query.is_empty() {
        format!("/api/accounts/{account_id}/portfolio")
    } else {
        format!("/api/accounts/{account_id}/portfolio?{raw_query}")
    };

    // Paper accounts bypass the cache entirely, exactly like Python.
    if account.is_paper_trading.unwrap_or(false) {
        return paper_portfolio(&account)
            .await
            .map(Json)
            .map(IntoResponse::into_response);
    }

    // Everything that is not a plain Coinbase CEX account goes to Python
    // verbatim: DEX needs RPC wallets, bybit/mt5_bridge need their own
    // clients — the delegate helper exists exactly for this. The shared
    // cache lives only on the Coinbase path below, mirroring Python (which
    // caches solely inside get_cex_portfolio).
    if account.account_type != "cex" {
        return delegate_to_python(&method, &forward_path, &headers, body)
            .await
            .map(IntoResponse::into_response);
    }
    let exchange = account.exchange.as_deref().unwrap_or("coinbase");
    if exchange == "bybit" || exchange == "mt5_bridge" {
        return delegate_to_python(&method, &forward_path, &headers, body)
            .await
            .map(IntoResponse::into_response);
    }

    if !force_fresh {
        if let Some(cached) = mem_get(account_id) {
            return Ok(Json(cached).into_response());
        }
        if let Some(cached) = disk_get(account_id) {
            mem_put(account_id, &cached);
            return Ok(Json(cached).into_response());
        }
    }

    live_cex_portfolio(&state, &account, account_id, include_details)
        .await
        .map(Json)
        .map(IntoResponse::into_response)
}

/// In-memory portfolio cache: account id -> (stored_at, response).
/// Mirrors Python's 25-second `api_cache` entry (`portfolio_acct_{id}`).
static MEM_CACHE: LazyLock<Mutex<HashMap<i32, (Instant, Value)>>> =
    LazyLock::new(|| Mutex::new(HashMap::new()));
const MEM_CACHE_TTL: Duration = Duration::from_secs(25);
/// Max age of the shared on-disk cache, mirroring Python's 120 s window.
const DISK_CACHE_MAX_AGE_SECS: i64 = 120;

fn cache_dir() -> std::path::PathBuf {
    super::news::repo_root()
        .join("backend")
        .join(".portfolio_cache")
}

/// Key-string core of the shared on-disk cache (same `_saved_at` envelope
/// and 120 s window Python enforces for every key).
fn disk_get_key(key: &str) -> Option<Value> {
    let raw = std::fs::read_to_string(cache_dir().join(format!("{key}.json"))).ok()?;
    let mut data: Value = serde_json::from_str(&raw).ok()?;
    let saved_at = data.get("_saved_at")?.as_str()?;
    let saved = parse_saved_at(saved_at)?;
    if (Utc::now() - saved).num_seconds() > DISK_CACHE_MAX_AGE_SECS {
        return None;
    }
    data.as_object_mut()?.remove("_saved_at");
    Some(data)
}

fn disk_put_key(key: &str, body: &Value) {
    let dir = cache_dir();
    let _ = std::fs::create_dir_all(&dir);
    let mut stamped = body.clone();
    if let Some(obj) = stamped.as_object_mut() {
        // Python writes `utcnow().isoformat()` (naive, microsecond precision
        // when nonzero); `pytime::isoformat` matches that shape exactly.
        obj.insert(
            "_saved_at".to_string(),
            Value::String(crate::pytime::isoformat(&crate::pytime::utcnow())),
        );
    }
    let _ = std::fs::write(
        dir.join(format!("{key}.json")),
        serde_json::to_string(&stamped).unwrap_or_default(),
    );
}

fn mem_get(account_id: i32) -> Option<Value> {
    let guard = MEM_CACHE.lock().ok()?;
    let (at, body) = guard.get(&account_id)?;
    if at.elapsed() <= MEM_CACHE_TTL {
        Some(body.clone())
    } else {
        None
    }
}

fn mem_put(account_id: i32, body: &Value) {
    if let Ok(mut guard) = MEM_CACHE.lock() {
        guard.insert(account_id, (Instant::now(), body.clone()));
    }
}

/// Parse a `_saved_at` timestamp the way Python's `fromisoformat` does:
/// offset-aware as-is, naive as UTC.
fn parse_saved_at(raw: &str) -> Option<chrono::DateTime<Utc>> {
    if let Ok(dt) = chrono::DateTime::parse_from_rfc3339(raw) {
        return Some(dt.with_timezone(&Utc));
    }
    chrono::NaiveDateTime::parse_from_str(raw, "%Y-%m-%dT%H:%M:%S%.f")
        .or_else(|_| chrono::NaiveDateTime::parse_from_str(raw, "%Y-%m-%dT%H:%M:%S"))
        .ok()
        .map(|naive| naive.and_utc())
}

/// Read the shared on-disk cache written by either backend. Returns `None`
/// when the file is missing, unparseable, undated, or older than the
/// 120 s window Python enforces.
fn disk_get(account_id: i32) -> Option<Value> {
    disk_get_key(&format!("acct_{account_id}"))
}

fn disk_put(account_id: i32, body: &Value) {
    disk_put_key(&format!("acct_{account_id}"), body);
}

// ---------------------------------------------------------------------------
// Pure math (port of portfolio_calculations.py, no DB, no network)
// ---------------------------------------------------------------------------

/// `float(x)`: ints, floats, digit strings (whitespace-tolerant, like
/// CPython); bools count; anything else is missing (the caller fails the
/// way Python's TypeError/ValueError does).
fn py_float(v: &Value) -> Option<f64> {
    match v {
        Value::Number(n) => n.as_f64(),
        Value::Bool(b) => Some(if *b { 1.0 } else { 0.0 }),
        Value::String(s) => s.trim().parse::<f64>().ok(),
        _ => None,
    }
}

fn base_of(product_id: &str) -> &str {
    // `split("-")[0]`, NOT upper-cased; default "ETH".
    if product_id.is_empty() {
        return "ETH";
    }
    product_id.split('-').next().unwrap_or("ETH")
}

fn quote_of(product_id: &str) -> &str {
    // `split("-")[1]`, NOT upper-cased; default "BTC".
    if product_id.is_empty() {
        return "BTC";
    }
    let mut parts = product_id.splitn(2, '-');
    let _ = parts.next();
    parts.next().unwrap_or("BTC")
}

/// Minimal open-position view for the math below. Every numeric field is
/// `Option`, mirroring Python exactly per use-site: `or 0.0` sites fall back
/// to 0.0, bare attribute uses are a 500 (like Python's TypeError on `None`
/// arithmetic, which the route renders as "An internal error occurred").
#[derive(Debug, Clone, Default)]
struct PositionView {
    direction: String,
    product_id: String,
    total_base_acquired: Option<f64>,
    total_quote_spent: Option<f64>,
    short_total_sold_base: Option<f64>,
    short_total_sold_quote: Option<f64>,
    entry_fees_quote: Option<f64>,
}

const DEFAULT_TAKER_FEE_RATE: f64 = 0.006;

fn missing_number(what: &str) -> ApiError {
    ApiError::internal(format!("missing numeric field: {what}"))
}

fn exit_fee_rate(p: &PositionView) -> f64 {
    // `float(getattr(...) or 0.0)`: None/0 fall back to the short leg.
    // `<=` (not `!>`) so NaN behaves exactly like Python (kept, not defaulted).
    let mut spent = p.total_quote_spent.unwrap_or(0.0);
    if spent <= 0.0 {
        spent = p.short_total_sold_quote.unwrap_or(0.0);
    }
    let entry_fee = p.entry_fees_quote.unwrap_or(0.0);
    if spent > 0.0 && entry_fee > 0.0 {
        entry_fee / spent
    } else {
        DEFAULT_TAKER_FEE_RATE
    }
}

/// `calculate_profit` unrealized leg: `profit_quote`. The cost basis lives
/// separately in `_compute_position_pnl` and does NOT include entry fees.
/// Non-`"long"` directions take the short branch, exactly like Python's
/// `if direction == "long" ... else ...`.
fn unrealized_quote(p: &PositionView, current_price: f64) -> Result<f64, ApiError> {
    if p.direction == "long" {
        let acquired = p
            .total_base_acquired
            .ok_or_else(|| missing_number("total_base_acquired"))?;
        let spent = p
            .total_quote_spent
            .ok_or_else(|| missing_number("total_quote_spent"))?;
        let unrealized = acquired * current_price;
        let entry_fees = p.entry_fees_quote.unwrap_or(0.0);
        let fee_rate = exit_fee_rate(p);
        Ok(unrealized - unrealized * fee_rate - (spent + entry_fees))
    } else {
        let sold_base = p.short_total_sold_base.unwrap_or(0.0);
        let sold_quote = p.short_total_sold_quote.unwrap_or(0.0);
        let entry_fees = p.entry_fees_quote.unwrap_or(0.0);
        let fee_rate = exit_fee_rate(p);
        let cost_to_cover = sold_base * current_price;
        Ok(sold_quote - entry_fees - cost_to_cover - cost_to_cover * fee_rate)
    }
}

#[derive(Debug, Clone, Default)]
struct Holding {
    asset: String,
    total_balance: f64,
    available: f64,
    in_positions: f64,
    hold: f64,
    current_price_usd: f64,
    usd_value: f64,
    btc_value: f64,
    percentage: f64,
    unrealized_pnl_usd: f64,
    unrealized_pnl_pct: f64,
}

fn holding_json(h: &Holding) -> Value {
    json!({
        "asset": h.asset,
        "total_balance": h.total_balance,
        "available": h.available,
        "in_positions": h.in_positions,
        "hold": h.hold,
        "current_price_usd": h.current_price_usd,
        "usd_value": h.usd_value,
        "btc_value": h.btc_value,
        "percentage": h.percentage,
        "unrealized_pnl_usd": h.unrealized_pnl_usd,
        "unrealized_pnl_percentage": h.unrealized_pnl_pct,
    })
}

struct HoldingsBuilt {
    holdings: Vec<Holding>,
    total_usd: f64,
    total_btc: f64,
    actual_usd: f64,
    actual_usdc: f64,
    actual_btc: f64,
    prices: HashMap<String, f64>,
}

/// `_build_portfolio_holdings`: spot positions + open-position in-deal
/// amounts; dust (< $0.01 with a price) is skipped; USD/USDC pin to 1.0,
/// BTC uses the ticker, everything else needs a cached public price.
#[allow(clippy::too_many_arguments)]
fn build_holdings(
    spots: &[Map<String, Value>],
    btc_usd_price: f64,
    positions: &[PositionView],
) -> ApiResult<HoldingsBuilt> {
    let mut in_positions: HashMap<String, f64> = HashMap::new();
    for pos in positions {
        if pos.direction == "long" {
            let base = base_of(&pos.product_id).to_string();
            // Python: `(pos.total_base_acquired or 0.0)` — None counts as 0.
            let acquired = pos.total_base_acquired.unwrap_or(0.0);
            *in_positions.entry(base).or_insert(0.0) += acquired;
        }
    }
    let mut out = HoldingsBuilt {
        holdings: Vec::new(),
        total_usd: 0.0,
        total_btc: 0.0,
        actual_usd: 0.0,
        actual_usdc: 0.0,
        actual_btc: 0.0,
        prices: HashMap::new(),
    };
    for position in spots {
        let asset = match position.get("asset") {
            Some(Value::String(s)) => s.clone(),
            Some(other) => crate::pyfmt::py_str(other),
            None => String::new(),
        };
        let total_balance = py_float(position.get("total_balance_crypto").unwrap_or(&Value::Null))
            .ok_or_else(|| ApiError::internal("non-numeric total_balance_crypto"))?;
        let in_pos = in_positions.get(&asset).cloned().unwrap_or(0.0);
        let available = (total_balance - in_pos).max(0.0);
        let hold = total_balance
            - py_float(
                position
                    .get("available_to_trade_crypto")
                    .unwrap_or(&Value::Null),
            )
            .unwrap_or(0.0);
        if total_balance == 0.0 {
            continue;
        }
        let usd_value = py_float(position.get("total_balance_fiat").unwrap_or(&Value::Null))
            .ok_or_else(|| ApiError::internal("non-numeric total_balance_fiat"))?;
        let current_price_usd: f64;
        let mut usd = usd_value;
        if total_balance > 0.0 && usd_value > 0.0 {
            current_price_usd = usd_value / total_balance;
        } else if asset == "USD" || asset == "USDC" {
            current_price_usd = 1.0;
            usd = total_balance;
        } else if asset == "BTC" {
            current_price_usd = btc_usd_price;
            usd = total_balance * btc_usd_price;
        } else {
            current_price_usd = 0.0;
        }
        match asset.as_str() {
            "USD" => out.actual_usd += total_balance,
            "USDC" => out.actual_usdc += total_balance,
            "BTC" => out.actual_btc += total_balance,
            _ => {}
        }
        if current_price_usd > 0.0 {
            out.prices.insert(asset.clone(), current_price_usd);
        }
        let btc_value = if btc_usd_price > 0.0 {
            usd / btc_usd_price
        } else {
            0.0
        };
        if usd < 0.01 && current_price_usd > 0.0 {
            continue;
        }
        out.total_usd += usd;
        out.total_btc += btc_value;
        out.holdings.push(Holding {
            asset,
            total_balance,
            available,
            in_positions: in_pos,
            hold,
            current_price_usd,
            usd_value: usd,
            btc_value,
            ..Default::default()
        });
    }
    apply_percentages(&mut out.holdings, out.total_usd);
    Ok(out)
}

/// `apply_holding_percentages`: pro-rata share; zero totals or zero/negative
/// costs yield 0.0, never a divide-by-zero.
fn apply_percentages(holdings: &mut [Holding], total_usd: f64) {
    for h in holdings.iter_mut() {
        h.percentage = if total_usd > 0.0 {
            h.usd_value / total_usd * 100.0
        } else {
            0.0
        };
        // NOTE: this initial pass always sees pnl_usd == 0.0, so the
        // percentage stays the plain pro-rata share; `_apply_asset_pnl_*`
        // overwrites only the PnL fields afterwards, exactly like Python
        // (which never recomputes `percentage` from PnL).
        let cost = h.usd_value - h.unrealized_pnl_usd;
        h.unrealized_pnl_pct = if cost > 0.0 {
            h.unrealized_pnl_usd / cost * 100.0
        } else {
            0.0
        };
    }
}

/// `_compute_position_pnl`: direction-aware unrealized PnL per asset, with
/// the quote converted to USD (USDC treated as USD; BTC legs convert at the
/// ticker; anything else has no price and is skipped). The cost basis
/// excludes entry fees (it is `total_quote_spent`, respectively
/// `short_total_sold_quote or 0.0`), exactly like Python.
fn compute_position_pnl(
    positions: &[PositionView],
    prices: &HashMap<String, f64>,
    btc_usd_price: f64,
) -> Result<HashMap<String, (f64, f64)>, ApiError> {
    let mut out = HashMap::new();
    for pos in positions {
        let base = base_of(&pos.product_id).to_string();
        let quote = quote_of(&pos.product_id).to_string();
        let (current_price, quote_to_usd) = if quote == "USD" || quote == "USDC" {
            (prices.get(&base).cloned(), 1.0)
        } else if quote == "BTC" {
            let base_usd = prices.get(&base).cloned().unwrap_or(0.0);
            let cp = if base_usd != 0.0 && btc_usd_price > 0.0 {
                Some(base_usd / btc_usd_price)
            } else {
                None
            };
            (cp, btc_usd_price)
        } else {
            (None, 1.0)
        };
        let Some(cp) = current_price else {
            continue;
        };
        let profit_quote = unrealized_quote(pos, cp)?;
        // The cost basis is `total_quote_spent` (long) or
        // `short_total_sold_quote or 0.0` (short) — WITHOUT entry fees.
        let cost_quote = if pos.direction == "long" {
            pos.total_quote_spent
                .ok_or_else(|| missing_number("total_quote_spent"))?
        } else {
            pos.short_total_sold_quote.unwrap_or(0.0)
        };
        let entry = out.entry(base).or_insert((0.0, 0.0));
        entry.0 += profit_quote * quote_to_usd;
        entry.1 += cost_quote * quote_to_usd;
    }
    Ok(out)
}

/// `_apply_asset_pnl_to_holdings`: attach per-asset PnL to holdings in place.
/// The percentage is only overwritten when cost is positive (never
/// recomputed from scratch), exactly like Python.
fn apply_asset_pnl(holdings: &mut [Holding], pnl: &HashMap<String, (f64, f64)>) {
    for h in holdings.iter_mut() {
        if let Some((pnl_usd, cost_usd)) = pnl.get(&h.asset) {
            h.unrealized_pnl_usd = *pnl_usd;
            if *cost_usd > 0.0 {
                h.unrealized_pnl_pct = pnl_usd / cost_usd * 100.0;
            }
        }
    }
}

/// `_compute_balance_breakdown`: per-currency totals, reserved, in-positions,
/// and floored-at-zero free amounts. Each branch reads exactly one numeric
/// field (like Python), so a None in the other field is not an error; a None
/// in the used field is a 500 (like Python's `None * price` TypeError).
#[allow(clippy::too_many_arguments)]
fn compute_balance_breakdown(
    positions: &[PositionView],
    actual_btc: f64,
    actual_usd: f64,
    actual_usdc: f64,
    total_reserved_btc: f64,
    total_reserved_usd: f64,
    prices: &HashMap<String, f64>,
    btc_usd_price: f64,
) -> ApiResult<Value> {
    let mut in_btc = 0.0;
    let mut in_usd = 0.0;
    let mut in_usdc = 0.0;
    for pos in positions {
        let quote = quote_of(&pos.product_id).to_string();
        let base = base_of(&pos.product_id).to_string();
        let pos_price = if quote == "USD" || quote == "USDC" {
            prices.get(&base).cloned()
        } else if quote == "BTC" {
            let base_usd = prices.get(&base).cloned().unwrap_or(0.0);
            if base_usd != 0.0 && btc_usd_price > 0.0 {
                Some(base_usd / btc_usd_price)
            } else {
                None
            }
        } else {
            None
        };
        // Python reads exactly one field per branch (`total_base_acquired *
        // pos_price`, else the raw `total_quote_spent`), so each `?` lives
        // inside its own arm — a None in the unused arm is not an error.
        let current_value = match pos_price {
            Some(pp) => {
                pos.total_base_acquired
                    .ok_or_else(|| missing_number("total_base_acquired"))?
                    * pp
            }
            None => pos
                .total_quote_spent
                .ok_or_else(|| missing_number("total_quote_spent"))?,
        };
        match quote.as_str() {
            "USD" => in_usd += current_value,
            "USDC" => in_usdc += current_value,
            _ => in_btc += current_value,
        }
    }
    let total_btc = actual_btc + in_btc;
    let total_usd = actual_usd + in_usd;
    let total_usdc = actual_usdc + in_usdc;
    Ok(json!({
        "btc": {
            "total": total_btc,
            "reserved_by_bots": total_reserved_btc,
            "in_open_positions": in_btc,
            "free": (total_btc - (total_reserved_btc + in_btc)).max(0.0),
        },
        "usd": {
            "total": total_usd,
            "reserved_by_bots": total_reserved_usd,
            "in_open_positions": in_usd,
            "free": (total_usd - (total_reserved_usd + in_usd)).max(0.0),
        },
        "usdc": {
            "total": total_usdc,
            "reserved_by_bots": 0.0,
            "in_open_positions": in_usdc,
            "free": (total_usdc - in_usdc).max(0.0),
        },
    }))
}
/// `aggregate_pnl_rows`: bucket pre-aggregated closed-PnL rows into
/// usd/btc/usdc. Quote = part after `-`, default `BTC`; unknown quotes
/// bucket into usd. `None` sums count as 0.0 (`or 0.0`).
fn aggregate_pnl_rows(rows: &[(Option<String>, Option<f64>, Option<f64>)]) -> (Value, Value) {
    let mut all = (0.0f64, 0.0f64, 0.0f64);
    let mut today = (0.0f64, 0.0f64, 0.0f64);
    for (product_id, all_sum, today_sum) in rows {
        let quote = product_id
            .as_deref()
            .and_then(|p| p.split('-').nth(1))
            .unwrap_or("BTC");
        let (a, t) = match quote {
            "USD" => (&mut all.0, &mut today.0),
            "BTC" => (&mut all.1, &mut today.1),
            "USDC" => (&mut all.2, &mut today.2),
            _ => (&mut all.0, &mut today.0),
        };
        *a += all_sum.unwrap_or(0.0);
        *t += today_sum.unwrap_or(0.0);
    }
    let mk = |(u, b, c): (f64, f64, f64)| json!({"usd": u, "btc": b, "usdc": c});
    (mk(all), mk(today))
}

fn quality_422_bool(name: &str, raw: &str) -> ApiError {
    ApiError {
        status: axum::http::StatusCode::UNPROCESSABLE_ENTITY,
        detail: json!([{
            "type": "bool_parsing",
            "loc": ["query", name],
            "msg": "Input should be a valid boolean, unable to interpret input",
            "input": raw,
        }]),
        bearer_challenge: false,
        retry_after: None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn pv(direction: &str, product: &str, base: f64, spent: f64) -> PositionView {
        PositionView {
            direction: direction.to_string(),
            product_id: product.to_string(),
            total_base_acquired: Some(base),
            total_quote_spent: Some(spent),
            ..Default::default()
        }
    }

    #[test]
    fn holdings_math_matches_python_vectors() {
        // Transcribed from real Python `_build_portfolio_holdings` output
        // (see /tmp/assemble_probe.py).
        let spots = [
            json!({"asset": "BTC", "total_balance_crypto": 2.0, "available_to_trade_crypto": 2.0, "total_balance_fiat": 200000.0}),
            json!({"asset": "ETH", "total_balance_crypto": 10.0, "available_to_trade_crypto": 6.0, "total_balance_fiat": 30000.0}),
            json!({"asset": "USD", "total_balance_crypto": 500.0, "available_to_trade_crypto": 500.0, "total_balance_fiat": 500.0}),
            json!({"asset": "DUST", "total_balance_crypto": 100.0, "available_to_trade_crypto": 100.0, "total_balance_fiat": 0.005}),
            json!({"asset": "ZERO", "total_balance_crypto": 0.0, "available_to_trade_crypto": 0.0, "total_balance_fiat": 10.0}),
        ];
        let spots: Vec<Map<String, Value>> = spots
            .iter()
            .map(|v| v.as_object().unwrap().clone())
            .collect();
        let positions = vec![pv("long", "ETH-USD", 4.0, 12000.0)];
        let built = build_holdings(&spots, 100000.0, &positions).unwrap();
        // Dust (sub-cent with price) and zero-balance rows are dropped.
        assert_eq!(built.holdings.len(), 3);
        let btc = &built.holdings[0];
        assert_eq!(btc.asset, "BTC");
        assert_eq!(btc.hold, 0.0);
        assert_eq!((btc.usd_value, btc.btc_value), (200000.0, 2.0));
        let eth = &built.holdings[1];
        assert_eq!(eth.in_positions, 4.0);
        assert_eq!(eth.available, 6.0);
        assert_eq!(eth.hold, 4.0);
        assert_eq!(eth.current_price_usd, 3000.0);
        assert_eq!(built.total_usd, 230500.0);
        // Float dust, exactly like Python: 2 + 0.3 + 0.005.
        assert_eq!(built.total_btc, 2.0 + 30000.0 / 100000.0 + 500.0 / 100000.0);
        assert_eq!(
            (built.actual_usd, built.actual_usdc, built.actual_btc),
            (500.0, 0.0, 2.0)
        );
        assert_eq!(built.prices.get("ETH"), Some(&3000.0));
        assert_eq!(built.prices.get("BTC"), Some(&100000.0));
    }

    #[test]
    fn pnl_and_breakdown_match_python_vectors() {
        // Transcribed from real Python output (see /tmp/assemble_probe.py):
        // 4 ETH bought for $12000, price now $3000, taker fee 0.006.
        let positions = vec![PositionView {
            direction: "long".to_string(),
            product_id: "ETH-USD".to_string(),
            total_base_acquired: Some(4.0),
            total_quote_spent: Some(12000.0),
            ..Default::default()
        }];
        let mut prices = HashMap::new();
        prices.insert("ETH".to_string(), 3000.0);
        let pnl = compute_position_pnl(&positions, &prices, 100000.0).unwrap();
        assert_eq!(pnl.get("ETH"), Some(&(-72.0, 12000.0)));
        let mut with_fee = positions.clone();
        with_fee[0].entry_fees_quote = Some(60.0);
        let pnl_fee = compute_position_pnl(&with_fee, &prices, 100000.0).unwrap();
        assert_eq!(pnl_fee.get("ETH"), Some(&(-120.0, 12000.0)));
        let body =
            compute_balance_breakdown(&positions, 2.0, 500.0, 0.0, 0.0, 0.0, &prices, 100000.0)
                .unwrap();
        assert_eq!(body["usd"]["in_open_positions"], 12000.0);
        assert_eq!(body["usd"]["total"], 12500.0);
        assert_eq!(body["usd"]["free"], 500.0);
        assert_eq!(body["btc"]["in_open_positions"], 0.0);
        assert_eq!(body["btc"]["free"], 2.0);
        assert_eq!(body["usdc"]["free"], 0.0);
    }

    #[test]
    fn aggregate_pnl_buckets_match_python() {
        // Verified against real Python output (PYTHONPATH=backend .venv):
        // None product_id defaults to the BTC bucket; ETH-BTC's today 0.0
        // adds nothing.
        let rows = vec![
            (Some("ETH-USD".to_string()), Some(100.0), Some(10.0)),
            (Some("ETH-BTC".to_string()), Some(1.0), Some(0.0)),
            (None, Some(5.0), None),
        ];
        let (all, today) = aggregate_pnl_rows(&rows);
        assert_eq!(all, json!({"usd": 100.0, "btc": 6.0, "usdc": 0.0}));
        assert_eq!(today, json!({"usd": 10.0, "btc": 0.0, "usdc": 0.0}));
    }

    #[test]
    fn missing_position_numerics_are_a_500_like_python() {
        // Python raises TypeError on None arithmetic and answers the generic
        // 500; the port mirrors it instead of guessing a value.
        let positions = vec![PositionView {
            direction: "long".to_string(),
            product_id: "ETH-USD".to_string(),
            total_base_acquired: None,
            total_quote_spent: Some(12000.0),
            ..Default::default()
        }];
        let mut prices = std::collections::HashMap::new();
        prices.insert("ETH".to_string(), 3000.0);
        assert!(super::compute_position_pnl(&positions, &prices, 100000.0).is_err());
    }
}

// ---------------------------------------------------------------------------
// DB rows
// ---------------------------------------------------------------------------

#[derive(sqlx::FromRow, Debug, Clone, Default)]
struct PositionRow {
    direction: Option<String>,
    product_id: Option<String>,
    total_base_acquired: Option<f64>,
    total_quote_spent: Option<f64>,
    short_total_sold_base: Option<f64>,
    short_total_sold_quote: Option<f64>,
    entry_fees_quote: Option<f64>,
}

#[derive(sqlx::FromRow, Debug, Clone, Default)]
struct BotRow {
    reserved_btc_balance: Option<f64>,
    reserved_usd_balance: Option<f64>,
}

fn to_position_view(r: &PositionRow) -> PositionView {
    PositionView {
        direction: r.direction.clone().unwrap_or_default(),
        product_id: r.product_id.clone().unwrap_or_default(),
        total_base_acquired: r.total_base_acquired,
        total_quote_spent: r.total_quote_spent,
        short_total_sold_base: r.short_total_sold_base,
        short_total_sold_quote: r.short_total_sold_quote,
        entry_fees_quote: r.entry_fees_quote,
    }
}

/// Mirror of `get_cex_portfolio`'s DB reads: open positions, bots' reserved
/// sums, and the closed-PnL aggregate for one account.
async fn load_account_state(
    state: &AppState,
    account_id: i32,
) -> ApiResult<(
    Vec<PositionView>,
    (f64, f64),
    Vec<(Option<String>, Option<f64>, Option<f64>)>,
)> {
    let pos_rows: Vec<PositionRow> = sqlx::query_as(
        "SELECT direction, product_id, total_base_acquired, total_quote_spent, \
         short_total_sold_base, short_total_sold_quote, entry_fees_quote \
         FROM trading.positions WHERE status = 'open' AND account_id = $1",
    )
    .bind(account_id)
    .fetch_all(&state.db)
    .await?;
    let positions: Vec<PositionView> = pos_rows.iter().map(to_position_view).collect();

    let bot_rows: Vec<BotRow> = sqlx::query_as(
        "SELECT reserved_btc_balance, reserved_usd_balance FROM trading.bots WHERE account_id = $1",
    )
    .bind(account_id)
    .fetch_all(&state.db)
    .await?;
    let mut reserved_btc = 0.0;
    let mut reserved_usd = 0.0;
    for b in &bot_rows {
        reserved_btc += b
            .reserved_btc_balance
            .ok_or_else(|| missing_number("reserved_btc_balance"))?;
        reserved_usd += b
            .reserved_usd_balance
            .ok_or_else(|| missing_number("reserved_usd_balance"))?;
    }

    // `closed_at >= today-midnight-UTC`, NULL sums count as 0.0 downstream.
    let today = Utc::now().date_naive().and_hms_opt(0, 0, 0).unwrap();
    let pnl_rows: Vec<(Option<String>, Option<f64>, Option<f64>)> = sqlx::query_as(
        "SELECT product_id, SUM(profit_quote), \
         SUM(CASE WHEN closed_at >= $2 THEN profit_quote END) \
         FROM trading.positions WHERE status = 'closed' AND account_id = $1 \
         AND profit_quote IS NOT NULL GROUP BY product_id",
    )
    .bind(account_id)
    .bind(today)
    .fetch_all(&state.db)
    .await?;
    Ok((positions, (reserved_btc, reserved_usd), pnl_rows))
}

/// Paper accounts: stored balances as an insertion-ordered list. Python
/// iterates the parsed JSON dict (insertion order); `serde_json` with
/// `preserve_order` keeps that order, and a `Vec` (not a `HashMap`) carries
/// it through so equal-`usd_value` ties keep file order instead of hashing
/// order. `float(amount or 0.0)` semantics: missing/null is 0.0, garbage is
/// a 500 (like Python's `ValueError`).
fn paper_balances(raw: Option<&str>) -> ApiResult<Vec<(String, f64)>> {
    let mut out = Vec::new();
    let Some(raw) = raw else {
        return Ok(out);
    };
    if raw.trim().is_empty() {
        return Ok(out);
    }
    let parsed: Value =
        serde_json::from_str(raw).map_err(|_| ApiError::internal("malformed paper_balances"))?;
    let Some(map) = parsed.as_object() else {
        return Err(ApiError::internal("malformed paper_balances"));
    };
    for (k, v) in map {
        let amount = match v {
            Value::Null => 0.0,
            other => {
                py_float(other).ok_or_else(|| ApiError::internal("non-numeric paper balance"))?
            }
        };
        out.push((k.clone(), amount));
    }
    Ok(out)
}

const PAPER_DUST: f64 = 1e-4;

/// Paper stablecoins, mirroring Python's `_STABLES`.
const PAPER_STABLES: [&str; 3] = ["USD", "USDC", "USDT"];

/// Mirror of `bulk_prices_for_products`: keep `{product_id: price}` for
/// wanted products with a valid price above zero. Missing, null, empty,
/// zero, `"0"`, unparseable, and non-positive entries are dropped, exactly
/// like Python (`raw in (None, "", 0, "0")` then `float(raw)`, then `> 0`;
/// `py_float` matches CPython `float()`, bools included).
fn filter_catalog_prices(catalog: &[Value], wanted: &HashSet<String>) -> HashMap<String, f64> {
    let mut out = HashMap::new();
    for p in catalog {
        let pid = p.get("product_id").and_then(Value::as_str).unwrap_or("");
        if pid.is_empty() || !wanted.contains(pid) {
            continue;
        }
        if let Some(price) = py_float(p.get("price").unwrap_or(&Value::Null))
            && price > 0.0
        {
            out.insert(pid.to_string(), price);
        }
    }
    out
}

/// Mirror of `_price_altcoins_usd`: price altcoins in USD from ONE catalog
/// fetch (USD leg, then a BTC-pair fallback for whatever is missing —
/// never one network call per coin). `fetch_catalog` runs exactly once; a
/// failed fetch behaves like Python's `except -> {}` (unpriced, kept at
/// 0.0 downstream — never a 500).
///
/// Decision 29: a currency STILL missing after both bulk hops is priced
/// from the per-product exchange feed (`fetch_price`, Python's
/// `get_current_price`) instead of being silently valued at $0; the
/// fallback is bounded to bulk-missing symbols and runs concurrently.
/// Returns (price_map, source_map, fallback_priced_symbols) where each
/// source is "bulk" | "exchange" | "none", exactly like Python.
async fn price_altcoins_usd<F, Fut, G, GFut>(
    altcoins: &[String],
    btc_usd_price: f64,
    fetch_catalog: F,
    fetch_price: G,
) -> (HashMap<String, f64>, HashMap<String, String>, Vec<String>)
where
    F: FnOnce() -> Fut,
    Fut: std::future::Future<Output = ApiResult<Vec<Value>>>,
    G: Fn(String) -> GFut,
    GFut: std::future::Future<Output = ApiResult<f64>>,
{
    if altcoins.is_empty() {
        return (HashMap::new(), HashMap::new(), Vec::new());
    }
    let catalog = fetch_catalog().await.unwrap_or_default();
    let wanted: HashSet<String> = altcoins.iter().map(|c| format!("{c}-USD")).collect();
    let usd = filter_catalog_prices(&catalog, &wanted);
    let missing: Vec<String> = altcoins
        .iter()
        .filter(|c| !usd.contains_key(&format!("{c}-USD")))
        .cloned()
        .collect();
    let mut btc_map = HashMap::new();
    if !missing.is_empty() && btc_usd_price > 0.0 {
        let wanted_btc: HashSet<String> = missing.iter().map(|c| format!("{c}-BTC")).collect();
        btc_map = filter_catalog_prices(&catalog, &wanted_btc);
    }
    let mut out = HashMap::new();
    let mut sources: HashMap<String, String> = HashMap::new();
    let mut still_missing: Vec<String> = Vec::new();
    for currency in altcoins {
        if let Some(p) = usd.get(&format!("{currency}-USD")) {
            out.insert(currency.clone(), *p);
            sources.insert(currency.clone(), "bulk".to_string());
            continue;
        }
        if let Some(p) = btc_map.get(&format!("{currency}-BTC"))
            && btc_usd_price > 0.0
        {
            out.insert(currency.clone(), p * btc_usd_price);
            sources.insert(currency.clone(), "bulk".to_string());
            continue;
        }
        still_missing.push(currency.clone());
    }
    let mut fallback_priced: Vec<String> = Vec::new();
    if !still_missing.is_empty() {
        // Concurrent, like Python's asyncio.gather; join_all keeps the
        // still-missing order, so fallback_priced matches Python's order.
        let results = futures_util::future::join_all(
            still_missing
                .iter()
                .map(|c| fetch_price(format!("{c}-USD"))),
        )
        .await;
        for (currency, res) in still_missing.iter().zip(results) {
            match res {
                Ok(p) if p > 0.0 => {
                    out.insert(currency.clone(), p);
                    sources.insert(currency.clone(), "exchange".to_string());
                    fallback_priced.push(currency.clone());
                }
                _ => {
                    sources.insert(currency.clone(), "none".to_string());
                }
            }
        }
    }
    (out, sources, fallback_priced)
}

/// Live Coinbase CEX path: mirror of `get_cex_portfolio`. Paper and
/// unsupported kinds never reach here (paper returns earlier, everything
/// else delegates to Python).
fn client_err(e: crate::exchange::ExchangeError) -> ApiError {
    match e {
        crate::exchange::ExchangeError::Unavailable(m) => ApiError::service_unavailable(m),
        e => ApiError::internal(e),
    }
}

/// Pure assembly of the paper response from a currency→USD price map: the
/// unit-test target. Balances arrive in file order and holdings KEEP that
/// order — Python never sorts paper holdings. Unpriced altcoins are kept
/// as 0.0-value holdings (`altcoin_usd_prices.get(currency, 0.0)`),
/// never dropped.
fn assemble_paper_holdings(
    balances: &[(String, f64)],
    btc_usd_price: f64,
    prices: &HashMap<String, f64>,
    sources: &HashMap<String, String>,
    fallback_priced: &[String],
) -> Value {
    let mut holdings: Vec<Value> = Vec::new();
    let mut total_usd = 0.0;
    let mut total_btc = 0.0;
    for (currency, amount) in balances {
        if *amount < PAPER_DUST {
            continue;
        }
        // Decision 29 labels, exactly like Python: BTC's price comes from
        // the exchange ticker feed, stables are valued at par on the bulk
        // path, altcoins take the pricing source map ("none" when unpriced).
        let price_source = if currency == "BTC" {
            "exchange"
        } else if PAPER_STABLES.contains(&currency.as_str()) {
            "bulk"
        } else {
            sources.get(currency).map(String::as_str).unwrap_or("none")
        };
        let (current_price_usd, usd_value) = if currency == "BTC" {
            (btc_usd_price, amount * btc_usd_price)
        } else if PAPER_STABLES.contains(&currency.as_str()) {
            (1.0, *amount)
        } else {
            let p = prices.get(currency).copied().unwrap_or(0.0);
            (p, amount * p)
        };
        let btc_value = if currency == "BTC" {
            *amount
        } else if btc_usd_price > 0.0 {
            usd_value / btc_usd_price
        } else {
            0.0
        };
        total_usd += usd_value;
        total_btc += btc_value;
        // Paper holdings carry NO unrealized-PnL keys (unlike live holdings).
        // Percentages are filled in below once the final total is known.
        holdings.push(json!({
            "asset": currency,
            "total_balance": amount,
            "available": amount,
            "hold": 0.0,
            "current_price_usd": current_price_usd,
            "usd_value": usd_value,
            "btc_value": btc_value,
            "percentage": 0.0,
            "price_source": price_source,
        }));
    }
    // Percentages need the final total: second pass, like Python's
    // `for holding ... percentage = usd_value / total_usd_value * 100`
    // (no sort — file order is the contract).
    let holdings: Vec<Value> = holdings
        .into_iter()
        .map(|mut h| {
            let usd = h["usd_value"].as_f64().unwrap_or(0.0);
            h["percentage"] = json!(if total_usd > 0.0 {
                usd / total_usd * 100.0
            } else {
                0.0
            });
            h
        })
        .collect();
    json!({
        "btc_usd_price": btc_usd_price,
        "total_usd_value": total_usd,
        "total_btc_value": total_btc,
        "holdings": holdings,
        "holdings_count": holdings.len(),
        "fallback_priced_symbols": fallback_priced,
        "is_paper_trading": true,
    })
}

/// Paper account path: stored balances priced from ONE bulk catalog fetch
/// (USD leg, then a BTC-pair fallback for whatever is missing), plus the
/// decision-29 exchange-feed fallback for symbols still missing after both
/// bulk hops — bounded to those symbols, via the same cached public
/// mid-price read Python's `get_current_price` uses. A failed catalog fetch
/// prices everything 0.0 (Python's `except -> {}`), never a 500.
async fn paper_portfolio(account: &AccountRow) -> ApiResult<Value> {
    let balances = paper_balances(account.paper_balances.as_deref())?;
    let btc_usd_price = account_client::public_mid_price("BTC-USD").await?;
    let altcoins: Vec<String> = balances
        .iter()
        .filter(|(c, a)| *a >= PAPER_DUST && c != "BTC" && !PAPER_STABLES.contains(&c.as_str()))
        .map(|(c, _)| c.clone())
        .collect();
    let (prices, sources, fallback_priced) = price_altcoins_usd(
        &altcoins,
        btc_usd_price,
        || account_client::public_products(false),
        |pid: String| async move { account_client::public_mid_price(&pid).await },
    )
    .await;
    Ok(assemble_paper_holdings(
        &balances,
        btc_usd_price,
        &prices,
        &sources,
        &fallback_priced,
    ))
}

/// Live Coinbase CEX path: mirror of `get_cex_portfolio`. Paper and
/// unsupported kinds never reach here (paper returns earlier, everything
/// else delegates to Python).
async fn live_cex_portfolio(
    state: &AppState,
    account: &AccountRow,
    account_id: i32,
    include_details: bool,
) -> ApiResult<Value> {
    let missing = || {
        ApiError::service_unavailable(
            "Coinbase account missing API credentials. Please update in Settings.",
        )
    };
    let has_key = account
        .api_key_name
        .as_deref()
        .is_some_and(|s| !s.is_empty());
    let has_secret = account
        .api_private_key
        .as_deref()
        .is_some_and(|s| !s.is_empty());
    if !has_key || !has_secret {
        return Err(missing());
    }
    let client = match account_client::resolve(
        state,
        &crate::account_client::AccountRef {
            id: account.id,
            account_type: &account.account_type,
            exchange: account.exchange.as_deref(),
            is_paper_trading: false,
        },
    )
    .await?
    {
        crate::account_client::AccountClient::Coinbase(c) => c,
        crate::account_client::AccountClient::MissingCredentials => return Err(missing()),
        // Unreachable: non-Coinbase kinds delegate before this point.
        crate::account_client::AccountClient::Paper
        | crate::account_client::AccountClient::Unsupported(_) => {
            return Err(ApiError::internal("unreachable account kind"));
        }
    };
    let breakdown = client
        .get_portfolio_breakdown(None)
        .await
        .map_err(client_err)?;
    let btc_usd_price = client.current_price("BTC-USD").await.map_err(client_err)?;
    if !include_details {
        let spots = spots_of(&breakdown)?;
        let built = build_holdings(&spots, btc_usd_price, &[])?;
        let body = json!({
            "total_usd_value": built.total_usd,
            "total_btc_value": built.total_btc,
            "btc_usd_price": btc_usd_price,
            "account_id": account_id,
            "account_name": account.name,
            "account_type": "cex",
            "is_dex": false,
            "holdings": [],
            "holdings_count": built.holdings.len(),
        });
        mem_put(account_id, &body);
        disk_put(account_id, &body);
        return Ok(body);
    }
    let (positions, (reserved_btc, reserved_usd), pnl_rows) =
        load_account_state(state, account_id).await?;
    let body = assemble_full(
        account,
        account_id,
        &positions,
        (reserved_btc, reserved_usd),
        &pnl_rows,
        &breakdown,
        btc_usd_price,
    )?;
    mem_put(account_id, &body);
    disk_put(account_id, &body);
    Ok(body)
}

/// Extract spot positions from a breakdown payload: missing key is `[]`;
/// a present non-list, or a non-dict item, is Python's AttributeError
/// path (500).
fn spots_of(breakdown: &Value) -> ApiResult<Vec<Map<String, Value>>> {
    match breakdown.get("spot_positions") {
        None => Ok(Vec::new()),
        Some(Value::Array(items)) => items
            .iter()
            .map(|v| {
                v.as_object()
                    .cloned()
                    .ok_or_else(|| ApiError::internal("non-object spot_position"))
            })
            .collect(),
        Some(_) => Err(ApiError::internal("non-list spot_positions")),
    }
}

/// Assemble the full live response from its inputs (no network, no DB):
/// the unit-test target for recorded-response vectors.
#[allow(clippy::too_many_arguments)]
fn assemble_full(
    account: &AccountRow,
    account_id: i32,
    positions: &[PositionView],
    reserved: (f64, f64),
    pnl_rows: &[(Option<String>, Option<f64>, Option<f64>)],
    breakdown: &Value,
    btc_usd_price: f64,
) -> ApiResult<Value> {
    let spots = spots_of(breakdown)?;
    let mut built = build_holdings(&spots, btc_usd_price, positions)?;
    let asset_pnl = compute_position_pnl(positions, &built.prices, btc_usd_price)?;
    apply_asset_pnl(&mut built.holdings, &asset_pnl);
    let mut holdings: Vec<Value> = built.holdings.iter().map(holding_json).collect();
    holdings.sort_by(|a, b| {
        b["usd_value"]
            .as_f64()
            .unwrap_or(0.0)
            .partial_cmp(&a["usd_value"].as_f64().unwrap_or(0.0))
            .unwrap_or(std::cmp::Ordering::Equal)
    });
    let breakdown_v = compute_balance_breakdown(
        positions,
        built.actual_btc,
        built.actual_usd,
        built.actual_usdc,
        reserved.0,
        reserved.1,
        &built.prices,
        btc_usd_price,
    )?;
    let (pnl_all, pnl_today) = aggregate_pnl_rows(pnl_rows);
    Ok(json!({
        "total_usd_value": built.total_usd,
        "total_btc_value": built.total_btc,
        "btc_usd_price": btc_usd_price,
        "holdings": holdings,
        "holdings_count": holdings.len(),
        "balance_breakdown": breakdown_v,
        "pnl": {"today": pnl_today, "all_time": pnl_all},
        "account_id": account_id,
        "account_name": account.name,
        "account_type": "cex",
        "is_dex": false,
    }))
}

#[cfg(test)]
mod assemble_tests {
    use super::*;
    #[test]
    fn assemble_full_matches_recorded_python_output() {
        // Recorded Coinbase-style breakdown + open positions; expected values
        // transcribed from real Python output (see /tmp/assemble_probe.py).
        let breakdown: Value = serde_json::from_str(
        r#"{"spot_positions": [
            {"asset": "BTC", "total_balance_crypto": 2.0, "available_to_trade_crypto": 2.0, "total_balance_fiat": 200000.0},
            {"asset": "ETH", "total_balance_crypto": 10.0, "available_to_trade_crypto": 6.0, "total_balance_fiat": 30000.0},
            {"asset": "USD", "total_balance_crypto": 500.0, "available_to_trade_crypto": 500.0, "total_balance_fiat": 500.0}
        ]}"#,
    )
    .unwrap();
        let positions = vec![
            PositionView {
                direction: "long".to_string(),
                product_id: "ETH-USD".to_string(),
                total_base_acquired: Some(4.0),
                total_quote_spent: Some(12000.0),
                ..Default::default()
            },
            PositionView {
                direction: "short".to_string(),
                product_id: "BTC-USD".to_string(),
                // A short never acquires/spends: both legs are 0.0, exactly
                // as in the recorded probe (/tmp/assemble_probe.py). Python's
                // `None * price` would 500, so the fixture carries zeros.
                total_base_acquired: Some(0.0),
                total_quote_spent: Some(0.0),
                short_total_sold_base: Some(1.0),
                short_total_sold_quote: Some(95000.0),
                ..Default::default()
            },
        ];
        let pnl_rows = vec![
            (Some("ETH-USD".to_string()), Some(100.0), Some(10.0)),
            (Some("BTC-USD".to_string()), Some(-5.0), Some(-5.0)),
        ];
        let account = AccountRow {
            id: 10,
            name: "main".to_string(),
            account_type: "cex".to_string(),
            ..Default::default()
        };
        let body = assemble_full(
            &account,
            10,
            &positions,
            (1.0, 100.0),
            &pnl_rows,
            &breakdown,
            100000.0,
        )
        .unwrap();
        assert_eq!(body["total_usd_value"], 230500.0);
        assert_eq!(body["holdings_count"], 3);
        // Sorted desc by usd_value; per-holding PnL attached.
        assert_eq!(body["holdings"][0]["asset"], "BTC");
        assert_eq!(body["holdings"][0]["unrealized_pnl_usd"], -5600.0);
        assert_eq!(
            body["holdings"][0]["unrealized_pnl_percentage"],
            -5.894736842105263
        );
        assert_eq!(body["holdings"][1]["asset"], "ETH");
        assert_eq!(body["holdings"][1]["unrealized_pnl_usd"], -72.0);
        assert_eq!(body["holdings"][1]["unrealized_pnl_percentage"], -0.6);
        assert_eq!(body["holdings"][2]["asset"], "USD");
        assert_eq!(body["balance_breakdown"]["btc"]["free"], 1.0);
        assert_eq!(body["balance_breakdown"]["usd"]["total"], 12500.0);
        assert_eq!(
            body["pnl"]["today"],
            json!({"usd": 5.0, "btc": 0.0, "usdc": 0.0})
        );
        assert_eq!(
            body["pnl"]["all_time"],
            json!({"usd": 95.0, "btc": 0.0, "usdc": 0.0})
        );
        assert_eq!(body["account_id"], 10);
        assert_eq!(body["account_name"], "main");
        assert_eq!(body["account_type"], "cex");
        assert_eq!(body["is_dex"], false);
    }

    #[test]
    fn paper_holdings_keep_file_order_with_unpriced() {
        // Python never sorts paper holdings and keeps unpriced altcoins as
        // 0.0-value rows (`altcoin_usd_prices.get(currency, 0.0)`): WHALE
        // would sort first under a desc sort, and MYST (no price) would be
        // dropped — both must NOT happen.
        let balances = vec![
            ("BETA".to_string(), 1.0),
            ("WHALE".to_string(), 2.0),
            ("MYST".to_string(), 3.0),
            ("ALPHA".to_string(), 1.0),
        ];
        let mut prices = HashMap::new();
        prices.insert("BETA".to_string(), 100.0);
        prices.insert("WHALE".to_string(), 100.0);
        prices.insert("ALPHA".to_string(), 100.0);
        let sources: HashMap<String, String> = ["BETA", "WHALE", "ALPHA"]
            .iter()
            .map(|c| (c.to_string(), "bulk".to_string()))
            .collect();
        let body = assemble_paper_holdings(&balances, 50000.0, &prices, &sources, &[]);
        let assets: Vec<&str> = body["holdings"]
            .as_array()
            .unwrap()
            .iter()
            .map(|h| h["asset"].as_str().unwrap())
            .collect();
        assert_eq!(assets, vec!["BETA", "WHALE", "MYST", "ALPHA"]);
        let myst = &body["holdings"][2];
        assert_eq!(myst["current_price_usd"], 0.0);
        assert_eq!(myst["usd_value"], 0.0);
        assert_eq!(myst["btc_value"], 0.0);
        assert_eq!(myst["price_source"], "none");
        assert_eq!(body["holdings_count"], 4);
        assert_eq!(body["fallback_priced_symbols"], json!([]));
    }

    #[test]
    fn paper_holdings_carry_price_source_labels_and_fallback_list() {
        // Python-verified vectors (paper_valuation_service, decision 29):
        // BTC is "exchange", stables are "bulk", altcoins take the source
        // map; fallback_priced_symbols lists the exchange-priced symbols.
        let balances = vec![
            ("BTC".to_string(), 0.5),
            ("USDC".to_string(), 100.0),
            ("ETH".to_string(), 2.0),
            ("XYZCOIN".to_string(), 10.0),
            ("RONIN".to_string(), 5.0),
        ];
        let mut prices = HashMap::new();
        prices.insert("ETH".to_string(), 3000.0);
        prices.insert("XYZCOIN".to_string(), 2.5);
        let mut sources = HashMap::new();
        sources.insert("ETH".to_string(), "bulk".to_string());
        sources.insert("XYZCOIN".to_string(), "exchange".to_string());
        sources.insert("RONIN".to_string(), "none".to_string());
        let fallback = vec!["XYZCOIN".to_string()];
        let body = assemble_paper_holdings(&balances, 100000.0, &prices, &sources, &fallback);
        let labels: Vec<(&str, &str)> = body["holdings"]
            .as_array()
            .unwrap()
            .iter()
            .map(|h| {
                (
                    h["asset"].as_str().unwrap(),
                    h["price_source"].as_str().unwrap(),
                )
            })
            .collect();
        assert_eq!(
            labels,
            vec![
                ("BTC", "exchange"),
                ("USDC", "bulk"),
                ("ETH", "bulk"),
                ("XYZCOIN", "exchange"),
                ("RONIN", "none"),
            ]
        );
        assert_eq!(body["fallback_priced_symbols"], json!(["XYZCOIN"]));
        assert_eq!(body["total_usd_value"], 56125.0);
        let xyz = &body["holdings"][3];
        assert_eq!(xyz["current_price_usd"], 2.5);
        assert_eq!(xyz["usd_value"], 25.0);
    }

    #[tokio::test]
    async fn paper_pricing_exchange_fallback_labels_bulk_missing() {
        // Decision 29: a symbol missing from BOTH bulk hops is priced from
        // the per-product exchange feed and labeled "exchange"; a failed
        // feed leaves it unpriced with source "none". Bulk-priced symbols
        // never touch the exchange feed.
        use std::sync::{Arc, Mutex};
        let catalog = vec![json!({"product_id": "ETH-USD", "price": 3000.0})];
        let altcoins = vec![
            "ETH".to_string(),
            "XYZCOIN".to_string(),
            "RONIN".to_string(),
        ];
        let seen: Arc<Mutex<Vec<String>>> = Arc::new(Mutex::new(Vec::new()));
        let seen2 = seen.clone();
        let (prices, sources, fallback) = price_altcoins_usd(
            &altcoins,
            100000.0,
            || async move { Ok(catalog) },
            move |pid: String| {
                seen2.lock().unwrap().push(pid.clone());
                async move {
                    if pid == "XYZCOIN-USD" {
                        Ok(2.5)
                    } else {
                        Err(ApiError::internal("no price"))
                    }
                }
            },
        )
        .await;
        assert_eq!(prices["ETH"], 3000.0);
        assert_eq!(prices["XYZCOIN"], 2.5);
        assert!(!prices.contains_key("RONIN"));
        assert_eq!(sources["ETH"], "bulk");
        assert_eq!(sources["XYZCOIN"], "exchange");
        assert_eq!(sources["RONIN"], "none");
        assert_eq!(fallback, vec!["XYZCOIN".to_string()]);
        let mut calls = seen.lock().unwrap().clone();
        calls.sort();
        assert_eq!(calls, vec!["RONIN-USD", "XYZCOIN-USD"]);
    }

    #[tokio::test]
    async fn paper_pricing_overlapping_refreshes_share_fallback_fetches() {
        // Two simultaneous refreshes over the same bulk-missing set
        // must not double the upstream ticker calls: the shared price
        // gate single-flights each product across requests (Python's
        // `api_cache.get_or_fetch` collapses the same overlap).
        use std::collections::HashMap;
        use std::sync::{Arc, Mutex};

        let _guard = crate::account_client::PRICE_GATE_TEST_LOCK.lock().await;

        #[derive(Clone, Default)]
        struct Counting {
            calls: Arc<Mutex<Vec<String>>>,
        }
        impl crate::exchange::Transport for Counting {
            async fn send(
                &self,
                _method: &str,
                url: &str,
                _headers: &HashMap<String, String>,
                _body: Option<&str>,
            ) -> Result<(u16, Value), crate::exchange::ExchangeError> {
                self.calls.lock().unwrap().push(url.to_string());
                tokio::time::sleep(std::time::Duration::from_millis(50)).await;
                Ok((200, json!({"best_bid": "2", "best_ask": "4"})))
            }
        }

        let counting = Counting::default();
        let altcoins: Vec<String> = (0..6).map(|i| format!("QF{i}")).collect();
        let run = |counting: Counting| {
            let altcoins = altcoins.clone();
            async move {
                price_altcoins_usd(
                    &altcoins,
                    100000.0,
                    || async move { Ok(Vec::new()) },
                    move |pid: String| {
                        let t = counting.clone();
                        async move {
                            crate::account_client::public_mid_price_via(|| Ok(t), &pid).await
                        }
                    },
                )
                .await
            }
        };
        let (a, b) = tokio::join!(run(counting.clone()), run(counting.clone()));
        for (prices, sources, fallback) in [&a, &b] {
            assert_eq!(prices.len(), 6);
            assert_eq!(fallback.len(), 6);
            for c in &altcoins {
                assert_eq!(sources[c.as_str()], "exchange");
            }
        }
        assert_eq!(
            counting.calls.lock().unwrap().len(),
            6,
            "two overlapping refreshes must share one fetch per product"
        );
    }

    #[test]
    fn bulk_filter_drops_missing_zero_garbage() {
        // Mirror of `bulk_prices_for_products` filtering: 300 wanted
        // products, only the valid positive ones survive.
        let mut catalog = vec![
            json!({"product_id": "KEEP-USD", "price": 12.5}),
            json!({"product_id": "ZERO-USD", "price": 0}),
            json!({"product_id": "ZERO2-USD", "price": "0"}),
            json!({"product_id": "EMPTY-USD", "price": ""}),
            json!({"product_id": "GARBAGE-USD", "price": "abc"}),
            json!({"product_id": "NULL-USD", "price": null}),
            json!({"product_id": "MISSING-USD"}),
            json!({"product_id": "NEG-USD", "price": -3.0}),
            json!({"product_id": "UNWANTED-USD", "price": 1.0}),
            json!({"product_id": "INT-USD", "price": 7}),
        ];
        for i in 0..290 {
            catalog.push(json!({"product_id": format!("C{i:03}-USD"), "price": 1.0}));
        }
        let wanted: std::collections::HashSet<String> = catalog
            .iter()
            .filter_map(|p| p.get("product_id").and_then(Value::as_str))
            .filter(|pid| *pid != "UNWANTED-USD")
            .map(str::to_string)
            .collect();
        let out = filter_catalog_prices(&catalog, &wanted);
        assert_eq!(out.len(), 292);
        assert_eq!(out["KEEP-USD"], 12.5);
        assert_eq!(out["INT-USD"], 7.0);
        assert!(!out.contains_key("ZERO-USD"));
        assert!(!out.contains_key("UNWANTED-USD"));
    }

    #[tokio::test]
    async fn paper_pricing_issues_exactly_one_upstream_call() {
        // 300 altcoins (290 USD-priced, 10 BTC-only, 1 unpriced): the whole
        // pricing runs on ONE catalog fetch, with the USD-then-BTC fallback.
        use std::sync::atomic::{AtomicUsize, Ordering};
        let mut catalog = Vec::new();
        for i in 0..290 {
            catalog.push(json!({"product_id": format!("C{i:03}-USD"), "price": 2.0}));
        }
        for i in 0..10 {
            catalog.push(json!({"product_id": format!("B{i:02}-BTC"), "price": 0.001}));
        }
        catalog.push(json!({"product_id": "UNWANTED-USD", "price": 9.0}));
        let calls = AtomicUsize::new(0);
        let mut altcoins: Vec<String> = (0..290).map(|i| format!("C{i:03}")).collect();
        altcoins.extend((0..10).map(|i| format!("B{i:02}")));
        altcoins.push("MYST".to_string());
        let (map, sources, fallback) = price_altcoins_usd(
            &altcoins,
            100000.0,
            || {
                calls.fetch_add(1, Ordering::SeqCst);
                let catalog = catalog.clone();
                async move { Ok(catalog) }
            },
            |_pid: String| async move { Err(ApiError::internal("no price")) },
        )
        .await;
        assert_eq!(calls.load(Ordering::SeqCst), 1);
        assert_eq!(map.len(), 300);
        // The one bulk-missing coin fell through to the exchange feed,
        // failed there too, and is labeled "none" (never fallback-priced).
        assert_eq!(sources["MYST"], "none");
        assert!(fallback.is_empty());
        assert_eq!(map["C000"], 2.0);
        assert_eq!(map["B00"], 100.0);
        assert!(!map.contains_key("MYST"));
        assert!(!map.values().any(|&v| v <= 0.0));
    }
}

// ---------------------------------------------------------------------------
// T2: GET /api/account/portfolio (user-level aggregate across the caller's
// owned live CEX accounts). Port of `get_account_portfolio_data`.
// ---------------------------------------------------------------------------

/// User-level in-memory cache: user id -> (stored_at, response). Mirrors
/// Python's 60-second `api_cache` entry (`portfolio_user_{id}`).
static USER_MEM_CACHE: LazyLock<Mutex<HashMap<i32, (Instant, Value)>>> =
    LazyLock::new(|| Mutex::new(HashMap::new()));
const USER_MEM_CACHE_TTL: Duration = Duration::from_secs(60);

fn user_mem_get(user_id: i32) -> Option<Value> {
    let guard = USER_MEM_CACHE.lock().ok()?;
    let (at, body) = guard.get(&user_id)?;
    if at.elapsed() <= USER_MEM_CACHE_TTL {
        Some(body.clone())
    } else {
        None
    }
}

fn user_mem_put(user_id: i32, body: &Value) {
    if let Ok(mut guard) = USER_MEM_CACHE.lock() {
        guard.insert(user_id, (Instant::now(), body.clone()));
    }
}

fn user_disk_get(user_id: i32) -> Option<Value> {
    disk_get_key(&format!("user_{user_id}"))
}

fn user_disk_put(user_id: i32, body: &Value) {
    disk_put_key(&format!("user_{user_id}"), body);
}

/// `float(x or 0.0)`: missing/null is 0.0, numbers pass through; garbage
/// strings (which Python would raise on) read as 0.0 — unreachable, since
/// merge inputs are built by `live_cex_portfolio`, never hand-written.
fn num_or_zero(v: Option<&Value>) -> f64 {
    v.and_then(py_float).unwrap_or(0.0)
}

/// `_merge_account_portfolios`: merge per-account portfolio dicts into one
/// user-level view. Holdings are summed by asset (first-seen order kept,
/// then a stable desc sort by `usd_value`, exactly like Python); totals
/// and PnL buckets are summed; `btc_usd_price` is the last truthy part's;
/// `current_price_usd` is overwritten by later truthy parts. The legacy
/// `"total"` alias for `total_balance` is honored, like Python.
fn merge_account_portfolios(parts: &[Value]) -> Value {
    let mut order: Vec<String> = Vec::new();
    let mut rows: HashMap<String, Holding> = HashMap::new();
    let mut total_usd = 0.0;
    let mut total_btc = 0.0;
    let mut btc_usd_price = 0.0;
    let mut pnl_today = [0.0; 3];
    let mut pnl_all = [0.0; 3];
    let mut account_ids: Vec<i64> = Vec::new();
    for part in parts {
        if let Some(aid) = part.get("account_id").and_then(Value::as_i64) {
            account_ids.push(aid);
        }
        total_usd += num_or_zero(part.get("total_usd_value"));
        total_btc += num_or_zero(part.get("total_btc_value"));
        let part_btc = num_or_zero(part.get("btc_usd_price"));
        if part_btc != 0.0 {
            btc_usd_price = part_btc;
        }
        for (side, dest) in [("today", &mut pnl_today), ("all_time", &mut pnl_all)] {
            let src = part.get("pnl").and_then(|p| p.get(side));
            for (i, k) in ["usd", "btc", "usdc"].iter().enumerate() {
                dest[i] += num_or_zero(src.and_then(|s| s.get(*k)));
            }
        }
        if let Some(holdings) = part.get("holdings").and_then(Value::as_array) {
            for h in holdings {
                let asset = h
                    .get("asset")
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .to_string();
                if asset.is_empty() {
                    continue;
                }
                let idx = match order.iter().position(|a| *a == asset) {
                    Some(i) => i,
                    None => {
                        order.push(asset.clone());
                        rows.insert(
                            asset.clone(),
                            Holding {
                                asset,
                                ..Default::default()
                            },
                        );
                        order.len() - 1
                    }
                };
                let row = rows.get_mut(&order[idx]).expect("just inserted");
                for key in [
                    "total_balance",
                    "available",
                    "in_positions",
                    "hold",
                    "usd_value",
                    "btc_value",
                    "unrealized_pnl_usd",
                ] {
                    let mut src = h.get(key);
                    // Accept the legacy "total" alias from partial fixtures.
                    if src.is_none() && key == "total_balance" {
                        src = h.get("total");
                    }
                    let add = num_or_zero(src);
                    match key {
                        "total_balance" => row.total_balance += add,
                        "available" => row.available += add,
                        "in_positions" => row.in_positions += add,
                        "hold" => row.hold += add,
                        "usd_value" => row.usd_value += add,
                        "btc_value" => row.btc_value += add,
                        _ => row.unrealized_pnl_usd += add,
                    }
                }
                let price = num_or_zero(h.get("current_price_usd"));
                if price != 0.0 {
                    row.current_price_usd = price;
                }
            }
        }
    }
    let mut holdings: Vec<Holding> = order
        .iter()
        .map(|a| rows.remove(a).expect("tracked in order"))
        .collect();
    apply_percentages(&mut holdings, total_usd);
    holdings.sort_by(|a, b| {
        b.usd_value
            .partial_cmp(&a.usd_value)
            .unwrap_or(std::cmp::Ordering::Equal)
    });
    let holdings: Vec<Value> = holdings.iter().map(holding_json).collect();
    let mk = |b: [f64; 3]| json!({"usd": b[0], "btc": b[1], "usdc": b[2]});
    json!({
        "total_usd_value": total_usd,
        "total_btc_value": total_btc,
        "btc_usd_price": btc_usd_price,
        "holdings": holdings,
        "holdings_count": holdings.len(),
        "pnl": {"today": mk(pnl_today), "all_time": mk(pnl_all)},
        "scope": "owned_accounts",
        "account_ids": account_ids,
        "is_paper_trading": false,
    })
}

/// GET /api/account/portfolio — port of
/// `account_router.get_portfolio` / `get_account_portfolio_data`: merge the
/// caller's OWNED live CEX accounts only (never membership-shared), paper
/// fallback when no live CEX is held, empty scope when nothing is held.
async fn get_user_portfolio(
    State(state): State<AppState>,
    user: CurrentUser,
    RawQuery(query): RawQuery,
) -> ApiResult<Json<Value>> {
    let p = Params::new(query.as_deref());
    let force_fresh = match p.query_map().get("force_fresh") {
        None => false,
        Some(raw) => crate::jbody::parse_lax_bool(&Value::String(raw.clone()))
            .map_err(|_| quality_422_bool("force_fresh", raw))?,
    };
    p.finish()?;
    let user_id = user.user.id;

    if !force_fresh {
        if let Some(cached) = user_mem_get(user_id) {
            return Ok(Json(cached));
        }
        if let Some(cached) = user_disk_get(user_id) {
            user_mem_put(user_id, &cached);
            return Ok(Json(cached));
        }
    }

    // Owned accounts only — never membership-shared (personal wealth).
    let owned = crate::access::owned_account_ids(&state.db, user_id).await?;
    let accounts: Vec<AccountRow> = sqlx::query_as(
        "SELECT a.id, a.name, a.type, a.is_paper_trading, a.exchange, a.api_key_name, a.api_private_key, a.paper_balances \
         FROM trading.accounts a WHERE a.id = ANY($1) AND a.is_active",
    )
    .bind(&owned)
    .fetch_all(&state.db)
    .await?;
    let mut live: Vec<&AccountRow> = Vec::new();
    let mut paper: Vec<&AccountRow> = Vec::new();
    for acc in &accounts {
        if acc.is_paper_trading.unwrap_or(false) {
            paper.push(acc);
        } else if acc.account_type == "cex" {
            live.push(acc);
        }
    }

    if live.is_empty() {
        // No owned live CEX: first owned paper account wins (same list
        // order Python iterates); without one, `get_user_paper_account`
        // would find nothing either (same owned-active-paper predicate),
        // so the empty scope below is exactly its `None` path.
        if let Some(acct) = paper.first() {
            let mut body = paper_portfolio(acct).await?;
            if let Some(obj) = body.as_object_mut() {
                obj.insert("scope".to_string(), Value::String("paper_only".to_string()));
                obj.insert("account_ids".to_string(), json!([acct.id]));
            }
            user_mem_put(user_id, &body);
            user_disk_put(user_id, &body);
            return Ok(Json(body));
        }
        return Ok(Json(json!({
            "holdings": [],
            "holdings_count": 0,
            "total_usd_value": 0,
            "total_btc_value": 0,
            "btc_usd_price": 0,
            "is_paper_trading": true,
            "scope": "empty",
            "account_ids": [],
        })));
    }

    // One account: build directly (no concurrency hazard); several: build
    // each in turn, skipping failures exactly like Python's gather with
    // `return_exceptions=True`. Per-account caches are shared with the
    // per-account route on both backends.
    let mut parts: Vec<Value> = Vec::new();
    for acc in &live {
        let cached = if force_fresh {
            None
        } else {
            mem_get(acc.id).or_else(|| {
                let hit = disk_get(acc.id);
                if let Some(ref body) = hit {
                    mem_put(acc.id, body);
                }
                hit
            })
        };
        let part = match cached {
            Some(body) => Ok(body),
            None => live_cex_portfolio(&state, acc, acc.id, true).await,
        };
        match part {
            Ok(body) => parts.push(body),
            Err(e) => tracing::warn!(
                "user portfolio: skip account {} ({}): {}",
                acc.id,
                acc.name,
                e.detail
            ),
        }
    }
    if parts.is_empty() {
        return Err(ApiError::service_unavailable(
            "No Coinbase portfolio data available for owned accounts.",
        ));
    }

    let mut result = merge_account_portfolios(&parts);
    // Balance breakdown over owned open positions and bots (reserved sums
    // are `or 0.0`, like Python — a NULL reserve contributes nothing).
    let pos_rows: Vec<PositionRow> = sqlx::query_as(
        "SELECT direction, product_id, total_base_acquired, total_quote_spent, \
         short_total_sold_base, short_total_sold_quote, entry_fees_quote \
         FROM trading.positions WHERE status = 'open' AND account_id = ANY($1)",
    )
    .bind(&owned)
    .fetch_all(&state.db)
    .await?;
    let positions: Vec<PositionView> = pos_rows.iter().map(to_position_view).collect();
    let bot_rows: Vec<BotRow> = sqlx::query_as(
        "SELECT reserved_btc_balance, reserved_usd_balance FROM trading.bots WHERE account_id = ANY($1)",
    )
    .bind(&owned)
    .fetch_all(&state.db)
    .await?;
    let mut reserved_btc = 0.0;
    let mut reserved_usd = 0.0;
    for b in &bot_rows {
        reserved_btc += b.reserved_btc_balance.unwrap_or(0.0);
        reserved_usd += b.reserved_usd_balance.unwrap_or(0.0);
    }
    let holdings = result
        .get("holdings")
        .and_then(Value::as_array)
        .cloned()
        .unwrap_or_default();
    let mut actual_btc = 0.0;
    let mut actual_usd = 0.0;
    let mut actual_usdc = 0.0;
    let mut prices: HashMap<String, f64> = HashMap::new();
    for h in &holdings {
        let asset = h.get("asset").and_then(Value::as_str).unwrap_or("");
        if asset.is_empty() {
            continue;
        }
        let balance = num_or_zero(h.get("total_balance"));
        match asset {
            "BTC" => actual_btc += balance,
            "USD" => actual_usd += balance,
            "USDC" => actual_usdc += balance,
            _ => {}
        }
        prices.insert(asset.to_string(), num_or_zero(h.get("current_price_usd")));
    }
    let btc_usd_price = num_or_zero(result.get("btc_usd_price"));
    result["balance_breakdown"] = compute_balance_breakdown(
        &positions,
        actual_btc,
        actual_usd,
        actual_usdc,
        reserved_btc,
        reserved_usd,
        &prices,
        btc_usd_price,
    )?;

    user_mem_put(user_id, &result);
    user_disk_put(user_id, &result);
    Ok(Json(result))
}

#[cfg(test)]
mod merge_tests {
    use super::*;
    #[test]
    fn merge_matches_recorded_python_output() {
        // Two per-account parts; expected output transcribed from real
        // Python `_merge_account_portfolios` output (see probe transcript).
        let p1: Value = serde_json::from_str(
            r#"{"account_id": 1, "total_usd_value": 230500.0, "total_btc_value": 2.3005,
            "btc_usd_price": 100000.0,
            "holdings": [
                {"asset": "BTC", "total_balance": 2.0, "available": 2.0, "in_positions": 0.0,
                 "hold": 0.0, "current_price_usd": 100000.0, "usd_value": 200000.0,
                 "btc_value": 2.0, "unrealized_pnl_usd": -5600.0},
                {"asset": "ETH", "total_balance": 10.0, "available": 6.0, "in_positions": 4.0,
                 "hold": 4.0, "current_price_usd": 3000.0, "usd_value": 30000.0,
                 "btc_value": 0.3, "unrealized_pnl_usd": -72.0}],
            "pnl": {"today": {"usd": 5.0, "btc": 0.0, "usdc": 0.0},
                    "all_time": {"usd": 95.0, "btc": 0.0, "usdc": 0.0}}}"#,
        )
        .unwrap();
        let p2: Value = serde_json::from_str(
            r#"{"account_id": 2, "total_usd_value": 50000.0, "total_btc_value": 0.5,
            "btc_usd_price": 100000.0,
            "holdings": [
                {"asset": "ETH", "total_balance": 5.0, "available": 5.0, "in_positions": 0.0,
                 "hold": 0.0, "current_price_usd": 3000.0, "usd_value": 15000.0,
                 "btc_value": 0.15, "unrealized_pnl_usd": 0.0},
                {"asset": "SOL", "total_balance": 100.0, "available": 100.0, "in_positions": 0.0,
                 "hold": 0.0, "current_price_usd": 350.0, "usd_value": 35000.0,
                 "btc_value": 0.35, "unrealized_pnl_usd": 100.0}],
            "pnl": {"today": {"usd": 1.0, "btc": 2.0, "usdc": 3.0},
                    "all_time": {"usd": 10.0, "btc": 20.0, "usdc": 30.0}}}"#,
        )
        .unwrap();
        let body = merge_account_portfolios(&[p1, p2]);
        assert_eq!(body["total_usd_value"], 280500.0);
        assert_eq!(body["total_btc_value"], 2.8005);
        assert_eq!(body["btc_usd_price"], 100000.0);
        assert_eq!(body["holdings_count"], 3);
        assert_eq!(body["scope"], "owned_accounts");
        assert_eq!(body["account_ids"], json!([1, 2]));
        assert_eq!(body["is_paper_trading"], false);
        // Sorted desc by usd_value; per-asset sums; float dust preserved.
        let btc = &body["holdings"][0];
        assert_eq!(btc["asset"], "BTC");
        assert_eq!(btc["usd_value"], 200000.0);
        assert_eq!(btc["unrealized_pnl_usd"], -5600.0);
        assert_eq!(btc["unrealized_pnl_percentage"], -2.7237354085603114);
        assert_eq!(btc["percentage"], 71.301247771836);
        let eth = &body["holdings"][1];
        assert_eq!(eth["asset"], "ETH");
        assert_eq!(eth["total_balance"], 15.0);
        assert_eq!(eth["available"], 11.0);
        assert_eq!(eth["in_positions"], 4.0);
        assert_eq!(eth["usd_value"], 45000.0);
        assert_eq!(eth["btc_value"], 0.44999999999999996);
        assert_eq!(eth["unrealized_pnl_usd"], -72.0);
        assert_eq!(eth["unrealized_pnl_percentage"], -0.1597444089456869);
        assert_eq!(eth["percentage"], 16.0427807486631);
        let sol = &body["holdings"][2];
        assert_eq!(sol["asset"], "SOL");
        assert_eq!(sol["unrealized_pnl_percentage"], 0.28653295128939826);
        assert_eq!(
            body["pnl"]["today"],
            json!({"usd": 6.0, "btc": 2.0, "usdc": 3.0})
        );
        assert_eq!(
            body["pnl"]["all_time"],
            json!({"usd": 105.0, "btc": 20.0, "usdc": 30.0})
        );
    }
}
