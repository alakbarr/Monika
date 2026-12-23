---
title: Weekly CFTC Commitments of Traders (COT) Outlook
description: Weekly CFTC Commitments of Traders institutional positioning outlook.
suggested_schedule: "00:00 UTC Sat"
timezone: "UTC"
target_symbols: ["XAUUSD", "EURUSD", "GBPUSD", "XTIUSD"]
data_capabilities:
  - cot_signals
  - cot_report
  - bond_yield_spreads
---

# Weekly CFTC Commitments of Traders (COT) Outlook

## 1. Institutional Net Positioning Shifts
- Commercial hedgers vs Non-Commercial institutional speculators in Gold, Crude Oil, Euro, and British Pound.
- Multi-week percentile ranking and extreme positioning divergence (> 90th percentile or < 10th percentile).

## 2. Smart Money Flow Integration
- Confirm whether institutional futures positioning aligns with underlying interest rate differentials.
- Check multi-timeframe positioning momentum across commercial and speculative participants.

## 3. Weekly Structural Bias
- Define directional macro biases for the subsequent trading week.

## 4. Verification & Fail-Closed Guard
- If latest CFTC COT or sovereign yield-spread feeds are missing or stale (> 8 days old), declare `NEUTRAL` / `UNKNOWN` — never interpolate or fabricate positioning percentiles.

## Verdict Format
*Verdicts are generated dynamically by MacroPlaybookRunner at runtime based on live market data.*
*Each verdict line MUST follow: `- {SYMBOL}: {BIAS} - {justification with concrete data points}`*
*Allowed biases: HOT_BULLISH, BULLISH, NEUTRAL, BEARISH, HOT_BEARISH, RISK_OFF*
