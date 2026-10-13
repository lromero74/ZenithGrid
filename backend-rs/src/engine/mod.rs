//! Trading-engine math ported from Python. Python is authoritative (CLAUDE.md
//! rule 13): every function here is pinned by golden fixtures generated from
//! the Python implementation (parity/golden/).

pub mod conditions;
pub mod indicators;
pub mod phase_conditions;
pub mod pyconfig;
pub mod sizing;
