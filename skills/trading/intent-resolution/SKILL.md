---
name: intent-resolution
description: "Resolves ambiguous trading queries into precise multi-tool execution chains."
category: TRADING
version: 1.0.0
platforms: [windows, linux, macos]
tags: [intent, clarify, gimana, cek, analisis, status, overview, summary, kondisi, pantau, akun, hari ini, buy, sell, sinyal, aman, risk, portfolio, profit, backtest, edukasi, bot, news, macro, smc, ict, fvg, order block, sweep, divergence, seasonality, cot, dxy, vix, yields, pivot, ichimoku, chart, pattern, forecast, timesfm, journal, cron, alert, trailing, breakeven, debug, devops, database, script, korelasi, monte carlo, counterfactual, stress test, graduation, slippage, broker, tick, terminal, gui, sentiment, funding rate, fear greed, research, intel, akademik, browser, laporan, report, tearsheet, excel, pptx, backtest, walk-forward, plateau, indonesia, idr, bi-rate, earnings, price alert, skill, learn, crystallize, debate]
---

# Institutional Intent Resolution Dispatcher

Map terse, bilingual (Indonesian/English) operator prompts directly to minimal verified tool chains without unnecessary clarifying questions or emoji clutter.

## 1. Resolution Priority & SSoT Risk Contract
1. **Safety First**: Resolve margin, configured `RiskConfig` daily/weekly drawdown limits (`5.0%` daily / `10.0%` weekly default under `penta_multi_asset`), and `get_risk_state()` before setup commentary.
2. **Execution**: Enforce minimum `1.50:1` R:R, `1.0%` max risk/trade, and `calculate_position_size` / `adopted_bracket`.
3. **Analysis & Root Cause**: Verify prices (`get_market_quote`), structure (`get_smc_zones`, `get_fvg_zones`, `get_order_blocks`), and catalysts (`get_news_items`, `get_economic_calendar`) before answering.

## 2. Progressive Routing Table (Cap <= 12-16 Tools/Turn)
- **A. Market & SMC**: `get_market_quote`, `get_multi_timeframe_summary`, `get_smc_zones`, `get_fvg_zones`, `get_order_blocks`
- **B. Macro & EM**: `get_fundamental_brief`, `get_economic_calendar`, `get_dxy`, `get_vix`, `get_indonesia_macro`
- **C. Portfolio & Audit**: `get_account_info`, `get_open_positions`, `get_risk_state`, `get_rejection_history`
- **D. Orders & Alerts**: `propose_action`, `calculate_position_size`, `get_active_triggers`
- **E-I. Quant / Research / System / Docs**: `execute_analysis_code`, `web_search`, `search_academic`, `get_fear_greed_index`, `get_system_health`, `run_adhoc_symbol_debate`

## 3. Full 25-Archetype Reference & Templates
For full trigger phrases, symbol alias mapping, and response templates, call:
`skill_view(skill_name="intent-resolution", file_path="references/intent_matrix.md")`
