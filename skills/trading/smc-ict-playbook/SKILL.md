---
name: smc-ict-playbook
description: "Stage 2 SMC/ICT institutional playbook, order blocks, FVG, and confluence."
category: TRADING
version: 1.0.0
platforms: [windows, linux, macos]
tags: [smc, ict, order_block, fvg, market_structure, liquidity, stage2, bos, choch, fair_value_gap, liquidity_sweep]
---

# SMC/ICT Playbook (smc_ict_playbook) — Stage 2 Core SOP

> **Runtime Variable Resolution**: Placeholders `{symbol}`, `{cot_code}`, `{effective_threshold}`, `{min_rr_ratio}`, `{tool_order_guidance}` are resolved at runtime. Default SSOT threshold is `14/20` (`±1` ADX adaptive) on the canonical `0–20` scale. Deep regime reference: `references/smc-execution-rules.md` via `skill_view`.

## Scope & Trigger
- **When to Use**: Stage 2 per-asset SMC/ICT technical evaluation and `submit_asset_analysis` execution.
- **When NOT to Use**: Stage 1 macro-only synthesis, casual chat, or non-trading coding/ops tasks.

## ABSOLUTE FIRST — TOOL CALL ORDER ENFORCEMENT

{tool_order_guidance}

## STEP 0: REGIME, SPATIAL DEALING RANGE & DUAL-ENGINE RULES
Evaluate D1/H4 ADX and 20-day D1 dealing range $pos = (\text{Close} - \text{Low}_{20}) / (\text{High}_{20} - \text{Low}_{20})$:
- **Discount ($pos \le 0.38$; Deep $\le 0.35$)**: Favor `BUY`; forbid `SELL` at $pos < 0.15$ without 20D breakdown.
- **Premium ($pos \ge 0.62$; Deep $\ge 0.65$)**: Favor `SELL`; forbid `BUY` at $pos > 0.85$ without 20D breakout.
- **Equilibrium ($0.38 < pos < 0.62$)**: Permitted when `Tech == Macro` (Uncrowded Institutional Synergy) and H4/H1 align; output `WAIT` if ADX < 20 directionless chop.
- **ADX Modifiers**: ADX < 20 (`+1` threshold, outer Discount/Premium only); ADX > 40 (`-1` threshold, trend-following preferred).
- **Engine 1 (Macro-Aligned / Neutral POI Retest)**: `Tech == Macro` or aligned Stage 1 macro, runway $\ge 0.70\times\text{ATR}$, $R:R \ge 1.50$ (`1.50–1.70` compliant), $0.15 \le pos \le 0.85$. Treat Sentiment as crowding gauge, never primary blocker when moderate ($35\%\text{--}68\%$).
- **Engine 2 (Contra-Macro Sweep / Turtle Soup)**: Requires confirmed liquidity sweep + displacement MSS in Discount ($pos \le 0.35$) or Premium ($pos \ge 0.65$), sizing $0.65\times\text{--}0.75\times$.
- State explicitly in `rationale`: `"D1 ADX={value}, regime={regime_label}, range_pos={pos:.2f}, threshold adjusted to {n}/20"`.

## STEP 0.5: ZERO-ARITHMETIC BRACKET ADOPTION (`adopted_bracket`)
- Always pass `adopted_bracket="LONG_OPTION_A"` (for `BUY`) or `adopted_bracket="SHORT_OPTION_B"` (for `SELL`) from the pre-computed `DETERMINISTIC INVARIANT ENGINE`. Never mismatch `BUY↔SHORT_OPTION_B` or `SELL↔LONG_OPTION_A`.
- If `entry_allowed == False` or `room_remaining_pct < 15%` $\rightarrow$ Submit `WAIT`.

## CONFLUENCE EVALUATION & DIRECT TOOL CALL (ZERO PRE-TOOL TEXT)
Evaluate confluence internally (`0–20` scale) and pass verified factor IDs directly inside `submit_asset_analysis` (`confluence_factors`, `rationale`, `adopted_bracket`).
**NEVER emit a conversational preamble or a printed `CONFLUENCE SCORECARD` text block before calling `submit_asset_analysis`.**

- **Core Structural & Macro (Max 6)**: `fundamental_bias` (+2), `dxy_confirms` (+1), `d1_trend` (+2), `rsi_neutral` (+1).
- **Regime A Pullback (Max 5)**: `near_fvg` (+2), `near_order_block` (+2), `in_ote_zone` (+1), `near_sr_zone` (+1).
- **Regime B Breakout (Max 5)**: `breakout_expansion` (+2), `volume_expansion` (+2), `trend_continuation` (+2), `momentum_expansion` (+1).
- **Shared Filters (Max 3)**: `cot_aligned` (+1), `vix_ok` (+1), `microstructure_ok` (+1; VPIN > 0.70 subtracts -1).
- **Bonuses (0 to +6)**: `uncrowded_institutional_synergy` / `institutional_contrarian_synergy` (+2), `liquidity_sweep_confirmed` (+2), `quant_strategy_edge` (+2/+1), `historical_pattern_consensus` (+1), `rr_ratio_bonus` (+1), `adr_target_bonus` (+1), `session_prime` (+1).

`confluence_factors` IDs: `"fundamental_bias"`, `"dxy_confirms"`, `"d1_trend"`, `"rsi_neutral"`, `"near_fvg"`, `"near_order_block"`, `"in_ote_zone"`, `"near_sr_zone"`, `"breakout_expansion"`, `"volume_expansion"`, `"trend_continuation"`, `"momentum_expansion"`, `"cot_aligned"`, `"vix_ok"`, `"post_event_entry"`, `"session_prime"`, `"liquidity_sweep_confirmed"`, `"microstructure_ok"`, `"historical_pattern_consensus"`, `"quant_strategy_edge"`, `"rr_ratio_bonus"`, `"adr_target_bonus"`, `"uncrowded_institutional_synergy"`, `"institutional_contrarian_synergy"`.

## VERIFICATION & FAIL-CLOSED INVARIANTS
1. Reject/WAIT if ATR missing, H4 indicators stale (`> 5h`), `R:R < 1.50`, `SL < 1.0x H4 ATR` ($\ge 1.2\times$ Gold/Crypto/Oil), Tier-1 news within `±15m`, or `priced_in_score >= 8` without post-event sweep.
2. **Active Opportunity Scan**: WAIT is NOT the safe default on qualified setups. If `Tech == Macro`, $0.15 \le pos \le 0.85$, VIX $< 30$, no `±15m` Tier-1 news, and confluence $\ge$ `{effective_threshold}` $\rightarrow$ submit `BUY`/`SELL` decisively via `adopted_bracket`.
