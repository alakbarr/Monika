// ==============================================================================
// File: risk/mod.rs
// Description: Deterministic mechanical fortress risk gating and position sizing.
// ==============================================================================

pub mod drawdown_guard;
pub mod sizing;

pub use drawdown_guard::*;
pub use sizing::*;
