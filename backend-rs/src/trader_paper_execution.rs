//! Transactional paper execution for the Rust trader (T-rust-paper-exec).
//!
//! Scope: one allowlisted paper account, one long-only spot pair, base buy
//! onto an open position and take-profit sell that closes the whole position.
//! Fill price is supplied by the caller (mid or VWAP is decided upstream).
//! No live signed order transport lives here.
//!
//! Mirrors `backend/app/exchange_clients/paper_trading_client.py` (balances
//! are a JSON object on `trading.accounts.paper_balances`) and the replay key
//! of `backend/app/trading_engine/buy_executor.py` (`paper-{client_order_id}`
//! stored on `trading.trades.order_id`). Every write happens in one
//! transaction that holds the account row lock, so concurrent duplicates
//! serialise and the second one replays the first.
//!
//! Financial authorities (one source of truth, no local re-derivation):
//! the step's fee-net profit comes from
//! `backend/app/services/pnl_service.py::calculate_realized_spot_profit`, and
//! the lifetime totals stored on the position come from
//! `engine::position_state::accumulate_close_totals`, the golden-pinned port of
//! `backend/app/trading_engine/sell_bookkeeping.py::_accumulate_close_totals`.
//! Python stores the lifetime-helper percentage, not the step percentage, so
//! this module stores exactly what the helper returns.
//!
//! Preconditions the caller must uphold (documented, not enforced here):
//! the pool was built with `db::connect_options`, and the account is on the
//! paper allowlist for the trader that calls this module.
//!
//! Known pre-canary requirement, blocking: `trading.trades.order_id` has no
//! index (it is not unique in the Python schema), so the replay lookup's `LIMIT
//! 1` bounds only the number of rows returned, not the work done — it is an
//! O(T) scan of `trading.trades`. Measured on a 101k-row scratch schema copy,
//! the planner full-scans `trades` (cost 2918); an index on `(order_id)` turns
//! it into an index scan (cost 8.44). Before this module carries a canary the
//! schema needs that index, owned by whichever backend owns migrations (the
//! Python replay lookup in `buy_executor._find_existing_stable_buy_trade` is
//! the same unindexed join). This file must not invent one.

use std::collections::BTreeMap;

use chrono::NaiveDateTime;
use sqlx::PgPool;

use crate::engine::position_state::accumulate_close_totals;
use crate::engine::strategy::types::Position;

/// Row shapes read by the locked queries (kept as aliases for readability).
type AccountRow = (Option<bool>, Option<String>);
type TradeRow = (i32, i32, String, String, f64, f64, f64);
type PositionRow = (
    String,
    String,
    String,
    String,
    f64,
    f64,
    f64,
    f64,
    f64,
    f64,
    Option<f64>,
);

/// Maximum length of a client order id (matches `validate_client_order_id`).
pub const CLIENT_ORDER_ID_MAX_LEN: usize = 128;

#[derive(Debug, Clone, PartialEq)]
pub struct PaperBuyRequest {
    pub account_id: i32,
    pub position_id: i32,
    pub product_id: String,
    pub client_order_id: String,
    pub base_size: f64,
    pub fill_price: f64,
    pub executed_at: NaiveDateTime,
    pub trade_type: String,
}

#[derive(Debug, Clone, PartialEq)]
pub struct PaperTakeProfitSellRequest {
    pub account_id: i32,
    pub position_id: i32,
    pub product_id: String,
    pub client_order_id: String,
    pub fill_price: f64,
    pub executed_at: NaiveDateTime,
    pub trade_type: String,
}

#[derive(Debug, Clone, PartialEq)]
pub struct PaperFill {
    pub trade_id: i32,
    pub side: String,
    pub base_amount: f64,
    pub quote_amount: f64,
    pub price: f64,
    /// True when the client order id had already been booked and the stored
    /// trade was returned without touching balances or the position.
    pub replayed: bool,
}

#[derive(Debug)]
pub enum PaperExecError {
    InvalidRequest(String),
    AccountNotFound(i32),
    NotPaperAccount(i32),
    PositionNotFound {
        account_id: i32,
        position_id: i32,
    },
    PositionNotOpen {
        position_id: i32,
        status: String,
    },
    ProductMismatch {
        position_id: i32,
        expected: String,
        got: String,
    },
    InsufficientBalance {
        currency: String,
        available: f64,
        required: f64,
    },
    NonFiniteBalance {
        currency: String,
    },
    ReplayConflict {
        client_order_id: String,
    },
    CorruptBalances(String),
    Database(sqlx::Error),
}

impl std::fmt::Display for PaperExecError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            PaperExecError::InvalidRequest(reason) => write!(f, "invalid paper request: {reason}"),
            PaperExecError::AccountNotFound(account_id) => {
                write!(f, "account {account_id} not found")
            }
            PaperExecError::NotPaperAccount(account_id) => {
                write!(f, "account {account_id} is not a paper account")
            }
            PaperExecError::PositionNotFound {
                account_id,
                position_id,
            } => {
                write!(
                    f,
                    "position {position_id} not found for account {account_id}"
                )
            }
            PaperExecError::PositionNotOpen {
                position_id,
                status,
            } => {
                write!(f, "position {position_id} is {status}, not open")
            }
            PaperExecError::ProductMismatch {
                position_id,
                expected,
                got,
            } => {
                write!(f, "position {position_id} trades {expected}, not {got}")
            }
            PaperExecError::InsufficientBalance {
                currency,
                available,
                required,
            } => {
                write!(
                    f,
                    "insufficient {currency}: available {available}, required {required}"
                )
            }
            PaperExecError::NonFiniteBalance { currency } => {
                write!(f, "{currency} balance would overflow or become non-finite")
            }
            PaperExecError::ReplayConflict { client_order_id } => {
                write!(
                    f,
                    "client_order_id {client_order_id} was already booked with a different payload"
                )
            }
            PaperExecError::CorruptBalances(raw) => {
                write!(f, "paper_balances is not a JSON object: {raw}")
            }
            PaperExecError::Database(error) => write!(f, "database error: {error}"),
        }
    }
}

impl std::error::Error for PaperExecError {}

impl From<sqlx::Error> for PaperExecError {
    fn from(error: sqlx::Error) -> Self {
        PaperExecError::Database(error)
    }
}

/// Split `BASE-QUOTE` into `(base, quote)`; rejects anything else.
pub fn split_product(product_id: &str) -> Result<(String, String), PaperExecError> {
    let mut parts = product_id.split('-');
    match (parts.next(), parts.next(), parts.next()) {
        (Some(base), Some(quote), None) if !base.is_empty() && !quote.is_empty() => {
            Ok((base.to_string(), quote.to_string()))
        }
        _ => Err(PaperExecError::InvalidRequest(format!(
            "invalid product_id {product_id:?}"
        ))),
    }
}

/// Validate a client order id: 1..=128 chars of ASCII alphanumerics, `-` or `_`.
pub fn validate_client_order_id(client_order_id: &str) -> Result<(), PaperExecError> {
    let valid_len = (1..=CLIENT_ORDER_ID_MAX_LEN).contains(&client_order_id.len());
    let valid_chars = client_order_id
        .chars()
        .all(|c| c.is_ascii_alphanumeric() || c == '-' || c == '_');
    if valid_len && valid_chars {
        Ok(())
    } else {
        Err(PaperExecError::InvalidRequest(
            "client_order_id must be 1-128 bounded ASCII identifier characters".into(),
        ))
    }
}

/// Parse `trading.accounts.paper_balances` (a JSON object of currency -> amount).
pub fn parse_paper_balances(raw: &str) -> Result<BTreeMap<String, f64>, PaperExecError> {
    let corrupt = || PaperExecError::CorruptBalances(raw.to_string());
    let value: serde_json::Value = serde_json::from_str(raw).map_err(|_| corrupt())?;
    let object = value.as_object().ok_or_else(corrupt)?;
    object
        .iter()
        .map(|(currency, amount)| {
            let amount = amount.as_f64().ok_or_else(corrupt)?;
            Ok((currency.clone(), amount))
        })
        .collect()
}

/// Serialise balances for the account row. Refuses non-finite amounts first,
/// because serde_json would otherwise write them as `null` and corrupt the row.
pub fn render_paper_balances(balances: &BTreeMap<String, f64>) -> Result<String, PaperExecError> {
    if let Some((currency, _)) = balances.iter().find(|(_, amount)| !amount.is_finite()) {
        return Err(PaperExecError::NonFiniteBalance {
            currency: currency.clone(),
        });
    }
    serde_json::to_string(balances)
        .map_err(|error| PaperExecError::CorruptBalances(error.to_string()))
}

/// A derived value must be finite (no overflow to infinity, no NaN).
fn validate_finite(name: &str, value: f64) -> Result<(), PaperExecError> {
    if value.is_finite() {
        Ok(())
    } else {
        Err(PaperExecError::InvalidRequest(format!(
            "{name} must be finite, got {value}"
        )))
    }
}

/// A derived amount must be finite and strictly positive, or the write is refused.
fn validate_positive(name: &str, value: f64) -> Result<(), PaperExecError> {
    if value.is_finite() && value > 0.0 {
        Ok(())
    } else {
        Err(PaperExecError::InvalidRequest(format!(
            "{name} must be a positive finite number, got {value}"
        )))
    }
}

fn replay_key(client_order_id: &str) -> String {
    format!("paper-{client_order_id}")
}

fn close_enough(a: f64, b: f64) -> bool {
    (a - b).abs() <= 1e-12 * a.abs().max(b.abs()).max(1.0)
}

struct LockedAccount {
    balances: BTreeMap<String, f64>,
}

/// Lock the account row and require it to be a paper account.
async fn lock_paper_account(
    tx: &mut sqlx::Transaction<'_, sqlx::Postgres>,
    account_id: i32,
) -> Result<LockedAccount, PaperExecError> {
    let row: Option<AccountRow> = sqlx::query_as(
        "SELECT is_paper_trading, paper_balances FROM trading.accounts WHERE id = $1 FOR UPDATE",
    )
    .bind(account_id)
    .fetch_optional(&mut **tx)
    .await?;
    let (is_paper, raw) = row.ok_or(PaperExecError::AccountNotFound(account_id))?;
    if is_paper != Some(true) {
        return Err(PaperExecError::NotPaperAccount(account_id));
    }
    let balances = match raw {
        Some(raw) => parse_paper_balances(&raw)?,
        None => BTreeMap::new(),
    };
    Ok(LockedAccount { balances })
}

/// What a replay must match: same position, product and side (and base, for buys).
struct ReplayKey<'a> {
    position_id: i32,
    product_id: &'a str,
    side: &'a str,
    base_amount: Option<f64>,
}

struct StoredTrade {
    trade_id: i32,
    position_id: i32,
    product_id: String,
    side: String,
    base_amount: f64,
    quote_amount: f64,
    price: f64,
}

/// Find a trade already booked under this account's replay key.
async fn find_replay(
    tx: &mut sqlx::Transaction<'_, sqlx::Postgres>,
    account_id: i32,
    client_order_id: &str,
) -> Result<Option<StoredTrade>, PaperExecError> {
    let row: Option<TradeRow> = sqlx::query_as(
        "SELECT t.id, t.position_id, p.product_id, t.side, COALESCE(t.base_amount, 0), \
         COALESCE(t.quote_amount, 0), COALESCE(t.price, 0) \
         FROM trading.trades t JOIN trading.positions p ON p.id = t.position_id \
         WHERE p.account_id = $1 AND t.order_id = $2 LIMIT 1",
    )
    .bind(account_id)
    .bind(replay_key(client_order_id))
    .fetch_optional(&mut **tx)
    .await?;
    Ok(row.map(
        |(trade_id, position_id, product_id, side, base_amount, quote_amount, price)| StoredTrade {
            trade_id,
            position_id,
            product_id,
            side,
            base_amount,
            quote_amount,
            price,
        },
    ))
}

/// Return the stored fill for a replay, or refuse when the payload differs.
fn replayed_fill(
    stored: StoredTrade,
    client_order_id: &str,
    key: &ReplayKey,
) -> Result<PaperFill, PaperExecError> {
    let same_payload = stored.position_id == key.position_id
        && stored.product_id == key.product_id
        && stored.side == key.side
        && key
            .base_amount
            .is_none_or(|base| close_enough(stored.base_amount, base));
    if !same_payload {
        return Err(PaperExecError::ReplayConflict {
            client_order_id: client_order_id.into(),
        });
    }
    Ok(PaperFill {
        trade_id: stored.trade_id,
        side: stored.side,
        base_amount: stored.base_amount,
        quote_amount: stored.quote_amount,
        price: stored.price,
        replayed: true,
    })
}

struct LockedPosition {
    status: String,
    product_id: String,
    direction: String,
    product_type: String,
    total_quote_spent: f64,
    total_base_acquired: f64,
    total_quote_received: f64,
    profit_quote: f64,
    entry_fees_quote: f64,
    exit_fees_quote: f64,
    /// Raw stored value: `None` (SQL NULL) and `Some(0.0)` are distinct because
    /// Python accumulates onto `profit_usd or 0` but skips the write entirely
    /// when the BTC/USD conversion is unavailable.
    profit_usd: Option<f64>,
}

/// Lock a position row scoped to the account; a foreign position is "not found".
async fn lock_position(
    tx: &mut sqlx::Transaction<'_, sqlx::Postgres>,
    account_id: i32,
    position_id: i32,
) -> Result<LockedPosition, PaperExecError> {
    let row: Option<PositionRow> = sqlx::query_as(
        "SELECT status, product_id, direction, COALESCE(product_type, 'spot'), COALESCE(total_quote_spent, 0), \
         COALESCE(total_base_acquired, 0), COALESCE(total_quote_received, 0), COALESCE(profit_quote, 0), \
         COALESCE(entry_fees_quote, 0), COALESCE(exit_fees_quote, 0), profit_usd \
         FROM trading.positions WHERE id = $1 AND account_id = $2 FOR UPDATE",
    )
    .bind(position_id)
    .bind(account_id)
    .fetch_optional(&mut **tx)
    .await?;
    let not_found = PaperExecError::PositionNotFound {
        account_id,
        position_id,
    };
    let (
        status,
        product_id,
        direction,
        product_type,
        total_quote_spent,
        total_base_acquired,
        total_quote_received,
        profit_quote,
        entry_fees_quote,
        exit_fees_quote,
        profit_usd,
    ) = row.ok_or(not_found)?;
    Ok(LockedPosition {
        status,
        product_id,
        direction,
        product_type,
        total_quote_spent,
        total_base_acquired,
        total_quote_received,
        profit_quote,
        entry_fees_quote,
        exit_fees_quote,
        profit_usd,
    })
}

/// Open, long, spot, same-product position or refuse. Only long spot is ported.
/// NULL `product_type` is read as spot, matching Python (`product_type or "spot"`).
fn require_open_long(
    position_id: i32,
    position: &LockedPosition,
    product_id: &str,
) -> Result<(), PaperExecError> {
    if position.status != "open" {
        return Err(PaperExecError::PositionNotOpen {
            position_id,
            status: position.status.clone(),
        });
    }
    if position.direction != "long" {
        return Err(PaperExecError::InvalidRequest(format!(
            "position {position_id} is {}, only long positions are ported",
            position.direction
        )));
    }
    if position.product_type != "spot" {
        return Err(PaperExecError::InvalidRequest(format!(
            "position {position_id} is {}, only spot positions are ported",
            position.product_type
        )));
    }
    if position.product_id != product_id {
        return Err(PaperExecError::ProductMismatch {
            position_id,
            expected: position.product_id.clone(),
            got: product_id.into(),
        });
    }
    Ok(())
}

/// Full-close precondition. The lifetime helper is used for the stored totals,
/// but only its no-prior-state case is ported: partial closes still need
/// Python's proportional cost-basis allocation and fee splitting, so a
/// position with prior receipts or fees is refused rather than guessed at.
fn require_plain_full_close(
    position_id: i32,
    position: &LockedPosition,
) -> Result<(), PaperExecError> {
    let plain = position.total_quote_received == 0.0
        && position.profit_quote == 0.0
        && position.entry_fees_quote == 0.0
        && position.exit_fees_quote == 0.0;
    if plain {
        Ok(())
    } else {
        Err(PaperExecError::InvalidRequest(format!(
            "position {position_id} has prior receipts or fees; lifetime close totals are not ported"
        )))
    }
}

fn require_funds(currency: &str, available: f64, required: f64) -> Result<(), PaperExecError> {
    if available < required {
        return Err(PaperExecError::InsufficientBalance {
            currency: currency.into(),
            available,
            required,
        });
    }
    Ok(())
}

struct NewTrade<'a> {
    position_id: i32,
    executed_at: NaiveDateTime,
    side: &'a str,
    quote_amount: f64,
    base_amount: f64,
    price: f64,
    trade_type: &'a str,
    client_order_id: &'a str,
}

async fn insert_trade(
    tx: &mut sqlx::Transaction<'_, sqlx::Postgres>,
    fill: &NewTrade<'_>,
) -> Result<i32, PaperExecError> {
    let (trade_id,): (i32,) = sqlx::query_as(
        "INSERT INTO trading.trades \
         (position_id, \"timestamp\", side, quote_amount, base_amount, price, trade_type, order_id) \
         VALUES ($1, $2, $3, $4, $5, $6, $7, $8) RETURNING id",
    )
    .bind(fill.position_id)
    .bind(fill.executed_at)
    .bind(fill.side)
    .bind(fill.quote_amount)
    .bind(fill.base_amount)
    .bind(fill.price)
    .bind(fill.trade_type)
    .bind(replay_key(fill.client_order_id))
    .fetch_one(&mut **tx)
    .await?;
    Ok(trade_id)
}

async fn save_balances(
    tx: &mut sqlx::Transaction<'_, sqlx::Postgres>,
    account_id: i32,
    rendered: String,
) -> Result<(), PaperExecError> {
    sqlx::query("UPDATE trading.accounts SET paper_balances = $2 WHERE id = $1")
        .bind(account_id)
        .bind(rendered)
        .execute(&mut **tx)
        .await?;
    Ok(())
}

/// Persist the buy totals on the position.
///
/// The `account_id` predicate is deliberately redundant with the preceding
/// `SELECT ... FOR UPDATE` lock: every positions write must be account-scoped
/// on its own (AGENTS.md cross-account hard rule), and the caller refuses the
/// fill when this affects anything but exactly one row. Public so the
/// predicate can be tested directly.
pub async fn apply_buy_totals(
    tx: &mut sqlx::Transaction<'_, sqlx::Postgres>,
    account_id: i32,
    position_id: i32,
    total_quote_spent: f64,
    total_base_acquired: f64,
    average_buy_price: f64,
) -> Result<u64, PaperExecError> {
    let affected = sqlx::query(
        "UPDATE trading.positions SET total_quote_spent = $3, total_base_acquired = $4, \
         average_buy_price = $5 WHERE id = $1 AND account_id = $2",
    )
    .bind(position_id)
    .bind(account_id)
    .bind(total_quote_spent)
    .bind(total_base_acquired)
    .bind(average_buy_price)
    .execute(&mut **tx)
    .await?
    .rows_affected();
    Ok(affected)
}

/// Persist the close totals on the position, account-scoped like
/// [`apply_buy_totals`]. Public so the predicate can be tested directly.
///
/// `profit_usd` is the amount to add to the stored value (Python accumulates
/// `position.profit_usd`), or `None` when the BTC/USD conversion is
/// unavailable: Python then skips the assignment entirely, so `COALESCE` leaves
/// whatever is already stored untouched instead of erasing it.
#[allow(clippy::too_many_arguments)]
pub async fn apply_close_totals(
    tx: &mut sqlx::Transaction<'_, sqlx::Postgres>,
    account_id: i32,
    position_id: i32,
    executed_at: NaiveDateTime,
    fill_price: f64,
    total_quote_received: f64,
    profit_quote: f64,
    profit_percentage: f64,
    profit_usd: Option<f64>,
) -> Result<u64, PaperExecError> {
    let affected = sqlx::query(
        "UPDATE trading.positions SET status = 'closed', closed_at = $3, sell_price = $4, \
         total_quote_received = $5, profit_quote = $6, profit_percentage = $7, \
         profit_usd = COALESCE($8, profit_usd) \
         WHERE id = $1 AND account_id = $2",
    )
    .bind(position_id)
    .bind(account_id)
    .bind(executed_at)
    .bind(fill_price)
    .bind(total_quote_received)
    .bind(profit_quote)
    .bind(profit_percentage)
    .bind(profit_usd)
    .execute(&mut **tx)
    .await?
    .rows_affected();
    Ok(affected)
}

/// Book a base buy onto an open position inside one locked transaction.
pub async fn execute_paper_buy(
    pool: &PgPool,
    request: &PaperBuyRequest,
) -> Result<PaperFill, PaperExecError> {
    validate_client_order_id(&request.client_order_id)?;
    validate_positive("base_size", request.base_size)?;
    validate_positive("fill_price", request.fill_price)?;
    let (base, quote) = split_product(&request.product_id)?;

    let mut tx = pool.begin().await?;
    let mut account = lock_paper_account(&mut tx, request.account_id).await?;
    let key = ReplayKey {
        position_id: request.position_id,
        product_id: &request.product_id,
        side: "buy",
        base_amount: Some(request.base_size),
    };
    if let Some(stored) = find_replay(&mut tx, request.account_id, &request.client_order_id).await?
    {
        return replayed_fill(stored, &request.client_order_id, &key);
    }
    let position = lock_position(&mut tx, request.account_id, request.position_id).await?;
    require_open_long(request.position_id, &position, &request.product_id)?;

    let quote_amount = request.base_size * request.fill_price;
    validate_positive("quote_amount", quote_amount)?;
    let available_quote = account.balances.get(&quote).copied().unwrap_or(0.0);
    require_funds(&quote, available_quote, quote_amount)?;
    *account.balances.entry(quote.clone()).or_insert(0.0) -= quote_amount;
    *account.balances.entry(base).or_insert(0.0) += request.base_size;
    let rendered = render_paper_balances(&account.balances)?;

    let total_quote_spent = position.total_quote_spent + quote_amount;
    let total_base_acquired = position.total_base_acquired + request.base_size;
    let average_buy_price = total_quote_spent / total_base_acquired;
    validate_positive("average_buy_price", average_buy_price)?;
    let affected = apply_buy_totals(
        &mut tx,
        request.account_id,
        request.position_id,
        total_quote_spent,
        total_base_acquired,
        average_buy_price,
    )
    .await?;
    if affected != 1 {
        return Err(PaperExecError::PositionNotFound {
            account_id: request.account_id,
            position_id: request.position_id,
        });
    }

    let trade_id = insert_trade(
        &mut tx,
        &NewTrade {
            position_id: request.position_id,
            executed_at: request.executed_at,
            side: "buy",
            quote_amount,
            base_amount: request.base_size,
            price: request.fill_price,
            trade_type: &request.trade_type,
            client_order_id: &request.client_order_id,
        },
    )
    .await?;
    save_balances(&mut tx, request.account_id, rendered).await?;
    tx.commit().await?;

    Ok(PaperFill {
        trade_id,
        side: "buy".into(),
        base_amount: request.base_size,
        quote_amount,
        price: request.fill_price,
        replayed: false,
    })
}

/// Close an open position by selling all held base at `fill_price`, inside one
/// locked transaction.
pub async fn execute_paper_take_profit_sell(
    pool: &PgPool,
    request: &PaperTakeProfitSellRequest,
) -> Result<PaperFill, PaperExecError> {
    validate_client_order_id(&request.client_order_id)?;
    validate_positive("fill_price", request.fill_price)?;
    let (base, quote) = split_product(&request.product_id)?;

    let mut tx = pool.begin().await?;
    let mut account = lock_paper_account(&mut tx, request.account_id).await?;
    let key = ReplayKey {
        position_id: request.position_id,
        product_id: &request.product_id,
        side: "sell",
        base_amount: None,
    };
    if let Some(stored) = find_replay(&mut tx, request.account_id, &request.client_order_id).await?
    {
        return replayed_fill(stored, &request.client_order_id, &key);
    }
    let position = lock_position(&mut tx, request.account_id, request.position_id).await?;
    require_open_long(request.position_id, &position, &request.product_id)?;
    require_plain_full_close(request.position_id, &position)?;
    let held = position.total_base_acquired;
    validate_positive("held base", held).map_err(|_| {
        PaperExecError::InvalidRequest("take-profit sell needs a position with held base".into())
    })?;

    let available_base = account.balances.get(&base).copied().unwrap_or(0.0);
    require_funds(&base, available_base, held)?;
    let proceeds = held * request.fill_price;
    validate_positive("quote_amount", proceeds)?;
    *account.balances.entry(base).or_insert(0.0) -= held;
    *account.balances.entry(quote.clone()).or_insert(0.0) += proceeds;
    let rendered = render_paper_balances(&account.balances)?;

    let cost_basis = position.total_quote_spent;
    let profit_quote = proceeds - cost_basis;
    // Step profit + its percentage are Python's (`calculate_realized_spot_profit`).
    // The percentage is not stored (the lifetime helper is, below), but a
    // non-finite one means the inputs are absurd, so refuse rather than write
    // a meaningless lifetime percentage for them.
    let step_percentage = if cost_basis > 0.0 {
        profit_quote / cost_basis * 100.0
    } else {
        0.0
    };
    validate_finite("profit_quote", profit_quote)?;
    validate_finite("step profit percentage", step_percentage)?;
    // What is stored is the lifetime helper's result, exactly as Python stores it
    // (sell_bookkeeping full-close branch -> _accumulate_close_totals, which now
    // takes the step percentage for the no-prior plain full close). Paper takes
    // only plain full closes (require_plain_full_close above), so passing the
    // validated step percentage mirrors Python on every path through here.
    let totals = accumulate_close_totals(
        &Position {
            total_quote_received: Some(position.total_quote_received),
            profit_quote: Some(position.profit_quote),
            exit_fees_quote: Some(position.exit_fees_quote),
            ..Position::default()
        },
        proceeds,
        profit_quote,
        Some(step_percentage),
    );
    validate_finite("total_quote_received", totals.total_quote_received)?;
    validate_finite("stored profit_quote", totals.profit_quote)?;
    validate_finite("profit_percentage", totals.profit_percentage)?;
    // Python: for a non-BTC quote profit_usd is the fee-net step profit and it
    // is ADDED to whatever the position already stored
    // (`position.profit_usd = (profit_usd or 0) + profit_usd`). For a BTC-quoted
    // product it is profit_quote * BTC/USD; this primitive fetches no BTC/USD
    // price, so it mirrors Python's failed-conversion branch, which skips the
    // assignment and leaves the stored value alone (None -> preserved in SQL).
    // The sum itself needs the same finiteness guard as every other derived
    // amount: two finite values can still add to infinity, and Postgres float8
    // would store that happily.
    let profit_usd = if quote == "BTC" {
        None
    } else {
        let value = position.profit_usd.unwrap_or(0.0) + totals.profit_quote;
        validate_finite("profit_usd", value)?;
        Some(value)
    };
    let affected = apply_close_totals(
        &mut tx,
        request.account_id,
        request.position_id,
        request.executed_at,
        request.fill_price,
        totals.total_quote_received,
        totals.profit_quote,
        totals.profit_percentage,
        profit_usd,
    )
    .await?;
    if affected != 1 {
        return Err(PaperExecError::PositionNotFound {
            account_id: request.account_id,
            position_id: request.position_id,
        });
    }

    let trade_id = insert_trade(
        &mut tx,
        &NewTrade {
            position_id: request.position_id,
            executed_at: request.executed_at,
            side: "sell",
            quote_amount: proceeds,
            base_amount: held,
            price: request.fill_price,
            trade_type: &request.trade_type,
            client_order_id: &request.client_order_id,
        },
    )
    .await?;
    save_balances(&mut tx, request.account_id, rendered).await?;
    tx.commit().await?;

    Ok(PaperFill {
        trade_id,
        side: "sell".into(),
        base_amount: held,
        quote_amount: proceeds,
        price: request.fill_price,
        replayed: false,
    })
}
