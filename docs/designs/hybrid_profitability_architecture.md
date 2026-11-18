# Hybrid (`AI + Quant`) High-Profitability & Execution Parity Architecture

> **Governance Status**: `Implemented` | **Baseline Safety**: `paper_trading.enabled: true`, `allow_hedging: false`, `RiskGate` Fail-Closed
> **Primary Subsystems**: `core/config`, `core/risk`, `core/analytics`, `domain/risk`, `domain/execution`, `application/{analysis,backtest,execution,graph,scheduler}`, `interfaces`, `frontend`

---

## 1. Architectural Problem Solved

Full-year production ablation (`2025-11-17` to `2026-11-17`, 324,892 OHLCV bars, `$10,000` initial equity) identified four structural gaps between backtested alpha and live Hybrid runtime behavior:

1. **Cold-Start Quant Deadlock & Toxicity Leaks:** Stage 2 AI `WAIT` decisions nullified validated cold-start quantitative strategies when `<15` live paper trades existed (`quant_arbitration.py`, `SignalArbitrator`, `StrategyRegistry`), while `EvidenceStore` leaked wildcard/`MULTI(...)` entries across mismatched symbols and unchecked regimes.
2. **Slot-Scoping & Risk-Gate Blind Spots:** Stage 2 persisted `source_strategy_id=None`, triggering legacy veto blocks against orthogonal Gold Core strategies (`asia_brk_metals`, `metals_donchian_trend`, `london_gold_breakout`) while missing unified `compute_r_ratchet_stop` parity, missing `PaperTracker` DB commits on in-progress SL ratchets, and un-upper-bounded `_check_copula_tail_risk` OHLCV queries.
3. **Closed-Bar Lookahead & US Equities Sync:** H1 Quant strategies could read forming bars prior to bucket close, `london_gold_breakout` evaluated prior to `(6, 7, 8, 9) UTC` and lacked full 6-site runtime wiring, and `connors_rsi2_equity` read wrong snapshot keys while `MarketDataScheduler` started NYSE open sync prior to `09:30 ET` cash open.
4. **Profile Leakage & Backtest Drift:** `StrategyProfileService.apply_profile` wrote sparse strategy patches allowing previously enabled strategies to remain active on disk; `PointInTimeBacktestEngine` bypassed `eff_settings`/`eff_sizer`/`eff_gate` in AI steps and missed `H1` preloads; `ReportGenerator` fell back to unleveraged `pnl_pct` when `len(equity_curve) == N + 1`.

---

## 2. Implemented Solution (`hybrid_optimal` Balanced C13)

- **Contracts & Ports (`core/config`, `core/risk`, `domain/risk/ports.py`):**
  - `RiskConfig.ai_risk_multiplier` (`0.1..1.5`), `allow_hedging: false` safety default across `risk_defaults.py` & `settings.example.yaml`, `us_equity_max_concurrent >= 0`.
  - Canonical slot resolver `resolve_effective_strategy_slot` (`AI_DISCRETIONARY_SLOT = "ai_confluence"`), cross-slot hedging guard `find_conflicting_exposure_row`, and shared `compute_r_ratchet_stop()` (`metals_m15_be65`, `ai_r_ratchet`).
  - Domain port `RiskPortRegistry` exposing `unified_threshold_calculator` without breaking clean architecture boundaries.
- **Arbitration & SSoT Execution (`application/{analysis,execution,graph}`):**
  - Strict `EvidenceStore.is_strategy_eligible_to_trade()` (`*`, `MULTI(...)`, ticker match, `is_reliable`, positive gross return & `pf >= 1.0`).
  - Cold-start de-gridlocking for validated Quant strategies + upstream drop of quarantined/unvalidated strategies.
  - Unified `auto_execute_min_confluence` (`10` in `hybrid_optimal`) enforced without edge bypasses or discounts on `ai_confluence`.
  - Unified `ai_r_ratchet` (`+0.85R -> +0.10R`, `+1.35R -> +0.65R`, `skip_trade_plan: true`) synchronized across `ClientOrderEmulator`, `TrailingStopManager` (`clock.now()` + non-paper guard), `PaperTracker` (`sl_modified` commit, strictly exclusive `> sl_time`, SELL Ask/slippage parity), and `OutcomeEvaluator`.
- **Closed-Bar Quant & Profile Governance:**
  - `EdgeStrategy.get_historical_candles(closed_only=True)` stripping forming bars (`timestamp >= cur_bucket`).
  - `london_gold_breakout` evaluated at `(6, 7, 8, 9) UTC` and wired across all 6 runtime modules; `connors_rsi2_equity` (`4` slots @ `[0.50, 0.40, 0.30, 0.25]`) reading D1 `AssetMarketSnapshot` in the `09:30–09:45 ET` NYSE open window.
  - `hybrid_optimal` profile registered in `StrategyProfileService` with explicit `{"enabled": False}` emitted in `build_settings_patch()` for all `KNOWN_BUILTIN_STRATEGY_IDS` and any extra keys on disk, mirrored in `ConfigEditorPanel.tsx`, and matched in `PointInTimeBacktestEngine` & `ReportGenerator`.
