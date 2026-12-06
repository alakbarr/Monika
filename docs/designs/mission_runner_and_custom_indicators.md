# Design Specification: Real Multi-Wave Mission Runner & Custom Indicator Quantitative Fortress (Fase P4)

> **Status**: `Approved` (EGM Readiness Audited) | **Anchor**: `PRD.md` (FR-3.6, FR-5.3), `AGENTS.md` (§1 Safety, §5.4–§5.7)
> **Scope**: `P4-A` (Real `LlmMissionWaveExecutor` + Omnichannel Mission Notifier + `is_estop_armed`) & `P4-B` (`CustomIndicatorValidator`, `0008_custom_indicators.py`, `CustomIndicatorService`, REST API + MQL5 Export, Chart Workspace Dynamic Series & "Custom" Studio Tab).

---

## 1. Non-Negotiable Safety & Layer Invariants

1. **AI Proposes, Mechanical Fortress Disposes**: Autonomous missions and custom indicators NEVER place live or paper broker orders directly. All live strategy/profile activation requires an explicit HITL approval record (`AWAITING_APPROVAL`) or RiskGate-backed execution service.
2. **Fail Closed Always**:
   - Unconfigured/unavailable LLM client inside `LlmMissionWaveExecutor` returns `WaveExecutionOutcome(..., failed=True)` so `MissionRunner` transitions to `MissionStatus.FAILED` (never silently succeeding as a no-op).
   - `AutonomousMissionService` wires `is_estop_active` (`monika.core.security.estop.is_estop_active`) by default so any armed kill-switch/E-Stop halts active mission waves immediately (`HALTED_BY_ESTOP`).
   - Custom indicators failing AST checks, fresh-namespace isolation, bounds/determinism, anti-mutation, or Dual Invariance (look-ahead truncation drift or same-length future-shock leak) are strictly rejected (`validation_status="rejected"`) and blocked from active chart/strategy execution.
3. **Honest Feasibility Stop (Skenario 5)**: Never fake `>=80%` all-bar predictive accuracy via look-ahead leakage, rare-signal overfitting, or cherry-picking. Enforce Minimum Signal Support + Wilson 95% CI Lower Bound + Temporal 3-Way Split / Walk-Forward + Brier/ECE; trigger `honest_feasibility_stop=True` when all-bar accuracy cannot clear target threshold honestly.
4. **Domain Boundary Isolation**: `monika/domain/indicators/custom_indicator_validator.py` and `monika/domain/ports/custom_indicator_store_port.py` import ONLY stdlib + `numpy`/`pandas` + `monika.domain.*` (zero imports from `application`, `infrastructure`, `interfaces`, `sqlalchemy`, or `alembic`).

---

## 2. Workstream P4-A: Real `LlmMissionWaveExecutor` & Omnichannel Notifier

### 2.1 `src/monika/application/agent/missions/llm_wave_executor.py`
- **`LlmMissionWaveExecutor`**:
  - Maps `MissionArchetype` to canonical task role:
    - `STRATEGY_DISCOVERY` -> `"strategy_discovery"` (fallback `"deep_research_synthesizer"`)
    - `DEEP_RESEARCH_DELIVERABLE` -> `"deep_research_synthesizer"`
    - `MT5_PERFORMANCE_AUDIT` -> `"chat_deep"`
    - `GENERAL_AUTONOMOUS` -> `"chat_deep"`
  - Resolves LLM client via injectable `client_resolver`, or `monika.domain.ports.runtime_ports.resolve_task_client_or_fallback(role, settings)` (and fallback `create_llm_client`). Returns `WaveExecutionOutcome(..., failed=True)` cleanly if unavailable (fail closed); classifies HTTP 429/rate-limit errors as `transient_rate_limited=True` for `MissionRunner._execute_wave_with_retry`.
  - Drains any queued steering directives from `steering_queue` into the wave prompt before running `UnifiedAgentLoop` with bounded turns/timeout (`mission.budget.wave_timeout_seconds`).
  - Uses archetype-scoped read/backtest/research/indicator tools registered in `unified_tool_registry` while strictly excluding `HARD_DENIED` broker mutation tools and interactive-only mutating tools (`create_skill`, unconfined `execute_code`).
  - Parses JSON wave outcome block (`summary`, `best_score`, `trials_added`, `completed`, `winning_profile_id`, `deliverable_paths`, `approval_record`) into typed `WaveExecutionOutcome` / `MissionApprovalRecord` safely with deterministic fallback to agent text response.

### 2.2 Omnichannel Mission Notifier (`omnichannel_notifier.py` & `mission_service.py`)
- **`dispatch_mission_notification(mission, event_type, message, attachments=())`**:
  1. Broadcasts WebSocket event `"mission_progress"` and `"mission_updated"` (`{timestamp, mission_id, event, status, current_wave, best_score, summary}` matching `routes/missions.py`) via `monika.core.streaming.live_event_hub.broadcast_live_event`.
  2. Pushes non-blocking notification via `monika.domain.ports.notifier.get_notifier()` / `resolve_port("agent_runtime_ops_port", AgentRuntimeOpsPort).create_notifier()` using strict `NotifierPort` methods (`send_warning`/`send_critical` for `halted`/`failed`/`approval`/`decision`, `send_info` for `progress`/`completed` — zero direct `monika.infrastructure` import to satisfy `.importlinter` Contract 3).
- `AutonomousMissionService.__init__` defaults to `wave_executor or LlmMissionWaveExecutor()`, `is_estop_fn or is_estop_active`, and `notify_fn or dispatch_mission_notification`.
- `MissionRunner` handles `outcome.failed=True` and uncaught non-`CancelledError` executor failures by persisting `MissionStatus.FAILED`, recording the failed wave, and notifying `"failed"`.

---

## 3. Workstream P4-B: Custom Indicator Quantitative Fortress & UI

### 3.1 `src/monika/domain/indicators/custom_indicator_validator.py`
Pure domain module enforcing:
1. **AST & Symtable Validation (`validate_custom_indicator_ast`)**:
   - Size limit `<= 65_536` bytes; requires top-level synchronous `def compute(df):`.
   - Blocks `Try`, `TryStar`, `Global`/`Nonlocal`, async constructs, `GeneratorExp`, `Yield`/`YieldFrom`, private `._*` attributes, frame/dunder attributes (`gi_frame`, `f_builtins`, `format`, `format_map`, etc.), dangerous Pandas/NumPy methods (`eval`, `query`, `pipe`, `to_parquet`, `read_parquet`, `to_csv`, `read_csv`, `fromfile`, `tofile`, `memmap`, `savemat`, `to_excel`, `read_pickle`, `apply`, `transform`, `agg`, `rolling(..., center=True)`, negative-shift `shift(-k)`), and forbidden builtins.
   - Allows imports strictly from `{"math", "numpy", "pandas", "statistics"}`; enforces `symtable` undefined-symbol scope resolution.
2. **Fresh-Namespace + Confined Subprocess Execution (`execute_custom_indicator_fresh` + `custom_indicator_sandbox.py`)**:
   - Every domain call compiles into a fresh `dict` namespace with safe builtins + prebound `math`/`np`/`pd`/`statistics`; untrusted code is executed inside a Win32 Job / `-I` isolated worker (`_custom_indicator_worker.py` reusing `ToolRuntimePort.spawn_in_win32_confined_job`, 15s timeout, 512 MB limit) to neutralize `while True` / `10**10**10` CPU/memory DoS.
   - Normalizes allowed return schemas (`pd.Series`, `np.ndarray`, sequence, or dict containing `"values"`/`"signal"`/`"prob_up"` + optional `"upper"`/`"lower"`/`"direction"`).
   - Verifies **Anti-Mutation**, exact length parity `== len(df)`, minimum finite bars (`finite_count >= min_signals`), **Determinism** across two independent fresh invocations, and strict `[0.0, 1.0]` bounds for probability/unit-bounded indicators.
3. **Dual Invariance Anti-Lookahead Proof (`verify_dual_invariance`)**:
   - **Dense Tail Truncation**: Re-runs fresh-namespace execution across dense tail cutoffs `[max(min_bars, n - k) for k in range(1, min(15, n // 3) + 1)]` plus an early midpoint cutoff `[n // 2, n // 2 + 1]` and verifies output at bar `t = cutoff - 1` matches `full[t]` within `atol=1e-6, rtol=1e-6`.
   - **Same-Length Future-Shock + Additive/Sign-Flip Perturbation**: Keeps DataFrame length identical `== n` and shocks ALL 5 OHLCV columns strictly after `t_pivot` (multiplicative AND nonzero additive + volume `+= 150.0` so zero-volume or high-low normalization cheats fail!), plus verifies zero timestamp/index leakage (`datetime` vs `RangeIndex`), across both `t_pivot = n // 2` and `t_pivot = max(min_bars, n - 25)`.
4. **Quantitative Fortress Evaluation (`evaluate_custom_indicator_quant_fortress`)**:
   - Splits chronologically into 3 ways (Train 50% / Validation 25% / Sealed Holdout 25%) + expands walk-forward folds.
   - Computes forward binary hits (`close[t + horizon] > close[t]`), **Minimum Signal Support** (`min_signals`, default 20), exact **Wilson 95% CI Lower Bound** (`wilson_lower_bound(wins, n)`), **Brier Score**, and **Expected Calibration Error (ECE, 10 bins)**.
   - Sets `honest_feasibility_stop = True` whenever validated OOS accuracy/Wilson LCB falls short of requested `target_accuracy` (`0.80` default), returning explicit structured diagnostics + optional high-conviction selective regime accuracy when sample support `>= min_signals`.

### 3.2 Persistence, Migration `0008_custom_indicators`, Service, API & Security Policy
- **ORM Model**: `src/monika/infrastructure/database/domain_models/custom_indicators.py` (`CustomIndicator` columns: `id`, `slug` unique, `name`, `description`, `render_mode`, `default_params_json`, `python_code`, `mql5_code`, `validation_status`, `validation_report_json`, `wilson_lcb`, `brier_score`, `ece`, `honest_feasibility_stop`, `is_active`, `created_by`, `created_at`, `updated_at`), exported in `domain_models/__init__.py` & `database/models.py`.
- **Idempotent Alembic Migration**: `src/monika/infrastructure/database/migrations/versions/0008_custom_indicators.py` (`down_revision = "0007_custom_strategies"`), indexes `idx_custom_indicators_slug` (unique), `idx_custom_indicators_active_mode`, `idx_custom_indicators_updated`, supporting online inspect + offline `--sql` + full `downgrade()`, updating `tests/integration/infrastructure/database/test_schema_completeness_and_migrations.py` (`head_rev = "0008_custom_indicators"`, 8 nodes).
- **Port & Repository**: `CustomIndicatorStorePort` (`domain/ports/custom_indicator_store_port.py`, exported in `domain/ports/__init__.py`: `list_indicators`, `get_indicator`, `get_indicator_by_slug`, `create_indicator`, `update_indicator`, `delete_indicator`) + `SqlAlchemyCustomIndicatorRepository` registered under `"custom_indicator_store"` in `src/monika/infrastructure/di_registry.py`.
- **Service & Fortress Enforcement**: `CustomIndicatorService` (`application/services/custom_indicator_service.py`) handles CRUD, confined-sandbox + Dual Invariance + Quant Fortress validation, deterministic MQL5 `.mq5` export scaffold (`export_mql5`), blocks `rejected` or `honest_feasibility_stop=True` custom indicators from strategy binding, and `evaluate_workspace_custom_indicators(df, workspace_config)` called inside `MarketWorkspaceService.get_chart_workspace`.
- **API & Security**: Router `src/monika/interfaces/dashboard/routes/custom_indicators.py` (`Role.VIEWER` GETs, `Role.OPERATOR` write/validate endpoints) mounted under `/api/v1/market/custom-indicators` with explicit Pydantic `response_model` schemas (`schemas/market.py`) + exact 7 rules in `src/monika/core/security/api_route_policy.py` (`3` `READ_SAFE` GET routes + `4` `MUTATE_HITL_ALLOW` write/validate routes) + regenerated `frontend/src/types/openapi.{json,ts}`.
- **Agent Tools**: Register `manage_custom_indicator` (read/list/validate/export + HITL-gated `create`/`update`/`delete`) in `tool_classification.py` & `capability_packs.py`.

### 3.3 Frontend Chart & Indicator Studio Integration
- Extend `ChartWorkspaceConfig` (`types/ui.ts`, `chartWorkspaceHelpers.ts`, and backend `workspace_chart/presets.py` normalizers) to preserve `custom_indicators: CustomChartIndicatorEntry[]` and update `countActiveIndicators`.
- Add 5th `"Custom"` tab (`CustomIndicatorsTab.tsx`) to `IndicatorStudioPopover.tsx` displaying validated indicators, Wilson 95% LCB / Brier / Feasibility badge, toggle overlay/pane rendering, and MQL5 export preview.
- Render active custom series dynamically in `CandlestickChart.tsx` (`renderCustomIndicatorSeries.ts`, plus dynamic `computeChartHeight` / pane stretch allocation when custom oscillator/probability-band panes are active) supporting main-pane overlay lines and dedicated probability-band panes (`custom_<slug>` + optional `__upper`/`__lower` confidence bands with `0.2`/`0.5`/`0.8` guides).
