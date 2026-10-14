//! Trading-engine math ported from Python. Python is authoritative (CLAUDE.md
//! rule 13): every function here is pinned by golden fixtures generated from
//! the Python implementation (parity/golden/).

pub mod book_depth;
pub mod condition_mirror;
pub mod conditions;
pub mod execution;
pub mod indicator_params;
pub mod indicators;
pub mod phase_conditions;
pub mod pnl;
pub mod position_state;
pub mod pyconfig;
pub mod signal;
pub mod sizing;
pub mod spacing;
pub mod strategy;
pub mod strategy_helpers;
pub mod strategy_indicators;
pub mod strategy_params;
pub mod trailing_stops;
