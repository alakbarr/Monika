# Rust Core Native Migration — v4.2 (Prototype-Validated Specification)

> **Status**: `Approved` | **Target**: `src/monika/core/native/monika_core_rs/`, `src/monika/core/native/`, Waves 0–6
> **Safety**: Preserves Mechanical Fortress (`RiskGate` Decimal-only), fail-closed C-ABI (`ffi_check` + non-generic `ffi_guard_i32`), zero external Cargo dependencies, 100% statement+branch coverage (zero `# pragma: no cover`), and `MONIKA_DISABLE_RUST_ACCEL=1` dual-fallback parity (`PRD.md` NFR-1 & NFR-5).

## Scope & Wave Roadmap
- **Wave 0 (P0 Foundation)**: Vectorized 0-warning `crt_shim.rs` + `ExitProcess(101)`, locale-safe `win_linker.cmd`, `ffi_check.rs`, non-generic `ffi_guard_i32`/`ffi_guard_f64`, purge 5 dead Rust modules/wrappers (`ring_buffer`, `sizing`, `drawdown_guard`), wire `qlib158_factor_count` ABI self-check, fix `xti_pairs_readiness.py` ADF fail-open, xdist `MONIKA_RUST_THREADS=1` guard.
- **Wave 1 (P0 RSS Demolition)**: Pure-Rust GARCH(1,1) (Analytical-Gradient BFGS + Digamma + `vol_q25/75/90`), EVT-GPD (scale-normalized Grimshaw + 128-pt log-geometric grid), ADF (`ceil` + Householder QR) / Ljung-Box / DW, Mean-Variance & HRP (`_quant_ffi.py`).
- **Wave 2 (P0 Live Hot-Path)**: `bind_fast_fn` (`ctypes.c_void_p`) + `as_contiguous_f64`, 4 existing 1D wrappers (`len < window` guard), canonical indicator bundle with local-TZ DST-safe `day_codes_ptr` (`_bundle_ffi.py`), SMC `equal_levels`, `breaker_blocks`, and multi-mode O((N+M)log N) `rasterize_active_masks` (`_smc_advanced_ffi.py`).
- **Wave 3 (P1 Multi-Core & Alpha Zoo)**: `parallel.rs` (`std::thread::scope`, cap 8), thread-invariant per-path `SplitMix64` parallel Monte Carlo, parallel `qlib158`/`rewiring`/`cscv`/`rolling_2d` (+ `ts_skew`), cross-sectional 2D & 27 live 1D factors (`_alpha_ffi.py`).
- **Wave 4 (P1 Backtest, Calibration & Correlation)**: Weekly bootstrap/MC, Platt & Isotonic PAV, Pearson & pandas-exact `pending_decay` EWMA correlation, multi-asset k-way alignment (`_calib_corr_ffi.py`), dual-mode `per_trade_sharpe` guard (`std_ret > 1e-12` in `metrics.rs:161` & `_portfolio_ffi.py:618`), vectorized `_compute_atr14`, flat-array `CandleRingBuffer`.
- **Wave 5 (P1/P2 Text, Security & -175 MB Lazy Adapters)**: Inverted-index `dedup_titles` (27 `_FINANCIAL_SHORT_TOKENS`, 3 `_POLARITY_GROUPS`), Overlap-mean `cluster_lessons`, 0%-FN/0%-FP `log_redactor` & `terminal_prefilter` (`_security_ffi.py`), Aho-Corasick `currency_tags` & `keyword_classify_batch` (`shock>=1 || high>=2 => HIGH`), Unicode emoji strip, `doc_score`, `strip_html_utf8` on `web_search.py:584`, PEP 562 lazy `adapters/__init__.py` & `auth_mcp_adapter.py`.
- **Wave 6 (P1 Pure-Rust Zero-Dep Chart Renderer)**: Pure-Rust RGB8 canvas + 5x7 crisp font + PNG Sub/LZ77/Fixed-Huffman encoder + 1-panel SMC, 2x2 Multi-TF, and column-interpolated equity PNG renderers (`_charts_ffi.py`), PEP 562 lazy `TV_DARK_STYLE`/`DARK_STYLE`, lazy `_workspace_chart_renderer.py`.

## Anti-Patterns Excluded
- Decimal risk/sizing (`RiskGate`, `position_sizing.py`, `position_math.py`, `ev_rr_policy.py`) stay pure `Decimal`.
- `numeric_spans.rs` (0.8x slower than CPython regex), `portfolio_sim.rs` (dynamic equity-dependent rounding), DOM/table BeautifulSoup (`web_search.py:485`, `journal_parser.py:201`), and `monika_qlib158_multi_symbol_f64` (no caller) are excluded.
