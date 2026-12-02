# Decision-Model Intent Routing & PostgreSQL Savepoint Isolation

> **Date**: 2026-12-02 | **Status**: `Implemented`
> **Subsystems**: `core/primitives`, `application/agent`, `application/analysis/tools`, `infrastructure/database`, `infrastructure/llm`

---

## 1. Root Cause Analysis

Incident `"Kapan brief fundamental terakhir kali update?"` via Telegram failed after exhausting `10/10` turns (`140,276` input tokens) while emitting repeated `asyncpg.exceptions.InFailedSQLTransactionError` log traces:

1. **Intent Routing Blindness**:
   - Empty `[SESSION PLAN]` wrappers (`Goal: ` + `update` boilerplate) injected by `prompt_builder.py` triggered `DATABASE_PATTERNS` (`\bupdate\b`), pushing `query_database` / `inspect_table` ahead of `get_fundamental_brief`.
   - Domain baseline (`DOMAIN_BASELINES["trading"]`) consumed 7 slots without `get_fundamental_brief` or `get_asset_analysis`.
   - `build_telegram_intent_questions()` only asked coarse 5-way intent without capability probes (`cap_*`), and its output was never fused with `chat_tool_router.py`.
2. **PostgreSQL Shared-Session Transaction Poisoning**:
   - Any failing SQL query (e.g., model probing a non-existent table or invalid SQL in `execute_readonly_sql`) inside a shared `AsyncSession` aborted the PostgreSQL transaction block. Subsequent queries (`retrieve_spilled_context`, `EventStore.emit`) then failed with `InFailedSQLTransactionError`.
   - `retrieve_spilled_context` bypassed the SQLAlchemy per-session lock because it was listed in `STANDALONE_NON_DB_TOOLS` despite taking `session` and writing/reading `SpilledContextBlob`.
3. **Turn Exhaustion Without Synthesis**:
   - `StallGuard` defaulted to `warning_threshold=10` even when `effective_max_turns=10`, preventing penultimate-turn course correction. Interactive Telegram turns hitting `effective_max_turns` returned a raw error banner instead of synthesizing already-verified tool results.

---

## 2. Architecture & Invariants

### Pillar A & D: Unified Decision-Model + Hybrid Semantic Tool Router
- `src/monika/core/primitives/_decision_builders_core.py`: `build_telegram_intent_questions()` asks 10 domain `intent` options plus 11 orthogonal `cap_*` capability probes (`Noul`).
- `src/monika/application/agent/chat_intent_fusion.py`:
  - `strip_internal_routing_wrappers()`: Removes internal `[SESSION PLAN]` / `[TEMPORAL ANCHOR]` / `[SYSTEM ...]` wrappers before regex, entity extraction, TF-IDF, and Decision Model classification.
  - `extract_interleaved_entity_anchors()`: Injects domain-critical tools for explicit mentions (e.g. `XAUUSD`, `NFP`, `PnL`, `news` / Hormuz, `brief fundamental`, `open position`) BEFORE generic semantic candidates.
  - `fuse_intent_and_semantic_tools()`: Fuses Decision Model intent primary tools (`prob >= 0.45`) and capability tools (`prob >= 0.60`), suppressing irrelevant system/git/bash tools on `trading`/`pnl`/`macro`/`news` intents via `TRADING_SEMANTIC_BLOCKLIST`.
- `src/monika/application/agent/chat/prompt_builder.py`, `coordinator.py`, `tiers.py`, `base.py`: Skip empty `[SESSION PLAN]`, invoke `_invoke_decision_intent_classifier` cleanly, and cache `intent_signals` per message across turns.

### Pillar B & C: PostgreSQL Savepoint Isolation & Dispatch Self-Healing
- `src/monika/infrastructure/database/safe_ops.py`: `isolated_savepoint(session)` wraps optional/read/write sub-operations in `session.begin_nested()` when a session supports it and skips/aborts cleanly when already inactive.
- Hardened modules: `tool_trade_intel_repository_ops.py`, `tool_trade_intel_repository_query.py`, `spill_subsystem.py`, `event_store.py` (non-strict events warn cleanly; `is_strict` events `risk.*`, `order.*`, `kill_switch*` still re-raise fail-closed), `_memory_reflection_queries.py`, `_risk_market_context_mixin.py`, `calibration_validation_repository.py`, `execution_sync_store_repository.py`, `paper_tracker_repository.py`, `service_trading_store_repository.py`, `cost_tracker.py`, `agent_chat_repository.py`.
- `src/monika/application/analysis/tools/_executor_dispatch.py`: Removed `"retrieve_spilled_context"` from `STANDALONE_NON_DB_TOOLS` so it acquires the session lock; added `_safe_session_rollback()` and 1-time retry on `InFailedSQLTransactionError` / `PendingRollbackError` / inactive session.

### Pillar E: `StallGuard` Alignment & Interactive Final Synthesis
- `src/monika/application/agent/harness/unified_agent_loop.py` & `turn_runner.py`: Align unconfigured `StallGuard.warning_threshold` to `min(base_warn, max(3, effective_max_turns - 2))`.
- `src/monika/application/agent/harness/turn_response_guards.py`:
  - `maybe_inject_final_turn_wrapup()`: Appends `<system-reminder type="turn-budget-final">` on the penultimate turn for interactive non-mandatory chats.
  - `try_interactive_final_synthesis()`: Runs a single tool-less (`tools=[]`) LLM synthesis step if an interactive non-mandatory chat exhausts `effective_max_turns` without `final_text`, bounded strictly by verified tool results without fabricating data.

---

## 3. Safety Boundaries Preserved
- **Mechanical Fortress**: `RiskGate` deterministic domain sizing/drawdown/slippage checks and mandatory-tool enforcement are untouched.
- **Fail-Closed Strict Audit**: `TradingEventStore.emit` preserves unconditional re-raise on `risk.*`, `order.*`, `kill_switch*`, and other strict audit streams.
- **KV-Cache Invariance**: `small_roles_anchor` prompt padding remains intact; `cache_read` / prompt anchor structure is preserved.
