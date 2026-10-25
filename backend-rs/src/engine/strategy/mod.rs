//! Port of the DECISION logic of `app/strategies/indicator_based.py`
//! (`IndicatorBasedStrategy`), as pure functions over plain data.
//!
//! Python is authoritative (CLAUDE.md rule 13); every function here is pinned
//! bit-for-bit by `tests/golden_strategy_decisions.rs` against
//! `parity/golden/strategy_decisions.json` (generated from the real Python
//! methods). Formulas are reused from the other engine modules — sizing
//! (`calculate_base_order_size`, `calculate_safety_order_size`,
//! `effective_max_safety_orders`), spacing (`calculate_safety_order_price`),
//! the phase evaluator, condition mirroring and the pnl fee math — never
//! re-derived here.
//!
//! Positions/trades/balances/indicator values are passed in as data structs: no
//! DB, no exchange, no async, no logging side effects. The IO the Python code
//! needs becomes an explicit input:
//!   * `utcnow()` (speculative max-hold) -> `now_epoch` seconds; the Python call
//!     site is `IndicatorBasedStrategy._check_speculative_max_hold`, which does
//!     `(utcnow() - position.opened_at).total_seconds()`.
//!   * AI opinions / Fear&Greed / DB lookups never reach these methods: they are
//!     already folded into `current_indicators` (or `signal_data`) by
//!     `analyze_signal`, so they arrive as plain indicator values.
//!
//! Faithfulness notes (documented divergences, none reachable from the golden):
//!   * `hasattr` on `previous_indicators` / `trailing_tp_active` is modelled with
//!     explicit `has_*` flags; a *present* `null` is treated as absent for the
//!     `highest_price_since_tp` direct read (Python would raise AttributeError).
//!   * `signal_data["entry_signals"]` being a non-mapping returns `false` rather
//!     than raising.
//!
//! Submodules — split by responsibility, no behavior change:
//!   * `types` — the plain data structs + resolved config the decisions read
//!   * `signal` — `analyze_signal`: phase-condition evaluation + response
//!   * `dca` — safety-order counting/sizing + `_check_dca_conditions`
//!   * `entry` — `should_buy` (base-order and bidirectional entry)
//!   * `exits` — `should_sell` (speculative max-hold, pattern, percentage)

pub mod dca;
pub mod entry;
pub mod exits;
pub mod intent;
pub mod signal;
pub mod types;
