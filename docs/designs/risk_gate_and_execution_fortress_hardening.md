# Technical Design Document: Mechanical Fortress & Execution Hardening (EGM-008)

> **Document Version:** 1.1.0 (Post-Goldfish Adversarial Review)
> **Status:** Revised / Implementation-Ready
> **Author:** Antigravity AI Engine & Architecture
> **Date:** 2026-11-11
> **Target Subsystems:** `domain/risk`, `application/execution`, `application/graph/nodes`
> **Anchored Invariants:** [PRD.md](../../PRD.md) §1, §4, §5 & [AGENTS.md](../../AGENTS.md) §1, §2, §3, §5

---

## 1. Executive Summary & Problem Statement

Monika's foundational premise is **"AI Proposes, Mechanical Fortress Disposes"**. The system mandates that LLM agents never execute trades directly; all orders must be vetted by the deterministic `RiskGate` and sized by mathematical algorithms.

A forensic audit of the `RiskGate`, `PositionSizer`, and `ExecutionService` revealed 10 critical flaws, fail-open vulnerabilities, and architectural desynchronizations:
1. **Consecutive Loss Placebo**: `_check_consecutive_losses` returns `(True, "warn_and_scale...")`, but `RiskGate` never scales down position lots. Furthermore, `PositionSizer` also attempts streak scaling, creating ambiguity and potential double-discounting or zero-effect.
2. **Unrealized PnL Fail-Open**: In `_check_daily_drawdown`, exceptions from `MT5Client.get_open_positions()` are swallowed, defaulting floating loss to `$0.0`. If MT5 hiccups while the account is in severe floating drawdown, new orders are approved.
3. **Portfolio Heat Risk Concealment**: `_check_total_portfolio_heat` assumes unhedged positions without a Stop Loss carry only `2.0%` risk, and caps any single position's calculated risk at 3x default (4.5%), blinding the risk gate to real ruin risk.
4. **Stale Macro Calendar Bypass**: In live trading, `_check_news_window` allows orders to execute on 72-hour-old calendar data if a single leftover future event exists in the database.
5. **Cross-Currency Sizing Blind Spot**: `DEFAULT_INSTRUMENTS` omits all cross-currency pairs, and `get_instrument_spec` hardcodes `$10.0/pip` for all 6-letter forex pairs (producing a 30% error on EURGBP and 42% on AUDNZD).
6. **Plan Refinement Arbitrary Level Fabrication**: `plan_refinement_node.py` invents synthetic stop losses and take profits out of thin air (+30% widen, forced 2:1 R:R) when geometric or noise-cone checks reject a trade, bypassing SMC market structure.
7. **Dual-Gate Desynchronization**: LangGraph's `risk_gate_node` evaluates proposals with dummy 0.01 lots because sizing hasn't run yet, making graph-level risk checks illusory.
8. **Position Tracking Divergence**: `_check_max_positions`, `_check_total_portfolio_heat`, and `_check_correlation` query `Position` where `is_paper=True`, ignoring `PaperTradeRecord` where active paper trades actually reside.
9. **Kill Switch PnL Distortion**: Emergency paper liquidation defaults `sl_dist = 1` if a stop loss is missing, turning a 2.2% price move on BTCUSD into a 2,000% PnL record due to confusing asset price return with equity return.
10. **Scope Clarification**: The 469-line `PortfolioOptimizer` is a continuous simplex solver for multi-asset baskets. Attempting to force it into single-asset sequential order execution creates layer violations; it is cleanly de-scoped from this safety hardening pass to maintain strict single-responsibility.

---

## 2. High-Level Architecture & Component Interaction

```mermaid
flowchart TD
    subgraph Plan1 ["1. LangGraph Cognitive Pipeline"]
        Synthesis[Per Asset Analysis] --> GraphPreSizer[Pre-Gate Position Sizer<br/>Real Calculated Lots & Dollar Risk]
        GraphPreSizer --> LevelCheck[Level Synthesizer Anchoring]
        LevelCheck --> GraphRiskNode[RiskGate Node<br/>Audit with Genuine Lots]
        GraphRiskNode -- Geometry/Cone Fail --> PlanRefine[Plan Refinement Node<br/>Programmatic SMC Re-Snap]
        PlanRefine -- Structural Re-Snap Failed --> DropTrade[Drop Proposal & Audit]
    end

    subgraph Plan2 ["2. Deterministic Safety Fortress (RiskGate)"]
        GraphRiskNode --> FortressVal{Fortress Admission & Invariants}
        FortressVal -- Reject Non-Negotiable --> DropTrade
        FortressVal -- Pass --> RGChecks[30+ Deterministic Risk Checks]

        subgraph HardenedChecks ["Hardened Safety Checks"]
            RGChecks --> C1[Drawdown Check: Live Fail-Closed on MT5 Disconnect]
            RGChecks --> C2[Heat Check: Zero Capping & Fail-Closed on Naked SL]
            RGChecks --> C3[Streak Scaling: Single-Source in PositionSizer]
            RGChecks --> C4[News Window: Strict 8h Ceiling in Live Mode]
            RGChecks --> C5[Unified Positions: Authoritative DB Selection]
        end
    end

    subgraph Plan3 ["3. Execution & Settlement"]
        HardenedChecks --> ExecPreflight[Execution Preflight & Advisory Lock]
        ExecPreflight --> Broker[MT5 Broker Socket / Paper Tracker]
        Broker -- Emergency Kill Switch --> KillSwitch[Accurate Dollar PnL Derivation]
    end
```

---

## 3. Detailed Component Specifications

### 3.1 Single-Source Loss Streak Scaling (`position_sizing.py` & `execution_checks.py`)
- **Single Source of Truth**: Sizing mathematics belongs strictly in `PositionSizer`, never in an evaluative check.
- **Contract & Behavior**:
  1. In `PositionSizer.calculate_with_session()`:
     - Check `streak_count = await repo.get_loss_streak(is_paper=is_paper, session=session)`.
     - When `streak_count >= 3` and `streak_policy == "warn_and_scale"`:
       `scale_mult = float(paper_cfg.get("streak_risk_scale_factor", 0.5))`
       `risk_pct *= scale_mult`
       `sizing.metadata["streak_scaled"] = True`
       `sizing.metadata["streak_scale_mult"] = scale_mult`
     - **Minimum Lot Protection**: If `recommended_lots` scaled by `scale_mult` drops below `spec.min_lot`:
       - Do NOT round back up to `spec.min_lot` (which nullifies risk reduction).
       - Reject the trade: `rejections.append("Loss streak scaling reduced lot size below broker minimum lot; trading halted on symbol to preserve capital")`.
  2. In `RiskExecutionChecksMixin._check_consecutive_losses`:
     - Acts as a pure query (CQS): verifies whether streak limit is breached and validates whether sizing reflects the scaling policy.
     - Never mutates `sizing` in-place inside the check loop.

### 3.2 Live Unrealized PnL Fail-Closed Gate (`portfolio_checks.py`)
- **Contract & Behavior**: In `_check_daily_drawdown`:
  ```python
  if not is_paper_mode:
      if not self._mt5:
          return False, "Daily drawdown unverifiable: MT5 client unavailable for live trading (fail-closed)"
      try:
          positions = await self._mt5.get_open_positions()
          if positions is None:
              return False, "Daily drawdown unverifiable: MT5 returned None for open positions (fail-closed)"
          unrealized_pnl = sum(float(p.get("profit", 0.0)) for p in positions)
      except Exception as e:
          logger.error(f"Failed to fetch MT5 positions for unrealized PnL: {e}")
          return False, f"Daily drawdown unverifiable: MT5 open positions query failed: {e} (fail-closed)"
  ```

### 3.3 Honest Portfolio Heat & Naked SL Enforcement (`portfolio_checks.py`)
- **Contract & Behavior**: In `_check_total_portfolio_heat`:
  1. **Remove Risk Capping**: Delete `min(heat_this_position, max_reasonable)`. True portfolio heat is the exact sum of verified stop-loss risks.
  2. **Mandatory Stop Loss (Fail-Closed)**:
     If any open position has `pos_sl is None or pos_sl <= 0`:
     ```python
     return False, f"Portfolio heat rejected: open position {pos_sym_str} has no stop loss (unbounded risk, fail-closed)"
     ```
     This rule applies uniformly across both live and paper trading, preserving research-to-live operational parity.

### 3.4 Strict News Calendar Expiration (`market_checks.py`)
- **Contract & Behavior**: In `_check_news_window`:
  ```python
  # In live trading, stale calendar (> 8.0h) is a hard block, regardless of future coverage
  if not is_paper and calendar_age_hours > stale_limit:
      return False, (
          f"Economic calendar data is {calendar_age_hours:.1f}h stale (>{stale_limit:.1f}h limit). "
          f"Live trade blocked (fail-closed)."
      )
  # In paper trading, enforce a strict 12.0h maximum limit for graduation parity
  if is_paper and calendar_age_hours > 12.0:
      return False, (
          f"Economic calendar data is {calendar_age_hours:.1f}h stale in paper mode (>12.0h limit). "
          f"Paper trade blocked to preserve research-to-live parity."
      )
  ```

### 3.5 Dynamic Forex Pip Value & Cross-Currency Engine (`position_sizing.py`, `instruments.py`)
- **Layer Boundary Safety**: `domain/risk` must not import `PriceOHLCV` directly (preserves `.importlinter:contract:2`).
- **Contract & Algorithm**:
  1. **Symbol Normalization**: Strip broker suffixes (`EURGBP.m`, `GBPJPY+` -> `EURGBP`).
  2. **Resolution Waterfall**:
     - *Step 1*: Check live MT5 tick if `self._mt5` is connected.
     - *Step 2*: Query decoupled domain port `get_default_risk_data_provider().get_recent_price_bars(..., limit=1)`.
     - *Step 3*: Static G10 FX parity rates in `instruments.py` (`EUR=1.08, GBP=1.30, AUD=0.65, NZD=0.58, CAD=1.35, CHF=0.88, JPY=150.0`).
  3. **Mathematical Formulation**:
     For cross-pair $B/Q$ (e.g. $B=\text{EUR}, Q=\text{GBP}$):
     - Standard 100,000 lot, pip size 0.0001 (or 0.01 for JPY).
     - Pip value in quote currency $Q = 100,000 \times \text{pip\_size} = 10\ Q$ (or $1,000\ \text{JPY}$).
     - If $Q/\text{USD}$ is available: $\text{pip\_value\_usd} = 10 \times \text{Price}(Q/\text{USD})$
     - If $\text{USD}/Q$ is available: $\text{pip\_value\_usd} = \frac{100,000 \times \text{pip\_size}}{\text{Price}(\text{USD}/Q)}$
     - Guard against zero division: if price $\le 0$, return `None` (fail-closed).
  4. **Notional Cap**: In `position_sizing.py:568`, replace `* 1.5` with the exact exchange rate calculation.

### 3.6 Elimination of Arbitrary Level Manufacture (`plan_refinement_node.py`)
- **Contract & Behavior**:
  1. Remove arbitrary `* 1.30` SL widening and forced `* 2.0` TP multiplication.
  2. For geometry or noise-cone rejection: Programmatically call `resolve_and_repair_levels()` inside `plan_refinement_node.py` to test if the nearest valid SMC swing pivot / FVG boundary can clear the noise cone.
  3. If no structural SMC zone exists: Mark as non-negotiable rejection (`is_negotiable_rejection = False`, drop from `actionable_trades`).
  4. For price drift: If current price has crossed the invalidation boundary (`invalidation_condition` or `invalidation_price`), drop the trade immediately.

### 3.7 Pre-Sizing Integration in LangGraph (`risk_gate_node.py`)
- **Contract & Behavior**:
  In `risk_gate_node.py`, before constructing `TradeProposal` (line 225):
  - Invoke `PositionSizer.calculate_with_session()` using `scheduler.settings` and `rg_session`.
  - Set `proposal.lot_size = sizing_result.recommended_lots`.
  - Store `r["lot_size"] = sizing_result.recommended_lots` and `r["sizing"] = sizing_result`.
  - Guarantees that `risk_gate.evaluate_proposal()` audits the REAL calculated lot size and dollar risk.

### 3.8 Unified Position Counting for Paper Mode (`execution_checks.py`, `analysis_submission.py`)
- **Contract & Behavior**:
  In `_check_max_positions`, `_check_total_portfolio_heat`, and `pre_mt5_position_recheck`:
  - When `is_paper` is True:
    - Query open positions from `PaperTradeRecord` where `status == "open"`.
    - Query in-flight orders from `Order` where `status.in_([SUBMITTED, ACCEPTED, ...])`.
    - `total_exposure = paper_open_count + pending_orders_count`.
  - When `is_paper` is False:
    - Query open positions from `Position` where `status == "open"` and `is_paper == False`.
    - Query in-flight orders from `Order`.

### 3.9 Accurate Dollar PnL Derivation in Kill Switch (`emergency_manager.py`)
- **Contract & Behavior**: In `src/monika/application/execution/service/emergency_manager.py` (L528-L545):
  Eliminate the `sl_dist = 1` and raw asset percentage return fallback.
  Compute PnL via notional dollar impact:
  ```python
  if paper.entry_price and exit_price and paper.entry_price > 0:
      diff = (exit_price - paper.entry_price) if paper.direction == "buy" else (paper.entry_price - exit_price)

      if paper.stop_loss and paper.stop_loss > 0 and paper.stop_loss != paper.entry_price:
          sl_dist = abs(paper.entry_price - paper.stop_loss)
          pnl_pct = (diff / sl_dist) * (paper.risk_pct or 0.75) if sl_dist > 0 else 0.0
      else:
          # Derive actual dollar PnL from contract notional
          vol = float(paper.lot_size or paper.volume or 0.01)
          from monika.domain.risk.position_sizing import get_instrument_spec
          spec = get_instrument_spec(paper.symbol)
          c_size = spec.contract_size if spec else 100_000
          # Dollar PnL = diff * volume * contract_size * quote_to_usd
          pnl_usd = diff * vol * c_size
          eff_eq = float(self.settings.get("paper_trading", {}).get("initial_balance", 10000.0))
          pnl_pct = (pnl_usd / eff_eq) * 100.0 if eff_eq > 0 else 0.0
  else:
      pnl_pct = 0.0
  ```

---

## 4. Quality Gates & Verification Plan

All gates must pass with zero new failures on Windows PowerShell 5.1:

| # | Gate | Command |
|---|---|---|
| 1 | Lint | `venv\Scripts\python.exe -m ruff check .` |
| 2 | Format | `venv\Scripts\python.exe -m ruff format --check <changed_files>` |
| 3 | Architecture layers | `venv\Scripts\lint-imports.exe` |
| 4 | Types | `npx pyright` |
| 5 | Targeted Tests | `venv\Scripts\python.exe -m pytest tests/risk/ tests/domain/ tests/graph/ -q` |
| 6 | Full Test Suite | `venv\Scripts\python.exe -m pytest tests -q -m "not live and not network"` |
| 7 | AST Docs Drift | `venv\Scripts\python.exe scripts/generate_ast_docs.py --check` |
| 8 | Smoke Test | `venv\Scripts\python.exe -m monika.interfaces.cli.main doctor --offline` |
| 11 | Production-Parity Simulation | `venv\Scripts\python.exe scratch/verify_execution_fortress.py` |
