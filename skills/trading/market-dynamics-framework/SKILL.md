---
name: market-dynamics-framework
description: "Framework for market expectations, priced-in scores, and macro regime shifts."
category: TRADING
version: 1.0.0
platforms: [windows, linux, macos]
tags: [market_dynamics, pricing_in, buy_the_rumor, sell_the_news, sentiment, canonical]
---

# Market Dynamics Framework — Expectations, Pricing & Event Behavior

## Part 1: Buy the Rumor, Sell the News Matrix

| Scenario | Pre-Event Market Positioning | Realized Event Outcome | Market Reaction Dynamic |
|:---|:---|:---|:---|
| **A: Fully Priced, Met** | Prior run-up $80\%\text{--}100\%$ of projected move | Meets consensus expectation | Counter-trend exhaustion / "Sell the News" liquidation. |
| **B: Fully Priced, Missed** | Prior run-up $80\%\text{--}100\%$ | Disappoints consensus | **Violent** counter-trend reversal cascade. |
| **C: Partially Priced, Beat** | Prior move $30\%\text{--}60\%$ | Exceeds consensus | Brief liquidity sweep followed by sharp trend continuation. |
| **D: NOT Priced In** | Flat consolidation or opposite pricing | Genuine surprise either way | **Large multi-day expansion** in the surprise direction. |

## Part 2: Canonical Composite Priced-In Score Calculation (1–10 Scale)

The composite Priced-In Score evaluates market anticipation across 4 quantitative pillars:

### Method 1: FedWatch Probabilities (Monetary Policy Pricing)
- Probability $> 95\%$ $\rightarrow$ Score component: $+3$
- Probability $88\%\text{--}95\%$ $\rightarrow$ Score component: $+2$
- Probability $75\%\text{--}88\%$ $\rightarrow$ Score component: $+1$
- Repricing Velocity ($> 40\%$ probability shift in 14 days) $\rightarrow$ Add $+1$ momentum premium.

### Method 2: CFTC COT Speculative Extreme (Crowded Positioning)
- Extreme Non-Commercial / Leveraged positioning ($> 90\text{th}$ percentile or $< 10\text{th}$ percentile on 52-week lookback) $\rightarrow$ Score component: $+3$
- Overcrowded positioning triggers high liquidation vulnerability on neutral/opposing catalysts.

### Method 3: Multi-Session Price Momentum & Run-Up vs ATR
- Evaluates directional price displacement against H4 ATR(14) over a 20-bar lookback window.
- Weighted USD basket change $> 3.0\%$ or symbol run-up $> 3.5\times$ ATR $\rightarrow$ Score component: $+3$
- Run-up $2.0\times\text{--}3.5\times$ ATR $\rightarrow$ Score component: $+2$
- Run-up $1.0\times\text{--}2.0\times$ ATR $\rightarrow$ Score component: $+1$

### Method 4: News Narrative & Sentiment Saturation
- Parsed via sentiment news digest extraction (`HIGH` saturation $\rightarrow +2$, `MEDIUM` $\rightarrow +1$, `LOW` $\rightarrow 0$).

### Composite Score Decision Matrix (Binding RiskGate Invariants)
| Composite Score | Institutional Label | Trading Rule & RiskGate Directive |
|:---|:---|:---|
| **8–10** | **FULLY PRICED IN** | **MANDATORY WAIT**. Prohibit opening new trend entries in event direction. Sell-the-news exhaustion risk extreme. RiskGate enforces hard block. |
| **5–7** | **LARGELY PRICED IN** | High-confluence setups only ($\ge \text{threshold}+1$). Downscale risk sizing by 30%–50%. |
| **3–4** | **PARTIALLY PRICED IN** | Standard confluence thresholds apply. |
| **1–2** | **NOT PRICED IN** | Genuine asymmetry. Pre-event positioning permitted only with tight structural invalidations. |

## Part 3: Driver Hierarchy & Conflict Resolution
1. Central Bank Rate Decisions & Quantitative Tightening/Easing Shifts
2. Geopolitical Systemic Shocks
3. Tier-1 Macroeconomic Data Releases (US CPI, NFP, GDP)
4. FedWatch Repricing & Sovereign Yield Curve Shifts
5. CFTC COT Extreme Positioning
6. Equity Volatility (VIX Index) Expansion
7. Dollar Index (DXY) Trend Continuity
8. Technical Chart Levels & Liquidity Pools

*Conflict Resolution Rule*: Fresh fundamental data and empirical cross-asset decoupling metrics (`corr_dxy_20d`, `corr_us10y_real_20d`) supersede stale static assumptions. Always distinguish short-term tactical catalysts (`1–3d`) from medium-term structural regimes (`1–4w`). When conflicting macro data produces low conviction ($< 50\%$), submit `WAIT`.
