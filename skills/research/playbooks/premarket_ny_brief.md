---
title: Pre-Market New York Overlap & Catalyst Briefing
description: Pre-market New York overlap and catalyst briefing playbook.
suggested_schedule: "12:45 UTC Mon-Fri"
timezone: "UTC"
target_symbols: ["XAUUSD", "EURUSD", "GBPUSD", "XTIUSD", "BTCUSD"]
data_capabilities:
  - economic_calendar
  - dxy
  - treasury_yields
  - vix
  - fear_greed
---

# Pre-Market New York Overlap & Catalyst Briefing

## 1. London-NY Overlap Dynamics
- London midday trend check and liquidity absorption analysis.
- DXY trend continuity and US 10-year Treasury yield momentum.
- Review market-implied odds for upcoming FOMC, CPI, and Fed speakers.

## 2. Risk Appetite & Commodities
- WTI / Crude Oil (XTIUSD) inventory context and energy shock risks.
- Gold (XAUUSD) reaction to real yields and equity index pre-market futures.
- Crypto (BTCUSD) funding rates and derivative sentiment bias.

## 3. High-Impact Macro Filters
- Review US 13:30 UTC releases (NFP, CPI, Retail Sales, Unemployment Claims).
- Enforce SSOT Tier-1 news blackout (`±15m` around release).

## 4. Verification & Fail-Closed Guard
- If live DXY, yield, or calendar feeds are missing or stale, declare `NEUTRAL` / `UNKNOWN` — never fabricate consensus or market levels.

## Verdict Format
*Verdicts are generated dynamically by MacroPlaybookRunner at runtime based on live market data.*
*Each verdict line MUST follow: `- {SYMBOL}: {BIAS} - {justification with concrete data points}`*
*Allowed biases: HOT_BULLISH, BULLISH, NEUTRAL, BEARISH, HOT_BEARISH, RISK_OFF*
