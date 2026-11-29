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

use std::collections::HashMap;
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
    Router::new().route(
        "/api/accounts/{account_id}/portfolio",
        get(get_account_portfolio),
    )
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

fn cache_file(account_id: i32) -> std::path::PathBuf {
    cache_dir().join(format!("acct_{account_id}.json"))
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
    let raw = std::fs::read_to_string(cache_file(account_id)).ok()?;
    let mut data: Value = serde_json::from_str(&raw).ok()?;
    let saved_at = data.get("_saved_at")?.as_str()?;
    let saved = parse_saved_at(saved_at)?;
    if (Utc::now() - saved).num_seconds() > DISK_CACHE_MAX_AGE_SECS {
        return None;
    }
    data.as_object_mut()?.remove("_saved_at");
    Some(data)
}

fn disk_put(account_id: i32, body: &Value) {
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
        cache_file(account_id),
        serde_json::to_string(&stamped).unwrap_or_default(),
    );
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

/// Live Coinbase CEX path: mirror of `get_cex_portfolio`. Paper and
/// unsupported kinds never reach here (paper returns earlier, everything
/// else delegates to Python).
fn client_err(e: crate::exchange::ExchangeError) -> ApiError {
    match e {
        crate::exchange::ExchangeError::Unavailable(m) => ApiError::service_unavailable(m),
        e => ApiError::internal(e),
    }
}

/// Pure assembly of the paper response from pre-fetched prices: the unit-test
/// target. Balances arrive in file order; holdings keep it (plus a stable
/// usd-value sort), so equal values tie-break deterministically like Python.
fn assemble_paper_holdings(
    balances: &[(String, f64)],
    btc_usd_price: f64,
    usd_prices: &HashMap<String, f64>,
    btc_prices: &HashMap<String, f64>,
) -> Value {
    let mut altcoins: Vec<String> = Vec::new();
    for (currency, amount) in balances {
        if *amount < PAPER_DUST {
            continue;
        }
        if currency == "USD" || currency == "USDC" || currency == "USDT" || currency == "BTC" {
            continue;
        }
        altcoins.push(currency.clone());
    }
    let mut holdings: Vec<Value> = Vec::new();
    let mut total_usd = 0.0;
    let mut total_btc = 0.0;
    for (currency, amount) in balances {
        if *amount < PAPER_DUST {
            continue;
        }
        let (current_price_usd, usd_value) = if currency == "BTC" {
            (btc_usd_price, amount * btc_usd_price)
        } else if currency == "USD" || currency == "USDC" || currency == "USDT" {
            (1.0, *amount)
        } else if let Some(p) = usd_prices.get(&format!("{currency}-USD")) {
            (*p, amount * p)
        } else if let Some(p) = btc_prices.get(&format!("{currency}-BTC")) {
            if btc_usd_price > 0.0 {
                (p * btc_usd_price, amount * p * btc_usd_price)
            } else {
                continue;
            }
        } else {
            continue;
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
        }));
    }
    // Percentages need the final total: second pass, like Python's
    // `for holding ... percentage = usd_value / total_usd_value * 100`.
    let mut order: Vec<usize> = (0..holdings.len()).collect();
    order.sort_by(|&a, &b| {
        holdings[b]["usd_value"]
            .as_f64()
            .unwrap_or(0.0)
            .partial_cmp(&holdings[a]["usd_value"].as_f64().unwrap_or(0.0))
            .unwrap_or(std::cmp::Ordering::Equal)
    });
    let holdings: Vec<Value> = order
        .into_iter()
        .map(|i| {
            let mut h = holdings[i].clone();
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
        "is_paper_trading": true,
    })
}

/// Paper account path: stored balances priced with public market data
/// (bulk USD pairs, then BTC-pair fallback for whatever is missing).
async fn paper_portfolio(account: &AccountRow) -> ApiResult<Value> {
    let balances = paper_balances(account.paper_balances.as_deref())?;
    let btc_usd_price = account_client::public_mid_price("BTC-USD").await?;
    let mut usd_prices: HashMap<String, f64> = HashMap::new();
    let mut btc_prices: HashMap<String, f64> = HashMap::new();
    let mut altcoins: Vec<String> = Vec::new();
    for (currency, amount) in &balances {
        if *amount < PAPER_DUST {
            continue;
        }
        if currency == "USD" || currency == "USDC" || currency == "USDT" || currency == "BTC" {
            continue;
        }
        altcoins.push(currency.clone());
    }
    for c in &altcoins {
        let product = format!("{c}-USD");
        match account_client::public_mid_price(&product).await {
            Ok(p) if p != 0.0 => {
                usd_prices.insert(product, p);
            }
            _ => {}
        }
    }
    if btc_usd_price > 0.0 {
        for c in &altcoins {
            if usd_prices.contains_key(&format!("{c}-USD")) {
                continue;
            }
            let product = format!("{c}-BTC");
            match account_client::public_mid_price(&product).await {
                Ok(p) if p != 0.0 => {
                    btc_prices.insert(product, p);
                }
                _ => {}
            }
        }
    }
    Ok(assemble_paper_holdings(
        &balances,
        btc_usd_price,
        &usd_prices,
        &btc_prices,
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
    fn paper_holdings_tie_break_follows_file_order() {
        // Equal usd_value ties keep paper_balances file order (Python's
        // stable sort over dict insertion order), never HashMap order:
        // BETA sorts before ALPHA here only if file order wins.
        let balances = vec![
            ("BETA".to_string(), 1.0),
            ("WHALE".to_string(), 2.0),
            ("ALPHA".to_string(), 1.0),
        ];
        let mut usd_prices = HashMap::new();
        usd_prices.insert("BETA-USD".to_string(), 100.0);
        usd_prices.insert("WHALE-USD".to_string(), 100.0);
        usd_prices.insert("ALPHA-USD".to_string(), 100.0);
        let body = assemble_paper_holdings(&balances, 50000.0, &usd_prices, &HashMap::new());
        let assets: Vec<&str> = body["holdings"]
            .as_array()
            .unwrap()
            .iter()
            .map(|h| h["asset"].as_str().unwrap())
            .collect();
        assert_eq!(assets, vec!["WHALE", "BETA", "ALPHA"]);
    }
}
