//! Port of the PURE logic of `app/trading_engine/book_depth_guard.py`: the
//! order-book VWAP walk and the sell/buy slippage decision core. Python is
//! authoritative (CLAUDE.md rule 13); `tests/golden_exit_guards.rs` pins every
//! function bit-for-bit against `parity/golden/exit_guards.json`.
//!
//! The async exchange lookup (`hasattr(exchange, "get_product_book")`, the
//! `try/except` fail-closed path, and the `pricebook` unwrapping) stays at the
//! Python boundary; the pure core here takes the already-extracted `bids`/
//! `asks` as data. The position is the shared plain-data
//! [`Position`](crate::engine::strategy::types::Position), and the fee-adjusted
//! floor is the shared [`strategy_tp_floor`] (never re-derived — CLAUDE.md
//! rule 13).
//!
//! Where Python raises, this raises the same CPython exception kind
//! ([`GuardErrorKind`]); it never silently defaults.

use serde_json::{Map, Value, json};

use crate::engine::pnl::resolve_take_profit_mode;
use crate::engine::pyconfig::{as_num, truthy};
use crate::engine::strategy::exits::strategy_tp_floor;
use crate::engine::strategy::types::Position;
use crate::pyfmt::{py_fixed, py_repr_float, py_str};

/// The CPython exception kinds the engine's pure ports reproduce.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum GuardErrorKind {
    KeyError,
    TypeError,
    ValueError,
    AttributeError,
    /// `math.floor()` on a non-finite value (and the other places CPython
    /// reports an overflow) — added for the execution-path ports.
    OverflowError,
}

impl GuardErrorKind {
    pub fn name(self) -> &'static str {
        match self {
            GuardErrorKind::KeyError => "KeyError",
            GuardErrorKind::TypeError => "TypeError",
            GuardErrorKind::ValueError => "ValueError",
            GuardErrorKind::AttributeError => "AttributeError",
            GuardErrorKind::OverflowError => "OverflowError",
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct GuardError {
    pub kind: GuardErrorKind,
    pub message: String,
}

impl GuardError {
    fn key(message: impl Into<String>) -> GuardError {
        GuardError {
            kind: GuardErrorKind::KeyError,
            message: message.into(),
        }
    }
    fn type_(message: impl Into<String>) -> GuardError {
        GuardError {
            kind: GuardErrorKind::TypeError,
            message: message.into(),
        }
    }
    pub(crate) fn value(message: impl Into<String>) -> GuardError {
        GuardError {
            kind: GuardErrorKind::ValueError,
            message: message.into(),
        }
    }
    fn from_pyconfig(e: crate::engine::pyconfig::TypeError) -> GuardError {
        GuardError::type_(e.0)
    }
    pub(crate) fn attribute(message: impl Into<String>) -> GuardError {
        GuardError {
            kind: GuardErrorKind::AttributeError,
            message: message.into(),
        }
    }
    pub(crate) fn overflow(message: impl Into<String>) -> GuardError {
        GuardError {
            kind: GuardErrorKind::OverflowError,
            message: message.into(),
        }
    }
}

pub type GuardResult<T> = Result<T, GuardError>;

/// Port of `_fmt_price`: enough decimals to be meaningful for any coin.
pub fn fmt_price(price: f64) -> String {
    if price >= 1.0 {
        format!("${}", py_fixed(price, 2))
    } else if price >= 0.01 {
        format!("${}", py_fixed(price, 4))
    } else if price >= 0.0001 {
        format!("${}", py_fixed(price, 6))
    } else {
        format!("${}", py_fixed(price, 8))
    }
}

/// `float(level[key])` over one book level: a missing key is a `KeyError`, a
/// non-mapping level or an unserializable value a `TypeError`, a malformed
/// numeric string a `ValueError`.
fn level_field(level: &Value, key: &str) -> GuardResult<f64> {
    let raw = match level {
        Value::Object(m) => m
            .get(key)
            .ok_or_else(|| GuardError::key(format!("'{key}'")))?,
        other => {
            return Err(GuardError::type_(format!("{other} is not subscriptable")));
        }
    };
    guard_float(raw)
}

fn guard_float(v: &Value) -> GuardResult<f64> {
    match v {
        Value::Number(n) => n
            .as_f64()
            .ok_or_else(|| GuardError::type_(format!("float({n})"))),
        Value::Bool(b) => Ok(*b as i64 as f64),
        Value::String(s) => s
            .trim()
            .parse::<f64>()
            .map_err(|_| GuardError::value(format!("could not convert string to float: {s:?}"))),
        other => Err(GuardError::type_(format!(
            "float() argument must be a string or a real number, not {other}"
        ))),
    }
}

/// Port of `calculate_vwap_from_bids`: walk bid levels selling `sell_amount`
/// base. Returns `(vwap, filled_base, fully_filled)`.
pub fn calculate_vwap_from_bids(bids: &[Value], sell_amount: f64) -> GuardResult<(f64, f64, bool)> {
    if sell_amount <= 0.0 || bids.is_empty() {
        return Ok((0.0, 0.0, false));
    }
    let mut remaining = sell_amount;
    let mut total_quote = 0.0;
    let mut total_base = 0.0;
    for level in bids {
        let price = level_field(level, "price")?;
        let size = level_field(level, "size")?;
        if price <= 0.0 || size <= 0.0 {
            continue;
        }
        // `min(remaining, size)`: Python's two-arg min keeps the first on a tie
        // (and a NaN first argument wins) — hence the explicit `if`.
        let fill = if size < remaining { size } else { remaining };
        total_quote += fill * price;
        total_base += fill;
        remaining -= fill;
        if remaining <= 0.0 {
            break;
        }
    }
    if total_base <= 0.0 {
        return Ok((0.0, 0.0, false));
    }
    let vwap = total_quote / total_base;
    let fully_filled = remaining <= 1e-12; // float tolerance
    Ok((vwap, total_base, fully_filled))
}

/// Port of `calculate_vwap_from_asks`: walk ask levels spending
/// `buy_quote_amount` quote. Returns `(vwap, filled_quote, fully_filled)`.
pub fn calculate_vwap_from_asks(
    asks: &[Value],
    buy_quote_amount: f64,
) -> GuardResult<(f64, f64, bool)> {
    if buy_quote_amount <= 0.0 || asks.is_empty() {
        return Ok((0.0, 0.0, false));
    }
    let mut remaining_quote = buy_quote_amount;
    let mut total_quote = 0.0;
    let mut total_base = 0.0;
    for level in asks {
        let price = level_field(level, "price")?;
        let size = level_field(level, "size")?;
        if price <= 0.0 || size <= 0.0 {
            continue;
        }
        let level_quote = price * size; // total quote available at this level
        // `min(remaining_quote, level_quote)` (see the bids note on ties).
        let spend = if level_quote < remaining_quote {
            level_quote
        } else {
            remaining_quote
        };
        let base_filled = spend / price;
        total_quote += spend;
        total_base += base_filled;
        remaining_quote -= spend;
        if remaining_quote <= 1e-12 {
            break;
        }
    }
    if total_base <= 0.0 {
        return Ok((0.0, 0.0, false));
    }
    let vwap = total_quote / total_base;
    let fully_filled = remaining_quote <= 1e-12;
    Ok((vwap, total_quote, fully_filled))
}

/// `config.get(key) or default` — the default applies to any falsy value
/// (`None`/`0`/`0.0`/`""`/`[]`/`{}`), like Python's `or`.
fn cfg_or(config: &Map<String, Value>, key: &str, default: Value) -> Value {
    match config.get(key) {
        Some(v) if truthy(v) => v.clone(),
        _ => default,
    }
}

/// Port of the pure decision core of `check_sell_slippage` (post book-fetch).
///
/// Returns `(proceed, reason)`; `proceed=false` blocks the sell. `bids` is the
/// already-extracted `pricebook["bids"]` list.
pub fn check_sell_slippage(
    bids: &[Value],
    position: &Position,
    config: &Map<String, Value>,
) -> GuardResult<(bool, Option<String>)> {
    if bids.is_empty() {
        return Ok((true, None));
    }
    let Some(sell_amount) = position.total_base_acquired else {
        return Ok((true, None));
    };
    // `if not sell_amount or sell_amount <= 0: return` — 0 / negative return
    // early, while NaN is truthy AND not `<= 0`, so Python PROCEEDS with it
    // into the VWAP walk (NaN must not be swallowed here).
    if sell_amount <= 0.0 {
        return Ok((true, None));
    }

    let (vwap, filled, fully_filled) = calculate_vwap_from_bids(bids, sell_amount)?;
    if vwap <= 0.0 {
        return Ok((true, None));
    }
    if !fully_filled {
        return Ok((
            false,
            Some(format!(
                "Insufficient book depth: only {} of {} base fillable at VWAP {}",
                py_fixed(filled, 8),
                py_fixed(sell_amount, 8),
                fmt_price(vwap)
            )),
        ));
    }

    let best_bid = level_field(&bids[0], "price")?;

    // Determine TP mode (`resolve_take_profit_mode` is the shared authority).
    let take_profit_mode = resolve_take_profit_mode(Some(config));
    if take_profit_mode == "minimum" || take_profit_mode == "trailing" {
        // Minimum/Trailing: TP% is the profit floor — check VWAP profit directly
        let raw_tp = cfg_or(config, "take_profit_percentage", json!(3.0));
        let tp_pct = as_num(&raw_tp, "take_profit_percentage")
            .map_err(GuardError::from_pyconfig)?
            .f();
        let tp_floor = strategy_tp_floor(position, tp_pct);
        if let Some(avg_price) = position.average_buy_price
            && avg_price > 0.0
        {
            let vwap_profit_pct = ((vwap - avg_price) / avg_price) * 100.0;
            if vwap_profit_pct < tp_floor {
                return Ok((
                    false,
                    Some(format!(
                        "VWAP profit {}% < fee-adjusted TP floor {}% (for {}% net; VWAP {} vs avg {})",
                        py_fixed(vwap_profit_pct, 2),
                        py_fixed(tp_floor, 2),
                        py_str(&raw_tp),
                        fmt_price(vwap),
                        fmt_price(avg_price)
                    )),
                ));
            }
        }
    } else {
        // Fixed mode: check raw slippage below the best bid
        let raw_max = cfg_or(config, "max_sell_slippage_pct", json!(0.5));
        if best_bid > 0.0 {
            let slip_pct = ((best_bid - vwap) / best_bid) * 100.0;
            let max_sell = as_num(&raw_max, "max_sell_slippage_pct")
                .map_err(GuardError::from_pyconfig)?
                .f();
            if slip_pct > max_sell {
                return Ok((
                    false,
                    Some(format!(
                        "Sell slippage {}% > max {}% (VWAP {} vs best bid {})",
                        py_fixed(slip_pct, 2),
                        py_str(&raw_max),
                        fmt_price(vwap),
                        fmt_price(best_bid)
                    )),
                ));
            }
        }
    }
    Ok((true, None))
}

/// Port of the pure decision core of `check_buy_slippage` (post book-fetch).
///
/// Note the asymmetry with the sell side: the max-slippage read uses
/// `config.get(key, 0.5)`, so a *present* `null` stays `None` and raises
/// `TypeError` at the comparison instead of falling back to `0.5`.
pub fn check_buy_slippage(
    asks: &[Value],
    quote_amount: f64,
    config: &Map<String, Value>,
) -> GuardResult<(bool, Option<String>)> {
    if asks.is_empty() {
        return Ok((true, None));
    }
    if quote_amount <= 0.0 {
        return Ok((true, None));
    }

    let (vwap, filled_quote, fully_filled) = calculate_vwap_from_asks(asks, quote_amount)?;
    if vwap <= 0.0 {
        return Ok((true, None));
    }
    if !fully_filled {
        return Ok((
            false,
            Some(format!(
                "Insufficient book depth: only {} of {} fillable at VWAP {}",
                fmt_price(filled_quote),
                fmt_price(quote_amount),
                fmt_price(vwap)
            )),
        ));
    }

    let best_ask = level_field(&asks[0], "price")?;
    let raw_max = config
        .get("max_buy_slippage_pct")
        .cloned()
        .unwrap_or_else(|| json!(0.5));
    if best_ask > 0.0 {
        let slip_pct = ((vwap - best_ask) / best_ask) * 100.0;
        let max_buy = as_num(&raw_max, "max_buy_slippage_pct")
            .map_err(GuardError::from_pyconfig)?
            .f();
        if slip_pct > max_buy {
            return Ok((
                false,
                Some(format!(
                    "Buy slippage {}% > max {}% (VWAP {} vs best ask {})",
                    py_fixed(slip_pct, 2),
                    py_str(&raw_max),
                    fmt_price(vwap),
                    fmt_price(best_ask)
                )),
            ));
        }
    }
    Ok((true, None))
}

/// The depth-block prefix (`book_depth_guard.DEPTH_BLOCK_PREFIX`): a slippage
/// reason starting with this prefix means the book is too thin for the full
/// size and is a candidate for a chunked exit. Single source for the sell
/// gate (`signal::sell_decision`) and the golden harness.
pub const DEPTH_BLOCK_PREFIX: &str = "Insufficient book depth";

/// `chunked_exit` no-bids pause message (byte-mirror of `chunked_exit.py`).
pub const CHUNKED_NO_BIDS: &str = "Chunked exit paused: no bids";

/// `chunked_exit` dust-terminus pause prefix (byte-mirror of `chunked_exit.py`:
/// `f"Chunked exit paused: dust remainder {rem} below minimum {min} —
/// chunking complete"`; the full message is built by
/// [`crate::engine::signal::sell_decision::chunk_dust_message`]).
pub const CHUNKED_DUST_REMAINDER_PREFIX: &str = "Chunked exit paused: dust remainder";

/// `chunked_exit` stall-signal pause prefix (byte-mirror of `chunked_exit.py`:
/// `f"Chunked exit paused: stalled — no fill progress since {ts} ({n} chunks
/// sold)"`; the full message is built by
/// [`crate::engine::signal::sell_decision::chunk_stall_message`]).
pub const CHUNKED_STALLED_PREFIX: &str = "Chunked exit paused: stalled";

/// Port of `chunked_exit.max_sellable_chunk`: largest base amount `<= max_base`
/// sellable into `bids` (best first) with cumulative VWAP `>= min_vwap_price`.
/// Returns `(chunk_base, vwap)`; `(0, 0)` when the chunk is below `min_base`
/// or would strand a sub-minimum remainder. Malformed levels raise the same
/// `GuardError` as the slippage walk (Python's `float()` raise); the
/// book/minimums fetch failure stays at the Python boundary and arrives here
/// as caller-side chunk inputs.
pub fn max_sellable_chunk(
    bids: &[Value],
    max_base: f64,
    min_vwap_price: f64,
    min_base: f64,
) -> GuardResult<(f64, f64)> {
    let mut base = 0.0;
    let mut quote = 0.0;
    for level in bids {
        let price = level_field(level, "price")?;
        let size = level_field(level, "size")?;
        if price <= 0.0 || size <= 0.0 {
            continue;
        }
        let remaining = max_base - base;
        let mut take = if size < remaining { size } else { remaining };
        let mut limited = false;
        if price < min_vwap_price {
            let slack = quote - min_vwap_price * base;
            let allowed = if slack > 0.0 {
                slack / (min_vwap_price - price)
            } else {
                0.0
            };
            if allowed < take {
                take = allowed.max(0.0);
                limited = true;
            }
        }
        base += take;
        quote += take * price;
        if limited || base >= max_base - 1e-12 {
            break;
        }
    }
    if base >= max_base - 1e-12 {
        base = max_base;
    } else if max_base - base < min_base {
        base = max_base - min_base; // never strand sub-minimum dust
    }
    if base <= 0.0 || base < min_base {
        return Ok((0.0, 0.0));
    }
    let vwap = chunk_vwap(bids, base)?;
    Ok((base, vwap))
}

fn chunk_quote_for(bids: &[Value], amount: f64) -> GuardResult<f64> {
    let mut remaining = amount;
    let mut total = 0.0;
    for level in bids {
        let price = level_field(level, "price")?;
        let size = level_field(level, "size")?;
        let fill = if remaining < size { remaining } else { size };
        if fill > 0.0 {
            total += fill * price;
            remaining -= fill;
        }
        if remaining <= 1e-12 {
            break;
        }
    }
    Ok(total)
}

fn chunk_vwap(bids: &[Value], amount: f64) -> GuardResult<f64> {
    Ok(chunk_quote_for(bids, amount)? / amount)
}

/// Port of `chunked_exit`'s fixed-mode floor (`sell_floor` fixed branch):
/// `best_bid * (1 - max_sell_slippage_pct / 100)`. `best_bid <= 0` means no
/// floor (`sell_floor` returns `None`, the caller uses `0.0`). The
/// `config.get(key) or 0.5` fallback applies to any falsy value, like Python.
pub fn chunk_fixed_floor(best_bid: f64, config: &Map<String, Value>) -> GuardResult<f64> {
    if best_bid <= 0.0 {
        return Ok(0.0);
    }
    let raw_max = cfg_or(config, "max_sell_slippage_pct", json!(0.5));
    let max_sell = as_num(&raw_max, "max_sell_slippage_pct")
        .map_err(GuardError::from_pyconfig)?
        .f();
    Ok(best_bid * (1.0 - max_sell / 100.0))
}

/// Byte-mirror of the `chunked_exit.plan_chunked_exit` success message:
/// `f"Chunked exit: selling {chunk:.8f} of {total:.8f} base (VWAP
/// {_fmt_price(vwap)} >= floor {_fmt_price(floor_price)})"`.
pub fn chunk_success_message(chunk: f64, total: f64, vwap: f64, floor_price: f64) -> String {
    format!(
        "Chunked exit: selling {} of {} base (VWAP {} >= floor {})",
        py_fixed(chunk, 8),
        py_fixed(total, 8),
        fmt_price(vwap),
        fmt_price(floor_price)
    )
}

/// Byte-mirror of the `chunked_exit.plan_chunked_exit` no-chunk pause:
/// `f"Chunked exit paused: no chunk >= min {min_base} fillable at floor
/// {_fmt_price(floor_price)}"`. `{min_base}` is Python `str(float)`, hence
/// `py_repr_float`.
pub fn chunk_no_chunk_message(min_base: f64, floor_price: f64) -> String {
    format!(
        "Chunked exit paused: no chunk >= min {} fillable at floor {}",
        py_repr_float(min_base),
        fmt_price(floor_price)
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::engine::strategy::types::Position;
    use serde_json::json;

    /// Python `if not sell_amount or sell_amount <= 0: return True, None` does
    /// NOT catch NaN (`not nan` is False; `nan <= 0` is False), so a NaN
    /// `total_base_acquired` proceeds into the VWAP walk and the depth block.
    ///
    /// Python (`check_sell_slippage` with `float("nan")`, bids `[100@5, 99@5]`,
    /// any config) returns:
    ///
    ///   `(False, 'Insufficient book depth: only nan of nan base fillable at VWAP $nan')`
    #[test]
    fn nan_sell_amount_reaches_the_slippage_computation_like_python() {
        let pos = Position {
            total_base_acquired: Some(f64::NAN),
            average_buy_price: Some(100.0),
            total_quote_spent: Some(1000.0),
            entry_fees_quote: Some(5.0),
            ..Position::default()
        };
        let bids = vec![
            json!({"price": "100", "size": "5"}),
            json!({"price": "99", "size": "5"}),
        ];
        let config = serde_json::from_value(json!({"max_sell_slippage_pct": 0.5})).unwrap();
        assert_eq!(
            check_sell_slippage(&bids, &pos, &config),
            Ok((
                false,
                Some(
                    "Insufficient book depth: only nan of nan base fillable at VWAP $nan"
                        .to_string()
                )
            ))
        );
    }
}
