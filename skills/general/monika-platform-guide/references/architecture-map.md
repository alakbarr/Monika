# Monika Clean Architecture & Core Subsystems Map

## 1. Layer Dependency Direction (`.importlinter`)
Strict acyclic hierarchy verified by `venv\Scripts\lint-imports.exe`:
- `core`: Pure primitives, config schemas (`RiskConfig`, `operator_commands`), security guards (`tool_classification`, `api_route_policy`, `log_redactor`), Rust C-ABI ctypes bridge (`monika_core_rs`), pure EV/R:R policy (`ev_rr_policy.py`), and Decision Builders. Imports **no** `domain`, `application`, `infrastructure`, or `interfaces` modules.
- `domain`: Entities, typed persistence/runtime ports (`domain/ports/`), deterministic `RiskGate`, position sizing (`Decimal`), pure causal indicator math & `CustomIndicatorValidator`. Zero external network/DB driver imports.
- `application`: Orchestration, LangGraph trading pipeline, debate + Brier/ECE calibration, Two-Stage Decision Tool Router (`CapabilityPackRegistry`), `TriggerChecker` + `_condition_event_rules`, `LlmMissionWaveExecutor`, `CustomIndicatorService`, and harness self-diagnosis (`tool_outcome_processor`, `_remediation_playbook`).
- `infrastructure`: Async SQLAlchemy repositories (PostgreSQL & SQLite parity), Alembic migrations (`0001`..`0008+`), MetaTrader 5 / EA bridge adapters, browser/news scrapers, and LLM provider failover adapters.
- `interfaces`: FastAPI REST/WebSocket server (`dashboard`), Telegram gateway, CLI (`typer`), and ACP stdio bridge. Never touches raw DB/MT5 drivers directly.

## 2. Chat Harness & Two-Stage Tool Routing
- **Stage 1 (`DecisionToolRouter` & `CapabilityPackRegistry`)**: Routes user intent + conversation context across verified capability packs (`macro_and_calendar`, `news_intel`, `technical_and_market`, `risk_and_execution`, `loss_diagnostics`, `strategy_lab`, `missions`, `mt5_toolkit`, `chart_visual_review`, `web_research`, `quant_code_lab`, `system_self_awareness`) with zero ghost tools.
- **Stage 2**: Hydrates exact registered tool definitions (`OPERATOR_INTERACTIVE_TOOLS`, `UnifiedToolRegistry`), runs read tools in parallel safely (`is_parallel_safe_capability`) while confining `BROKER_WRITE` / `ADMIN_CONTROL` mutations behind HITL approval and `asyncio.shield`.

## 3. Proactive Loops & Research Engines
- **Condition & Event Triggers (`TriggerChecker`)**: Evaluates `price_level`, causal built-in & `custom:<slug>` indicator conditions (`above`, `below`, `cross_above`, `cross_below`), and `event_rule` windows (`block_new_entries`, `tighten_sl_to_be`, `close_exposed`, `propose_reanalysis`).
- **Custom Indicator Quantitative Fortress**: Validates AST + causal right-indexed truncation invariance (anti-lookahead/anti-repainting), confined Win32 Job Object `-I` subprocess execution, walk-forward + holdout Wilson LCB, Brier score, and ECE calibration, plus automatic `.mq5` scaffold generation.
- **Autonomous Wave Missions**: `LlmMissionWaveExecutor` executes real multi-wave research/monitoring steps with per-wave token/wall-clock budgets and persistent checkpoints.
