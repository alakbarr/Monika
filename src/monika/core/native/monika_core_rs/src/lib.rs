//! Monika Core Native Acceleration Library (Rust)
//!
//! Provides ultra-low-latency, zero-allocation vectorized kernels for:
//! - Technical indicators (SMA, EMA, RSI, MACD, Stochastic, ATR, Bollinger, ADX, SuperTrend, Donchian)
//! - Market microstructure (Fractional VPIN, Kyle's Lambda OLS, CVD)
//! - Smart Money Concepts / Market Structure (Swings, FVGs, Order Blocks, S/R Zones, Structure Breaks)
//! - Quantitative statistics (Rolling ranks, linear decay, Pearson correlation, Yang-Zhang volatility, DTW, Candle resampling)
//! - Portfolio optimization & Simulation (SplitMix64 PRNG, Monte Carlo paths, CSCV PBO, Risk Parity ERC, Turnover-aware utility, Graph edge density)
//!
//! Exposes both safe, idiomatic Rust APIs (`Result<T, MonikaError>`) and zero-cost `#[no_mangle] pub extern "C"` ABI functions for Python ctypes integration.

pub mod charts;
pub mod error;
pub mod ffi_check;
pub mod indicators;
pub mod microstructure;
pub mod parallel;
pub mod portfolio;
pub mod security;
pub mod simulation;
pub mod smc;
pub mod statistics;
pub mod text;

pub use charts::*;

pub use error::*;
pub use security::*;
pub use simulation::*;
pub use text::*;
