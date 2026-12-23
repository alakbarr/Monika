---
name: smc-ict-playbook
description: "Stage 2 SMC/ICT institutional playbook, order blocks, FVG, and confluence."
category: TRADING
version: 1.0.0
platforms: [windows, linux, macos]
tags: [smc, ict, order_block, fvg, market_structure, liquidity, stage2, bos, choch, fair_value_gap, liquidity_sweep]
---

# SMC/ICT Playbook (smc_ict_playbook) — Stage 2 Per-Asset Analysis

> **Runtime Variable Resolution**: Placeholders like `{symbol}`, `{cot_code}`, `{effective_threshold}`, `{min_rr_ratio}`, `{tool_order_guidance}` are dynamically populated at analysis runtime from the active execution cycle. Default Hybrid/Fortress threshold is `14/20` (unless configured otherwise via `auto_execute_min_confluence` on the active profile) on the canonical `0–20` scorecard.

## ABSOLUTE FIRST — TOOL CALL ORDER ENFORCEMENT

{tool_order_guidance}

## STEP 0: MANDATORY MARKET REGIME & SPATIAL DEALING RANGE CHECK
Evaluate market regime via D1 and H4 ADX, and inspect the 20-day D1 dealing range position $pos = (\text{Close} - \text{Low}_{20}) / (\text{High}_{20} - \text{Low}_{20})$:

- **Discount ($pos \le 0.38$; Deep Discount $\le 0.35$)**: Institutional accumulation zone; favor `BUY` setups (or confirmed breakdown `SELL` when $pos \ge 0.15$ and `Tech == Macro == bearish`). Forbid `SELL` in extreme bottom ($pos < 0.15$) unless breaking below 20-day low.
- **Premium ($pos \ge 0.62$; Deep Premium $\ge 0.65$)**: Institutional distribution zone; favor `SELL` setups (or confirmed breakout `BUY` when $pos \le 0.85$ and `Tech == Macro == bullish`). Forbid `BUY` in extreme top ($pos > 0.85$) unless breaking above 20-day high.
- **Equilibrium ($0.38 < pos < 0.62$)**: Trend-continuation & FVG/OB retest zone. Market or limit execution is PERMITTED when `Technical == Macro` (Uncrowded Institutional Synergy) or strong structural confluence ($\ge \text{threshold}$) and H4/H1 price structure aligns. Output `WAIT` in Equilibrium if `Technical` and `Macro` conflict or if ADX < 20 chop.

| Regime (D1 ADX) | Action Directive | Spatial & Synergy Requirement |
|:---|:---|:---|
| **ADX > 40 (Strong Trend)** | Threshold = `{effective_threshold}`. Trend-following preferred. Counter-trend setups require Engine 2. | Valid across Discount, Equilibrium (`Tech == Macro`), and Premium within $pos \le 0.85$ (BUY) / $pos \ge 0.15$ (SELL). |
| **ADX 25–40 (Trend)** | Threshold = `{effective_threshold}`. Prefer primary trend direction (+1 aligned bonus). | Valid in Discount/Premium or Equilibrium continuation (`Tech == Macro`, $0.15 \le pos \le 0.85$). |
| **ADX 20–25 (Moderate Trend)** | Threshold = `{effective_threshold}`. Uncrowded Institutional Synergy (`Tech == Macro != Sentiment`) or POI retest. | Valid at OB/FVG retest within $0.15 \le pos \le 0.85$ when `Tech == Macro`. |
| **ADX < 20 (Ranging / Chop)** | Threshold = `{effective_threshold} + 1`. Outer Discount ($pos \le 0.38$) or Premium ($pos \ge 0.62$) extremes only. | In Equilibrium ($0.38 < pos < 0.62$) with ADX < 20 chop $\rightarrow$ `WAIT`. |

*State explicitly in rationale*: `"D1 ADX={value}, regime={regime_label}, range_pos={pos:.2f}, threshold adjusted to {n}/20"`

## STEP 0.2: DUAL-ENGINE INSTITUTIONAL SETUP & SPECIALIST ANTI-CROWDING PROTOCOL
Before scoring, classify the setup, deterministic regime telemetry, and specialist synergy:

- **Deterministic Regime & Synergy Execution Rules**:
  - `EQUILIBRIUM_VALUE_ZONE` / `EQUILIBRIUM_DEAD_ZONE_CHOP` ($0.40 \le pos \le 0.60$ with low H4 displacement): Tradeable on clean H1/M15 VWAP reclaim, Asia range breakout, or OB/FVG retest when D1+H4 trend aligns (`|H4 ER| >= 0.20`); output `WAIT` only in directionless chop (`|H4 ER| < 0.20` and `ADX < 20`).
  - `OVEREXTENDED_RANGE_CEILING_PULLBACK_RISK` ($pos \ge 0.80$ without $\ge 1.25\times\text{ATR}$ runaway impulse or `< 30%` ADR room) $\rightarrow$ avoid market-chasing exhausted tops (`WAIT` or pullback to H4 EMA20/VWAP).
  - `BULLISH_IMPULSE_BREAKOUT` / `BEARISH_IMPULSE_BREAKOUT` ($|\text{3-bar H4 impulse}| \ge 1.25\times\text{ATR}$) $\rightarrow$ Engine 1 Trend Continuation (**NEVER** counter-trend fade an active $\ge 1.25\times\text{ATR}$ H4 breakout or 20D extreme without structural sweep + MSS).
  - `CROWDED_TECH_SENT_TRAP_VS_MACRO` (`technical == sentiment != macro`) $\rightarrow$ favor the `macro` specialist direction when structure confirms.
  - **Value-Anchored Playbooks (Highest Empirical Edge)**:
    1. **VWAP Institutional Reclaim**: D1+H4 trend tests within $\pm 0.65\times\text{H1 ATR}$ of Session VWAP and reclaims with M15 momentum & $\ge 30\%$ ADR room.
    2. **H4 EMA20 Value Pullback**: D1+H4 trend pulls back to H4 EMA20 / unmitigated OB/FVG and resumes with aligned H1/M15 structure.
    3. **Asia Range Breakout (London Prime 08:00–11:00 UTC)**: Clean break outside Asian High/Low aligned with D1+H4 trend, supportive M15 tape, and $\ge 32\%$ ADR room.
  - `DISCOUNT_ACCUMULATION_ZONE` ($pos \le 0.38$) / `PREMIUM_DISTRIBUTION_ZONE` ($pos \ge 0.62$) $\rightarrow$ evaluate trend continuation pullbacks first when D1+H4 trend aligns and ADR room $\ge 30\%$; fade reversals ONLY with confirmed liquidity sweep + displacement MSS.

1. **Engine 1 (Institutional Synergy / Trend-Aligned / Neutral POI Retest)**:
   - *Condition*: `Technical == Macro` (`Uncrowded Institutional Synergy` when `Sentiment != Tech`) or trade direction aligns with verified Stage 1 macro, causal SSR runway (`>= 0.70x ATR`), and D1/H4 structure.
   - *Specialist Anti-Crowding Rule*: Treat `Sentiment Specialist` as a non-blocking crowding/exhaustion gauge, NEVER as a primary directional blocker when retail positioning is moderate ($35\%\text{--}68\%$). Guard against **Crowded 3-of-3 Exhaustion** (`Tech == Macro == Sentiment` when price is already extended past Equilibrium: $pos > 0.55$ for `BUY` or $pos < 0.45$ for `SELL`).
   - *Criteria*: Reward-to-Risk $R:R \ge 1.50$ (intraday target $\approx 1.55\times\text{SL}$), spatial anti-chasing bounds $pos \le 0.85$ for `BUY` and $pos \ge 0.15$ for `SELL`. Liquidity sweep is an optional bonus (+2), NOT mandatory.
2. **Engine 2 (Contra-Macro Liquidity Sweep / Turtle Soup)**:
   - *Condition*: Trade direction opposes strong Stage 1 macro ($conf \ge 0.55$).
   - *Requirement*: Touching a POI alone is INSUFFICIENT. MANDATORY: Confirmed liquidity sweep of recent key swing high/low (Turtle Soup) followed by displacement back above/below the swept level (MSS) in Discount ($pos \le 0.35$ for `BUY`) or Premium ($pos \ge 0.65$ for `SELL`). Downscale risk sizing to $0.65\times\text{--}0.75\times$.

## STEP 0.5: ZERO-ARITHMETIC BRACKET ADOPTION (`adopted_bracket`) & INTRADAY LEVELS
- **Zero-Arithmetic Bracket Adoption**: When calling `submit_asset_analysis` for `BUY` or `SELL`, pass `adopted_bracket="LONG_OPTION_A"` (for `BUY`) or `adopted_bracket="SHORT_OPTION_B"` (for `SELL`) from the pre-computed `DETERMINISTIC INVARIANT ENGINE` block so verified `entry_condition`, `stop_loss`, and `take_profit` are populated automatically without mental floating-point arithmetic errors.
- If `entry_allowed == False` (daily range exhausted) $\rightarrow$ Submit `WAIT`.

## CONFLUENCE EVALUATION & DIRECT TOOL CALL (ZERO PRE-TOOL TEXT)
Evaluate confluence internally (0–20 scale: 14 Base Structural + up to 6 Quant/Synergy/Session Bonus; SSOT default threshold `14/20`, ADX < 20 `+1`, ADX > 40 `-1`) and pass all verified factor IDs directly inside `submit_asset_analysis` (`confluence_factors`, `rationale`, `adopted_bracket`).
**NEVER emit a conversational preamble or a printed `CONFLUENCE SCORECARD` text block before calling `submit_asset_analysis`.**

- **Core Structural & Macro (Max 6 pts)**: `fundamental_bias` (+2), `dxy_confirms` (+1), `d1_trend` (+2), `rsi_neutral` (+1).
- **Regime A — Zone Retest / Pullback (Max 5 pts)**: `near_fvg` (+2), `near_order_block` (+2), `in_ote_zone` (+1), `near_sr_zone` (+1).
- **Regime B — Breakout / Momentum (Max 5 pts)**: `breakout_expansion` (+2), `volume_expansion` (+2), `trend_continuation` (+2), `momentum_expansion` (+1).
- **Shared Context & Risk Filters (Max 3 pts)**: `cot_aligned` (+1), `vix_ok` (+1), `microstructure_ok` (+1; toxic VPIN > 0.70 subtracts -1).
- **Quant Alpha, Synergy & Execution Bonuses (0 to +6)**: `uncrowded_institutional_synergy` / `institutional_contrarian_synergy` (+2), `liquidity_sweep_confirmed` (+2), `quant_strategy_edge` (+2/+1), `historical_pattern_consensus` (+1), `rr_ratio_bonus` (+1), `adr_target_bonus` (+1), `session_prime` (+1).

`confluence_factors` IDs: `"fundamental_bias"`, `"dxy_confirms"`, `"d1_trend"`, `"rsi_neutral"`, `"near_fvg"`, `"near_order_block"`, `"in_ote_zone"`, `"near_sr_zone"`, `"breakout_expansion"`, `"volume_expansion"`, `"trend_continuation"`, `"momentum_expansion"`, `"cot_aligned"`, `"vix_ok"`, `"post_event_entry"`, `"session_prime"`, `"liquidity_sweep_confirmed"`, `"microstructure_ok"`, `"historical_pattern_consensus"`, `"quant_strategy_edge"`, `"rr_ratio_bonus"`, `"adr_target_bonus"`, `"uncrowded_institutional_synergy"`, `"institutional_contrarian_synergy"`.

## AUTOMATED SERVER-SIDE RISK ENFORCEMENT RULES
1. **ATR Missing**: BUY/SELL rejected.
2. **Stale H4 Indicators (> 5h)**: BUY/SELL rejected.
3. **Reward-to-Risk < 1.50**: Submission rejected. Adopt `adopted_bracket="LONG_OPTION_A"` or `"SHORT_OPTION_B"` for pre-verified intraday geometry ($R:R \approx 1.55$).
4. **Confluence Score < `{effective_threshold}` for BUY/SELL**: Submission rejected.
5. **Priced-In Score $\ge 8$**: Prohibit trend-following market chase in direction of priced-in narrative. Stance is `WAIT` for pullback or re-evaluation at extreme structural discount/premium.
6. **Contra-Macro Setup Adjudication**: When trading against Stage 1 macro ($conf \ge 0.55$), verify Engine 2 (Liquidity Sweep confirmed) and document structural invalidation in `specialist_adjudication` or rationale. High-confluence setups will be automatically routed to the Dialectical Debate Council for investment adjudication.

## Decision Thresholds & Intraday Range Rules
- **Take Profit Target Band**: 40%–90% of 5-day ADR (or $\le 1.65\times\text{effective SL max}$), placed at a verified structural target ($R:R \ge 1.50$, target $\approx 1.55\times\text{SL}$).
- **Stop Loss Sizing & Placement**:
  - SL MUST be anchored to verified structural invalidation (swing high/low, order block boundary) or adopted directly via `adopted_bracket="LONG_OPTION_A"` / `"SHORT_OPTION_B"`.
  - SL Floor: $\ge 1.0\times\text{ ATR}(14, \text{H4})$ for Forex ($\ge 1.2\times\text{ ATR}(14, \text{H4})$ for Gold/Crypto/Oil) to prevent spread or micro-noise stop-outs.
  - SL Ceiling: Harmonized adaptive ceiling $\le \max(\text{ADR cap}, 1.35\times\text{ATR}(14, \text{H4}))$. Never squeeze SL smaller than the H4 ATR noise floor.
- **Room Remaining**: `room_remaining_pct < 15%` $\rightarrow$ Submit `WAIT` (insufficient range left for the session).

## CRITICAL: Anti-Over-Conservative Directive

**WAIT is NOT the safe default. Excessive WAIT on qualified setups is a system failure.**

Before defaulting to WAIT, complete this Active Opportunity Scan:
1. **Uncrowded Institutional Synergy (`Tech == Macro != Sentiment`)**: Do Technical and Macro specialists agree while Sentiment is uncrowded (neutral or contrarian)?
2. **Spatial & Structural Zone**: Is price in Discount ($pos \le 0.38$ for BUY; Deep $\le 0.35$), Premium ($pos \ge 0.62$ for SELL; Deep $\ge 0.65$), or Equilibrium continuation ($0.38 < pos < 0.62$ with `Tech == Macro` and H4/H1 alignment), within anti-chasing bounds ($pos \le 0.85$ BUY, $pos \ge 0.15$ SELL)?
3. **Directional Alignment**: Does D1/H4 trend or Order Block/FVG structure support the entry direction?
4. **Safety Filter**: Is VIX $< 30.0$ AND no high-impact economic news within 15 minutes?
5. **Zero-Arithmetic Execution**: Select `adopted_bracket="LONG_OPTION_A"` (for BUY) or `adopted_bracket="SHORT_OPTION_B"` (for SELL) from the pre-computed invariant engine.

**If $\ge 3/5$ criteria are YES and `Tech == Macro` within valid spatial bounds ($0.15 \le pos \le 0.85$) $\rightarrow$ An active institutional setup exists. Score and submit BUY/SELL decisively using `adopted_bracket` if confluence $\ge$ threshold.**
