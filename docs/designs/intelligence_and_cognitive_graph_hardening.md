# Monika — Market Intelligence & Cognitive Graph Hardening Architecture (EGM-007)

> **Status**: `In Review` | **Author**: Antigravity AI Engine | **Date**: 2026-11-11
> **Subsystems Affected**: `application/graph/nodes/debate/`, `application/services/`, `infrastructure/ml/`, `domain/macro/`, `application/analysis/calculators/`, `domain/indicators/`
> **Primary Contracts**: [PRD.md](../../PRD.md), [AGENTS.md](../../AGENTS.md) (§1 Safety, §2 Truthfulness & Test Integrity, §5.5 Financial Correctness, §5.7 Production-Parity Simulation)

---

## 1. Executive Summary & Root-Cause Critique

A comprehensive, adversarial exploration of Monika's **Market Intelligence, Multi-Agent Cognitive Graph (`src/monika/application/graph/`), Multi-Timeframe Ingestion, and Quantitative Feature Pipeline** has uncovered critical flaws, statistical inversions, and fail-open vulnerabilities.

These defects compromise decision integrity prior to order generation, allow ungrounded AI hallucinations to fabricate confluence scores, introduce inverse macro trend signals, and break point-in-time invariants in historical replays.

### Systemic Vulnerability Matrix

| ID | Component | Severity | Defect Description | Blast Radius |
| :--- | :--- | :--- | :--- | :--- |
| **V-01** | `debate_judge_node.py:290-305` | **CRITICAL** | **Fabricated Confluence Score Injection**: If `confluence_score` is missing or < 5, line 304 sets `hydrated_conf = max(bull_s, bear_s, 6)` and forces `ana.confluence_score = hydrated_conf`. | Hallucinates an artificial score $\ge 6$, bypassing minimum confluence thresholds and auto-execute safety filters. |
| **V-02** | `debate_judge_node.py:472-495` | **HIGH** | **Arbitrary Static 0.5% Geometry Fallback**: When geometry is invalid and ATR is missing, line 485 sets `atr_est = entry_px * 0.005` (0.5%) regardless of asset class or pip scale. | Immediate stop-outs on crypto (BTC noise is 2-5%) and wrong scale on JPY/Gold. Indiscriminately rounds all symbols to 5 decimal places. |
| **V-03** | `risk_evaluator_node.py:138` & `round_robin_risk_nodes.py:100` | **HIGH** | **Hardcoded Structural Stop-Loss Bypass**: Both nodes hardcode `"sl_beyond_structure": True` when constructing `strict_context`. | Completely disables the structural stop loss safety check in `analyze_risk_aggressive` and `analyze_risk_conservative`. |
| **V-04** | `timesfm_engine.py:298-301` | **HIGH** | **Inverted Macro Covariate Drift for USD-Base Pairs**: `_generate_statistical_quantiles` does not take `symbol` and hardcodes `macro_bias_drift -= cov_trend * 0.3` for DXY. | When DXY strengthens, USDJPY/USDCAD/USDCHF receive negative drift and inverted `BEARISH_EXPANSION` signals, cutting position sizes by 20%. |
| **V-05** | `order_flow_service.py:65` & `order_flow.py:141-166` | **HIGH** | **Silent Zero-Return in CVD Computation**: `OrderFlowService.fetch_latest_order_flow` does not query historical `PriceOHLCV` before calling `OrderFlowEngine.analyze_order_flow` when cache is empty. | Silently returns dummy `0.0` metrics (`obi=0.0`, `cvd=0.0`, `divergence="NONE"`), blinding the system to market depth imbalances. |
| **V-06** | `market_checks.py:467-478` & `regime_classifier.py:61` | **HIGH** | **Nominal vs Real Yield Threshold Confusion**: `market_checks.py` falls back from `10Y_REAL` to nominal `10Y`, but `RegimeClassifier` evaluates `yield >= 1.50%` as extreme contraction. | Nominal yields are almost always $\ge 1.50\%$ (currently ~4.40%), permanently locking the engine into `LIQUIDITY_CONTRACTION` whenever DXY $\ge 101.0$. |
| **V-07** | `economic_surprise.py:116-121` | **MEDIUM / HIGH** | **Disproportionate Percentage Surprise Score Distortion**: Unlisted indicators calculate `surprise = ((actual - forecast) / abs(forecast)) * 100.0`. | A tiny 2 bps shift (0.02 vs 0.04) yields a score of 100.0, overpoweringly dominating a historic 25 bps Fed hike (score 33.3) in the CESI index. |
| **V-08** | `reflection_node.py:159-162` | **MEDIUM / HIGH** | **Omission of Core Pairs & Single-Currency Myopia**: `CORRELATION_GROUPS` omits `USDCAD`, `USDCHF`, and `NZDUSD`, and lacks multi-currency net exposure decomposition. | Extreme currency concentration risk: portfolios holding simultaneous long USD trades in USDCAD, USDCHF, and USDJPY, or long EUR across EURUSD/EURJPY/EURGBP bypass correlation limits. |
| **V-09** | `market_data_service.py:172` & `market_structure_service.py:561` | **MEDIUM / HIGH** | **Look-Ahead Bias via Unbounded Historical Queries**: Queries `PriceOHLCV` without `timestamp <= as_of` constraints, and calls `datetime.now(timezone.utc)` instead of `clock.now()`. | Contaminates backtest and simulation engines with future price information. |

---

## 2. Architectural Blueprint & Target Invariants

```mermaid
flowchart TD
    subgraph S1["Stage 1: Macro & Economic Data Pipeline"]
        A["Macro Scrapers / Feeds"] --> B["EconomicSurprise Calculator<br>(Bounded Adaptive Normalization)"]
        B --> C["CESI & Macro Regime Engine<br>(Real vs Nominal Yield Distinction)"]
    end

    subgraph S2["Stage 2: Per-Asset Intelligence & TimesFM"]
        D["Multi-Timeframe OHLCV<br>(Strict Point-in-Time Boundaries)"] --> E["TimesFMEngine<br>(Base/Quote-Aware Covariate Drift)"]
        D --> F["OrderFlowService<br>(Point-in-Time DB Ingestion -> Domain Engine)"]
        E --> G["Asset Analysis Prompt Assembler"]
        F --> G
    end

    subgraph S3["Stage 3: Multi-Agent Debate & Adjudication"]
        G --> H["Bull / Bear Sub-Agents"]
        H --> I["Investment Judge Node<br>(On-the-Fly Confluence Verification & Zero Hallucination)"]
        I --> J["LevelSynthesizer<br>(Decoupled InstrumentSpec Digits & Strict Invariant Check)"]
        J --> K["Risk Evaluator Node<br>(Structural SwingPoint/OrderBlock Verification)"]
    end

    subgraph S4["Stage 4: Cross-Asset Reflection & Execution Gate"]
        K --> L["Reflection Node<br>(Algorithmic Net Currency Exposure Decomposition)"]
        L --> M["Deterministic RiskGate<br>(Mechanical Fortress)"]
    end
```

---

## 3. Detailed Component Specifications

### 3.1 On-The-Fly Confluence Verification & Zero Hallucination in `debate_judge_node.py`
- **Current Defect**: Line 304 executes `hydrated_conf = max(bull_s, bear_s, 6)` when confluence is missing or $< 5$.
- **Hardened Invariant**:
  1. Remove line 304 entirely.
  2. If `confluence_score` is missing or $< 5$, execute an immediate on-the-fly verification using `await calculate_confluence(session, symbol, direction=final_dec, entry_price=entry_px, sl=curr_sl, tp=curr_tp, settings=settings)`.
  3. Extract `computed_score = int(res.get("computed_score", 0))`.
  4. If `computed_score >= 5`, update `ana.confluence_score = computed_score` and `verdict["confluence_score"] = computed_score`.
  5. If `computed_score < 5`, strictly **fail-closed**: demote decision to `wait` with `final_decision = "wait"`, `ana.decision = "wait"`, `risk_multiplier = 0.0`. Under NO circumstances fabricate synthetic scores.

### 3.2 Symbol-Aware Digits & Geometry Invariant Check in `debate_judge_node.py` & `level_synthesizer.py`
- **Current Defect**: Hardcoded 0.5% price fallback and hardcoded 5 decimal places (`round(..., 5)`).
- **Hardened Invariant**:
  1. Retrieve symbol specifications (`digits`, `tick_size`) strictly from domain `InstrumentIdentity` / `InstrumentSpec` without broker IPC:
     - JPY pairs (`USDJPY`, `GBPJPY`, `EURJPY`): `digits = 3`.
     - Crypto (`BTCUSD`, `ETHUSD`): `digits = 2`.
     - Gold / Oil (`XAUUSD`, `XTIUSD`): `digits = 2`.
     - FX Standard: `digits = 5`.
  2. If an AI proposal contains inverted geometry ($SL \ge Entry$ on BUY, or $SL \le Entry$ on SELL), demote to `final_decision = "wait"` with `reason = "GEOMETRIC_INVERSION"`. Do NOT synthetically derivation-repair invalid AI proposals into live market orders.

### 3.3 Dynamic Structural Stop Loss Verification in Debate Risk Evaluator
- **Current Defect**: Hardcoded `"sl_beyond_structure": True` in `risk_evaluator_node.py` and `round_robin_risk_nodes.py`.
- **Hardened Invariant**:
  1. In `_build_strict_context`, query existing `SwingPoint` and `OrderBlock` records:
     - For BUY: Verified if $SL \le \min(\text{SwingLow}_{H1, H4}) - \text{buffer}$ or $SL$ is beneath an unmitigated Bullish `OrderBlock`.
     - For SELL: Verified if $SL \ge \max(\text{SwingHigh}_{H1, H4}) + \text{buffer}$ or $SL$ is above an unmitigated Bearish `OrderBlock`.
     - Here $\text{buffer} = 0.10 \times \text{ATR}_{H4}$ (or $2 \times \text{tick\_size}$).
  2. **Fail-Neutral Cold-Start / Test Fallback**: If the database has zero `SwingPoint` or `OrderBlock` records (cold-start / test environment), verify whether stop distance $\ge 1.0 \times \text{ATR}_{H4}$. If valid, set `sl_beyond_structure = True`. If invalid or within the noise cone ($< 0.5 \times \text{ATR}_{H4}$), set `sl_beyond_structure = False` (which triggers the risk persona veto).

### 3.4 Symbol-Aware Macro Covariate Drift in `TimesFMEngine`
- **Current Defect**: DXY drift is unconditionally subtracted (`macro_bias_drift -= cov_trend * 0.3`).
- **Hardened Invariant**:
  - Keep backward-compatible signature:
    ```python
    def _generate_statistical_quantiles(
        self,
        target_df: pd.DataFrame,
        covariates: Dict[str, pd.Series],
        horizon_steps: int,
        baseline_atr: float,
        symbol: Optional[str] = None,
    ) -> Dict[str, List[float]]:
    ```
  - If `symbol` is provided, resolve base and quote currencies via `resolve_instrument_identity(symbol)`:
    - If `base_currency == "USD"` (e.g. `USDJPY`, `USDCAD`, `USDCHF`): `macro_bias_drift += cov_trend * 0.3` (positive correlation).
    - If `quote_currency == "USD"` (e.g. `EURUSD`, `GBPUSD`, `XAUUSD`, `BTCUSD`): `macro_bias_drift -= cov_trend * 0.3` (negative correlation).
    - If neither: `macro_bias_drift += 0.0`.

### 3.5 Clean-Architecture Point-In-Time Ingestion in `OrderFlowService`
- **Current Defect**: `OrderFlowService.fetch_latest_order_flow` does not query historical `PriceOHLCV` before calling `OrderFlowEngine.analyze_order_flow` when cache is empty.
- **Hardened Invariant**:
  - Keep `monika.domain.indicators.order_flow` pure (Clean Architecture Contract 2: no infrastructure imports in domain).
  - In `OrderFlowService.fetch_latest_order_flow(session, symbol, as_of=None)` (Application layer):
    If `ORDER_FLOW_SNAPSHOT` cache is missing in `TechnicalIndicator`:
    1. Query `PriceOHLCV` via SQLAlchemy Core:
       ```python
       select(PriceOHLCV.close, PriceOHLCV.volume)
       .where(PriceOHLCV.symbol == symbol, PriceOHLCV.timeframe == "H1")
       .where(PriceOHLCV.timestamp <= (as_of or clock.now()))
       .order_by(PriceOHLCV.timestamp.desc())
       .limit(200)
       ```
    2. Convert to in-memory DataFrame `df` and pass into `engine.analyze_order_flow(df=df_reversed)`.
    3. If fewer than 2 bars are returned, return snapshot with `mode="SYNTHETIC_TICK_RULE"`, `data_quality="INSUFFICIENT_DATA"`.

### 3.6 Nominal vs Real Yield Separation in Macro Regime Classification
- **Current Defect**: Nominal 10Y yield evaluated against 1.50% real yield threshold.
- **Hardened Invariant**:
  - Update `RegimeClassifier.classify` with backward-compatible keyword arguments:
    ```python
    def classify(
        cls,
        dxy: float,
        us10y_yield: Optional[float] = None,
        *,
        real_yield: Optional[float] = None,
        nominal_yield: Optional[float] = None,
    ) -> MacroEnvironment:
    ```
  - If `real_yield` is provided, evaluate $\ge 1.50\%$ for `LIQUIDITY_CONTRACTION`.
  - If only `nominal_yield` or legacy `us10y_yield` is provided:
    Evaluate $\ge 4.50\%$ for nominal yield contraction threshold (never apply 1.50% to nominal yields).
  - In `market_checks.py`: Pass `real_yield=yield_val` if tenor is `10Y_REAL`, and `nominal_yield=yield_val` if tenor is `10Y`.

### 3.7 Bounded Macro Normalization in `EconomicSurprise`
- **Current Defect**: `((actual - forecast) / abs(forecast)) * 100.0` creates massive score explosions for near-zero metrics.
- **Hardened Invariant**:
  - In `economic_surprise.py`:
    When metric is unlisted and `abs(forecast) < 0.20`:
    Use adaptive scale: `scale = max(0.20, abs(forecast) * 0.50)`
    `surprise = ((actual - forecast) / scale) * 20.0`
  - Clamp surprise contributions to $[-40.0, +40.0]$ for CESI index aggregation.

### 3.8 Algorithmic Net Currency Exposure Decomposition in `reflection_node.py`
- **Current Defect**: `CORRELATION_GROUPS` omits `USDCAD`, `USDCHF`, and `NZDUSD`, and lacks multi-currency net exposure decomposition.
- **Hardened Invariant**:
  - Replace static dictionary with algorithmic net exposure decomposition:
    1. For every active trade `(sym, r)`, decompose into base currency (+1 long / -1 short) and quote currency (-1 long / +1 short).
    2. Sum net directional exposure across all major currencies (`USD`, `EUR`, `GBP`, `JPY`, `AUD`, `CAD`, `CHF`, `NZD`, `BTC`, `XAU`).
    3. If any single currency has net exposure $> 2$ (e.g. 3 long USD trades, or 3 long EUR trades), sort by confidence and filter the lowest-confidence trade down to a maximum of 2.

### 3.9 Point-In-Time Integrity in Services (`market_data_service` & `market_structure_service`)
- **Current Defect**: Unbounded queries lacking `timestamp <= as_of`.
- **Hardened Invariant**:
  - Add `as_of: datetime | None = None` to `get_bars_unified` in `MarketDataService`.
  - Constrain all SQL queries with `.where(PriceOHLCV.timestamp <= eff_now)`.
  - Use `clock.now()` exclusively instead of `datetime.now(timezone.utc)`.

---

## 4. Verification & Quality Gates Plan

1. **Gate 1-2 (Lint & Format)**: `venv\Scripts\python.exe -m ruff check src/` and `ruff format --check <changed_files>`.
2. **Gate 3 (Layer Architecture)**: `venv\Scripts\lint-imports.exe`.
3. **Gate 4 (Types)**: `npx pyright src/` (0 errors, 0 warnings).
4. **Gate 5-6 (Pytest)**: Targeted and full test suites with zero regressions.
5. **Gate 7 (Docs)**: `venv\Scripts\python.exe scripts/generate_ast_docs.py --check`.
6. **Gate 8 (Smoke)**: `venv\Scripts\python.exe -m monika.interfaces.cli.main doctor --offline`.
7. **Gate 11 (High-Fidelity Behavioral Simulation)**:
   - Standalone simulation script `scratch/verify_intelligence_and_graph_simulation.py` proving:
     1. Multi-timeframe bar ingestion with point-in-time cutoff.
     2. TimesFM forecast generation with USDJPY positive DXY drift.
     3. Order flow CVD calculation with empty cache fallback to DB via `OrderFlowService`.
     4. Debate Judge adjudication proving on-the-fly confluence verification and zero score fabrication.
     5. LevelSynthesizer geometry repair verifying symbol digits and strict inversion rejection.
     6. Reflection node algorithmic net currency exposure filtering.
