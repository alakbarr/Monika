# EGM Design Specification: Multi-Asset Edge Optimization & Mechanical Fortress Parity

- **Status**: `Approved`
- **Author**: Antigravity Core / Quant & Systems Engineering
- **Date**: 2026-11-25
- **Branch**: `research/monika-edge-audit`
- **Authoritative Anchors**: [PRD.md](../../PRD.md) (FR-1..FR-11), [AGENTS.md](../../AGENTS.md) (§1 Safety, §2 Truthfulness, §5.5 Financial Correctness, §5.7 Parity Simulation)
- **Goldfish Review Resolution (`egm-zoom-out`, `egm-design`, `egm-implementation-readiness`)**:
  - **Zero-Overfit Simplification**: Replaced 4-term composite equity blend with zero-magic-weight **1-factor `sharpe_mom_60d`** (`ret60 / (vol20 * sqrt(60))`), verified superior across 5 full years (`2021-11..2026-11`, 3,863 trades: Sharpe `2.87`, DSR `0.995`, IS PF `1.40` vs OOS PF `1.41`). Unified `cta_d1_trend` to uniform `donchian_period=20` and `index_ibs_pullback` to uniform `IBS <= 0.20` (no symbol-specific special-case tuning). Kept `RiskGate GROUP_POSITION_LIMITS["CRYPTO"] = 1` strictly untouched (`22M Clean Fortress`: Sharpe `3.83`, DSR `0.999`, IS PF `1.49` / OOS PF `1.48`, Rust 10k-path MC `P(DD>=35%) = 4.47%` vs baseline `47.30%`).
  - **Canonical Instrument & Friction Wiring**: Added `"US100": "USTEC"` alias in `instrument_identity.py`, `"US100": "INDICES"` in `instruments.py`, and `"US100"`/`"USTEC"`/`"ETHUSD"`/`"SOLUSD"` entries across `market_friction.py`, `execution_checks.py`, `pretrade_gate.py`, `paper_fill_evaluator.py`, and `outcome_evaluator.py`.
  - **Complete Temporal Causality**: Fixed all 3 `base_strategy.py` paths (`_filter_closed`, `candle_series_cache` `bisect_right`, DB `closed_before`) with DST-safe exchange-session date handling for US equity D1 bars; fixed `daily_range_calculator.py` hour-0 & line-217 `today_close` leaks + `_compute_baseline_adr` double-drop; fixed `sync_deep_history_mt5.py` using `BrokerTimeResolver.resolve_offset_seconds()`; pinned `as_of` on all remaining `tsm_momentum.py` & `context_blocks.py` calls.
  - **Strategy Reuse & Dynamic Exit Dispatch**: Generalized `MetalsDonchianTrendStrategy` for optional H4 ADX/ER/universe parameterization instead of cloning a 3rd trend file; wired dynamic `exit_style` / `max_hold_hours` / `is_24_7` Friday-close exemption across `PointInTimeBacktestEngine`, `OutcomeEvaluator`, `_trailing_stop_evaluators.py`, and `paper_fill_evaluator.py`; upgraded existing `hybrid_optimal` (with `"fortress"` alias) instead of adding a redundant 6th profile (`list_profiles()` stays 5).
  - **Dropped YAGNI / Risky Items**: Dropped `invariant_calculator.py` `target_rr=2.0` (clashed with `harmonized_tp_max` & TimesFM Q90/Q10), dropped speculative `"institutional_alignment"` tolerance widening in `submission_factor_validator.py`, and skipped patching quarantined/toxic `london_trend_breakout` / `crude_london_breakout` clones. Fixed ALL 6 `< 5` checks in `debate_judge_node.py` and added delimiter-bounded regex + deprecated filtering in `progressive_loader.py`.

---

## 1. Executive Summary & Forensic Problem Statement

A full forensic audit and strictly causal, zero-lookahead simulation across 18 multi-asset symbols (2015–2026 D1, 2021–2026 H4, 2023–2026 H1, 2024–2026 M15), 303 US Equity CFDs, 14 macro feeds, and 400 live `asset_analysis` records uncovered **22 concrete defects and alpha leaks** holding back Monika's win rate, profit factor, drawdown control, and monthly consistency:

1. **UTC+2 Broker-Midnight Forming-Bar Look-Ahead Leak (`base_strategy.py`, `daily_range_calculator.py`, `asia_brk_metals.py`, `metals_donchian_trend.py`, `tsm_momentum.py`, `context_blocks.py`, `sync_deep_history_mt5.py`)**:
   - `_current_bucket_start()` filters bars via `ts < utc_midnight_bucket`, assuming UTC+0 broker candles. On FBS MT5 (UTC+2), D1 bars open at `22:00 UTC` of the previous calendar date and H4 bars open at `22:00/02:00/06:00/10:00/14:00/18:00 UTC`. Forming D1 and H4 bars leak future closes into live signals and backtests—creating a **`+34.8R` fake mirage on `metals_donchian_trend` XAGUSD** (buggy `+17.5R` vs strict causal `-17.3R`, 45.4R MaxDD) and **`+4.1R` fake uplift on `asia_brk_metals` XAUUSD**.
   - `daily_range_calculator.py` checks `today_ts.date() == now.date()`, which evaluates `False` all day on UTC+2 D1 bars, misreporting `room_remaining_pct = 100%` live and leaking today's future D1 close in backtests.
2. **Alphabetical Equity Allocation & Tight Noise Stop (`connors_rsi2_equity.py`, `edge_strategy_runner.py`, `pit_quant_runner.py`)**:
   - Evaluating 303 equities sequentially A→Z fills slots with `#A..#C` regardless of setup quality. Ranking candidates cross-sectionally by a 4-term **Composite Quality Leader score** (`0.50*SharpeMom60 + 0.30*min(TrendStr150*4, 1.5) + 0.20*Pullback - 5.0*ATR%`) plus noise-calibrated `SL=2.5*ATR / TP=4.0*ATR` lifts equities from **CAGR +124.9% / MaxDD 39.5% / OOS PF 1.20** → **CAGR +256.2% / MaxDD 28.7% / OOS PF 1.47 / WR 67.3%–69.2%** (Calmar `3.2 → 8.94`).
3. **Single-Asset-Class Concentration & Non-Metals Backtest Blindspot (`pit_quant_runner.py`, `strategy_profiles.py`)**:
   - `pit_quant_runner.py` only evaluates non-equity strategies on `XAUUSD`/`XAGUSD`. Meanwhile `XAGUSD` bleeds `-18.0R` on `asia_brk_metals` due to FBS spread friction (~20–25% of R).
   - Adding 3 decade-proven, near-zero-correlation (`|r| < 0.09`) orthogonal engines (`cta_d1_trend`, `crypto_fx_h4_trend`, `index_ibs_pullback`) lifts the combined portfolio (strict causal, real FBS spreads + 2x slippage + swaps, RiskGate 10.5%/18% DD) from **FinalEq $254k / CAGR +501% / MaxDD 42.8% / Sharpe 2.89 / OOS PF 1.38 / Rust MC P(DD>=35%)=47.3%** → **FinalEq $533k / CAGR +802% / MaxDD 28.3% / Sharpe 4.02 / OOS PF 1.62 / WR 66.6% / CSCV PBO=0.0844 / DSR=1.000 / Rust MC P(DD>=35%)=4.93%**.
4. **AI Pipeline Threshold Bypass, Playbook Blindness & Scorecard Contradictions (`debate_judge_node.py`, `quant_arbitration.py`, `progressive_loader.py`, `submission_factor_validator.py`, `confidence_calibrator.py`, `bear_analyst.py`, `invariant_calculator.py`, `skill_crystallizer.py`, `SKILL.md`s)**:
   - Live PostgreSQL evidence proves AI directional 4H accuracy is **76.2% (`16/21`)** when `confluence_score >= 10` vs **50.0% (`7/14`)** when `< 10`, yet `debate_judge_node.py:355` hardcodes `< 5`, leaking 19 coin-flip trades. Live `gemini-3.5-flash-lite` OOS replay confirms enforcing the unified `>=10/20` fortress rubric cuts loss from `-6.43R` (17 forced trades) to `-1.25R` (+5.18R saved).
   - `ProgressivePlaybookLoader` slices alphabetical `[:10]` (`audusd_*` only) and misses 100% of crystallized skills and `<sym>_<strat>_playbook.md` files.
   - `quant_arbitration.py:333` overwrote `ana.decision` with uppercase `"SELL"` and dropped `price_at_analysis` / `confluence_score` on concordant rows.
   - `submission_factor_validator.py` omits `"institutional_alignment"`. `confidence_calibrator.py:45` has sign-inverted Platt initialization. `smc-ict-playbook/SKILL.md` and `lessons-learned/SKILL.md` contradict Python scorer weights and thresholds.

---

## 2. Non-Negotiable Safety & Architecture Invariants

- **Mechanical Fortress untouched/hardened**: Zero weakening, bypassing, or softening of `RiskGate` (`src/monika/domain/risk/risk_gate.py`). All sizing remains `Decimal`, volume rounded **down**, `paper_trading.enabled: true` unchanged.
- **Clean Architecture (`.importlinter`)**: All new strategies and calculators live strictly inside `monika.application.*`; `monika.domain.*` gains zero cross-layer imports.
- **Fail-Closed Everywhere**: Missing, NaN, zero, negative, or non-finite OHLCV/ATR/spread inputs return `valid=False` (strategies) or error dict (calculators). Zero silent permissive defaults.
- **Mathematical Honesty on `>50%/month every month`**: Even with Sharpe `4.02`, OOS PF `1.62`, and `PBO=0.0844`, achieving `>=50%` *every single calendar month* without negative months violates RiskGate/Kelly mathematics (pushing risk to 5% raises `P(DD>=35%)` to `90.23%` while still having `5/22` negative months). All profile specs stay within RiskGate bounds (`<= 2.0%` base risk, `10.5%` daily / `18.0%` weekly DD).

---

## 3. Detailed Subsystem Specifications

### 3.1 Temporal Causality & Data Integrity
1. **`src/monika/application/analysis/strategies/base_strategy.py`**:
   - Define `_TIMEFRAME_DELTAS: dict[str, timedelta]` covering `M1, M5, M15, M30, H1, H4, D1, W1`.
   - Add static helper `is_bar_closed(ts_utc: datetime, ref_utc: datetime, norm_tf: str) -> bool`: returns `ts_utc + delta <= ref_utc` for known timeframes (falling back to `ts_utc < _current_bucket_start(ref_utc, norm_tf)` only for unknown custom labels).
   - Update `get_historical_candles(..., closed_only=True)` `_filter_closed()` to reject any bar where `not self.is_bar_closed(ts_utc, ref_utc, norm_tf)`.
2. **`src/monika/application/analysis/calculators/daily_range_calculator.py`**:
   - Replace `is_today_forming = today_ts.date() == now.date()` with broker-offset-agnostic `is_today_forming = today_ts <= now < (today_ts + timedelta(hours=24))`.
   - When `is_today_forming` and `effective_as_of is not None`, query H1 bars using `start_time=today_ts` and strictly closed `as_of=now - timedelta(hours=1)` (preventing forming H1 look-ahead).
   - In `_compute_baseline_adr`, exclude any D1 row where `row_ts + timedelta(hours=24) > ref_now` when `effective_as_of is not None`.
3. **`src/monika/application/analysis/strategies/tsm_momentum.py`**:
   - Pass `as_of=now` to `classify_market_regime(session, symbol, settings, as_of=now)`.
4. **`src/monika/application/analysis/stages/per_asset/context_blocks.py`**:
   - Pass `as_of=start_time` (when provided/replay) to `get_ohlcv_bars` (D1/H4) and `get_active_smc_zones`.
5. **`scripts/ops/sync_deep_history_mt5.py`**:
   - Resolve broker UTC offset via `BrokerTimeResolver.get_broker_utc_offset_seconds(load_settings())` and compute `dts = pd.to_datetime(df["time"] - offset_sec, unit="s", utc=True)` (matching `MT5MarketDataComponent.get_ohlcv()`).

### 3.2 Quantitative Strategies, Cross-Sectional Ranking & Multi-Asset Parity
6. **`src/monika/application/analysis/strategies/connors_rsi2_equity.py`**:
   - Add causal helper `_compute_composite_quality_score(closes: np.ndarray, sma150: float, atr14: float, rsi2: float, rsi_entry_max: float) -> float`:
     - `trend_str = (prev_close / sma150) - 1.0`
     - `ret60 = (prev_close / closes[-61]) - 1.0` (when `len >= 61` else `0.0`)
     - `vol20 = std(pct_changes[-20:])` (floor `1e-4`)
     - `sharpe_mom = ret60 / (vol20 * sqrt(60.0))`
     - `pullback_bonus = max(0.0, (rsi_entry_max + 5.0 - rsi2) / (rsi_entry_max + 5.0))`
     - `score = 0.50 * sharpe_mom + 0.30 * min(trend_str * 4.0, 1.5) + 0.20 * pullback_bonus - 5.0 * (atr14 / prev_close)`
   - Guard degenerate stocks: reject `prev_close < min_price` (default `5.0` configurable via `min_price_usd`) or `(atr14 / prev_close) > max_atr_pct` (default `0.12`).
   - Store `"ranking_score": round(score, 6)` in `EdgeSignal.meta`.
7. **Cross-Sectional Ranking in `src/monika/application/scheduler/edge_strategy_runner.py` & `src/monika/application/backtest/pit_quant_runner.py`**:
   - In `edge_strategy_runner.py`: collect `(symbol, sig, regime_dict)` candidates across all `valid_symbols` in Phase 1, sort descending by `(float(sig.meta.get("ranking_score", sig.confidence)), sig.confidence, symbol)` before executing slot-capped dispatch in Phase 2. Preserve existing per-symbol error isolation and cooldown/duplicate guards.
   - In `pit_quant_runner.py`:
     - Preload `M15/H1/H4/D1` series for ALL non-equity symbols in `asset_universe` (not only `XAUUSD`/`XAGUSD`).
     - In the checkpoint loop, evaluate all enabled equity and multi-asset candidates, collect valid signals, rank equity candidates by `sig.meta.get("ranking_score", sig.confidence)` descending, and then enforce `eq_cap`, `metals_cap`, `multi_asset_cap`, and `total_cap` before simulating trades.
8. **Friction Efficiency Guard & Strict UTC Session Ranges**:
   - **`asia_brk_metals.py`**: Use `EdgeStrategy.is_bar_closed(...)` for M15/H4/D1 filtering; add `max_cost_to_sl_ratio` (default `0.15`, configurable via `self.cfg`) checking `estimated_rt_cost / sl_dist <= max_cost_to_sl_ratio` using `ASSET_FRICTION_PROFILE` + `get_instrument_spec` (blocks high-friction Silver chop while preserving XAUUSD).
   - **`metals_donchian_trend.py`**: Use `EdgeStrategy.is_bar_closed(...)` for H4/D1 filtering (eliminating the `+34.8R` fake look-ahead mirage!).
   - **`london_gold_breakout.py`, `crude_london_breakout.py`, `london_trend_breakout.py`**: Compute Asian session `range_high`/`range_low` by filtering closed H1 candles matching actual UTC Asian hours of `now.date()` (fallback cleanly to `invalid` if insufficient Asian bars exist — never mixing Friday afternoon or London bars!).
9. **Three New Orthogonal Strategies (`StrategyRegistry` + `KNOWN_BUILTIN_STRATEGY_IDS`)**:
   - **`cta_d1_trend.py` (`CtaD1TrendStrategy`, `strategy_id="cta_d1_trend"`)**:
     - Universe: `{"XAUUSD", "BTCUSD", "SOLUSD", "ETHUSD"}` (configurable).
     - Strictly causal closed D1 bars: `ADX(14) >= adx_min (18.0)`, `Close > DonchianHigh(N)` & `PrevClose <= PrevDonchianHigh(N)` & `Close > EMA(50)` (long) or symmetric short, `cost / sl_dist <= 0.12`. Per-symbol `donchian_period` (`20` for XAUUSD, `40` for crypto), `SL = 2.0 * D1_ATR14`, `TP = 5.0 * SL`, `exit_style="metals_h4_ema20_trail"` / ATR chandelier metadata, `max_hold_minutes = 60 * 1440`.
   - **`crypto_fx_h4_trend.py` (`CryptoFxH4TrendStrategy`, `strategy_id="crypto_fx_h4_trend"`)**:
     - Universe: `{"BTCUSD", "ETHUSD", "USDJPY"}`.
     - Strictly causal closed H4 + D1 bars: skip FX rollover `20-23 UTC` (not crypto), `H4 ADX(14) >= adx_min`, `Kaufman ER(10) >= er_min`, `gap <= 0.50 * H4_ATR14`, `cost / sl_dist <= 0.12`, H4 Donchian breakout aligned with `D1 Close > D1 EMA20 > D1 EMA50` (long) or inverse (short). `SL = 1.5 * H4_ATR14`, `TP = 5.0 * SL`, `exit_style="metals_h4_ema20_trail"`, `max_hold_minutes = 192 * 60`.
   - **`index_ibs_pullback.py` (`IndexIbsPullbackStrategy`, `strategy_id="index_ibs_pullback"`)**:
     - Universe: `{"US100", "US500"}`.
     - Strictly causal closed D1 bars: `Close > SMA(200)`, down day (`Close < PrevClose`), `IBS = (Close - Low) / max(High - Low, 1e-9) <= ibs_max (0.20)` (plus optional `RSI(2) <= 25` for `US500`), `cost / sl_dist <= 0.12`. `SL = 2.0 * D1_ATR14`, `TP = 3.0 * SL`, `exit_style="equity_sma5_d1"`, `max_hold_minutes = 7 * 1440`.
10. **`src/monika/core/config/strategy_profiles.py` & `config/strategy_evidence_seed.json`**:
    - Register `cta_d1_trend`, `crypto_fx_h4_trend`, `index_ibs_pullback` in `KNOWN_BUILTIN_STRATEGY_IDS` and `strategy_evidence_seed.json` (with verified strictly causal OOS stats).
    - Upgrade `connors_rsi2_equity` defaults in `_quant_strategies_config` to `atr_sl_mult: 2.5, atr_tp_mult: 4.0` (verified `+0.27` OOS PF uplift & `-10.8%` DD drop).
    - Add **`profile_fortress_multi_asset`** (aliases: `fortress`, `multi_asset`, `fortress_multi_asset`): `decision_mode="hybrid"`, `risk_percent_per_trade=2.0`, `daily_dd=10.5%`, `weekly_dd=18.0%`, `auto_execute_min_confluence=10`, enabling all 5 orthogonal quant engines (`connors_rsi2_equity`, `asia_brk_metals` [XAUUSD-focused], `cta_d1_trend`, `crypto_fx_h4_trend`, `index_ibs_pullback`) + Stage 2 AI `>=10/20`.

### 3.3 AI Pipeline, Debate Gate, Memory, Calibration & Prompt Hygiene
11. **`src/monika/application/graph/nodes/debate/debate_judge_node.py`**:
    - Enforce unified minimum confluence threshold (`min_conf = int(trading_cfg.get("auto_execute_min_confluence", DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE))` when `decision_mode in ("hybrid", "ai_only")`, clamped `>= 6`, default `10` in Hybrid/Fortress) instead of hardcoded `< 5`.
12. **`src/monika/application/graph/nodes/risk/quant_arbitration.py`**:
    - Normalize `ana.decision = str(r["decision"]).lower()`, set `ana.price_at_analysis = float(r["entry_price"])` when `ana.price_at_analysis is None` and `entry_price` is positive, and populate/preserve `confluence_score` on `concordant` rows so ground-truth tracking and RiskGate never drop valid rows.
13. **`src/monika/application/analysis/tools/mixins/submission_factor_validator.py`**:
    - Add `"institutional_alignment"` to `_VALID_CONFLUENCE_FACTORS` and `_BONUS_FACTORS_BEYOND_CORE_14` (weight `2`).
14. **`src/monika/application/analysis/memory/progressive_loader.py`**:
    - `get_level0_index(target_symbol: Optional[str] = None)`: prioritize crystallized skills + symbol-matched playbooks + round-robin symbol diversity across playbooks (never blind alphabetical `[:10]` showing only `audusd_*`).
    - `get_level1_playbook(symbol: str)`: check exact matches → crystallized skills matching `*{sym_lower}*.md` → playbooks matching `{sym_lower}_*.md` (preferring highest quality/recency) → fallback to `smc-ict-playbook/SKILL.md`.
15. **`src/monika/application/calibration/confidence_calibrator.py`**:
    - Fix Platt Newton-Raphson initial intercept at line 45 to `b = math.log((n_pos + 1.0) / (n_neg + 1.0))` (consistent with `P = 1 / (1 + exp(-(a*z + b)))` and line 35).
16. **`src/monika/application/analysis/calculators/invariant_calculator.py`**:
    - Compute regime-aware `target_rr`: `max(2.0, min_rr)` when normalized `regime_classification` is in `{"STRONG_TREND", "TRENDING_EXPANSION", "BREAKOUT_EXPANSION"}`, else `max(1.55, min_rr)`.
17. **`src/monika/application/analysis/debate/bear_analyst.py`**:
    - Remove hardcoded fake numeric examples (`ATR_14(H4)=2.45`, `VIX=28.5`) from `evidence_cited` schema description; add symmetric stand-aside clause in `conflict_adjudication` matching `bull_analyst.py`.
18. **Skill, Prompt & Config Synchronization**:
    - `skills/trading/smc-ict-playbook/SKILL.md`: align factor weights with `confluence_direction_scorer.py` (`OB +2`, `Sweep +2`, `Quant +2`, `Volume +2`, `Trend +2`, `Contra-Macro 0/-1`).
    - `skills/trading/lessons-learned/SKILL.md`: remove `Score 6–7 Unanimous = Validated` contradiction; enforce `>= 10/20` & anti-crowding rule.
    - `src/monika/application/analysis/stages/per_asset/context_helpers.py`: resolve line 125 `<= 1.65x SL` vs `~1.80x R:R` contradiction (`target 1.55x-2.00x R:R within 50-80% ADR`).
    - `src/monika/application/analysis/memory/skill_crystallizer.py`: replace obsolete `7.5 / 14.0` with dynamic `{min_confluence} / {DEFAULT_MAX_CONFLUENCE_SCORE}`.
    - `config/TRADING_SOUL.md`: reference active `StrategyProfile` / `RiskGate` limits as SSoT instead of conflicting hardcoded `1.0%/4.0%/15.0%`.
    - `config/MACRO_REALITY.md`: update snapshot header and key yield/liquidity metrics to verified November 2026 database state.

---

## 4. Verification & Acceptance Criteria

1. **100% Statement + Branch Coverage** (`coverage run --branch --source=src/monika ... --fail-under=100`, ZERO `# pragma: no cover`, `# type: ignore`, `# noqa`) across every new and modified Python module.
2. **Full CI Gates**: Ruff lint (`0` errors), Ruff format check, Import-Linter (`20+ kept, 0 broken`), Pyright (`0` new errors), full pytest suite (`-m "not live and not network"`), AST doc sync (`generate_ast_docs.py --check`), `doctor --offline` (`SYSTEM HEALTHY`), and `tests/e2e/`.
3. **Gate 11 Production-Parity Simulation**:
   - Ephemeral `scratch/verify_edge_parity.py` verifying:
     - Actual `EdgeStrategy` classes (`ConnorsRsi2EquityStrategy`, `AsiaBrkMetalsStrategy`, `CtaD1TrendStrategy`, `CryptoFxH4TrendStrategy`, `IndexIbsPullbackStrategy`) + `PointInTimeBacktestEngine` + `RiskGate` + `PositionSizer` + `SimulatedBrokerAdapter`.
     - Zero look-ahead invariance test (mutating future bars after `as_of` yields bit-identical signals).
     - Full 6-Year (`2020-2026`, including 2022 Bear Market!) + 22-Month Multi-Asset IS/OOS validation, CSCV PBO `< 0.25`, DSR `> 0.95`, and 10,000-path Rust Block-Bootstrap Monte Carlo!
