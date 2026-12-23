---
name: central-banks-framework
description: "Core SOP for Fed, ECB, BoE, BoJ, and RBA reaction functions and FX transmission."
category: TRADING
version: 2.0.0
platforms: [windows, linux, macos]
tags: [central_banks, monetary_policy, fomc, ecb, boe, boj, rba, macro, yields, suku_bunga, interest_rate, fed]
---

# Central Banks Framework — Core SOP

## Scope & Trigger
- **When to Use**: Translating inflation, labor, GDP, or central bank communications into relative policy-path shifts and FX/Gold/Yield directional bias.
- **When NOT to Use**: Pure chart-pattern execution without a macro driver, or non-trading tasks.
- **Deep Reference**: Load `references/central-bank-mandates.md` via `skill_view` ONLY when full statutory mandate tables, voting splits, or sovereign plumbing details are needed.

## Transmission Chain
`Data Surprise -> Policy Rate Path Repricing -> Front-End Yield Differential (2Y) -> Cross-Border Capital Flows -> FX / Gold Valuation`

## 5 Major Central Bank Reaction Functions (Quick Matrix)
- **Fed (USD — Dual Mandate)**: Tracks 2.0% Core PCE + labor market (NFP, U-3, JOLTS, AHE). Sticky Core PCE > 2.5% constrains cuts unless unemployment rises materially.
- **ECB (EUR — Single Mandate)**: Price stability (2.0% symmetric HICP) strictly primary; monitors Wage Tracker, Unit Profits, and BTP/Bund fragmentation (TPI).
- **BoE (GBP — Tiered Mandate)**: 2.0% CPI primary; services inflation, wage growth, and Gilt fiscal-risk premium drive GBP sensitivity.
- **BoJ (JPY — Price Stability & Carry Anchor)**: Core-core CPI, *Shunto* wages, 10Y JGB yields, and MOF FX intervention risk during disorderly JPY weakness (no fixed release hour: 11:30–13:30 JST).
- **RBA (AUD — Triple Mandate)**: 2–3% band (Trimmed Mean CPI), labor slack, and Iron Ore / China demand transmission.

## Verification & Fail-Closed Guard
- **Grounded Yields Only**: Verify live yield differentials and calendar prints via tools before asserting hawkish/dovish repricing.
- **Fail-Closed**: If central bank data or yield series are unavailable or stale, state `UNKNOWN` and avoid directional macro claims.
- **SSOT Blackout**: Enforce `±15m` Tier-1 news blackout around rate decisions and press conferences.
