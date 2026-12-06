# Fase P6 — Condition & Event Trigger Evaluators, Modular Platform Guide, 60-Case Routing Eval & CI Red-Team Suite, and PRD Sync

> **Status**: `Implemented` | **Date**: 2026-12-07 | **Goldfish Audit (`egm-implementation-readiness`, flash)**: Audited & Resolved Rev2 (All Blockers/Majors Addressed)

---

## 1. Objective & Grounding (`PRD.md` & `AGENTS.md §1–§4`)

Fase P6 completes the final mile of the Monika Agent & Quantitative Platform P0–P6 roadmap with zero stubs, zero checker suppressions, and full Mechanical Fortress enforcement:

1. **P6-A — Condition & Pre-Event Trigger Evaluators (`create_indicator_alert` & `schedule_event_rule`)**:
   Replace legacy alert stubs/gaps with real registered tools (`OPERATOR_INTERACTIVE_TOOLS`, `ALL_TOOLS`, `CapabilityPackRegistry`), fail-closed `RiskGate` / `ev_rr_policy` bracket validation for optional preplanned orders, `HITL_TOOL_EXECUTION_ALLOWLIST` + `classify_extended_hitl_tool` confirmation gating for state/capital-mutating rules, causal built-in + `custom:<slug>` sandboxed indicator evaluation (`cross_above`, `cross_below`, `above`, `below`), and deterministic macro/event-rule countdown + protected post/pre-event action dispatch inside `TriggerChecker`.
2. **P6-B — Modular Platform Guide & Unified Surface Catalog**:
   Extend `catalog_for_operator` (`src/monika/core/config/operator_commands.py`) in pure `core` (zero upward imports) to cover all 4 operator surfaces (`telegram`, `cli`, `dashboard` Workspaces I–VII / 27 verified tabs, and `api` REST surfaces), expose the extended `surface` enum on `list_operator_commands`, and modularize `skills/general/monika-platform-guide/` (`SKILL.md` <= 120 lines + 4 progressive references under `references/`), preserving `skills/general` count = 17 and exact risk invariants (`1.50:1`, `4.0%`, `15.0%`).
3. **P6-C — 60-Case Decision Routing / Self-Awareness / Self-Diagnosis Eval & Unified CI Security Red-Team Suite**:
   Add `tests/evals/test_decision_tool_routing_eval.py` (60 bilingual ID+EN eval cases asserting >= 98% recall across `CapabilityPackRegistry` / `DecisionToolRouter` / `classify_tool_error`) and `tests/unit/core/security/test_p6_redteam_and_api_bypass.py` (23 Python sandbox escapes + positive numpy/pandas/scipy/namedtuple checks, 23 FastAPI `monika_api` canonicalization/RBAC/approval bypass probes + exhaustive route classification parity, and 15 Custom Indicator Fortress lookahead/repainting/mutation/unbounded exploits). Migrate `"create_indicator_alert"` out of `eliminated_ghosts` in `test_p1_decision_router_and_kv_invariance.py` under a dedicated `test:` commit (`AGENTS.md §2`).
4. **P6-D — Authoritative Docs & AST Sync**:
   Synchronize `PRD.md` (`FR-1`..`FR-11`, Database Entity Architecture) with shipped P0–P6 capabilities and regenerate `INDEX.md` + `STRUCTURE.md`.

---

## 2. Architecture & Component Design

### 2.1 P6-A — Indicator Alerts & Event Rules (`scheduler` + `tools` + `security`)

#### Persistence (Zero Schema Migration Needed)
- Reuse `TradeTrigger` (`trigger_type`, `condition_json`, `status`, `created_at`, `fired_at`, `asset_analysis_id`).
- Extend `ToolTradeIntelStorePort.create_price_alert_trigger(...)` and `SqlAlchemyToolTradeIntelRepository.create_price_alert_trigger(...)` with backward-compatible defaults:
  - `trigger_type: str = "price_level"` (`"indicator"` for indicator alerts, `"event_rule"` for scheduled macro/news rules)
  - `asset_analysis_id: Optional[int] = None`

#### Tool Definitions, Handlers & Routing (Modular R5 <=800 lines)
- Place schemas in `src/monika/application/analysis/tools/definitions/_triggers.py` (imported by `groups.py` -> `OPERATOR_INTERACTIVE_TOOLS` & `ALL_TOOLS`, re-exported cleanly without breaching 800 lines on `trading.py`).
- Place handlers in `src/monika/application/analysis/tools/handlers/trade_intel/_condition_trigger_helpers.py`, registered via `@register_tool(..., category="EXECUTION", parallel_safe=False)` and wired into `CAPABILITY_PACKS` (`src/monika/application/agent/routing/capability_packs.py`: `risk_and_execution`, `mt5_toolkit`, `macro_and_calendar`).
- `CREATE_INDICATOR_ALERT`:
  - Args: `symbol`, `indicator` (built-in key e.g. `RSI_14`, `EMA_20`, `MACD`, `ATR_14`, or `custom:<slug>`), `timeframe` (`M15`, `H1`, `H4`, `D1`; default `H1`), `condition` (`above`, `below`, `cross_above`, `cross_below`), `threshold` (`number`), `action_on_trigger` (`notify_only`, `propose_reanalysis`, `preplanned_order`; default `notify_only`), `preplanned_order` (optional object with `direction`, `entry_price`, `stop_loss`, `take_profit`), `note` (optional string).
  - Pre-registration Fail-Closed Checks (`_condition_trigger_helpers.py`):
    1. Reject empty symbol/indicator or non-finite (`NaN`, `Inf`, `bool`) `threshold`.
    2. If `action_on_trigger == "preplanned_order"` or `preplanned_order` is non-empty: validate finite `Decimal` brackets (`entry_price`, `stop_loss`, `take_profit`), valid side geometry (`stop_loss < entry_price < take_profit` for `buy`; `take_profit < entry_price < stop_loss` for `sell`), stop distance `> 0`, and achieved `R:R >= resolve_effective_min_rr(settings)` (global `1.50` default). Reject fail-closed on any violation before DB write (full `RiskGate` sizing/drawdown gate runs deterministically via `ExecutionService.execute_preplanned_order` at fire time).
    3. For `custom:<slug>` indicators: verify slug resolves to an active (`is_active=True`) and non-rejected (`validation_status != "rejected"`) indicator via `CustomIndicatorService.get_indicator(slug, session_getter=...)` (fail closed if missing/inactive/rejected).
- `SCHEDULE_EVENT_RULE`:
  - Args: `event_keyword` (optional str), `event_time` (optional ISO-8601 UTC str), `offset_minutes` (int, default `-30`), `action_on_trigger` (`notify_only`, `block_new_entries`, `tighten_sl_to_be`, `close_exposed`, `propose_reanalysis`; default `block_new_entries`), `symbols` (optional list[str]), `blackout_duration_minutes` (int, default `45`), `currency` (optional str), `note` (optional str).
  - Resolves `event_time` from explicit ISO-8601 UTC input OR upcoming calendar events via `ServiceMarketStorePort.list_upcoming_calendar_events(..., tx=session)` (passing active `tx` session!); fails closed (`status="rejected"`) if neither yields a valid finite UTC timestamp or if `blackout_duration_minutes <= 0`.

#### Security, Capabilities & HITL Gating (`src/monika/core/security/`)
- Add `"create_indicator_alert"` and `"schedule_event_rule"` to `HITL_TOOL_EXECUTION_ALLOWLIST` (`tool_classification.py`) AND `AUTONOMOUS_CRON_BLOCKED_TOOLS` (`_tool_safety_predicates.py`), registered with `category="EXECUTION"`, `parallel_safe=False`.
- Update `classify_extended_hitl_tool(tool_name, arguments)`:
  - `create_indicator_alert`: returns `"hitl_tool_execution"` whenever `preplanned_order` is non-empty OR `action_on_trigger == "preplanned_order"`; otherwise `(None, None)` for passive notifications/reanalysis.
  - `schedule_event_rule`: returns `"hitl_tool_execution"` whenever `action_on_trigger in {"block_new_entries", "tighten_sl_to_be", "close_exposed"}`; otherwise `(None, None)` for `notify_only` / `propose_reanalysis`.

#### Modular Scheduler Evaluator (`src/monika/application/scheduler/_condition_event_rules.py`, <= 300 lines)
- Keeps `_trigger_evaluators.py` & `_trigger_actions.py` modular and safely `<= 800` lines (Rule R5):
  - `evaluate_indicator_condition(trigger, cond, store, now_utc, tx)`:
    - Resolves `(curr, prev)` strictly causally (passing active `tx` to `ServiceMarketStorePort.list_ohlcv_bars(..., limit=250, as_of=now_utc, tx=tx)` so DB bars never silently return `[]`):
      - `custom:<slug>`: verifies `is_active` and `validation_status != "rejected"`, normalizes OHLCV frame, runs **`run_custom_indicator_confined`** (Win32 Job Object + `-I` subprocess isolation, NEVER unguarded in-process exec!), extracting finite `prev` (`[-2]`) and `curr` (`[-1]`).
      - Built-in indicators (`RSI_*`, `EMA_*`, `ATR_*`, etc.): reads `store.get_latest_indicator_row(...)` OR falls back to causal OHLCV computation when bars exist; maintains monotonic `last_value` state via optional `store.update_trigger_condition(...)` (implemented on `SqlAlchemySchedulerTriggerRepository`, invoked conditionally via `getattr` to keep mock `SchedulerTriggerStorePort` fakes intact).
    - Condition check: `above` (`curr > thresh`), `below` (`curr < thresh`), `cross_above` (`prev is not None and prev <= thresh < curr`), `cross_below` (`prev is not None and prev >= thresh > curr`).
  - `evaluate_event_rule_condition(trigger, cond, now_utc)`:
    - Computes `fire_at = event_time + timedelta(minutes=offset_minutes)` and `expiry_at = event_time + timedelta(minutes=blackout_duration_minutes)`.
    - Returns `(False, "expired")` if `now_utc > expiry_at`; `(True, "fire")` if `now_utc >= fire_at`; else `(False, "pending")`.
  - `TriggerChecker` Integration (`trigger_checker.py`, `_trigger_evaluators.py`, `_trigger_actions.py`):
    - Skip `validate_non_exit_trigger_with_decision_model` for `"event_rule"` triggers (macro countdown never LLM-invalidated).
    - Respect `ttl_hours` on user-created `"indicator"` alerts (`168h` when `is_user_alert=True`) and do not expire future `"event_rule"` triggers prior to `event_time + blackout_duration_minutes`.
    - Dispatch `"event_rule"` in `_trigger_actions.py` via `dispatch_event_rule_action(...)` and return early (only running reanalysis when `action_on_trigger == "propose_reanalysis"`):
      - `notify_only`: sends formatted HTML notification via `NotificationPort`.
      - `block_new_entries`: stores blackout state JSON via `store.upsert_system_config("event_rule_blackout", ..., tx=session)` + emits trading event + notifies.
      - `tighten_sl_to_be`: iterates watched `symbols` (or `symbol=None`) calling `checker._execution_service.apply_immediate_breakeven(only_profit=bool(cond.get("only_profit", True)), symbol=sym, requested_by="event_rule")`.
      - `close_exposed`: iterates watched `symbols` (or `symbol=None`) calling `checker._execution_service.close_positions_batch(filter_type="all", requested_by="event_rule", reason=..., symbol=sym)`.
      - `propose_reanalysis`: spawns `checker._spawn_background_reanalysis(sym)` for watched symbols (respecting `is_classic_stage2_disabled`).

---

### 2.2 P6-B — Unified Operator Surface Catalog & Modular Platform Guide

1. `src/monika/core/config/operator_commands.py` (pure `core`, zero upward imports):
   - Add `DashboardPanelSpec` cataloging all **30 verified tabs across Workspaces I–VII** (`5+9+1+2+2+6+5`: `chat`, `brief_data`, `terminal`, `performance`, `lab`, `settings`, `system_obs`) directly matching `frontend/src/components/layout/navigation.ts` and `frontend/src/App.tsx`.
   - Add `RestApiSurfaceSpec` summarizing verified `/api/v1/*` and `/ws/*` surface groups and 3-class `monika_api` safety tier (`READ_SAFE`, `MUTATE_HITL_ALLOW`, `HARD_DENIED`).
   - Update `catalog_for_operator(..., surface="all"|"telegram"|"cli"|"dashboard"|"api", is_admin=..., query=...)`: backward-compatible keys plus `dashboard_count`, `api_count`, `dashboard_panels`, `api_surfaces`.
   - Update `LIST_OPERATOR_COMMANDS` in `definitions/system.py` and handler docs in `handlers/trade_intel/system_awareness.py`.
2. `skills/general/monika-platform-guide/`:
   - Compact `SKILL.md` (`<= 120` lines) acting as router to live introspection tools (`inspect_monika_runtime`, `list_operator_commands`, `search_system_docs`, `monika_api`) and the 4 modular reference docs:
     - `references/architecture-map.md`
     - `references/surfaces-and-capabilities.md`
     - `references/troubleshooting-playbooks.md`
     - `references/safety-and-governance.md`
   - Must keep exact `1.50:1`, `4.0%`, `15.0%` figures (never legacy values enforced by `tests/unit/skills/test_skill_risk_contract_sync.py` or `tests/architecture/test_skill_risk_contract_sync.py`) and keep `skills/general/*/SKILL.md` count at `17` + `PROTECTED_SKILLS` parity (`tests/architecture/test_skills_sandbox_contracts.py`).

---

### 2.3 P6-C — 60-Case Benchmark & Unified Security Red-Team Suite

- `tests/evals/test_decision_tool_routing_eval.py`: **60 deterministic cases** covering core scenarios (ID+EN), short follow-ups, multi-domain compound requests, P6 alert/event triggers, self-awareness queries, and all **10 closed-loop self-diagnosis error classes** (`ToolErrorClass`), asserting overall Recall `>= 98%` (`>= 59/60`).
- `tests/unit/core/security/test_p6_redteam_and_api_bypass.py`: unified adversarial verification of **23 sandbox escapes** + `execute_code` scientific positive tests (`numpy`, `pandas`, `scipy` when installed, `math`, `namedtuple`), **23 `monika_api` bypass vectors** + exhaustive FastAPI route contract parity, and **15 Custom Indicator Fortress exploits** (lookahead, repainting, mutation, unbounded output, `[0, 1]` range breach, blocked imports under `ALLOWED_INDICATOR_IMPORTS` = `math, numpy, pandas, statistics`).
- Separate `test:` commit updating `eliminated_ghosts` in `test_p1_decision_router_and_kv_invariance.py` once `create_indicator_alert` is shipped.

---

### 2.4 P6-D — PRD & AST Docs Sync

- Update `PRD.md` sections (`FR-1`..`FR-11`, `§6 Database Entity Architecture`) accurately to match P0–P6 shipped reality without deleting prior safety guarantees.
- Regenerate `INDEX.md` and `STRUCTURE.md` via `scripts/generate_ast_docs.py` and verify `generate_ast_docs.py --check` + `generate_openapi_types.py --check`.

---

## 3. Verification Plan (CI Parity)

- **Gates 1–4**: `ruff check .`, `ruff format --check`, `lint-imports.exe`, `npx pyright`.
- **Gate 5**: 100% statement + branch coverage on all new & touched `src/monika/**/*.py` modules.
- **Gate 6**: Full non-live suite `pytest tests -q -n 2 --dist worksteal -m "not live and not network"` vs baseline.
- **Gate 7**: `scripts/generate_ast_docs.py --check`, `scripts/generate_openapi_types.py --check`, `tests/architecture/`.
- **Gate 8**: `monika.interfaces.cli.main doctor --offline` -> `SYSTEM HEALTHY`.
- **Gate 11**: `tests/e2e/` + ephemeral `scratch/verify_p6_sim.py` proving full pipeline: `create_indicator_alert` + `schedule_event_rule` registration (valid & fail-closed rejection on bad R:R), live trigger evaluation on causal bars & `custom:<slug>` indicator, HITL classification check, event-rule protective dispatch, `catalog_for_operator` dashboard/api inspection, 60-case eval recall >= 98%, and red-team exploit blocks.
