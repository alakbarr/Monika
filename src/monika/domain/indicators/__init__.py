"""
Quantitative Indicators, Causal SMC, Microstructure & Alpha Zoo Domain Architecture.

Pure mathematical domain boundary (zero I/O, zero DB/broker/network imports;
enforced by ImportLinter Contract 7):
- Classic & Polars SSOT (`classic.py`, `polars_indicators.py`): Canonical SMA/EMA,
  Wilder ATR/RSI/ADX, Bollinger/Keltner/Donchian, Supertrend, causal Ichimoku,
  VWAP, OBV, CVD, Yang-Zhang volatility, and candlestick/chart pattern math.
- Causal SMC (`smc/`): Modular Fair Value Gaps, causal per-bar ATR Order Blocks,
  fractals/swings with explicit `confirmed_at` lag, BOS/CHoCH, and liquidity sweeps.
- Microstructure & Regime (`microstructure.py`, `order_flow.py`, `regime_detector.py`):
  Fail-closed Rust C-ABI / NumPy VPIN, Kyle's Lambda, Roll Spread, Amihud,
  L2 DOM OBI, Lee-Ready tick CVD, and hysteresis-based SchmittRegimeDetector.
- Pattern Similarity (`pattern_similarity/`): Pure geometric normalization, DTW/cosine
  scanning, and direction-aware MFE/MAE outcome analytics (application orchestration
  lives in `application/services/pattern_similarity/`).
- Primitives & Alpha Zoo (`primitives/`, `alpha_zoo/`): Fail-closed cross-sectional
  and causal time-series primitives plus 272 curated, zero-lookahead formulas across
  `worldquant_101`, `microsoft_qlib_158`, `academic`, and `microstructure`.
"""
