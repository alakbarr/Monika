# Technical Design Document: End-to-End AI Analysis Accuracy & Harness Pipeline Hardening (EGM-018)

> **Document Version:** 1.1.0 (Post-Goldfish Implementation-Ready)
> **Status:** Approved
> **Author:** Antigravity AI Engine & Architecture
> **Date:** 2026-11-16
> **Target Subsystems:** `core/config`, `domain/risk`, `infrastructure/providers`, `infrastructure/llm`, `infrastructure/ml`, `infrastructure/data_ingestion`, `application/agent/harness`, `application/analysis`, `application/scheduler`, `application/backtest`
> **Anchored Invariants:** [PRD.md](../../PRD.md) FR-1..FR-10, NFR-1..NFR-5 & [AGENTS.md](../../AGENTS.md) §1, §2, §3, §5

---

## 1. Executive Summary & Root Causes

Empirical forensic investigation (live `gemini-3.5-flash-lite` end-to-end runs + 12-month walk-forward backtests across 4,257 signals) proved that Monika's main analysis pipeline and research harness suffered from structural defects across four coupled layers:

1. **Multi-Turn Deadlocks & Harness Resilience:**
   - `UnifiedAgentLoop._normalize_llm_response` + `GeminiProvider.run_tool_agent` drop native `thoughtSignature` across OpenAI `tool_calls` and `role="tool"` serialization, split adjacent `role="tool"` turns into separate `user` turns, and fall through the retry loop on deterministic HTTP 400 (`INVALID_ARGUMENT`) up to 5x per key (`generate` L883–906 & `run_tool_agent` L1398–1407), plus omit `self._sticky_session_key = None` on `RateLimitError` in `run_tool_agent` and omit `api_key` in `GeminiRateLimiter.try_acquire`.
   - `UnifiedAgentLoop.run_loop` (`L2050-2054`) instantiates a stateless `fallback_exec = ToolExecutor(session)` per tool call whenever `tool_executor=None` (true for both Stage 1 & Stage 2), wiping `called_tools` and `prefetch_satisfied_tools` across turns.
   - `_DOMAIN_BUDGET_FALLBACKS["trading"]` (`$0.35`, `180.0s`) and `settings*.yaml` (`0.35`) kill multi-turn Stage 1/2 right before `submit_*` execution even on Free-Tier keys. Meanwhile `pricing.py` charges paid prices on `gemini-3.5-flash-lite` unless `is_free_tier` / key tier is respected, while paid-key spillover (`_get_api_key` L285–288) requires dynamic `response.is_paid` re-arming mid-loop.
   - `UnifiedAgentLoop._execute_planned_tool_call` (`L2858`) + `AntiOscillationGuard.evaluate` (`L258-264`) suppress `submit_fundamental_brief` / `submit_asset_analysis` after 2 attempts even when self-correcting deterministic validation rejections (`status == "validation_failed"`).
   - `composite_tools._run_tasks_gather` leaks unawaited coroutines on cancellation and `_record_bundle_tools` marks failed subtools as called; `timesfm_engine.ensure_timesfm_sidecar_running` ignores `enabled=False`, lacks a singleton lock/cooldown, and calls blocking `time.sleep`.
2. **Data Integrity & Split-Brain Quantitative Thresholds:**
   - `fred_treasury_yield.py:67` persists `EUROZONE_REAL_GDP` (`CLVMNACSCAB1GQEA19`, EUR million levels) to `MacroLiquidityCreditMetric` mislabeled `PERCENT_CHANGE`, while `universal_macro_analyzer.py:290` queries `TreasuryYield` (wrong table!) without `seen_tenors` or YoY `%` conversion.
   - `confluence_calculator.py:274, 300` queries `TechnicalIndicator.timeframe.in_(["H4", "H1"])`, silently selecting newer `H1` EMAs instead of `H4`. Pre-`2026-09-13` DB bars lack `TechnicalIndicator` rows, collapsing `atr_val=0` and disabling FVG/OB/S/R scoring & `classify_market_regime`.
   - Split-brain confluence threshold: `unified_threshold_calculator.py:127` caps at `<= 7/20`, while `risk_defaults.py` (`DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE = 7`), `AdaptiveRiskPolicy`, `SingleAssetAnalysisMixin`, `analysis_submission.py`, and `RiskGate._check_analysis_quality_scores` enforce `[6, 8]`. Live-DB walk-forward proof shows scores `8–13` deliver `40.0%–48.7%` 4h accuracy, whereas `score >= 14` (`B3 High-Conviction`) delivers **1.43 PF / 4.49% MaxDD (12M)** and **1.64 PF / 54.55% WR / 65.26% 24hAcc / t=2.37 (OOS 4M)**. Also `FACTOR_POINT_MAP` (`executor.py`) omits `institutional_contrarian_synergy: 2`.
   - `daily_range_calculator.py:212` + `settings*.yaml` (`0.35–0.40 * ADR`) chokes live SL compared to `PointInTimeBacktestEngine`'s `0.75 * ADR` (`42.0%` WR / `19.06%` DD when forced to `0.35`).
3. **Prompt Contradictions, Consensus Paradox & Broken Feedback Loops:**
   - Stage 2 injects `81k–93k` char bundles directly below `"You start with ZERO pre-fetched data"` (`settings*.yaml` sets `stage2_max_bundle_chars: 50000`, `stage2_prefetcher.py:1433` passes `max_tokens: 64000`, `SYMBOL_FETCH_TASKS` pulls 20–25 bars/TF). `Stage2DataBundler` also writes `SystemConfig` & `PatternScreeningCache` unconditionally even in read-only/backtest runs.
   - `prompt_tiers.py:664-666` caps `flash-lite` to `8` tools (`_STANDARD_CHAR_LIMIT=24000`); `fundamental_stage.py:480-483 & 640` skips/resets `prefetch_satisfied_tools` in agentic mode while `brief_submission.py:346, 361` enforces `get_dxy`/`get_vix`.
   - Technical Specialist requires `R:R >= 2.0` vs SSoT `1.5`, all 3 Specialists target `500–600 words` truncated at `900 chars`, and `specialist_council.py` + `fact_sheet.py:324-357` penalize unanimous agreement (`0 pts`) outside narrow extremes regardless of COT/retail crowding.
   - `investment_judge.py:39-65` calls `resolve_regime_weights(original_context)` before reading `fact_sheet["regime_classification"]`, failing to `"unknown"`, and `has_degraded_or_parse_error` omits `_is_fallback`. `bull_analyst.py` forces `wait` into Long advocacy and embeds `'ATR_14(H4)=2.45'`.
   - `cycle_scheduler.py:1291` filters `direction_correct_4h.is_(None)` with lowercase `in_(["buy", "sell"])` and never updates `direction_correct_24h` (`0/400` in DB).
   - `strategy_synthesis_scheduler.py` uses `mean/std * sqrt(252)` without `window_days`, misses `compatible_regimes`/`factor_family` AST checks before compilation, and `PointInTimeBacktestEngine` omits `simulated_positions` / `simulated_daily_pnl` / `as_of` across replay & parity modes.

---

## 2. Locked Owner Design Decisions & Exact Config Contracts

- **A1 — `B3 High-Conviction` (`14/20`) Fail-Closed SSoT:**
  - `src/monika/core/config/risk_defaults.py`: `DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE = 14`, `DEFAULT_CORE_CONFLUENCE_SCORE = 14`.
  - `config/settings.example.yaml`: `trading.auto_execute_min_confluence: 14` (live `config/settings.yaml` safety keys like `paper_trading.enabled` are NEVER altered without explicit owner consent).
  - `unified_threshold_calculator.py`: remove `min(final_threshold, 7)` cap; cap at `DEFAULT_MAX_CONFLUENCE_SCORE` (`20`); `AdaptiveRiskPolicy.get_effective_threshold(session, symbol, as_of=as_of)` resolves against configured base (`14` default when not overridden), never decaying below `[base - 1, base + 1]` (`[13, 15]`) and failing closed (`WAIT`) on stale/missing data.
  - `domain/risk/ports.py` + `domain/risk/evaluators/intelligence_checks.py`: forward `as_of=as_of` into `policy.get_effective_threshold(session, analysis.symbol, as_of=as_of)` eliminating live-row lookahead in backtests. Add `"institutional_contrarian_synergy": 2` and `"institutional_alignment": 2` to `FACTOR_POINT_MAP` (`executor.py`).
- **A2 — Financial Governor (`Free-Tier Unlimited / Paid $1.50 / Preserve 180s`):**
  - Keep existing `180.0s` `max_wall_clock_seconds` fallback for `"trading"` (never reduce to `120s`!).
  - Raise default paid `max_turn_cost_usd` fallback and `settings.example.yaml` (`harness.domain_budgets.trading.max_turn_cost_usd`) from `0.35` -> `1.50`.
  - Reuse `core.analytics.pricing.is_free_tier(...)` at `run_loop` entry AND track `response.is_paid` per turn: if `is_free_tier(...)` is True AND `not getattr(response, "is_paid", False)`, skip USD turn cutoff (enforce only `effective_max_turns` / token budget / wall-clock); if `getattr(response, "is_paid", False)` flips True mid-loop (paid-key failover), immediately re-arm `$1.50` USD governor!
- **A3 — ADR Stop-Loss Harmonization (`0.75 * ADR`) & Horizon (`72h`, `1.8x` target):**
  - `daily_range_calculator.py:212` & `config/settings.example.yaml:76`: set `intraday_max_sl_adr_pct` default to `0.75` (preserving configured `risk_percent_per_trade: 1.0%` via `PositionSizer`), cap `_band_scale_factor` scaled `sl_max` at `<= 0.85 * ADR`, keep `min_tp_ceiling = max(1.50, 1.65) * SL` harmonized inside `0.85–1.55 * ADR` so `BracketOptimizer` & `TimesFM` cones remain consistent, set `stage2_prefetcher.py:1059` label dynamically, and keep `OutcomeEvaluator.__init__` `max_holding_hours = 72` aligned in `settings.example.yaml:628` (`backtest.max_holding_hours: 72`).

---

## 3. Implementation Plan (4 Clean Atomic Phases)

### Phase 1: Provider & Agent Harness Resilience (`commit 1: fix(harness): ...`)
1. **`src/monika/infrastructure/providers/gemini_provider.py`**
   - `_is_transient_error`: return `False` immediately for `status in (400, 404, 422)` or `"invalid_argument"` / `"thought_signature"` in body.
   - `generate` (`L883-906`) & `run_tool_agent` (`L1398-1407`): when `not self._is_transient_error(e)` and not retryable `403`, exit immediately (`raise` in `run_tool_agent`, `return None` in `generate`) instead of falling into remaining retry attempts; clear `self._sticky_session_key = None` on `RateLimitError` in `run_tool_agent`; pass chosen `api_key` into `GeminiRateLimiter.try_acquire(self.model, api_key=api_key)`.
   - `run_tool_agent` (`L1026-1063, 1186-1188`): attach valid non-synthetic `thoughtSignature` (`not startswith("gemini_tool_fallback_", "call_", "toolu_")`) in both `tool_calls` and `role == "tool"` serialization; merge adjacent `gemini_contents` entries sharing the same `role` (`parts.extend(...)`).
2. **`src/monika/application/agent/harness/unified_agent_loop.py`**
   - `_normalize_llm_response` (`L1962-1979`) & assistant serialization (`L3628-3635`): preserve `thoughtSignature` field cleanly on OpenAI `tool_calls` items.
   - `run_loop`: pass a loop-local `loop_executor` (`ToolExecutor(session, self.settings, prefetch_satisfied_tools=prefetch_tools, symbol=target_symbol_ctx, model_name=..., verification_ledger=self.verification_ledger)`) when `self.tool_executor is None and session is not None` without mutating `self.tool_executor` across concurrent calls; wire `loop_executor` cleanly into tool execution & `get_tool_schema`.
   - `resolve_domain_turn_budgets` & loop cost check (`L3362, 3468`): raise paid `"trading"` fallback to `(1.50, 180.0)`; re-use `pricing.is_free_tier(...)` + per-response `getattr(response, "is_paid", False)` so only non-paid free-tier calls bypass the USD ceiling while paid-key spillover enforces `$1.50`.
   - `_execute_planned_tool_call` (`L2858`) & `is_tool_error_payload`: elevate repeat suppression threshold to `>= 4` for `TERMINAL_ACTION_TOOLS`, and treat `"status": "validation_failed"` as `is_error=True` so validation repairs don't poison `seen_signatures`.
3. **`src/monika/application/analysis/tools/tool_guardrails.py`**
   - `AntiOscillationGuard.evaluate` (`L233-264`): allow up to `threshold = max(threshold, 4)` for `("submit_fundamental_brief", "submit_asset_analysis")` and bypass `BatchCycleGuard` blocking when re-submitting terminal submission tools after a validation repair (`>= 4` still protects against infinite loops).
4. **`src/monika/application/analysis/tools/composite_tools.py`**
   - `_run_tasks_gather`: close any un-awaited `inspect.iscoroutine(coro)` tasks in `finally:`; `_record_bundle_tools`: record subtool only when its result dict contains no `"error"`.
5. **`src/monika/infrastructure/ml/timesfm_engine.py`**
   - `ensure_timesfm_sidecar_running`: add `enabled: bool = True` parameter wired from `TimesFMEngine.enabled`, guard spawn with module-level `threading.Lock()` + spawn cooldown (`60s`), and avoid calling directly inside running event loops without `asyncio.to_thread`.

### Phase 2: Data Integrity, Indicators, Calibration & Consensus (`commit 2: fix(analysis): ...`)
1. **`src/monika/infrastructure/data_ingestion/sources/fred_treasury_yield.py` & `src/monika/application/analysis/calculators/universal_macro_analyzer.py`**
   - Update `fred_treasury_yield.py:67` `EUROZONE_REAL_GDP` `unit` to `"EUR_MILLIONS"`.
   - In `UniversalMacroAnalyzer.analyze_g10_macro_divergence`, track `seen_tenors`, query `US_REAL_GDP` and `EUROZONE_REAL_GDP` from `MacroLiquidityCreditMetric` (with `TreasuryYield` fallback for legacy/test rows), sort `DESC`, and compute YoY `%` growth `((latest - prior_4q) / prior_4q) * 100` using the observation closest to `365 +/- 30` days prior (`idx >= 4` / date scan) whenever raw value > `50` or `unit != "PERCENT_CHANGE"`; skip override cleanly (keep benchmark neutral) if `< 2` quarters / invalid base.
2. **`src/monika/application/analysis/calculators/confluence_calculator.py` & `technical_regime_calculator.py` & `analysis_submission.py`**
   - Strict `"H4"` query for `EMA_20` and `EMA_50` (remove `"H1"` from `.in_(["H4", "H1"])`).
   - Reuse **`src/monika/domain/indicators/classic.py`** (`compute_moving_averages`, `compute_rsi`, `compute_atr`, `compute_adx`) in a small helper inside `technical_regime_calculator.py` / `confluence_calculator.py` loading completed `PriceOHLCV <= as_of` whenever `TechnicalIndicator` DB rows are missing (`EMA_50 >= 50` bars, `ADX_14 >= 28` bars), failing neutral (`None`) only if OHLCV itself is insufficient. Update `analysis_submission.py:848-878` to validate `PriceOHLCV` freshness when indicator DB rows are backfilled from OHLCV.
   - Align `cot_aligned` logic uniformly across `direction is None` and `direction is not None`.
3. **`src/monika/core/config/risk_defaults.py`, `unified_threshold_calculator.py`, `domain/risk/evaluators/intelligence_checks.py`, `config/settings.example.yaml`, `executor.py`**
   - Set `DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE = 14`, update `settings.example.yaml`, remove `min(final_threshold, 7)` cap in `unified_threshold_calculator.py:127` (cap at `DEFAULT_MAX_CONFLUENCE_SCORE`), pass `as_of=as_of` from `RiskGate._check_analysis_quality_scores` to `policy.get_effective_threshold`, and add `institutional_contrarian_synergy: 2` + `institutional_alignment: 2` to `FACTOR_POINT_MAP`.
4. **`src/monika/application/analysis/calculators/daily_range_calculator.py` & `config/settings.example.yaml` & `stage2_prefetcher.py` & `confluence_calculator.py`**
   - Set `intraday_max_sl_adr_pct = 0.75` default, cap scaled `sl_max <= 0.85 * ADR`, harmonize `target_tp_min/max`, update `settings.example.yaml` (`intraday_max_sl_adr_pct: 0.75`, `backtest.max_holding_hours: 72`), and replace hardcoded `"35% ADR"` strings in `confluence_calculator.py:615` and `stage2_prefetcher.py:1059`.
5. **`src/monika/application/analysis/stages/per_asset/specialist_council.py`, `fact_sheet.py`, `confluence_calculator.py`, `context_builder.py`**
   - Extend `compute_specialist_consensus_summary(biases, dealing_range_pos=None, retail_long_pct=None, cot_extreme=None)` so unanimous `Tech == Macro == Sentiment` emits `"institutional_alignment"` (`+2` pts) unless `cot_extreme` or directional `retail_long_pct` (`> 70` on bullish, `< 30` on bearish) signals genuine retail crowding. Deduplicate `fact_sheet.py:324-357` to call `compute_specialist_consensus_summary`, and align `context_builder.py` rules.
6. **`src/monika/application/analysis/tools/domain/technical_handlers.py` & `structures_smc.py`**
   - Default `direction: str = "buy", entry_price: float = 0.0` on `get_optimal_intraday_levels`; when `entry_price <= 0`, fetch latest `PriceOHLCV` close safely in handler before failing neutral if absent.

### Phase 3: Prompts, Stage 1/2 Token Economics, Specialists & Debate (`commit 3: fix(prompts): ...`)
1. **`src/monika/infrastructure/llm/prompt_tiers.py`**
   - Exempt `flash[-_]lite` models from `_STRICT_EIGHT_TOOL_TAG_RE` `8`-tool cap (give `14` tool slots); raise `_STANDARD_CHAR_LIMIT` cleanly while preserving `CANONICAL_TIER0_ANCHOR` for Gemini KV caching.
2. **`src/monika/application/analysis/stages/fundamental_stage.py`**
   - Preserve `prefetch_satisfied_tools` when `Stage1Prefetcher` succeeds even in `is_agentic=True` (ensure `Stage1Prefetcher` still populates prefetched summary or `get_macro_rates`/`get_macro_sentiment` subtools flow into `ToolExecutor.effective_called_tools`).
3. **`src/monika/application/analysis/prefetch/stage2_prefetcher.py`, `single_asset.py`, `prompt_assembler.py`, `specialist_pipeline.py`**
   - Trim `SYMBOL_FETCH_TASKS` bar counts (`8-12` bars) and enforce section-budgeted compaction keeping `EFFICIENCY PROTOCOL`, `ADR`, `SMC`, `CONFLUENCE`, `AUTO-PI`, and `TIMESFM` intact below `~14,000` chars (`settings.example.yaml` `stage2_max_bundle_chars: 14000`, `max_tokens=16000`).
   - Add `read_only: bool = False` on `Stage2DataBundler` / `specialist_pipeline` and check `has_prefetched_bundle: bool` in `build_stage2_agentic_prompt` to omit `"You start with ZERO pre-fetched data"` when injected.
4. **`src/monika/application/analysis/stages/per_asset/context_builder.py` & `specialist_pipeline.py`**
   - Align Technical Specialist `R:R >= 1.5`, tighten Specialist target output to `220–300 words`, raise `_distill_specialist_report(max_chars=2000)`.
5. **`src/monika/application/analysis/debate/bull_analyst.py` & `investment_judge.py`**
   - `bull_analyst.py`: remove literal example numbers (`'ATR_14(H4)=2.45'`) and give `"wait"` / `"neutral"` / `"conflict_adjudication"` balanced non-directional evaluation instructions rather than pure Long advocacy.
   - `investment_judge.py`: extend `resolve_regime_weights(original_context, fact_sheet=None)` (read `fact_sheet["regime_classification"]`, `fact_sheet["vix"]`, recognize `impulse|breakout|accumulation|distribution` -> `"trending"`), call after `effective_fact_sheet` resolution, and check `_is_fallback` inside `has_degraded_or_parse_error`.

### Phase 4: Ground Truth Learning Loop, Strategy Synthesis & Backtest Parity (`commit 4: fix(backtest,scheduler): ...`)
1. **`src/monika/application/scheduler/cycle_scheduler.py`**
   - Update `_update_analysis_ground_truth` to query `or_(AssetAnalysis.direction_correct_4h.is_(None), AssetAnalysis.direction_correct_24h.is_(None))` with case-insensitive `func.lower(AssetAnalysis.decision).in_(["buy", "sell"])`, populating both `direction_correct_4h`/`price_4h_after` (`>= 4h`) and `direction_correct_24h`/`price_24h_after` (`>= 24h`) using `H1`/`H4` bars.
2. **`src/monika/application/scheduler/strategy_synthesis_scheduler.py` & `synthesis_validator.py`**
   - Derive Sharpe in `run_backtest_sandbox` using `compute_trade_statistics(returns, window_days=...)` (accepting optional `window_days`, using `window_days_from_trades` in `run_historical_simulation`, returning deterministic fallback when bare `simulated_returns` omits `window_days`).
   - Validate AST `ClassDef` attributes (`strategy_id`, `applicable_symbols`, `compatible_regimes`, valid `factor_family` in `{'trend','momentum','reversal','breakout','volatility'}`, rejecting typos like `compatible_regines`) inside `validate_code_safety_detailed`.
3. **`src/monika/application/backtest/point_in_time_engine.py`**
   - Reuse `conf_res.get("dominant_direction", "neutral")` (eliminating tie->`"buy"` bias); enable `enforce_risk_gate=True` default for full-parity simulation; maintain complete open `simulated_positions` dicts (`symbol`, `direction`, `volume`, `entry_price`, `sl`) + per-day `simulated_daily_pnl` + valid `analysis` (`SimpleNamespace`) across `_run_full_mode`, `_run_replay_mode`, and `_run_langgraph_parity_mode`; align backtest SL/TP with `adr_ctx["target_sl_max_distance"]` / `0.75 * ADR` + `1.8x` R:R.

---

## 4. Verification Checklist (`AGENTS.md §3.2`)

- **Gate 1 & 2 (`ruff`)**: `venv\Scripts\python.exe -m ruff check .` and `ruff format --check <changed .py files>`
- **Gate 3 (`import-linter`)**: `venv\Scripts\lint-imports.exe` (`4 kept, 0 broken`)
- **Gate 4 (`pyright`)**: `npx pyright` (`0 errors, 0 warnings`)
- **Gate 5 & 6 (`pytest`)**: Targeted unit tests per phase + full suite `venv\Scripts\python.exe -m pytest tests -q -m "not live and not network"`
- **Gate 7 (`AST Docs`)**: `venv\Scripts\python.exe scripts/generate_ast_docs.py` + `--check`
- **Gate 8 (`CLI Doctor`)**: `venv\Scripts\python.exe -m monika.interfaces.cli.main doctor --offline` (`SYSTEM HEALTHY`)
- **Gate 11 (`Production-Parity Simulation`)**: Un-monkeypatched `walkforward_12m_proof.py` + live `gemini-3.5-flash-lite` end-to-end verification (`ab_live_fixed.py` parity without patches).
