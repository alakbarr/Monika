---
name: prompt-intent-disambiguation
description: "Autonomous expansion of brief user queries into institutional analyses."
category: TRADING
version: 1.0.0
platforms: [windows, linux, macos]
tags: [prompt_expansion, intent_disambiguation, autonomous_execution, user_interaction, anti_ai_slop, cognitive_anatomy, prompt_anatomy, role, task, context, reasoning, stop_conditions, output]
---

# Autonomous Prompt Intent Disambiguation — Core SOP

## Scope & Trigger
- **When to Use**: User sends a brief or open-ended market request (e.g., *"Analisa gold"*, *"Gimana EURUSD?"*).
- **When NOT to Use**: Simple greetings/chitchat, explicit single-fact lookups, or mutating broker commands requiring explicit confirmation.
- **Deep Reference**: Load `references/cognitive-anatomy.md` via `skill_view` when full 6-pillar deliberation templates are needed.

## Autonomous Top-Down Expansion (Zero AI-Slop)
1. **No Unnecessary Clarification**: Default directly to top-down institutional synthesis:
   - Macro & Fundamental Drivers (Fed stance, real yields, DXY, calendar)
   - Sentiment & Positioning (COT, retail crowding, VIX)
   - Market Structure & Technicals (D1/H4 trend, OB/FVG, liquidity sweeps)
   - Actionable Plan or `WAIT` (entry zone, structural SL `>= 1.0x ATR`, TP `R:R >= 1.50`, invalidation)
2. **Proactive Tool Grounding**: Call authoritative tools (`get_verified_market_snapshot`, `get_fvg_zones`, `get_order_blocks`, `get_optimal_intraday_levels`, `get_dxy`) before citing any live level.

## Verification & Fail-Closed Guard
- **Grounded Numbers Only**: Never invent live prices, yields, or ATR values if tools fail or return empty — declare `UNKNOWN`.
- **Risk SSOT**: Never propose a directional trade without `R:R >= 1.50`, `SL >= 1.0x H4 ATR`, and checking `±15m` Tier-1 blackout.
