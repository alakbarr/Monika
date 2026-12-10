# Project Requirements Document (PRD): Monika

**Document Version:** 1.0.0
**Project Status:** Active Quantitative Research & Production Development
**Primary System Role:** Domain-Specific Trading Agent Harness & Multi-Agent Execution Framework for MetaTrader 5 (MT5)
**Execution Runtime:** MetaTrader 5 (Windows Native IPC & Linux Wine/Docker RPC Bridge)
**Database Backend:** Dual-Tier: PostgreSQL 16+ (Asyncpg + SQLAlchemy 2.0 + Alembic Migrations) & Canonical SQLite (WAL Mode via aiosqlite)
**Cognitive Architecture:** Hybrid Decision & Generation Engine (Decision Model Fast-Reflex + Generation Model LangGraph StateGraph Synthesis)
**Author & Maintainer:** Saiful Akbar & Contributors

---

## 1. Executive Summary & Vision

### 1.1 What is Monika?
**Monika** is an institutional-grade, domain-specific **Trading Agent Harness** and multi-agent execution framework designed for quantitative financial research, algorithmic market analysis, and automated trade execution on **MetaTrader 5 (MT5)**.

Rather than relying on naive single-prompt LLM execution or rigid, static indicator-based Expert Advisors, Monika implements a decoupled, multi-stage architecture:
1. **Perception & Macro Ingestion:** Automated scraping and structured parsing of macroeconomic calendars, central bank communications (Federal Reserve, ECB, BOJ, BOE, Bank Indonesia), breaking news feeds, and sentiment matrices.
2. **Deterministic Microstructure & Alpha Zoo:** Exact mathematical computation of Classical Indicators, Smart Money Concepts (SMC), Liquidity Sweeps, Order Blocks, Fair Value Gaps (FVG), Extreme Value Theory (EVT) tail risk, and 272 curated quantitative factor formulas (WorldQuant 101, active Qlib 154, 13 Academic & 4 Microstructure alphas), supplemented by optional Google TimesFM 3.0 deep forecasting.
3. **Hybrid Decision & Generation Reasoning Architecture:**
   - **Decision Model (Fast-Reflex):** Sub-second rule-based and categorical reflex filters, session timing gates, realtime news escalations, and position safety guards.
   - **Generation Model (Cognitive Synthesis):** Multi-agent dialectical adversarial debates (Bull vs. Bear specialists) adjudicated by an impartial Investment Judge on a stateful LangGraph StateGraph.
4. **Mechanical Capital Fortress (`RiskGate`):** An unbypassable mathematical validation layer enforcing over 30 non-negotiable deterministic risk checks across execution, portfolio, market, and intelligence dimensions, position sizing (Kelly / Volatility Parity), slippage budgets, and emergency circuit breakers.
5. **Resilient Execution & Dead-Man's Switch:** Dual-layer broker bridge pairing native Python IPC with a compiled MQL5 Expert Advisor (`AIAgent_EA.mq5`) monitoring independent heartbeat pulses to guarantee emergency position protection in the event of Python runtime failure.
6. **Continuous Learning & Model Benchmarking:** Closed-loop crystallization of winning strategies into executable playbooks, accompanied by the **Alpha Arena** tournament engine and multi-layer benchmark harness.

### 1.2 The Core Concept: Why an "Agent Harness"?
In advanced artificial intelligence engineering, an **Agent Harness** is the specialized runtime substrate that equips, constrains, isolates, and monitors an autonomous agent.

Large Language Models (LLMs) are probabilistic, non-deterministic, and prone to hallucinations. In financial markets, granting an unconstrained LLM direct access to broker order sockets is unacceptable. Monika provides the harness:
- **Perception Harness:** Pre-fetches, cleans, deduplicates, and structures live market quotes, economic calendars, and news feeds before the LLM ever inspects them.
- **Cognitive Harness:** Orchestrates multi-agent discourse through deterministic state machines, enforcing distinct personas (Macro Analyst, Technical Specialist, Bull Debater, Bear Debater, Investment Judge).
- **Safety Fortress Harness:** Enforces immutable mathematical boundaries (hard daily drawdown ceilings, volatility-adjusted position sizing, news event blackout windows, and circuit breakers). The AI can only *propose* a trade hypothesis; only the mechanical backend can *dispose* and execute it.
- **Security & Sandbox Harness:** Sandboxes tool executions with SSRF protection, prevents prompt injection, secures host credentials, and snapshots environment variables.
- **Evaluation Harness:** Provides zero-lookahead backtesting, Walk-Forward Optimization (WFO), Deflated Sharpe Ratio (DSR) analysis, and multi-model benchmark evaluation (Alpha Arena).

---

## 2. Core Architectural Principles

Monika is engineered around five immutable pillars:

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                          MONIKA CORE PHILOSOPHY                             │
├─────────────────────────────────────────────────────────────────────────────┤
│  1. "AI Proposes, Mechanical Fortress Disposes" (Fail-Closed Architecture)  │
│  2. Strict Separation of Concerns (Cognitive Reasoning vs. Exact Math)      │
│  3. Capital Preservation as the Primary Directive (Survival > Profit)       │
│  4. Comprehensive Auditability & Persistent Memory (Every Token & Ticket)   │
│  5. Hybrid Architecture (Decision Model Reflexes + Generation Debate)      │
└─────────────────────────────────────────────────────────────────────────────┘
```

1. **"AI Proposes, Mechanical Fortress Disposes"**: AI agents produce structured proposals (`SubmitAssetAnalysisSchema`), never direct broker orders. Every proposal must pass mathematical validation through `RiskGate` before reaching the broker execution bridge.
2. **Separation of Concerns**: Indicators (ATR, RSI, Moving Averages), structural zones (Fair Value Gaps, Swing Pivots), microstructure toxicity/impact metrics (VPIN, Kyle's Lambda, Tick CVD), and position lot sizes are computed strictly by deterministic Python/NumPy modules and the zero-dependency Native Rust C-ABI Accelerator (`monika_core_rs` via `src/monika/core/native/rust_bridge.py`, with 100% parity vectorized NumPy fallback). The LLM is never permitted to calculate lot sizes or pip measurements mentally.
3. **Capital Preservation Above All**: Protecting trading capital takes precedence over generating alpha. If market conditions are ambiguous, volatile, or anomalous, the correct and praised action is `WAIT` or `NO TRADE`.
4. **Comprehensive Auditability**: Every prompt payload, tool execution, token expenditure, debate argument, judicial verdict, and broker order ticket is permanently logged into PostgreSQL.
5. **Hybrid Decision & Generation Architecture**: High-frequency reflexive responses (fast news reaction, hard session cutoffs) are handled by Decision Models, freeing Generation Models (LangGraph) for deliberate, multi-turn macroeconomic and technical synthesis.

---

## 3. End-to-End System Architecture

```mermaid
flowchart TD
    subgraph PerceptionTier ["1. Perception & Ingestion Tier"]
        DataSources[Market Data, News RSS, Calendars, Central Banks]
        DataSources --> MacroIngest[Macro & News Ingestion Engine]
        DataSources --> MicroCalc[Deterministic Microstructure & Alpha Zoo]
    end

    subgraph HybridCognitionTier ["2. Hybrid Decision & Generation Reasoning Tier"]
        MicroCalc --> DecisionEngine[Decision Model: Fast-Reflex Engine]
        MacroIngest --> Stage1[Stage 1: Macroeconomic Grounding]
        MicroCalc --> Stage2[Stage 2: Tactical Asset Synthesis]
        Stage1 --> Stage2
        Stage2 --> Specialists[Technical & Sentiment Specialists]
        Specialists --> Debate[Bull vs. Bear Dialectical Debate]
        Debate --> Judge[Investment Arbitration Judge]
        Judge --> OutputVerifier[Output Verifier & Coordinate Snapping]
    end

    subgraph FortressTier ["3. Deterministic Safety Fortress Tier"]
        OutputVerifier --> RiskGate{Deterministic RiskGate}
        DecisionEngine -. Quick Guard .-> RiskGate
        QuantRunner[Quantitative Edge Strategy Runner] --> SignalArb[Signal Arbitrator]
        SignalArb --> RiskGate
        RiskGate -- Breached --> Reject[Proposal Rejected & Audit Logged]
        RiskGate -- Approved --> Sizer[Volatility & Kelly Position Sizer]
        Sizer --> PortfolioOpt[Portfolio Optimizer & Correlation Cap]
    end

    subgraph ExecutionTier ["4. Broker Execution & Observability Tier"]
        PortfolioOpt --> ExecService[Execution Service & Idempotency Guard]
        ExecService --> MT5_IPC[Native MetaTrader 5 Python IPC]
        ExecService --> EA_Bridge[MQL5 Expert Advisor<br/>Heartbeat Dead-Man Switch]
        MT5_IPC --> Broker[(Broker Execution Book)]
        EA_Bridge --> Broker

        Broker --> Postgres[(PostgreSQL 16+ Database)]
        Postgres --> Dashboard[React 19 Web Dashboard]
        Postgres --> TUI[Textual Terminal UI]
        Postgres --> TeleBot[Telegram Bot & Omnichannel Gateway]
    end
```

---

## 4. Functional Requirements (FR)

### FR-1: Macroeconomic Grounding, News Ingestion & Central Bank Intelligence
- **FR-1.1 (Macro Calendar Monitoring):** Programmatic ingestion of global economic releases (CPI, PPI, NFP, Unemployment, GDP, Retail Sales, Rate Decisions).
- **FR-1.2 (Active Event Poller):** Increases polling frequency around tier-1 events to capture actual reported metrics within seconds of public release.
- **FR-1.3 (Post-Release Settlement Filter):** Enforces a configurable settlement blackout window ($\pm 15$ minutes) around high-impact announcements to avoid erratic broker spreads and slippage. Evaluates *economic surprise* (`actual` vs `forecast`) upon settlement.
- **FR-1.4 (Central Bank Intelligence):** Dedicated scrapers and parsers for monetary policy statements, speeches, and minutes from the Federal Reserve, ECB, BOJ, BOE, and Bank Indonesia (`bank_indonesia.py`, `central_bank_doc_scraper.py`).
- **FR-1.5 (Thematic News Clustering, Multi-Source Ingestion & Sentiment):** Deduplicates and clusters headlines across 23 RSS feeds (FinancialJuice, OilPrice/EIA Energy, BIS, ZeroHedge, Al Jazeera, ActionForex, The Block, Bloomberg, Dow Jones, WSJ, MarketWatch, FXStreet, ForexLive, Investing.com, Reuters, CNBC, FT, CoinDesk, and 5 central bank official feeds), public Telegram OSINT channels (`t.me/s/`), X/Twitter watchlists, Kitco, and multi-asset TradingView feeds (`priority: low`), computing entity-level sentiment and macro threat indexes; global stablecoin liquidity flows (`DefiLlamaStablecoinFetcher`) complement crypto derivatives context.
- **FR-1.6 (Fail-Closed Macro Divergence):** `UniversalMacroAnalyzer` evaluates G10 rate/growth/inflation differentials strictly from DB-backed `MacroDataPort` series, failing closed (`data_unavailable`) when central bank rates are absent.

### FR-2: Microstructure, Quantitative Indicators & Alpha Zoo
- **FR-2.1 (Classical Quantitative Indicators & Chart Workspace SSOT):** Deterministic computation of SMA-seeded EMAs, SMAs, WMAs, Wilder RSI (14), Wilder's ATR (14), ADX/DI (14), Bollinger Bands, Keltner/Donchian Channels, Supertrend, causal Ichimoku (no negative-shift look-ahead), rolling/cumulative VWAP, CVD, Yang-Zhang volatility, and Average Daily Range (ADR) unified across `monika_core_rs` C-ABI, `polars_indicators.py`, and `classic.py`, plus exact TypeScript frontend math parity (`chartIndicatorsClientMath.ts`) and shared preset definitions (`config/workspace_presets.json` via `WorkspaceChart` service). `TechnicalIndicator` / `TechnicalIndicatorCalculator` stay pure-domain with persistence and delta-checking orchestrated by `TechnicalIndicatorService`.
- **FR-2.2 (Causal Smart Money Concepts / SMC):** Modular `domain/indicators/smc/` package (`models`, `swings`, `fvg`, `order_blocks`, `structure_breaks`, `advanced`):
  - Swing Highs and Swing Lows (Fractal pivots accelerated via `monika_core_rs` C-ABI `find_swings_f64` and `find_swing_pivots_f64` with vectorized NumPy fallback and explicit `confirmed_at = timestamps[i + n]` lag).
  - Break of Structure (BOS) and Change of Character (CHoCH).
  - Fair Value Gaps (FVG) and causal per-bar ATR Order Blocks tracked by mitigation state (unfilled, partially filled, mitigated) with candle delta-checking (`MarketStructureService`).
  - Liquidity Pools (buy-side and sell-side liquidity clusters and sweeps).
- **FR-2.3 (Alpha Zoo, Fail-Closed Microstructure & Pattern Similarity):**
  - **Active Curated Catalog (272 Formulas):** WorldQuant 101 (`wq_alpha_001.py`–`wq_alpha_101.py`), active Qlib 154 features (`microsoft_qlib_158/`), 13 Academic quant/statistical factors (`academic/`), and 4 Microstructure flow factors (`microstructure/`), loaded from external SSOT (`data/alpha_catalog/factors.json` via `infrastructure/catalogs/AlphaCatalogLoader`) and executed via causal 1D/2D primitives (`domain/indicators/primitives/`) that raise `CrossSectionRequiredError` instead of leaking `axis=0` time-series distributions into cross-sectional operators.
  - **Fail-Closed Microstructure & Regime Hysteresis:** Native Rust C-ABI (`monika_core_rs`) and vectorized NumPy computation of VPIN (fractional bucket slicing, returning `NaN` on empty/zero-volume data), Kyle's Lambda rolling OLS price impact, Lee-Ready Tick-Rule CVD (fail-closed on zero volume), DOM L2 OBI (MT5 I/O isolated in `infrastructure/brokers/mt5_order_flow_adapter.py`), Roll Effective Spread, Amihud Illiquidity, and stateful `SchmittRegimeDetector` hysteresis (non-disarming on mid-crisis `NaN`/dropout).
  - **Pattern Similarity Split:** Pure geometric normalization, DTW/cosine scanning, and direction-aware outcome analytics reside in `domain/indicators/pattern_similarity/`, while asynchronous multi-timeframe matching, keyed context scoring, and concurrent web/LLM context verification reside in `application/services/pattern_similarity/`.
  - **Polars Adoption & High-Throughput Matrix Bridge (`core/dataframe/polars_bridge.py`):** Apache Arrow columnar memory backend for vectorized indicator calculation, zero-copy multi-asset dataframe alignment, and zero-lookahead backtest stepping.
- **FR-2.4 (Deep Volatility Forecasting):** Optional integration with **Google TimesFM 3.0** generating forward-looking quantile volatility bounds ($q_{0.1}$ to $q_{0.9}$) for intraday boundary guidance.
- **FR-2.5 (Custom Indicator Quantitative Fortress & Confined Sandbox):** Persists validated user/agent Python indicators (`custom_indicators` table via `0008_custom_indicators`) through AST/symtable guards blocking disallowed imports, negative `.shift(-k)`/`.roll(..., -k)`/reverse `[::-k]` lookahead, and SHA-256 input DataFrame mutations; runs Win32 Job Object `-I` confined subprocess execution (`run_custom_indicator_confined`), Dual Invariance anti-lookahead/repainting proof, 3-way split + walk-forward Wilson LCB/Brier/ECE calibration with Honest Feasibility Stop, `.mq5` scaffold export, and Chart Workspace integration (`manage_custom_indicator`).

### FR-3: Multi-Agent Adversarial Debate & Cognitive Synthesis
- **FR-3.1 (Stateful Graph Workflow):** Governed by LangGraph StateGraph connecting prefetch, macro grounding, tactical screening, specialist debate, risk gating, and execution nodes.
- **FR-3.2 (Adversarial Bull & Bear Specialists):** Candidate setups passing initial filters are debated across structured rounds by adversarial personas identifying structural flaws, liquidity traps, and counter-trend risks.
- **FR-3.3 (Judicial Arbitration, Brier Calibration & Confidence Scoring):** An impartial `InvestmentJudge` evaluates debate transcripts against empirical price structure using rolling per-agent Brier credibility (`AnalystBrierLedger`), emitting a calibrated confidence score ($0.0$ to $1.0$) refined via Asymmetric Brier-Weighted Ensemble v2 (`0.72 * gemini-decision-1 + 0.28 * opencode/jev-1.13-free`, fail-closed single-model bypass elimination, temperature smoothing) and model-specific out-of-sample CV Logit/PAV calibration (`ConfidenceCalibrator`, OOS Brier + ECE gates). Adversarial Debate Evidence Auditing runs a semantic Decision pre-check (`has_ungrounded_claims` / `has_factual_fabrication`) plus telemetry cascade (`p >= 0.75` or contradictory numeric variance -> `verify_claims -> judge`) before final scoring. Portfolio synthesis optionally applies 1-pass thematic crowding pre-triage scaling size adjustments downward only (`<= 1.0`, never overriding `RiskGate`). Projections below configured thresholds (e.g., $0.70$) are discarded.
- **FR-3.4 (Deterministic Coordinate Snapping & Fail-Closed Schemas):** The `OutputVerifier` automatically snaps classic LLM-proposed price coordinates to exact, verified swing pivots, order blocks, or FVG boundaries, rejecting proposals violating geometric invariants (e.g., stop loss on wrong side of entry). `SubmitAssetAnalysisSchema` and `SubmitFundamentalBriefSchema` enforce explicit risk, invalidation, and priced-in fields without auto-fabricating missing parameters. Deterministic closed-bar ATR brackets emitted by `MacroCouncilRunner` (`source_strategy_id="macro_regime_council"`) preserve their exact ATR SL/TP geometry (exempt from pivot snapping, ADR band clipping, and `BracketOptimizer` TP expansion) while still passing strict finite/direction/stops-level/EV-positive validation fail-closed.
- **FR-3.5 (Signal Arbitration Governance):** Allowed `decision_mode` values are `"hybrid"`, `"quant_profile"`, and `"ai_only"` (default `"ai_only"` on clean installs), and allowed `trading.ai_engine` values are `"classic_confluence"` (default) and `"macro_regime_council"`. In `"hybrid"` and `"ai_only"`, `SignalArbitrator` preserves an LLM `WAIT`/`AVOID`/opposite stance against unvalidated or experimental signals without TimesFM directional confirmation ($|skew| \geq 0.20$), while validated cold-start strategies eligible in `EvidenceStore` are exempt from both upstream `WAIT` nullification and the 15-trade incubation deadlock; quarantined/unvalidated strategies are filtered upstream. Classic Stage 2 AI discretionary trades canonicalize to `source_strategy_id="ai_confluence"`, share unified `compute_unified_confluence_threshold` resolution via `RiskPortRegistry` and `debate_judge_node`, enforce cross-slot `allow_hedging: false` netting across `Order`/`Position`/`PaperTradeRecord`, and execute deterministic `ai_r_ratchet` trailing (`compute_r_ratchet_stop`) under bounded `ai_risk_multiplier`. In `"quant_profile"` and `"hybrid"` modes, deterministic validated strategy profiles (`StrategyProfileService`: `hybrid_macro_council`, `hybrid_optimal` [alias `fortress`], `profile_a_conservative`, `profile_b_optimal`, `profile_c_low_dd`) execute strictly causal broker-offset-agnostic closed-bar orthogonal strategies (`connors_rsi2_equity` with 1-factor `SharpeMom60` or `atr_pct` cross-sectional ranking plus optional fail-closed `spx_rsi2_max`/`min_atr_pct`/`max_open_gap_atr` filters, `asia_brk_metals`, `metals_donchian_trend`, `cta_d1_trend`, `index_ibs_pullback` on US100/US500/US30 with optional `rsi2_max`/`max_open_gap_atr`, `london_gold_breakout`; `hybrid_optimal` and `hybrid_macro_council` enable only the OOS-proven `connors_rsi2_equity` + `index_ibs_pullback` core at 1.5% risk, 5% daily / 10% weekly drawdown) under full `RiskGate` fortress enforcement with explicit profile `enabled: false` isolation on disk (`AtomicConfigWriter`). When `hybrid_macro_council` (`ai_engine="macro_regime_council"`) is selected, the isolated 8-agent `MacroCouncilRunner` runs in parallel with Quant `CORE-2` across 35 multi-asset symbols (5 non-correlated pillars: Global Indices [LONG-only on US100/US500/US30 with `08:55–09:45 ET` quiet window and `quant_priority_exclusive`], Metals, Energy, Crypto, FX Crosses) using split Tailwind/Risk `responseSchema` contracts (zero-drift, fail-closed on any LLM error/429), shared 6h UTC Stage-1 council caching on the cycle scheduler, `0.40%` base risk × Judge tier (`1.00/0.85/0.65`), isolated pure `CAP8` (`max 8`, cluster cap `2`), and deterministic `macro_council_fixed_horizon` exits (`120h` TradFi / `72h` Crypto, exempt from `ai_r_ratchet`, generic ATR trailing, breaking-news BE SL tightening, Friday weekend close/BE, and non-emergency premature close). All approved (`decision="buy"/"sell"`) and rejected (`decision="avoid"`) Council candidates persist full 8-agent audit traces into `AssetAnalysis` with optional observational `brief_id` lineage (exempt from stale-brief execution rejection), surfaced via Decision Dossier and `/brief` UI. Simultaneously, an independent decoupled `MacroBriefScheduler` synthesizes a comprehensive 3x/session Institutional English Global Macro Brief (`trading.schedule.global_brief_times_local`, default `['07:00', '15:00', '20:00']` in `Asia/Jakarta` for Asia/Tokyo-Sydney, Europe/London, and US/New York sessions) grounded with 5-pillar macro telemetry and active `TimesFMEngine` H1 forecasts (respecting `3.5h` cache TTL across short restarts), exposed via `GET /api/v1/brief`, `GET /api/v1/briefs`, `POST /api/v1/brief/refresh`, Dashboard archive/refresh UI, and Telegram `/brief` (`/brief refresh`). Under `macro_regime_council` and `quant_profile`, `NewsWatcher`, `PostReleaseAnalyzer`, and `TriggerChecker` continue delivering alerts, Chronicle/Digest updates, emergency `PositionGuardian`, and Stage-1 delta revisions (`patch_brief`) while strictly suppressing classic Stage-2 `PerAssetStage` leakage.

- **FR-3.6 (Autonomous Multi-Wave Mission Engine, Strategy Lab & MT5 Completeness):** Supports durable multi-wave autonomous missions persisted in isolated SQLite WAL (`data/missions/missions.db`, `MissionStorePort`) across four archetypes (`strategy_discovery`, `mt5_performance_audit`, `deep_research_document`, `general_autonomous`) with strict budget/stall governors (default 12 waves, 2h, $5 paid API, 4-wave plateau, 5 Sealed Holdout audits, 600s wave timeout), 1-pass `audit_mission_wave_with_decision_model` stall/overfit/2x-friction/lookahead enforcement, and immediate `ESTOP`/kill-switch halt. Strategy discovery runs inside a closure-isolated $O(1)$ causal sandbox with causal HTF indicators (`htf_ema_50/200`, `htf_adx_14`, `htf_atr_14`), scale-invariant weekly consistency + multiplicative Monte Carlo, TRUE 2x friction stress testing, event-driven multi-symbol portfolio evaluation, and a Two-Stage Sealed Holdout Vault enforcing an 8-Point Institutional Statistical Proof Gate (OOS PF, Trades/Week, Profitable Weeks %, MaxDD, DSR, BH-FDR q-value, CSCV PBO, 2x stress + RT cost ratio) sealed with key-rotation HMAC-SHA256 (`custom_profile_certification_hmac`). Certified custom profiles (`data/profiles/custom_profiles.json`) execute via `CustomEdgeStrategyAdapter` with live source-code SHA-256 verification, zero-restart `EdgeStrategyRunner` hot-reload, `StrategyDecayMonitor` Rolling-PF Slow-Bleed Drift Guard, explicit cross-channel HITL (Chat/Telegram `/missions` & `/profile rollback`/CLI `missions` & `strategy rollback`/Dashboard), 1-Click Rollback (`previous_strategy_profile`), and dual-mode safety (`paper_trading.enabled: true` never auto-flipped; existing FR-5.3 graduated Live deployments remain Live under full `RiskGate` enforcement). MT5 operator completeness adds enforced behavioral quarantine in `RiskGate` (item 37), `buy_stop`/`sell_stop` breakout stop orders, 7-day/indicator/pre-news `TriggerChecker` alerts, WIB-aware `UnifiedCronEngine` (`launch_mission=True`), and MT5 execution/discipline/prop-firm/watchlist toolkit handlers.

### FR-4: Deterministic Capital Protection (RiskGate) & Portfolio Optimization
- **FR-4.1 (Mandatory Deterministic Risk Clearance — Over 30 Checks across 4 Evaluator Modules):**
  1. *Emergency Disk Kill Switch:* Fails closed if `data/kill_switch.flag` is detected.
  2. *Live Capital Availability:* Fails closed if live account equity is missing, negative, or zero.
  3. *Daily Trade Frequency Ceiling:* Rejects orders exceeding max daily trade allotments (`max_daily_trades`).
  4. *Global Operational State:* Rejects orders if system is manually paused (`trading_not_paused`).
  5. *Quantitative Edge Status:* Rejects orders if the strategy runner is paused.
  6. *Macro Volatility Ceiling (VIX):* Blocks entries when broad volatility exceeds threshold.
  7. *Flash Crash Quarantines:* Blocks trading during cooldown following severe price dislocation.
  8. *Sizing Mathematical Bounds:* Enforces positive stop distances, proper direction-geometry invariants, and non-zero lot sizing.
  9. *Broker Lot Size Bounds:* Validates symbol step, min, and max lot constraints, rounding volume **down**.
  10. *Daily Drawdown Ceiling:* Halts trading when realized + unrealized daily losses breach configured threshold (default 4.0%, profile-configured up to 10.5%).
  11. *Weekly Drawdown Ceiling:* Enforces weekly cumulative drawdown protection (default 15.0%, profile-configured up to 18.0%).
  12. *Concurrent Open Positions Ceiling:* Caps simultaneous market exposures across open positions and in-flight orders (default 5, profile-configured up to 17 in `hybrid_macro_council` with isolated leg caps: `6` US Equities + `3` Index IBS + `8` Macro Council) paired with paper/live-aware per-leg sector group caps (`USD_MAJORS`, `FX_CROSSES`, `INDICES`, `ENERGY`, `CRYPTO`, `METALS`, `US_EQUITIES`) and FX/Metals net-USD exposure caps.
  13. *Strategy-Scoped Duplicate Exposure Guard:* Blocks duplicate exposure scoped by `(symbol, is_paper, source_strategy_id)`, enforces `quant_priority_exclusive` on overlapping US indices (`US100`/`US500`/`US30`), and disallows opposite-direction unhedged exposure in netting accounts.
  14. *Total Portfolio Heat Ceiling:* Restricts total aggregate open risk across all positions (default 4.0%, profile-configured up to 21.5%) while capping per-trade upside multipliers to prevent double-compounding.
  15. *Weekend Proximity Quarantine:* Halts new entries late Friday UTC to eliminate weekend gap risks.
  16. *Daily Rollover Liquidity Freeze:* Halts entries during illiquid market rollover / swap hours.
  17. *Post-Stop-Loss Cooldown:* Enforces emotional / whipsaw cooling-off windows after consecutive SL hits.
  18. *High-Impact News Blackout Window:* Enforces $\pm 15$ minutes blackout around tier-1 economic announcements.
  19. *Dynamic Cross-Asset Correlation Cap:* Evaluates rolling asset return correlation matrix to prevent concentrated systemic currency exposure.
  20. *Consecutive Loss Circuit Breaker:* Suspends trading on symbols experiencing consecutive loss streaks.
  21. *Data Freshness & Timestamp Hygiene:* Rejects orders with stale quotes or delayed bar timestamps.
  22. *TimesFM Directional Expectancy:* Validates deep learning volatility and directional consistency (swing strategies with multi-day horizons including `connors_rsi2_equity`, `index_ibs_pullback`, and `macro_regime_council` are exempt from the 24h H1 cone).
  23. *Schmitt Trigger Regime Hysteresis:* Prevents whipsaw regime switching during transitional market states (scoped per engine leg so equity slots do not starve orthogonal multi-asset legs).
  24. *Macro Regime Policy Alignment:* Ensures trade thesis aligns with active central bank monetary policies (strategies carrying dedicated deterministic macro grounding such as `macro_regime_council` are explicitly exempt from legacy DXY/US10Y override).
  25. *Microstructure Toxicity Filter (VPIN):* Rejects setups with elevated informed trading volume imbalance.
  26. *Average Daily Volume (ADV) Liquidity Floor:* Verifies sufficient underlying market liquidity.
  27. *Clayton Copula Multi-Asset Tail Risk:* Computes joint crash probability across correlated holdings.
  28. *Quant Scorecard Evidence Gate:* Verifies minimum sample size and empirical performance before strategy deployment.
  29. *Bounded Mandate Compliance:* Enforces portfolio asset allocation caps.
  30. *Minimum Risk-to-Reward Ratio (RRR):* Enforces minimum expected payoff ratio (global default $\ge 1:1.5$, unchanged for all standard/quant strategies). A strategy-scoped EV-positive override (`core/risk/ev_rr_policy.py`, floor $\ge 0.20$) is permitted **exclusively** for `source_strategy_id="macro_regime_council"` when all coordinates are finite/positive, server-derived calibrated win probability $p_{\text{cal}} \ge \max(0.80, p_{\text{be}} + 0.02)$, deterministic $EV_R = p_{\text{cal}} \cdot RR - (1 - p_{\text{cal}}) > 0$, and `spread_cost / tp_dist <= 0.06` (strictly fail-closed on missing/stale/`NaN` inputs).
  31. *Maximum Broker Spread Threshold:* Blocks execution during abnormal broker spread widening, rejecting broker spread-query errors or zero/missing live spreads fail-closed and enforcing `spread_cost / tp_dist <= 0.06` when configured.
  32. *Judicial Confidence Score Floor:* Rejects LLM proposals with judicial confidence below threshold.
  33. *Strategy Factor Crowding Cap:* Prevents excessive concentration in single factor families (e.g. all momentum).
  34. *Modular Risk Registry Plugins:* Executes dynamically registered external risk rules.
  35. *Asymmetric Exit Pass-Through:* Guarantees stop losses, trailing stops, and liquidations reduce market exposure and are never blocked by entry limits.
  36. *Restricted Asset Universe Guard (`trading.restricted_assets`):* Blocks new trade entries across canonical broker-suffix-agnostic symbol normalization in both `cycle_scheduler` screening and deterministic `RiskGate` entry validation (`execution_checks`), while permitting exits and protective SL modifications.
  37. *Behavioral Discipline Quarantine Guard (`_check_behavioral_quarantine`):* Persists and deterministically enforces active trader/strategy behavioral quarantines (tilt, revenge trading, over-trading) via `RiskStateStore` with fail-closed blocking on entry until quarantine expiry or explicit operator clearance.
- **FR-4.2 (Position Sizing & Portfolio Optimization):** Volatility parity, fractional Kelly criterion sizing, and risk parity portfolio allocation (`portfolio_optimizer.py`).
- **FR-4.3 (Circuit Breakers & Flash Crash Protection):** Automatic trading freeze and defensive stop trailing upon detecting abnormal price dislocation ($>5\times$ ATR within 30 seconds) or drawdown breach.
- **FR-4.4 (Pending Action, EV-R:R Decay Policy & Crypto Audit Ledger):** Persistent ledger tracking pending broker requests (`pending_action.py`), cryptographic audit records (`crypto_audit_ledger.py`), and `ev_rr_policy.py` Beta-Binomial Bayesian live EV decay guarding R:R overrides (auto-reverting to the $1.50:1$ global floor if live win probability degrades below $0.80$).

### FR-5: MetaTrader 5 Broker Connectivity & Execution
- **FR-5.1 (Native IPC, Containerized Wine Bridge & IBKR):** High-speed Python IPC on Windows hosts, Docker/Wine RPC bridge for Linux VPS deployments, and `IBKRBrokerAdapter` (`ib_async` / `ib_insync`) with paper-port safety (`port=7497`, `allow_live_ports=false`) and mandatory bracket SL/TP protection.
- **FR-5.2 (MQL5 EA Dead-Man's Switch):** Independent Expert Advisor (`AIAgent_EA.mq5`) monitoring `ai_agent_heartbeat.txt` with `magic=<int>` isolation (15s write/poll cadence). Automatically closes matching magic-scoped positions and cancels pending orders if the Python daemon hangs or disconnects for $>240$ seconds.
- **FR-5.3 (Paper Trading Graduation Protocol):** Default strict paper trading (`paper_trading.enabled: true`). Switching to live money requires at least 50 validated paper trades with win rate $\ge 55\%$, scoped per active `(strategy_id/profile, is_paper)`.
- **FR-5.4 (Order Idempotency, 10030 Probe & Snapshot Reconciliation):** Cryptographic idempotency keys prevent duplicate order dispatches; multi-flag broker `10030` fill-mode sequential probing handles `FOK`/`IOC`/`RETURN`; ambiguous timeout/disconnect failures reconcile ticket and position snapshot diffs (`_order_reconciliation`) before any subsequent order actions (zero blind retries).

### FR-6: Agent Harness, Plugin Engine & Security Fence
- **FR-6.1 (Universal Plugin Contract):** Standardized interfaces (`TradingPlugin`, `PluginContext`, `PluginMetadata`) across analysis, brokers, indicators, and risk models.
- **FR-6.2 (Topological Dependency Lifecycle):** Kahn's topological sort initializes and tears down plugins in deterministic sequence.
- **FR-6.3 (Security Fence, Unified Gateway & Closed-Loop Self-Diagnosis):**
  - **SSRF Guard & Browser Proxy:** Restricts tool, scraper, and Playwright browser access strictly to public `http`/`https` URLs via `SSRFEnforcingProxy` (loopback HTTP/CONNECT proxy with per-boot Basic auth and IP pinning) and `HttpClientFactory.fetch_public_url()`.
  - **Terminal Guard, MCP, `monika_api` & Sandbox Isolation:** Inspects commands and inputs to block prohibited shell signatures and prompt injection; enforces `filesystem_workspace` `--read-only` by default; confines SQLite MCP queries via `set_authorizer` + `PRAGMA query_only=ON`; confines `execute_code` via AST + runtime `sys.addaudithook` (`SandboxedKernel`) and Docker sandboxes (`--network=none --read-only --cap-drop=ALL --user 65534:65534`); exposes all FastAPI routes cleanly via the exhaustive 3-class default-deny `monika_api` gateway (`READ_SAFE`, `MUTATE_HITL_ALLOW`, `HARD_DENIED` with NFKC + double-percent + backslash/semicolon traversal rejection) and live runtime introspection (`inspect_monika_runtime`, `search_system_docs`, `ui_bridge`).
  - **Two-Stage Decision Router, Wave Missions & 10-Class Self-Diagnosis:** Stage-1 `DecisionToolRouter` + `CapabilityPackRegistry` routes queries cleanly across verified zero-ghost packs (including `model_catalog_management` with live `ground_ai_model`, `web_search`/`read_url` grounding, SSRF/Tier-1 free-billing guards, and HITL-gated catalog mutations); `LlmMissionWaveExecutor` executes budget-capped multi-wave autonomous missions; `_remediation_playbook` + `tool_outcome_processor` deterministically classifies runtime failures into 10 `ToolErrorClass` buckets to guide non-looping recovery without bypassing security rails.
  - **Credential Vault & MCP Client Governance:** Owner-only masked Credential & Playwright Cookie Vault (`GET/PUT/DELETE /api/v1/credentials/env`, `/credentials/sessions`, `/credentials/sessions/test`, `/clear-quarantine`) masks raw `.env` values, blocks safety-critical env mutations (`BLOCKED_ENV_VARS` including auth keys, live-trading toggles, web PTY, and Rust lib paths), and validates uploaded TradingView/X cookie bundles inside canonical isolated paths (`tv_session.json` / `twitter_session_{slug}.json`). Outbound MCP client server CRUD & probing (`/api/v1/mcp/clients`) enforce `ALLOWED_MCP_EXECUTABLES` (`python`, `npx`, `uvx`, `node`) without bypassing OS permissions.
  - **Antigravity ACP Sandbox (v3.0.0):** Routes Antigravity inference strictly through a multiplexed localhost HTTP-to-ACP bridge (`127.0.0.1:8877`, `BRIDGE_PROTOCOL_VERSION=3.0.0`, `X-Monika-Bridge-Version: 3.0.0`, `X-Monika-Antigravity-Profile`) driving isolated per-profile `agy acp --include-default-customizations=false --gemini-dir <profile_root> --app-data-dir antigravity-acp --sandbox --stdio --process-per-session --disable-telemetry` workers. Every profile (including `default`) enforces `storage_mode=isolated_file` (`AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1` + `AGY_CLI_DISABLE_AUTO_UPDATE=true` + short `agy-tmp` Windows `MAX_PATH`-safe runtime temp dirs) so the host OS keyring is never modified, supports all four official ACP auth methods (`oauth-personal`, `oauth-business`, `gemini-api-key`, `agent-platform`), negotiates ACP protocol v2/v1 (`session/set_config_option` with `session/set_model` fallback), enforces profile hygiene (`hooks.json`/`mcp_config.json` empty), aborts fail-closed on unexpected `tool_call`/client-method requests, inspects ephemeral `conversations/<sid>.db` read-only (`step_type=17`) for silent upstream errors before pruning, scopes `BackendIdentity` and `CostTracker` (`oauth-*` = `$0`, `gemini-api-key`/`agent-platform` = paid) per profile, forbids automated failover across distinct `oauth-personal` profiles, exposes `GET /api/v1/antigravity/profiles` (owner-authenticated), and preserves zero spoofed OAuth client impersonation.
  - **OpenCode v2 Dual-Transport & ACP Sandbox:** Routes OpenCode free-tier chat models (`is_free=True`, prioritizing ZDR `deepseek-v4.1-flash-free` and `hy4-flash-free`) over a persistent multiplexed local `opencode acp` worker (`N=4` concurrent sessions, `OPENCODE_DB=":memory:"`, minimal OS env allowlist stripped of all Monika secrets, project-precedence 3-rule `.opencode/opencode.jsonc` sandbox with `* -> ask`, `execute -> deny`, and turn-scoped `monika_* -> allow` backed by an authenticated loopback HTTP MCP bridge `127.0.0.1:0/mcp/<turn_id>` with per-turn cryptographic bearer nonce, plus 100% unconditional `reject` on every `session/request_permission` callback); serves `jev-1.13-free` keyless directly via `/inference/systemone/v1/systemone` even when provider config defaults to `plan: go`, and serves paid System One decision models via authenticated `/systemone/v1/systemone` with full native Decision Model parity (`supports_native_decisions`, `decide()`, `classify_json()` with `min_confidence`/`reject_low_confidence`, `generate_content()`, and `RateLimitError` on HTTP 429); serves authenticated Go (`/inference/go`) and Console/Zen (`/inference`) models across all 4 HTTP dialects (failing closed with HTTP `401` in `auto` transport when `OPENCODE_API_KEY` is absent without spawning ACP) with nested `usage.opencode` telemetry and optional fail-closed `zdr_only` enforcement.

- **FR-6.4 (Unified Dynamic Model & Provider Catalog — 24/7 Hot-Reload):** Manages all Direct Providers, Routers (`OpenRouter`, `9Router`), and Harnesses (`OpenCode`, `Antigravity`, `Codex`, `Claude Agent`) via `config/models.yaml` + `config/models.discovered.yaml` backed by thread-safe `ModelCatalogStore` pub/sub hot-reload (zero daemon restart), fail-closed atomic delete/replacement across `task_roles`, SSRF endpoint hardening, server-verified Tier-1 free-billing corroboration, live probing, and Web UI Studio / CLI (`monika models`, `monika providers`) / Telegram (`/model`, `/provider`) / Gateway (`/v1/models`) / HITL AI Chat tooling parity.

### FR-7: Omnichannel Gateway & Remote Supervision
- **FR-7.1 (Supervision Bot & Voice Safety Gate):** Telegram bot supporting operator commands (`/status`, `/positions`, `/brief`, `/risk`, `/pause`, `/resume`, `/kill`) with voice note processing (Whisper speech-to-text) protected by `VoiceSafetyGate`.
- **FR-7.2 (Multi-Platform Adapters):** Integrated Telegram Bot (`telegram_notifier.py`) with async Discord webhook forwarding (`DISCORD_WEBHOOK_URL` via `HttpClientFactory`) and Webhooks with priority outbox, poison-pill eviction, and turn-lease concurrency management.
- **FR-7.3 (Unified Cognitive Chat, Surface Catalog, Inner Grounding & Multi-Format Ingestion):** All interactive surfaces (Telegram streaming/non-streaming, CLI, 30-tab Web Dashboard, Gateway) share a unified `UnifiedAgentLoop` contract, live `catalog_for_operator` (`telegram`, `cli`, `dashboard`, `api` SSOT), modular `monika-platform-guide` skill + references, inner grounding provenance verification (`_grounding_provenance.py`, `TurnStopAuditor`), priority-ordered Universal Core + dynamic `describe_tool` activation, unified HITL handoff across `ToolSafetyPolicy` and `_instrument_executor`, and hardened Telegram document ingestion (`.pdf`, `.csv`, `.xlsx`, `.docx`, `.txt`, `.md`, `.json`, `.yaml`, `.py`, `.log`; rejecting `.xls`, >5 MB files, and >25 MB uncompressed ZIP bombs).

### FR-8: Memory, Continuous Learning & Crystallized Skills
- **FR-8.1 (Layered Memory Architecture):**
  - *Layer 0 (Soul):* Immutable core risk identity and operational bounds.
  - *Layer 1 (Macro Reality):* Validated central bank and macroeconomic baseline (with negation-safe polarity windows and 60K Decision Model CB policy scoring).
  - *Layer 2 (Chronicle):* Ongoing log of weekly market regimes and narratives with 1-pass `ChronicleCurator` semantic pre-triage (`merge`/`create_new`/`retire`) and 1-pass context compaction salience scoring (`score_turns_salience_with_decision_model`) pinning active risk constraints and trade levels.
  - *Layer 3 (Episodic Reflection):* Post-trade reflections evaluating thesis vs. reality with 14-class semantic `FailureCategory` classification and 1-pass cross-encoder reranking filtering contradictory-regime playbooks/precedents.
- **FR-8.2 (Skill Crystallization Engine):** Autonomously transforms repeatedly successful trading strategies into permanent markdown skills (`continuous_learning.py`, `skills/crystallized/`), audited by `SkillsGuard` (with `PlaybookLinter` enforced on trading playbooks and structured Trigger/Invalidation templates on crystallized skills) and persisted via `MemoryStorePort`.
- **FR-8.3 (Single-SSoT Durable Chat Transcript, Isolated `memory` & Portable `session_search`):** Persists interactive chat transcripts and compact verified tool digests onto canonical SQLAlchemy tables (`agent_sessions`, `agent_session_messages`, `session_tool_records`) via `AgentChatStorePort` with PostgreSQL 16 + SQLite parity and automated retention pruning; exposes a namespace-isolated curated `memory` tool (`chat_memory_user` / admin-only `chat_memory_agent`, hard deny-list on risk/workspace categories, Block-2 frozen session snapshot caching, untrusted-turn write guard, and multilingual prompt-injection defense) alongside portable `session_search` (hiding `subagent`/`tool`, demoting `cron`) and the protected `monika-platform-guide` self-awareness hub skill.

### FR-9: Decision Model Fast-Reflex Architecture & Proactive Condition Triggers
- **FR-9.1 (Sub-Second Reflex, Indicator Alerts & Event Protection Rules):** Fast-path trigger evaluation executes causal rule-based price, built-in/custom indicator (`create_indicator_alert` supporting `custom:<slug>` via confined subprocess execution and `above`/`below`/`cross_above`/`cross_below` with optional `RiskGate`/`ev_rr_policy` R:R-validated preplanned brackets), time-relative macro/event rules (`schedule_event_rule` supporting `notify_only`, `block_new_entries`, `tighten_sl_to_be`, `close_exposed`, and `propose_reanalysis` under HITL gating), batched `chunk=12` (auto-capped `<=3` on Jev) news triage with asymmetric urgent-tail promotion (`P(HIGH)+P(BREAKING) >= 0.20`), and 4-chart packed ZOMA visual invariance audits + S2-Hard semantic position exit reviews without invoking redundant multi-turn LLM debates.
- **FR-9.2 (Session Timing & Confluence Gates):** Validates killzones (London Open, New York Open, Asian session) and confluence filters.
- **FR-9.3 (Real-Time Position Guard):** Monitors active floating positions against sudden liquidity grabs, triggering emergency trailing stops or partial exits. Uses an event-driven `ActivePositionStateCache` (`EventBus` subscription + 5-second TTL fallback) so `TrailingStopManager.on_tick` and `PositionGuardian.on_tick` incur zero database queries when flat.

### FR-10: Research, Alpha Arena & Multi-Layer Benchmark Harness
- **FR-10.1 (Point-in-Time Backtest Engine):** Zero-lookahead historical bar stepping (`IsolatedStrategyBacktestHarness` & single-compile `ZeroLookaheadSliceSession` with monotonic HTF cursors), execution friction modeling, Walk-Forward Optimization (WFO), and Rust C-ABI accelerated Monte Carlo stress testing (`eval_equity_paths_f64`) and Combinatorially Symmetric Cross-Validation (CSCV) Probability of Backtest Overfitting (`cscv_pbo_from_chunks_f64`).
- **FR-10.2 (Alpha Arena Head-to-Head Tournament):** Automated Elo rating tournament (`alpha_arena.py`) evaluating competing LLM models across standardized financial cases.
- **FR-10.3 (Golden Scenario Fixture Matrix):** Curated library of 65 historical market events (macro surprises, news escalations, liquidity traps, debt crises) for deterministic model evaluation.
- **FR-10.4 (Token Drift, Cost Tracking & Unified Evals):** Measures reasoning degradation, schema compliance, prompt cache hit rates (normalized `cache_read_tokens / total_input_tokens` without double-counting), Decision Model confidence calibration (`_confidences[base_key]` lookup, `mean_brier`, `ece`, `brier_skill_score`, `mean_entropy`, `abstention_rate`), and input/output cost deltas via `TokenDriftTracker` and `score_decision_model` wired into `BenchmarkRunner` (`monika benchmark`). `UnifiedEvalRunner` (`monika eval replay`) executes deterministic point-in-time LLM replay via `AnalysisDataPort` and `MemoryStorePort`, while `mock_llm` runs are isolated from DB persistence.

### FR-11: Observability, User Interfaces & Executive Reporting
- **FR-11.1 (React 19 Web Dashboard):** 7-Workspace Swiss Editorial Command Architecture (`I. Chat & Agent Desk` with Chat/Session History/Sub-Agents/Memories/Skills; `II. Brief & Data Hub`; `III. Terminal` multi-pane chart & drawings + manual/pending orders + active ledger; `IV. Performance` trade history & metrics; `V. Lab` Custom Strategy Backtest Studio & LLM Benchmark Evaluator; `VI. Settings` 7-tab studio with unified Global Settings Search (`/`) & floating Sticky Save Bar covering Trade & Risk [8 structured sections incl. Strategy Profiles, Risk, Asset Universe grouped by class / `restricted_assets` / spread guardrails, Auto-Execute, Broker, Paper Capital Shield with read-only FR-5.3 graduation status, Schedule, Indicators & Backtest — without Raw YAML Viewer or LLM Task Roles Snapshot], Engine & Data [`settings_engine_data`, 6 structured sections exposing 100% of remaining user-configurable `settings.yaml` sections via declarative parity-verified field catalog], LLM [5-view segmented bar: Task Routing with hydrated `fallback_1`/Thinking dropdown/batch Apply, Providers Studio with status filters & Editor Modal, full-width Model Catalog Table, Live Discovery/Probe, Runtime & Cache], Budget & Rate-Limiters [2-view toggle separating Controls & Limits from Usage & Cost Ledger, Trading/General buckets, Cycle Budget, 7-field Provider Rate-Limiters, visual Quota Pool bars], Plugins & MCP [global MCP runtime, Add/Edit MCP Modal, 2-step delete confirm, Plugin Config Drawer backed by plugin JSON schemas], Hardened Credential Vault [categorized `.env` credentials with autofill hardening, multi-key pool UX, strict HTTPS webhook allowlist, write-only masking, Playwright `.json` cookie loader, and transparent Host-Protected Read-Only Status], and App [Alabaster/Graphite theme cards, Timezone, CLI/App Identity, Tactile Audio & Single-Owner Session Access keeping Emergency Kill/Pause reachable]; `VII. System` Risk Fortress, Pipeline DAG, Recursive Harness Telemetry, Traces/Lineage, Diagnostics & PTY Shell).
- **FR-11.2 (Textual Terminal UI - TUI):** Lightweight console dashboard for remote server and SSH operation.
- **FR-11.3 (Automated Report Generators):** Generates executive multi-format reporting: DOCX audit reports (`docx_report_generator.py`), PowerPoint presentation decks (`pptx_deck_generator.py`), and HTML/PDF intelligence reports (`trade_intel/reporting.py`).

### FR-12: Single-Owner Auth, Native Windows & Android Apps, VPS/Hybrid Multi-Node & 1-Click Installer
- **FR-12.1 (Binary Single-Owner Auth & Paired Device Revocation):** Replaces multi-role RBAC/`SafeModeManager` with deterministic binary owner access control (`owner` vs fail-closed `HTTP 401` / `WS 1008`) across all Dashboard routes, 5 WebSocket channels, and Gateway surfaces (`auth.py`, `http_auth.py`, `middleware.py`). Remote devices pair via compact <=200-byte QR URIs (`monika://pair?...` with single-use OTP and `3/5m` IP lockout), receive SHA-256 hashed `mkd_*` tokens persisted in `paired_devices`, and are revoked across all 4 active WebSocket channels in `<100 ms` (`close code 1008`).
- **FR-12.2 (Portable `MONIKA_HOME`, Onboarding Standby & Trial-to-Full Upgrade):** Decouples read-only `PACKAGE_ROOT` from writable `MONIKA_HOME` (`%LOCALAPPDATA%\Monika` on Windows, `~/.monika` on Linux), runs programmatic Alembic upgrades without foreign-CWD `alembic.ini` assumptions, keeps `_dashboard_lifespan` strictly non-blocking (`asyncio.timeout(5.0)`), boots unconfigured installations into `--allow-onboarding` Standby Mode (disarming `StartupWatchdog` until `promote_from_onboarding()`), auto-reconciles `models.yaml` on first valid LLM probe, deploys compiled `AIAgent_EA.ex5` via UTF-16 BOM `origin.txt` terminal discovery (`ea_installer.py`), and performs deterministic SQLite `Trial` to PostgreSQL 16 + `pgvector` `Full` migration (`upgrade_trial_to_full()` across all 91 ORM tables, 3 `TSVECTOR` search vectors, and 74 integer primary-key `setval()` sequences after a SHA-256 verified SQLite snapshot backup).
- **FR-12.3 (Hybrid Multi-Node Control Plane & 3-Layer Anti-Double-Order):** Supports simultaneous PC + VPS deployments via allowlisted `NodeCoordinationService` settings/knowledge sync (denylisting `.env` and credentials), atomic node switching in Web/Desktop/Mobile clients (`AbortController`, `UNVERIFIED` state reset, and `X-Monika-Target-Node-Id` `HTTP 409 Conflict` guard), `telegram.polling_enabled` single-poller arbitration, and 3-layer fail-closed live execution protection: Layer 1 shared PostgreSQL `account_execution_leases`, Layer 2 fail-closed HTTP peer lease probe, and Layer 3 MT5 order comment tags (`N:<4-hex>|`) audited by `OrderReconciler` to trigger `FOREIGN_NODE_DETECTED` halt without touching manual `magic=0` trades.
- **FR-12.4 (19-Method Split MT5 Execution Gateway & EA Relay):** `MT5RemoteGatewayAdapter` implements all 19 `BrokerAdapter` methods with fail-closed `is_connected()`, Bearer authentication, and EA relay (`send_ea_heartbeat`, `get_ea_status`, `send_ea_command`) communicating with `MT5ExecutionGatewayServer` (`mt5_gateway_server.py`) bound strictly to loopback and optional Tailscale `100.x.y.z` interfaces.
- **FR-12.5 (Tauri v2 Desktop/Android Native Shells & `$0` Release Automation):** Unified `apps/monika-native/` Tauri v2 codebase delivering: (a) Windows Desktop Shell with OS DPAPI Keystore auto-auth, Close-to-Tray lifecycle, `rustls` ECDSA P-256 SHA-256 certificate pinning, `engine_supervisor` (`8000..8099`), restricted-token `postgres_supervisor` (`5433..5499`, `max_wal_size=512MB`, `pgvector`), `tunnel_supervisor`, and interactive Session-1 `vps_autostart` (`/sc onlogon /it` + Private-Profile-Only firewall), packaged into 1-screen NSIS installers (`Monika-Setup.exe` and `Monika-Remote-Setup.exe`) via `build_runtime_bundle.py` and data-safe `hooks.nsh`; (b) Android Remote Companion (`Monika-Remote.apk`/`.aab`) enforcing a strict 4-permission manifest (`INTERNET`, `CAMERA`, `USE_BIOMETRIC`, `POST_NOTIFICATIONS`), AndroidKeyStore AES-GCM encryption, `BiometricPrompt` HITL approvals, `onResume` >5-minute re-lock, and high-contrast `Slide-to-Kill`; and (c) `$0` GitHub Actions + SignPath OSS release pipeline (`.github/workflows/release-native.yml`).

---

## 5. Non-Functional Requirements (NFR)

### NFR-1: Reliability & Fault Tolerance
- **Fail-Closed Default & Faithfulness Defense:** Unhandled exceptions or data dropouts immediately abort evaluation to a `NO TRADE` state. Asynchronous external content ingestion (`WebReader`, `RssBaseScraper`) applies deterministic Tier-1 plus optional multilingual (EN+ID) Tier-2 `PromptInjectionScanner.ascan_semantic` filtering, and `TurnStopAuditor.audit_completion_async` executes a multilingual EN+ID faithfulness verification check comparing draft numeric/execution claims against tool outputs.
- **24/7 Self-Healing Process Supervision:** Daemon wrapped in auto-restart supervision (`ProcessGuardian` and `TaskRegistry`) with exponential backoff, single-instance PID locking (`trading_agent.pid`), and a 300-second healthy-uptime restart counter decay. Process hang signals (`HeartbeatStale`) trigger automatic daemon respawn without tripping a permanent financial kill-switch, whereas financial/operator kill-switches (`POST /api/v1/kill`, `DrawdownMonitor`, `MarginMonitor`) remain strictly fail-closed until explicitly healed.
- **Bounded Memory & Automated Storage Hygiene:** In-memory execution locks, alert deduplication sets, and LangGraph `SqliteCheckpointSaver` blob caches enforce hard capacity ceilings, complemented by daily batched retention pruning (`cleanup_old_data()`) across high-growth time-series and telemetry tables.
- **Gemini Multi-Key Quota Governance & Failover:** `GeminiRateLimiter` tracks RPM, TPM (including cached tokens per `promptTokenCount`), RPD (midnight `America/Los_Angeles` reset), and `in_flight` leases independently per `(canonical_model, key_id)` with least-loaded round-robin across independent GCP-project keys, computes effective pool capacity strictly from healthy (non-`FORBIDDEN`) keys across `GET /api/v1/gemini-quota` and `/credits`, emits deduplicated once-per-PT-day `send_warning()` alerts on healthy-pool RPD >=85% (configurable `rpd_alert_threshold_pct`), 100% pool RPD exhaustion, and key `403`/`401` (`FORBIDDEN`/`KEY_INVALID`) transitions, provides a per-model 4-tier priority queue (`HOT_PATH` 10s / `INTERACTIVE` 20s / `NORMAL`/`BACKGROUND` 65s, `<1ms` instant fail-fast on full RPD exhaustion), and performs structured Google RPC `429`/`403`/`503` classification without triggering 2-hour global model blacklisting.

### NFR-2: Security & Credential Hygiene
- **Zero Exposure of Secrets:** `.env` and credential files must never be read, parsed, or printed by LLMs or committed to source control.
- **Bootstrap Environment Snapshot & Binary Single-Owner Auth:** Host-level variables (`PATH`, `PYTHONPATH`) snapshotted at startup to prevent environment hijacking. Dashboard HTTP and WebSocket APIs enforce fail-closed binary single-owner authentication (`HTTP 401` / `WS 1008` when unauthenticated; single `DASHBOARD_API_KEY`, per-boot `LocalAdminTokenManager` token, or localhost-only HttpOnly cookie via `GET /api/v1/auth/status` and CSRF-protected `POST /api/v1/auth/local-session` when `DASHBOARD_API_KEY` is unset) while keeping Emergency Kill/Pause (`/api/v1/kill`, `/pause`) reachable for authenticated owner sessions at all times.

### NFR-3: Concurrency & Transactional Integrity
- **PostgreSQL Advisory Locks:** Critical order modifications and balance audits use transactional advisory locks.
- **Partial Unique Indexes:** Database schema strictly prevents duplicate active trades for identical signals.

### NFR-4: Token Economics & Caching
- **Prompt Caching Optimization:** Static system instructions engineered for provider KV caching ($>70\%$ target hit rate).
- **Dynamic Model Routing:** Lighter models handle high-volume filtering, reserving high-reasoning models for debate arbitration.
- **Multi-Horizon AI Budget Governor & Circuit Breaker (User-Configurable; Trading Defaults $3.00/Day, $18.00/Week, $60.00/Month):**
  - **Multi-Horizon Spend Ceilings:** Budget caps are user-configurable per bucket (`cost_tracking.trading` and `cost_tracking.general`, with backward-compatible flat keys `cost_tracking.daily_budget_usd` = $3.00/day default, `cost_tracking.weekly_budget_usd` = $18.00/week default, `cost_tracking.monthly_budget_usd` = $60.00/month default). Setting `enforce: false` or `0` disables a ceiling explicitly. Legacy provider daily token ceilings (`daily_gemini_limit`, `daily_anthropic_limit`, `daily_token_limit`) default to `0` (opt-in paid-only per-bucket ceilings); `$0.00` free-tier usage never triggers paid cost-tracking alerts or `TokenBudgetManager` degradation, and Google Gemini paid calls bill `thoughtsTokenCount` alongside visible output tokens.
  - **Alert Severity & Deduplication:** Soft threshold alerts (`alert_threshold_pct`, default `80%`) for daily, weekly, monthly USD spend (and any explicit paid-only token ceilings) emit deduplicated once-per-UTC-day `send_warning()` notifications (reset when budget is raised or pause is cleared); read-only reporting paths (`/cost`) pass `notify=False` and never emit side-effect alerts. Hard circuit breaker trips (`100%` daily/weekly, `95%` monthly MTD) emit deduplicated `send_critical()` alerts.
  - **90% Soft Guard (90% of configured daily/weekly cap):** When daily or weekly spend reaches 90% of its configured ceiling, `NewsWatcher` throttles targeted Stage 2 re-analysis for idle assets (symbols with NO active open positions), preserving remaining quota for scheduled cycle updates and active trade management.
  - **100% Hard Circuit Breakers:** When daily, weekly, or monthly spend reaches 100% (or 95% for monthly MTD) while `enforce` is enabled, `CostTracker` trips `budget_pause_<bucket>` (syncing `budget_pause` for `trading`) via `SystemConfig`, suppressing new non-essential AI calls in that bucket until raised, acknowledged, or reset.
  - **Fail-Safe Zero-Compromise on Capital Protection (§1):** Mechanical capital protection paths — including deterministic `RiskGate`, `PositionGuardian` emergency stop-loss tightening / trailing stops, emergency kill-switch (`POST /api/v1/kill`), and MT5 EA watchdog (`AIAgent_EA.mq5`) — are deterministic, non-LLM paths and are NEVER paused, throttled, or compromised by AI budget state.

### NFR-5: Portability & Cross-Platform Operation
- **Primary Windows Execution & Native Desktop Shell:** Native MT5 execution on Windows 10/11 or Windows Server (plus Tauri v2 Desktop App with portable `MONIKA_HOME`, DPAPI keystore, supervised local Python/PostgreSQL 16 + `pgvector`, and interactive Session-1 autostart), with SHA-256 shadow-copy DLL loading (`rust_bridge.py`) so `monika_core_rs.dll` is never file-locked during 24/7 operation.
- **Linux Headless & Android Remote Companion Support:** Headless Linux supported via Split MT5 Execution Gateway (`mt5_gateway_server.py`) or Docker/Wine RPC bridge (`deploy/Dockerfile.mt5-wine`) with 100%-parity vectorized NumPy kernels when `monika_core_rs` is disabled (`MONIKA_DISABLE_RUST_ACCEL=1`); Android remote operations served via Tauri v2 APK/AAB connecting over zero-click Tailscale (`100.x.y.z` / `*.ts.net`) or SHA-256 pinned LAN TLS (`0.0.0.0` public binding strictly forbidden).

---

## 6. Data Schema & Persistence Model

Managed via **PostgreSQL 16+** (with canonical SQLite WAL trial-tier support) using async SQLAlchemy 2.0 and tracked through idempotent Alembic migrations (`0001_initial_schema` through `0010_paired_devices_and_node_leases`, 91 ORM tables) across modular domain model packages (`domain_models/`, including `custom_indicators`, `custom_strategies`, `chart_drawings`, `agent_rooms`, `missions`, `trade_triggers`, and `remote_nodes` [`paired_devices`, `pairing_challenges`, `account_execution_leases`, `onboarding_state`]).

### Database Entity Architecture
```
┌─────────────────────────────────────────────────────────────────────────────┐
│                           CORE POSTGRESQL TABLES                            │
├───────────────────────┬─────────────────────────────────────────────────────┤
│ positions             │ Active and historical broker execution tickets.     │
│ trade_signals         │ Evaluated trading signals and arbitration outcomes. │
│ paper_trade_records   │ Simulated trade executions and graduation metrics.  │
│ risk_state            │ Daily drawdown meters, circuit breaker status.      │
│ fundamental_briefs    │ Stored Stage 1 macroeconomic regime evaluations.    │
│ debate_transcripts    │ Multi-round Bull/Bear debate arguments and verdicts.│
│ news_articles         │ Scraped news articles, source URLs, and timestamps. │
│ economic_events       │ Calendar releases, forecasts, and reported values.  │
│ decision_reflections  │ Post-trade reflections and empirical lessons.       │
│ token_usage_logs      │ Granular token and cache cost tracking per model.   │
│ activity_logs         │ Structured operational logs and diagnostic events.  │
│ user_preferences      │ Dynamic user configurations and trading parameters. │
│ trading_journal       │ Operator notes, subjective annotations, and reviews.│
│ llm_benchmark_run     │ Benchmark execution sessions, models, and metadata. │
│ llm_benchmark_result  │ Case-by-case benchmark scores, latency, and costs.  │
└───────────────────────┴─────────────────────────────────────────────────────┘
```
