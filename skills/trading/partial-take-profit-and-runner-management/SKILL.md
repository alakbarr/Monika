---
name: partial-take-profit-and-runner-management
description: "Position lifecycle: partial profit taking, breakeven, and runner trailing."
category: TRADING
version: 1.0.0
platforms: [windows, linux, macos]
tags: [partial_tp, breakeven, trailing_stop, risk_management, execution]
---

# Partial Take Profit and Runner Management Playbook

## 1. Core Philosophy: Asymmetric Risk Neutralization
Institutional trade management seeks to convert speculative exposure into a "risk-free" trade as soon as structural milestones are achieved, while preserving upside potential to capture high-beta trending moves (runners).

Key Objectives:
1. **Capital Preservation**: Eliminate catastrophic loss risk by moving stop loss to breakeven once Target 1 is secured.
2. **Profit Banked**: Realize partial gains (typically 50% to 70% of total volume) at high-probability liquidity pools (opposing liquidity, session extremes, ADR boundaries).
3. **Runner Exploitation**: Allow residual volume (30% to 50%) to trail dynamic market structure (ATR trail or swing point trail) into higher-timeframe targets.

## 2. Multi-Stage Scale-Out Architecture

### Stage 1: Initial Risk Zone (Entry to Partial TP1 Trigger `1.00 ATR`)
- **Stop Loss**: Maintained strictly at verified structural invalidation point (minimum `>= 1.0x H4 ATR`).
- **Rule**: Avoid tightening stop loss prematurely into micro-noise before the configured `partial_tp1_atr_multiple` (`1.00x ATR` default in `TrailingStopConfig`) is reached.

### Stage 2: Partial TP1 (`60%` @ `+1.00 ATR`) & Breakeven (`+0.05 ATR`)
- **Automated Engine Parity**: `ClientOrderEmulator` & `TrailingStopManager` share `compute_partial_tp1_plan` (from `monika.core.risk.trailing_math`) governed by `TrailingStopConfig` (`partial_tp_enabled=True`, `partial_tp1_fraction=0.60`, `partial_tp1_atr_multiple=1.00`, `partial_tp1_be_buffer_atr=0.05`).
- **Fail-Closed Lot Rounding**: Partial close volume is strictly rounded **DOWN** to broker `lot_step` and executed ONLY if both `partial_lots >= min_lot` and `runner_lots >= min_lot` (e.g. `0.01` total lot skips partial split safely and falls back to full-position BE move without rounding volume up!).
- **Manual HITL Action**: When proposing discretionary partial scale-out from chat:
  `propose_action(action_type="partial_close_and_breakeven", params={"ticket": ticket, "volume": partial_vol})`.

### Stage 3: Runner Trailing Protocol (`40%` Remainder -> `2.25 ATR` TP2)
- **Remaining Exposure**: Default `40%` (`1 - partial_tp1_fraction`) trails dynamically while protected by BE SL (`entry +/- 0.05 ATR`) toward `runner_tp2_atr_multiple` (`2.25x ATR`) or higher-timeframe liquidity pool (`trailing_atr_multiple` & swing structure).

## 3. Operational Tool Commands in Monika
- **Partial Close & Breakeven**:
  `propose_action(action_type="partial_close_and_breakeven", params={"ticket": 12345, "volume": 0.05, "reason": "TP1 hit at opposing H1 liquidity"})`
- **Bulk Risk Neutralization**:
  `propose_action(action_type="bulk_breakeven", params={"only_profit": True, "symbol": "EURUSD"})`
- **Set Trailing Stop**:
  `propose_action(action_type="set_trailing_stop", params={"ticket": 12345, "trailing_pips": 25.0})`
- **Emergency Protection**:
  `propose_action(action_type="secure_positions", params={"only_profit": True})`
