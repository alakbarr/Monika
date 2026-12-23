# Macro-Regime Archetype Council (`hybrid_macro_council`) — EGM Architecture Specification

> **Status:** `Approved` | **Date:** 2026-11-30 | **EGM Audit:** 4-Auditor Zero-Context Goldfish Pass (`Gemini 4 Hydrogen XHigh`: `egm-codebase-details`, `egm-design`, `egm-implementation-readiness`, `egm-zoom-out` — all 34 P0/P1/P2 findings resolved)
> **Owner Sign-Off:** `OPT-A (0.40% AI base risk * JudgeTier)` + honest `PRD.md` contract sync + `paper_trading.enabled: true` default.

---

## 1. Architectural Grounding & Safety Invariants

1. **AI Proposes, Mechanical Fortress Disposes (`AGENTS.md §1`):**
   - The Macro-Regime Council (`ai_engine="macro_regime_council"`, grounded via `src/monika/application/analysis/council/` and orchestrated through the canonical LangGraph debate/per-asset pipeline) runs a structured reasoning pipeline via `ModelProviderGatewayPort` + `GeminiClient(response_schema=...)` + `GeminiRateLimiter` across 8 existing canonical task roles (`stage1_fundamental`, `specialist_technical`, `specialist_sentiment`, `specialist_macro`, `stage2_adjudicator`, `debate_bull`, `debate_bear`, `debate_judge`).
   - It emits a canonical `AssetAnalysis` (`source_strategy_id = decision_source = "macro_regime_council"`) and NEVER talks to broker sockets directly. Every trade passes `ExecutionService` + deterministic `RiskGate`.
2. **Fail-Closed Everywhere:**
   - Missing, stale, `NaN`, zero, negative, or future-dated OHLCV/macro/COT/calendar/spread data strictly returns `REJECT` / `WAIT`.
   - Any LLM error, 429, timeout, or schema/flag hallucination in Agents 1–8 strictly fails closed (`REJECT` / `WAIT`; NEVER auto-executes from deterministic grounding scores without Judge adjudication).
   - Live `check_max_spread` rejects `spread_info.get("error")` or non-positive spreads fail-closed; `spread_cost / tp_dist <= 6%` is enforced across both live and paper modes.
3. **Zero-Lookahead Causality:**
   - All `H1/H4/D1` bars are loaded via `AnalysisDataPort.get_ohlcv_bars(..., closed_before=decision_time_utc)`.
   - CFTC COT queries enforce `report_date <= as_of - 3 days` (Tuesday survey vs Friday 20:30 UTC release).
   - Settled episodic memory queries strictly enforce `closed_at_utc < decision_time_utc`.
4. **Clean Architecture (`.importlinter` & `<= 800 LOC`):**
   - Pure `Decimal` EV-positive R:R policy lives in `src/monika/core/risk/ev_rr_policy.py` (Contract 1 compliant: importable by `core`, `domain`, and `application` without `core -> domain` leaks).
   - Zero new DB tables and zero Alembic migrations: cross-asset Yahoo macro series (`YAHOO_VIX3M`, `YAHOO_VVIX`, `YAHOO_TLT`, `YAHOO_SPY`, `YAHOO_HYG`, `YAHOO_SMH`) and daily Fear & Greed (`CRYPTO_FEAR_GREED`) persist into existing `MacroLiquidityCreditMetric`; Council scorecard & exit metadata persist in existing `AssetAnalysis.confluence_factors_json`.
   - All new modules stay `< 250 LOC` to preserve the `<= 800 LOC` hard ceiling (`test_layer_contracts.py:841`).

---

## 2. Quant `CORE-2` + Macro-Regime Council Parallel Hybrid Contract (`hybrid_macro_council`)

- **`decision_mode = "hybrid"`** keeps **Quant `CORE-2`** (`connors_rsi2_equity` on 303 US Equities + `index_ibs_pullback` on `US100/US500/US30`) **100% active** alongside `MacroCouncilRunner` (35 symbols across 5 non-correlated asset pillars: `10 Indices`, `5 Metals`, `2 Energy`, `2 Crypto`, `16 FX_Crosses`).
- **Isolated Slot & Risk Budgets:**
  - `max_concurrent_positions: 17` (`us_equity_max_concurrent: 6`, `index_ibs_max_concurrent: 3`, `ai_council_max_concurrent: 8`) under shared `max_portfolio_heat_pct: 14.0%`, `max_daily_drawdown_percent: 5.0%`, `max_weekly_drawdown_percent: 10.0%`, `allow_hedging: false`.
  - Quant `CORE-2`: `1.5%` base risk (`slot_decay_weights [1.0, 0.80, 0.65, 0.55, 0.45, 0.40]`), global **`min_rr_ratio >= 1.50` untouched**.
  - Macro Council (`OPT-A`): **`0.40%` base risk** × `JudgeTier` (`HIGH 1.00x / STANDARD 0.85x / CAUTIOUS 0.65x`), pure `CAP8` (`cluster_cap: 2` scoped per leg, 2h symbol dedup, 1h post-exit cooldown), **strategy-scoped EV-positive `min_rr_ratio >= 0.20`** using **server-derived `p_cal`** per `(asset_class, archetype_id)` + `spread_cost / tp_dist <= 0.06`.
  - **US3 Index Overlap (`{US100, US500, US30}`):** `index_overlap_policy: "quant_priority_exclusive"` + Council strictly **LONG-only** on US3 + `[08:55, 09:45] ET` quiet window so `index_ibs_pullback` (`09:30–09:40 ET`) keeps 100% race-free priority.
- **Deterministic Fixed-Horizon Exit (`FIXED_HORIZON_MODE = "macro_council_fixed_horizon"`):**
  - `120h` max hold for TradFi (`Indices`, `Metals`, `Energy`, `FX_Crosses`), `72h` for `Crypto` (`BTCUSD`, `ETHUSD`), fixed ATR SL/TP (`H4_W85`: `3.20/0.70 H4_ATR`, `H4_W82`: `2.90/0.75 H4_ATR`, `H1_W85`: `3.20/0.70 H1_ATR`).
  - Exempt from generic ATR trailing / BE / `near_tp_lock` (`order_emulator.py`), `ai_r_ratchet` (`analysis_submission.py`), `TradePlan` TP1 partial closes (`skip_trade_plan=True`), LLM exit review (`position_exit_reviewer.py`), non-emergency Friday close (`_guardian_threat_friday.py`), and `close_before_news` (`position_guardian.py`). Enforced at bar/tick level in both live MT5 (`_trailing_stop_evaluators.py`, independent of `trailing_stop.enabled`) and Paper (`paper_fill_evaluator.py`, `outcome_evaluator.py`).

---

## 3. Empirical Validation Summary (Verbatim)

- **7-Year Unified Portfolio Backtest (`2020-01-01..2026-11-23`, `$10,000` start, `OPT-A`):**
  - `1.0x` costs: `7/7` positive years (all double-digit `+14.7%..+48.6%`), `8,182` trades (`22.75/w`), `WR 81.59%`, `PFw 1.328`, `+454.4%` (`CAGR +28.2%`), `Max MTM DD 10.8%`, `Sharpe 2.38`, `Calmar 2.61`, `24/28` green quarters, cross-leg `monthly_rho = -0.0189`, Quant retention `99.7%` (`index_ibs 100.0%`), `0` Daily/Weekly DD breaker triggers.
  - `1.5x` simultaneous cost stress on both legs: `7/7` positive years, `+277.4%` (`CAGR +21.2%`), `Max MTM DD 11.9%`, `Sharpe 1.87`, `Calmar 1.79`, `23/28` green quarters.
  - 10k 5-day block bootstrap: `P(CAGR > 0) = 1.0000`, `P(DD > 20%) = 0.93%` (`1.0x`) / `3.37%` (`1.5x`).
- **Live 8-Agent LLM Integrity (`175/175` evaluations, Gemini `3.5-flash-lite` + `3.1-flash-lite` 4:4):** `0` errors, `0` flag hallucinations, `0` OOB, `0.0` score drift, `100.0%` Judge rubric agreement; blind `2019-06` live CAP8 replay `WR 83.33%`, `PF 1.332`, `1.5x PF 1.255`.
- **Blind `2018–2019` Holdout (Caveated Half-Universe):** `2/2` positive years at `1.0x` (`+13.0%`, `Sh 0.91`, `DD 8.4%`, beating both standalone legs); `1/2` years at `1.5x` (`+7.6%`, `PFw 1.122`, `DD 8.6%`) with 0 late-2019 equity signals (`ATR% < 3%`) and 22/35 active broker M15 symbols.

---

## 4. Decoupled Global Macro Brief, Runtime Hardening & Full 8-Agent Audit Architecture

1. **News & Weekend Exemptions Without Suppressing Macro Monitoring:**
   - `_news_responder.py` parses Noul `threatens_positions` safely (`YES`/`TRUE`/`HIGH` vs `NO`), exempts fixed-horizon / `macro_regime_council` / `equity_sma5_d1` positions from breaking-news BE tightening and Friday weekend close/BE (`_cycle_maintenance.py`), and skips classic Stage-2 `PerAssetStage` triggers in `NewsWatcher`, `PostReleaseAnalyzer`, and `TriggerChecker` while preserving breaking alerts, Chronicle/Digest updates, emergency `PositionGuardian`, and Stage-1 `patch_brief`.
2. **Decoupled Recovery, TimesFM Cache Reuse & Shared Cycle Cache:**
   - `AgentRecoveryComponent` separates stale Global Macro Brief recovery (`recovery_global_macro_brief`) from trading cycle catch-up; `CycleScheduler._pre_cycle_setup` passes `respect_cache_ttl_hours=3.5` to `TimesFMEngine.generate_and_store_universe_forecasts`; `MacroCouncilRunner` reuses `scheduler._macro_council_stage1_cache` (6h UTC bucket).
3. **Decoupled 3x/Session Institutional Global Macro Brief (`MacroBriefScheduler`):**
   - Scheduled on `trading.schedule.global_brief_times_local` (`["07:00", "15:00", "20:00"]` WIB for Asia, Europe, US sessions) under an independent `_brief_lock`, injecting 5-pillar macro grounding (`FED_NET_LIQUIDITY`, `HY_OAS`, `VIX/VIX3M`, `DXY/SPY`, `COT/F&G`) and TimesFM H1 quantile/volatility summaries (`council_macro_context.py`) into Stage 1 setup and `FundamentalBrief.structured_json`.
4. **Full 8-Agent Audit Persistence & Observability Surfaces:**
   - Both approved and rejected Council candidates persist full 8-agent specialist/adjudicator/debate/grounding traces in `AssetAnalysis` with observational `brief_id` lineage (exempt from stale-brief execution rejection), exposed across `GET /api/v1/brief`, `GET /api/v1/briefs`, `POST /api/v1/brief/refresh`, enriched `DecisionDossier`, Dashboard `MacroBriefPanel` + `DossierStagesView`, and Telegram `/brief` (`/brief refresh`).
