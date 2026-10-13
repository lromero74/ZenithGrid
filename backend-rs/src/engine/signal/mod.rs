//! Signal-processor PURE decision logic ported from Python's
//! `app/trading_engine/signal_processor/` (CLAUDE.md rule 13 — Python is
//! authoritative; every function here is pinned bit-for-bit by
//! `tests/golden_signal_sell.rs` against `parity/golden/signal_sell.json`).
//!
//! Ported (pure): the sell-side gate/orchestration decisions in
//! [`sell_decision`] (`resolve_execution_type`, `mid_price`, `is_protective_exit`,
//! the fee-calibrated mark-profit gate, the gate ordering, the webhook force
//! resolution + the composed `decide_sell`), the market-context assembly and its
//! previous-context cache in [`market_context`], the
//! advisory fail-open throttle in [`collapse_gate`], and the sellable-minimum
//! sizing + post-admission checks in [`post_admission_checks`].
//!
//! Left at the Python boundary (IO, documented at the Rust call sites): DB
//! reads/writes (`_record_signal`, `get_deal_cooldown_remaining`,
//! `validate_speculative_entry`, the last-failed-order dedupe), exchange calls
//! (`get_ticker`, `get_product_book`, `get_product_minimums`), the actual order
//! executors, the ceiling reservation release, logging and `utcnow()`. Each such
//! value arrives here as plain input data.
//!
//! Reuse (never a duplicated formula): `engine::strategy::should_sell` +
//! `strategy_tp_floor`, `engine::pnl::{fee_adjusted_tp_floor,
//! position_exit_fee_rate, resolve_take_profit_mode}`, `engine::indicators`
//! (RSI/MACD/Bollinger + `py_str`), `engine::pyconfig` (truthiness, numeric
//! coercion) and `pyfmt`/`stream::pydecimal` for Python `str(float)`/`Decimal`
//! semantics.

pub mod collapse_gate;
pub mod market_context;
pub mod post_admission_checks;
pub mod sell_decision;
