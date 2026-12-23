---
name: mt5_slippage_defense
description: Asset-scaled slippage and requote defense during high volatility
version: 1.1.0
category: CRYSTALLIZED
learned_at: "2026-10-13 17:31:59"
platforms:
  - windows
  - linux
  - macos
---

# Learned Skill: mt5_slippage_defense

## Scope & Trigger
- **When to Use**: Broker returns `10004 REQUOTE` or spread spikes during volatile sessions outside the hard `±15m` Tier-1 news blackout.
- **When NOT to Use**: Inside active `±15m` Tier-1 macro blackout or `21:55–22:15 UTC` rollover window (fail-closed: block new market execution).

## Resolution & Standard Procedure
1. Check current spread ratio vs asset baseline (`spread_ratio <= 2.0x`).
2. Scale deviation tolerance dynamically to asset volatility (`<= 0.15x M15 ATR`, never a flat hardcoded pip count across FX/Gold/Crypto).
3. Use IOC (Immediate or Cancel) within the scaled tolerance or place a structural limit/stop order after spread normalizes.

## Verification & Fail-Closed Guard
- **Fail-Closed**: If `spread_ratio > 2.0x` or M15 ATR is missing/stale, reject market entry (`WAIT`) rather than widening slippage tolerance.
- Never widen Stop Loss or reduce net `R:R < 1.50` to compensate for slippage.
