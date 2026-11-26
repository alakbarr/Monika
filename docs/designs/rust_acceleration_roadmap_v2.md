# Monika — EGM-Audited Rust Acceleration & Runtime Optimization Roadmap (v2)

> **Status**: `Approved` | **Author**: Antigravity Core Architect | **Date**: 2026-11-27
> **EGM Auditors**: Hostile Design Critic (`egm-design`), Skeptical Architect (`egm-zoom-out`), Codebase Details Verifier (`egm-codebase-details`)
> **Target Subsystems**: `core/native`, `domain/indicators`, `domain/market`, `domain/risk`, `application/backtest`, `application/analysis`, `application/scheduler`, `infrastructure/database`, `core/security`, `core/primitives`
> **Primary Contracts**: `PRD.md` §2, §4 (FR-2, FR-4, FR-9, FR-10), §5 (NFR-1 Bounded Memory `<180–280 MB RSS`, NFR-5 Cross-Platform Parity); `AGENTS.md` §1, §2, §3.2, §5.5, §5.6, §5.9

---

## 1. Executive Summary & Audit Findings

A full empirical CPU/memory audit across **1,907 Python modules** and the **`monika_core_rs` (`37` `.rs` files, `50+` C-ABI exports)** crate revealed four critical classes of issues:

1. **Hidden Bugs & Wrapper Overhead in Existing Rust/FFI**:
   - `trade_outcome.rs`: `simulate_batch_trade_outcomes` and full-tail calls to `simulate_single_trade_outcome` execute $O(M \cdot N)$ redundant `is_finite()` validations (`92.30 ms` in Rust vs `7.62 ms` in Python for 1,000 trades over 20k bars).
   - `_ffi_loader.py` + `_indicators_ffi.py`: `8.73x` wrapper overhead (`18.10 µs/call` vs `2.07 µs/call` direct C call) due to unconditional lock acquisition, env string normalization, per-call `ctypes.POINTER` construction, and `getattr`.
   - `CandleRingBuffer`: allocates dual 48 KB buffers (`_buffer` + Rust `NativeCandleRingBuffer`) and executes 4 FFI calls per live tick (`478.44 ms / 10k ticks` vs `18.81 ms` single NumPy buffer).
   - `position_math.round_lots_down`: scalar ctypes FFI (`204.61 ms / 50k`) is slower than exact Python `Decimal(str)` (`123.51 ms / 50k`).
   - Unwired existing Rust kernels: `monte_carlo_simulate_f64` (`511.3x` less RAM, `4.0x` faster), `wma_f64` (`43.2x`), `keltner_channels_f64` (`9.0x`), `rolling_corr_f64` in AC1, `rsi_f64` in Connors RSI2 (`7.1x`), `find_fvg_f64` in `smc_fvg.py`, plus 1-column DataFrame bypasses in `primitives/time_series.py`.
   - Safety & overflow gaps in Rust: `sizing.rs:35` `+ 1e-12` upward tolerance, `turnover.rs:59` NaN fail-open `1/n` fallback, `monte_carlo.rs:235` multiplicative equity overflow -> `-1` -> NumPy `inf - inf = NaN`.

2. **Live & Analytical Hotspots Solvable Without New Rust (`egm-zoom-out` Cuts)**:
   - `SimilarityScanner`: `73.92 MB` peak RAM spike from `sliding_window_view` eliminated via anchored MASS FFT (`scipy.signal.correlate`, `5.66 MB`, `23.89 ms`, exact match).
   - `TechnicalIndicatorCalculator._compute_all`: `82.75 ms/call` driven by 1,500 redundant `fast_json.dumps` + `loads` roundtrips, `pd.Series.clip()`, and pure-Pandas `AC1_20` (13 FFI calls are only `0.23 ms`).
   - `detect_equal_highs_lows` (`3,338 ms -> 15 ms`), `detect_breaker_blocks` (`972 ms -> <1 ms`), `compute_vwap` (`261 ms -> 0.69 ms`), `detect_candlestick_patterns` (`265 ms -> <0.1 ms`), `_causal_atr_array` (`20.25 ms -> 4.43 ms`), `industry_neutralize` (`1,026 ms -> ~3 ms` via `np.bincount`), `solve_hrp` (`1,395 ms -> 0.87 ms` via SciPy `method="weighted"` WPGMA), `solve_mean_variance` (`2,257 ms -> ~1.3s` via analytical `jac=`).

3. **24/7 Memory & Runtime Hygiene (Non-Rust)**:
   - `session_db_wal.py` still sets `PRAGMA cache_size = -64000` (64 MB/thread) and `mmap_size = 268435456` (256 MB) instead of `-4000` (4 MB).
   - `isolated_harness_candle_sim.py` slices `candles[:i+1]` ($O(N^2)$: `104 ms` @ 5k, `938 ms` @ 15k).
   - `FactorRegistry.compute()`, `log_redactor.py`, `EventBus.get_subscribers()`, and `FlashCrashDetector.on_tick()`.

4. **Research-Scale Rust Kernels (Owner-Approved Wave 3)**:
   - `statistics/rolling_2d.rs`: Column-major 2D rolling kernels (`monika_ts_op_2d_f64`, `monika_ts_pair_2d_f64`, streaming `monika_ts_resi_rsqr_f64`) eliminating Pandas multi-column fallbacks and `7.48 MB` `sliding_window_view` allocations.
   - `portfolio/rewiring.rs`: Zero-allocation `monika_correlation_rewiring_f64` for 303-equity cross-sectional research (`605.90 ms @ 1500x50 -> <10 ms`).

---

## 2. Architectural Decisions & Owner Approvals

| Decision | Chosen Option | Rationale |
| :--- | :--- | :--- |
| **FFI Mechanism** | Retain zero-dep `cdylib` (`monika_core_rs`) + optimized `ctypes` | Direct call = `2.07 µs`; zero external crates; `<5s` offline build via `compat/win_linker.cmd`; Python 3.14 native; preserves CI `100%` `cargo llvm-cov`. |
| **`CandleRingBuffer`** | **Opsi A (Owner Approved)**: Single 48 KB NumPy buffer on tick path | `25.4x` faster (`1.88 µs/tick`), `-50%` RAM, zero raw-pointer `&mut`/`&` UB across `RLock`. |
| **`MonteCarloStressTester`** | **Opsi A (Owner Approved)**: Wire `monte_carlo_simulate_f64` | `511.3x` less RAM (`85.01 MB -> 0.17 MB`), `4.0x` faster; harden `seed=None`, log-equity overflow guard, and statistical parity tests. |
| **Risk & Sizing Math** | Keep Python `Decimal(str(x))` | `AGENTS.md` §5.5 mandate; scalar FFI is `1.66x` slower and loses decimal precision. |
| **`solve_hrp` Linkage** | SciPy `linkage(..., method="weighted")` (WPGMA) | Exact cluster-order match with legacy `_hrp_hierarchical_linkage` (`method="average"` is UPGMA and diverges). |

---

## 3. Execution Waves

```mermaid
flowchart LR
    W0["Wave 0: Rust Safety/O(M*N) Fixes,\nFFI Fast-Path & Unwired Kernels"]
    W1["Wave 1: Live Hot Paths & Vectorized\nNumPy/SciPy (Zero New Rust)"]
    W2["Wave 2: 24/7 Memory & Runtime Hygiene\n(WAL PRAGMA, PrefixView, EventBus, Log)"]
    W3["Wave 3: Research-Scale Rust Kernels\n(rolling_2d.rs + rewiring.rs)"]
    W0 --> W1 --> W2 --> W3
```

- **Wave 0**: Fix `trade_outcome.rs`, `sizing.rs`, `turnover.rs`, `monte_carlo.rs`; optimize `_ffi_loader.py` & `_indicators/_smc/_portfolio/_risk_ffi.py`; revert `position_math.py` to `Decimal`; switch `CandleRingBuffer` to single NumPy buffer; wire `monte_carlo_simulate_f64`, `wma_f64`, `keltner_channels_f64`, `rolling_corr_f64` (AC1), `atr_f64` (`_causal_atr_array`), 1-col `time_series.py`, `rsi_f64` (`connors_rsi2_equity.py`), `find_fvg_f64` (`smc_fvg.py`), `sim_trade_outcome_f64` (`isolated_harness_*`).
- **Wave 1**: `TechnicalIndicatorCalculator` lazy JSON (`include_json=False` for hot cache), `classic.py` NumPy YZ clip, `SimilarityScanner` anchored MASS FFT, `detect_equal_highs_lows` vectorized NumPy, `detect_breaker_blocks` `searchsorted`, `compute_vwap` monotonic `cumsum` reset, `detect_candlestick_patterns` tail-first slicing, `PortfolioOptimizer` WPGMA HRP + analytical `jac=` SLSQP, `industry_neutralize` `np.bincount` + deduplicate 18 `wq_alpha_*` copies.
- **Wave 2**: `session_db_wal.py` `-4000` / no-mmap parity, `_CandlePrefixView`, `FactorRegistry` NumPy post-masking, `log_redactor.py` combined static pre-filter (preserving unconditional `vault.redact()`), `EventBus` weak-ref dispatch cache, `FlashCrashDetector` $O(1)$ monotonic deque.
- **Wave 3**: `statistics/rolling_2d.rs` (`monika_ts_op_2d_f64`, `monika_ts_pair_2d_f64`, `monika_ts_resi_rsqr_f64`) + `portfolio/rewiring.rs` (`monika_correlation_rewiring_f64`) with 100% Rust `#[cfg(test)]` & Python parity tests.

---

## 4. Verification & Acceptance Criteria

All waves are committed atomically (Conventional Commits) and gated against `AGENTS.md` §3.2:
- **Gate 1–4**: `ruff check .`, `ruff format --check`, `lint-imports.exe`, `npx pyright` (`0` new errors).
- **Gate 5**: `coverage run --branch --source=src/monika` with `100%` statement+branch coverage on every modified Python file (`0` `# pragma: no cover`).
- **Gate 6–8, 11, 12**: `cargo check --tests`, `cargo test --offline`, `cargo build --release --offline`, `generate_ast_docs.py --check`, `doctor --offline` (`SYSTEM HEALTHY`), `tests/e2e/`, full `pytest`, and before/after benchmarks.
