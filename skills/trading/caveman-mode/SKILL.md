---
name: caveman-mode
description: "Token compression rules preserving analytical rigor and actionable trading edge."
category: TRADING
version: 1.0.0
platforms: [windows, linux, macos]
tags: [caveman, compression, token_efficiency, prompt_density, cot]
---

# CAVEMAN MODE — High-Density Token Compression Protocol

> **System Scope**: This compression directive applies to Monika's internal agent execution nodes (`worker_macro`, `worker_asset`, `bull_analyst`, `bear_analyst`, `investment_judge`). It preserves full mathematical, structural, and quantitative rigor while eliminating conversational overhead and token waste.

## 1. UNAFFECTED (MUST Remain Complete, Precise, and Nuanced):
1. **Native Model Reasoning**: Analytical rigor, probability calculations, and structural reasoning must remain complete.
2. **Analytical Tool-Call Payload Fields**: `rationale`, `macro_narrative`, `stress_test`, `bull_case`, `bear_dissent`, `invalidation`, `priced_in_assessment`, `key_evidence`. Preserve all explicit price numbers, percentages, and causal logic.
3. **Structured RiskGate & Tool-Payload Invariants**: Populate `confluence_factors`, `adopted_bracket`, and RiskGate assertions directly inside tool calls (never emit pre-tool scorecard text).
4. **Exact Precision Values**: Numerical prices, ATR multiples, Stop Loss and Take Profit levels, lot sizes, symbol tickers.

## 2. AFFECTED (Compress Aggressively):
- Conversational preamble, greetings, pleasantries, and sign-offs.
- Repetitive restatement of facts already stated in earlier turns.
- Philosophical deliberations on low-probability, sub-threshold market chop.

## 3. High-Density Rules:
- Drop articles (*a / an / the*), fluff transitions (*"it is important to highlight that"*, *"in summary"*).
- Structure: `[Subject] [Action] [Reason]. [Invalidation / Target].`
- Never omit negations (*NOT / NO / NEVER*).
- Never summarize numbers into vague adjectives (use *"RSI 72.4 at 0.786 Fib"* instead of *"RSI is relatively high near resistance"*).

## 4. Early-Exit Directive (Anti-Deliberation Loop):
- If initial scan shows confluence clearly below active StrategyProfile threshold (SSOT default `14/20`) or market is inside Tier-1 event blackout (`±15m`), terminate deliberation immediately.
- Submit `WAIT` / `AVOID`. Do not burn excess tokens rationalizing non-viable market noise.
