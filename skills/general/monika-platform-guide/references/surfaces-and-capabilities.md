# Monika Operator Surfaces & Unified API Reference

All 4 surfaces share the same underlying domain services and Single Source of Truth catalog (`src/monika/core/config/operator_commands.py` + `_operator_surfaces.py`), discoverable live via `list_operator_commands(surface=...)`.

## 1. Web Dashboard — 7 Workspaces (30 Tabs)
- **I. Chat (`chat`)**: `chat`, `sessions` (Session History), `subagents` (Sub-Agents), `memories` (Memories), `skills` (Skills).
- **II. Brief & Data (`brief_data`)**: `macro` (Macro Fundamental), `asset_analysis`, `trade_signals`, `news`, `twitter`, `vix`, `fedwatch` (CME FedWatch), `sentiment`, `calendar_cot` (Calendar & COT).
- **III. Terminal (`terminal`)**: `trading_terminal` (Interactive Chart with custom overlays, order ticket & active ledger).
- **IV. Performance (`performance`)**: `performance_metrics` (Graduation gate, calibration, attribution), `trade_history` (Closed trades archive).
- **V. Lab (`lab`)**: `strategy_backtest` (PIT strategy backtester, walk-forward, plateau), `llm_benchmark` (Model arena & replay evals).
- **VI. Settings (`settings` — Admin)**: `settings_trade_risk`, `settings_app`, `settings_llm` (Role Routing + UDMC Model & Provider Studio + Discovery/Probe), `settings_budget`, `settings_plugins_mcp`, `settings_credential`.
- **VII. System (`system_obs`)**: `sys_risk_monitor` (Risk Fortress), `sys_dag` (Pipeline DAG), `sys_observability` (Traces & Activity), `sys_diagnostics` (Host Diagnostics), `sys_pty` (Admin OS PTY Shell).

## 2. REST & WebSocket API (`/api/v1/*` & `/ws/*`)
- Call `monika_api(action="discover")` for live OpenAPI paths.
- Key prefixes: `/api/v1` (health, status, activity), `/api/v1/trading` & `/api/v1/trades`, `/api/v1/market/custom-indicators`, `/api/v1/missions`, `/api/v1/backtest`, `/api/v1/benchmark`, `/api/v1/memory`, `/api/v1/traces`, `/api/v1/intelligence`, `/api/v1/config` (Admin), `/api/v1/plugins` & `/api/v1/mcp` (Admin), `/api/v1/credentials` (`HARD_DENIED` to agent calls), `/ws/*`.
- **3-Class Gateway Policy**: Every FastAPI route is exhaustively classified as `READ_SAFE` (GET), `MUTATE_HITL_ALLOW` (Admin + HITL approval required), or `HARD_DENIED` (blocked cleanly before dispatch; NFKC + double-percent + backslash/semicolon traversal rejected).

## 3. CLI (`monika <cmd>`) & Telegram (`/<cmd>`)
- Offline health check: `python -m monika.interfaces.cli.main doctor --offline` (`SYSTEM HEALTHY`).
- Dynamic AI catalog management without code edits:
  - CLI: `monika models {list,show,add,edit,remove,sync,test,assign}` & `monika providers {list,add,edit,remove,test}`
  - Telegram: `/model [list|show|add|edit|remove|sync|test|set|reset]` & `/provider [list|add|edit|remove|test]`
- Live discovery: call `list_operator_commands(surface="telegram" | "cli", query=...)` rather than memorizing flags.
