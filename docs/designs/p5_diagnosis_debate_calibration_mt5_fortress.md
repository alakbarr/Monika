# Design Specification: Closed-Loop Self-Diagnosis, Debate Brier Ledger, Calibration Fortress & MT5/EA Hardening (Fase P5)

> **Status**: `Implemented` (Goldfish Revision 2 — Audited, Implemented & Verified) | **Anchor**: `PRD.md` (FR-3, FR-5.2, §1 Safety), `AGENTS.md` (§1 Safety, §5.4–§5.7, Rule R5 <=800 lines)
> **Scope**: 4 Integrated Workstreams — (1) Closed-Loop Self-Diagnosis & Expanded `SystemDoctor`; (2) Rolling Analyst Brier Ledger, Hardened Fatal-Flaw Debate Override & Task-Completion Post-Verification Gate; (3) Logit-Space Platt + Linear-Interpolated Isotonic PAV + Temporal OOS Brier Gate + Bayesian Live EV Decay Guard; (4) MT5 Read-Only Filling Negotiation, Broker-Time Ticket-Snapshot Reconciliation & Multi-Chart Non-Blocking EA Bridge Hardening.

---

## 1. Non-Negotiable Safety, Layering & R5 `<= 800`-Line Invariants

1. **AI Proposes, Mechanical Fortress Disposes (`AGENTS.md §1`)**: Calibration corrections, Brier weighting, and closed-loop tool remediation NEVER bypass `RiskGate`, NEVER weaken limits, and NEVER submit orders without RiskGate/HITL approval.
2. **Fail Closed Always**:
   - **Broker `order_send()`**: Strictly **1x call per order intent**, zero auto-retries. Filling-mode negotiation (`10030`) executes **exclusively** inside read-only `mt5.order_check()`. Post-`None`/timeout reconciliation resolving 0 or >1 distinct orders triggers `AMBIGUOUS_RECONCILE_REQUIRED` / `AMBIGUOUS_MULTIPLE_NEW_FILLS` (`success=False`) and arms `EffectGate.require_reconciliation()` in `application/execution/service/self_healing_executor.py` (never from `monika.infrastructure`).
   - **Calibration & EV Policy**: Non-finite/bool probabilities in `calibrate_probability()` fail closed to `0.0`. Temporal expanding-window OOS Brier gate activates learned Platt/PAV parameters ONLY when OOS Brier strictly improves below baseline Brier (`calibration_active=False` otherwise). If Bayesian Beta-Binomial live posterior drops below `0.80` (`MIN_CALIBRATED_WIN_PROB`), scoped relaxed R:R fails closed back to global `1.50` using pure `Decimal` math.
   - **Debate Judge**: `fatal_flaw_override` enforces `"avoid"` across **all** debate modes (`BUY`, `SELL`, `CONFLICT_ADJUDICATION`, `WAIT`, `NEUTRAL`) whenever `effective_counter_threat >= 9` and resolved `final_decision in ("buy", "sell")`. Counter-threat reduction requires Judge/rebuttal schema confirmation `rebuttal_verified_by_facts=True`.
   - **MQL5 EA Watchdog**: `WriteEAHeartbeat()`, `CheckPythonHeartbeat()`, and `EnforceSLOnAIPositions()` in `OnTimer()` run first without blocking/sleeping; optional non-blocking command dispatch checks `monika_ea_cmd.json` only after safety checks pass. Preserves `HEARTBEAT_TIMEOUT_SECONDS = 240;`, `CHECK_INTERVAL_SECONDS = 15;`, `AI_MAGIC_NUMBER = 20250101`, `string fileName = "chart_objects_" + sym + ".json";`, and `ea_heartbeat.txt` `magic=20250101`.
3. **Rule R5 (`<= 800` Physical Lines) & `.importlinter` Extraction Budgets**:
   - Every touched file MUST remain strictly `<= 800` lines by extracting focused cohesive helpers:
     - `src/monika/application/agent/harness/_remediation_playbook.py` (new <=300 lines; keeps `turn_failure_diagnostics.py` <=430, `_executor_dispatch.py` <=590, `tool_outcome_processor.py` <=710)
     - `src/monika/application/agent/harness/_task_completion_verifier.py` (new <=250 lines; keeps `turn_stop_auditor.py` <=790, `turn_runner.py` <=799 by replacing inline error formatting/timeout calls cleanly with 1-line delegation)
     - `src/monika/application/analysis/tools/_guardrail_evaluators.py` + `tool_guardrails.py` (~+45 lines -> ~554 and ~565 lines)
     - `src/monika/application/diagnostics/_doctor_runtime_probes.py` (new <=260 lines; zero `monika.infrastructure` imports to keep Contract 3; `doctor.py` <=580 lines)
     - `src/monika/application/analysis/debate/analyst_brier_ledger.py` (new <=180 lines; imports only `AnalyticsQueryStorePort`, `core/primitives/constants`, `core/analytics/trade_metrics`; wired in `application/graph/nodes/debate/subgraph.py` & `debate_judge_node.py`)
     - `src/monika/infrastructure/brokers/mt5/_order_reconciliation.py` (new <=280 lines; shrinks `order_ops.py` below 730 lines and keeps `execution.py` strictly `<= 800` lines!)

---

## 2. Workstream P5-A: Closed-Loop Self-Diagnosis & Expanded `SystemDoctor`

### 2.1 10-Class Deterministic Remediation Playbook (`_remediation_playbook.py` & `turn_failure_diagnostics.py`)
- Create `src/monika/application/agent/harness/_remediation_playbook.py` exposing `ToolErrorClass` (10 deterministic classes), `classify_tool_error(tool_name, error_msg, failover_reason=None)`, `build_remediation_directive(...)`, `format_unknown_tool_error(tool_name, registered_names)`, and `extract_error_message_from_outcome(content)`:
  1. `UNKNOWN_OR_UNMOUNTED_TOOL`: Missing/unregistered tool -> top-3 `difflib.get_close_matches` candidates across `unified_tool_registry` + `ALL_TOOLS`, direct pointer to `tool_search` / `describe_tool` / `monika_api(action="discover")`.
  2. `INVALID_CONFIG_KEY_OR_PROTECTED_FILE`: Invalid config key, rejected YAML key, or protected path -> direct pointer to `inspect_monika_runtime(section="config")` or `monika_api(GET /api/v1/config/schema)`.
  3. `SCHEMA_OR_PARAMETER_ERROR`: Schema mismatch / missing parameter -> delegate `from_schema_validation_error` with expected enum/type hints.
  4. `RBAC_SAFEMODE_OR_ADMIN_ONLY`: `SecurityViolationError`, prompt injection block, RBAC/Safe-Mode/Admin denial, `PRE_TOOL_CALL_ABORT` -> forbid repeated retries; instruct plain explanation of required privilege.
  5. `BROKER_MT5_EA_OR_DATA_STALE`: `FailoverReason.BROKER_DISCONNECT`/`BROKER_DISCONNECTED`/`DATA_FEED_STALE`/`MARKET_DATA_STALE`/`MARKET_CLOSED` or MT5/EA tokens -> instruct `inspect_monika_runtime(section="health")` + `read_system_logs(filter_query="MT5")`, optional read-only DB fallback or HITL `restart_mt5_service`.
  6. `SANDBOX_RPC_DENIED`: Access denied RPC in `execute_code` -> enumerate allowed sandbox RPCs (`get_price_history`, `get_technical_indicators`, `run_strategy_backtest`, `evaluate_custom_indicator`, read-only `monika_api`) or suggest direct tool invocation.
  7. `PROVIDER_QUOTA_OR_THINKING_TIMEOUT`: `FailoverReason` rate-limit/quota/billing/overloaded/timeout OR `ThinkingTimeoutGuidance.detect(...)` -> inspect `inspect_monika_runtime(section="models")` and advise thinking-budget reduction or model switch.
  8. `WEB_SCRAPE_ANTIBOT_OR_PDF_LIMIT`: CAPTCHA, Cloudflare, anti-bot block, HTTP 403/429 scrape, or PDF size/page limit -> switch to `academic_search`, alternate query, or PDF page slicing.
  9. `SKILL_LINTER_OR_VALIDATION`: Skill frontmatter / linter / token limit / custom indicator AST rejection -> print exact rule violation for immediate repair.
  10. `TRADING_DOMAIN_OR_RISKGATE_REJECTION`: Trading submission tools (`submit_*`, `propose_*`) or RiskGate/R:R/SL-TP/confluence rejections -> surface numerical constraint violation cleanly and forbid limit bypass.
- Update `TurnFailureDiagnosticBuilder.from_tool_execution_error(...)` in `turn_failure_diagnostics.py` to delegate classification through `_remediation_playbook.classify_tool_error` + `FailoverReason` + `ThinkingTimeoutGuidance` (eliminating false trading R:R advice on config/skill/RBAC errors!).

### 2.2 Wiring `ToolOutcomeProcessor`, `_executor_dispatch`, `TurnRunner`, and Dual Security/Transient Breakers
- **`ToolOutcomeProcessor.process_and_append_tool_outcomes` (`tool_outcome_processor.py`)**:
  - Whenever `outcome.is_error` is True and `_turn_failure_diagnostic` / `<diagnostic_directive>` is absent, extract error text from BOTH JSON dicts AND plain `[ERROR]`/`[REJECTED/ERROR]`/`Safety Guard:` strings.
  - Prepend concise `[SELF-DIAGNOSIS | Class=...] <remediation>` BEFORE `general_tool_pruner.prune_by_tool_type(...)` runs so long outputs never truncate away the remediation directive.
- **`_executor_dispatch.py`**: Replace lines 355-362 generic `Unknown tool` response with `_remediation_playbook.format_unknown_tool_error(tool_name, registered_names)` returning top-3 `difflib` suggestions (`suggestions: [...]`).
- **`ThinkingTimeoutGuidance` Live Integration (`_task_completion_verifier.py` + `turn_runner.py`)**:
  - In `_task_completion_verifier.py`, define `enrich_step_error_with_thinking_guidance(harness, exc, elapsed_seconds) -> Optional[str]` calling `ThinkingTimeoutGuidance.detect(str(exc), model_name=model_id, elapsed_seconds=elapsed_seconds)`.
  - Call it concisely inside `turn_runner.py`'s `execute_llm_turn_with_retries` error path (`<= 799` lines!).
- **Split `SecurityDenialBreaker` vs `TransientToolErrorBudget` (`_guardrail_evaluators.py`, `tool_guardrails.py`, `tool_dispatch_coordinator.py`)**:
  - Add `TransientToolErrorBudget(max_identical_errors: int = 2)` in `_guardrail_evaluators.py` & `ToolGuardrailController`: tracks `(tool_name, args_hash)` repeated transient errors softly (suppresses/warns via directive instead of permanent session kill).
  - Keep `DenialCircuitBreakerGuard` (`record_denial`) strictly for genuine security/policy violations (`is_security_denial_outcome(error_code, content)` matching `PRE_TOOL_CALL_ABORT`, `RBAC_DENIED`, `SECURITY_VIOLATION`, `PROMPT_INJECTION`, `PATH_TRAVERSAL`, `SANDBOX_VIOLATION`, `SecurityViolationError`) plus backward-compatible direct `.record_denial()` unit API. Normal broken-arg/file-not-found/network errors hit `record_transient_error(...)` instead.

### 2.3 Expanded Offline-Safe `SystemDoctor` Probes (`_doctor_runtime_probes.py` & `doctor.py`)
- Create `src/monika/application/diagnostics/_doctor_runtime_probes.py` importing **only** stdlib, `monika.core.*` (`core.telemetry.tracing.exporters.global_trace_store`, `core.config.model_role_compatibility`, `core.primitives.constants.AI_MAGIC_NUMBER`), and `monika.application.*` (`skills.unified_runtime`, `plugins.engine.hooks`) — zero `monika.infrastructure` imports (`Contract 3`):
  1. `LLM-Provider-Health`: Inspects configured providers/budget/cooldown state locally (offline-safe).
  2. `Model-Role-Compatibility`: Validates `llm.task_roles` against `llm.model_catalog` & Decision vs Generation compatibility.
  3. `Skill-Workspace-Integrity`: Checks loaded skills & `SkillConsumerCache` role bindings cleanly.
  4. `Plugins-And-MCP`: Reports loaded plugin count / errors & configured MCP server specs without spawning subprocesses.
  5. `Mission-And-Cron`: Inspects local mission / cron state safely (no DB locks).
  6. `EA-Magic-And-Error-Spans`: Checks local `ea_heartbeat.txt` `magic=<int>` parity against `AI_MAGIC_NUMBER` (`INFO` if offline/absent, `FAIL` if magic mismatched) + recent `ERROR` tool spans in `global_trace_store`.
- Call `run_extended_offline_probes(self, settings)` cleanly from `SystemDoctor.run_diagnostics()`.

---

## 3. Workstream P5-B: Rolling Analyst Brier Ledger, Hardened Fatal-Flaw Debate & Task-Completion Gate

### 3.1 Real Rolling Analyst Brier Ledger (`analyst_brier_ledger.py` + `AnalyticsQueryStorePort`)
- Extend `ClosedTradeWithAnalysis` (`domain/ports/analytics_store_port.py`) with trailing optional `confidence: Optional[float] = None`, and `list_closed_trades_with_analysis(..., order_desc: bool = False, limit: Optional[int] = None)` implemented cleanly in `infrastructure/database/repositories/analytics_query_repository.py`.
- Create `src/monika/application/analysis/debate/analyst_brier_ledger.py`:
  - `compute_analyst_brier_snapshot(session, *, settings=None, window=50, prior_k=15, store=None) -> dict[str, Any]`:
    - Queries latest `window=50` closed market-outcome trades (`exit_reasons=MARKET_OUTCOME_EXIT_REASONS`, `order_desc=True`, `limit=50`).
    - Computes directional probability $p_i \in [0.5, 0.99]$ from `row.confidence` (default `0.65` when missing) vs binary outcome $y_i \in \{0, 1\}$ (`is_trade_win(row.trade)`).
    - Tracks `bull_analyst` (long proposals), `bear_analyst` (short proposals), and specialists (`technical`, `sentiment`, `macro` when `specialist_biases_json` marks directional agreement: aligned specialist uses $p_i$, dissenting specialist uses $1 - p_i$).
    - Applies **Laplace prior shrinkage toward neutral `0.25`** ($k = 15$): $\text{brier} = (\sum (p_i - y_i)^2 + 15 \cdot 0.25) / (n + 15)$.
    - Detects `same_model_groupthink_warning: bool` when `debate_bull`, `debate_bear`, and `debate_judge` share identical configured `primary` model IDs.
- Wire cleanly in **both** `application/graph/nodes/debate/subgraph.py` and `application/graph/nodes/debate/debate_judge_node.py` before `evaluate_debate()`: inject `bull_brier_score`, `bear_brier_score`, `specialist_brier_scores`, and `same_model_groupthink_warning` into `original_context` when not explicitly pre-set.

### 3.2 Hardened `InvestmentJudge` Fatal-Flaw Override (`investment_judge.py`)
- Add `"rebuttal_verified_by_facts": {"type": "boolean"}` into `schema["properties"]` (`investment_judge.py` L317-333) and document it in `ROUND 2 REBUTTAL` instructions.
- Replace lines 525-528: permit counter-threat downgrade (`effective_counter_threat = max(1, counter_threat - 3)`) **ONLY** when `counter_threat < 10` AND `(bool(parsed.get("rebuttal_verified_by_facts")) or bool((active_rebuttal or {}).get("rebuttal_verified_by_facts")))`. Never downgrade from unverified `rebuttal_strength` or `pro_strength` alone!
- Replace line 556: `fatal_flaw_override = (final_dec in ("buy", "sell")) and (effective_counter_threat >= 9)` so `CONFLICT_ADJUDICATION`, `WAIT`, and `NEUTRAL` debates enforce `"avoid"` whenever Judge resolves directional alongside an unrefuted fatal counter-threat.

### 3.3 Deterministic Task-Completion Post-Verification Gate (`_task_completion_verifier.py` & `turn_stop_auditor.py`)
- Add `verify_turn_completion_effects(called_tools, unpersisted_validation_failures, turn_state) -> Optional[str]` in `_task_completion_verifier.py`:
  - Checks recorded outcomes for state-changing tools (`bind_skill_to_agents`, `skill_manage`, `manage_custom_indicator`, `ui_bridge`/chart commands, mutated files): if any recorded `"ok": false` or unresolved `rejected`/`validation_failed`/`error` without a later verified success, rejects premature completion and instructs deterministic verification before claiming completion.

---

## 4. Workstream P5-C: Logit-Space Calibration Fortress & Bayesian EV Decay Guard

### 4.1 Logit-Space Platt, Linear-Interpolated Monotonic PAV & Temporal OOS Gate (`confidence_calibrator.py` & `calibration_validation_store_port.py`)
- Update `ConfidenceOutcomeRecord` (`domain/ports/calibration_validation_store_port.py`) with optional trailing `pnl_pct: Optional[float] = None` and update `calibration_validation_repository.py` to populate `pnl_pct` ordered chronologically (`order_by(closed_at.asc(), id.asc())`).
- **Logit-Space Monotonic Platt (`fit_platt_scaling` & `calibrate_probability`)**:
  - Helper `_clean_finite_pairs(confidences, outcomes)` strips any non-finite/bool values safely.
  - If `n < 5`, return `(1.0, 0.0)` (**identity in logit space**, preserving `test_arbitrator_regime_hardening.py`!).
  - Transform each probability $p_i = \text{clamp}(p_i, 0.01, 0.99)$ to logit $z_i = \ln(p_i / (1 - p_i))$. Zero variance (`var_z < 1e-6` OR input variance `var_p < 1e-6`) returns `(0.0, round(math.log((n_pos + 1.0) / (n_neg + 1.0)), 4))`.
  - Enforce monotonic non-negative slope `a = max(0.0, min(20.0, a))`.
  - In `calibrate_probability(raw_conf, platt_params=None, pav_bins=None, *, space="logit")`:
    - Guard non-finite/bool `raw_conf` FIRST -> fail closed returning `0.0`!
    - For `platt_params` with `space == "logit"`: evaluate $\sigma(A \cdot \ln\frac{\text{clamp}(p, 0.01, 0.99)}{1 - \text{clamp}(p, 0.01, 0.99)} + B)$ (preserving optional `space="linear"` only when explicitly requested). Note `(1.0, 0.0)` in logit space maps `p -> p` cleanly!
- **Running-Max Monotonic Linear-Interpolated PAV**:
  - `fit_isotonic_pav` filters non-finite values safely and emits sorted non-decreasing bins.
  - `calibrate_probability(..., pav_bins=...)`: sanitizes & enforces running-max cumulative monotonicity (`cur_max = max(cur_max, b["calibrated_prob"])`), returns `calibrated_prob` inside matching bin, clamps edges `< min_x` / `> max_x`, and performs **monotonic linear interpolation** inside any inter-bin gap `b_i["max_x"] < p < b_{i+1}["min_x"]`.
- **Full Market Outcomes (`MARKET_OUTCOME_EXIT_REASONS`) & Temporal OOS Brier Gate**:
  - `compute_confidence_calibration` queries `exit_reasons=list(MARKET_OUTCOME_EXIT_REASONS)` and computes win via `(rec.pnl_pct > 0.0)` if `rec.pnl_pct is not None` else `(rec.exit_reason in ("tp_hit", "trailing_stop_win"))`.
  - Add `evaluate_oos_brier_gate(confidences, outcomes, *, min_oos=10)`: chronological 60% train / 40% OOS expanding evaluation comparing `baseline_brier` vs `platt_oos_brier` vs `pav_oos_brier`. Sets `calibration_active = (best_oos_brier < baseline_brier)` and selects `active_method` (`"isotonic_pav"` or `"platt"`, or `"conservative_fallback"` when OOS gate fails). Applies the same OOS check for regime sub-models before persisting them!
  - `get_calibrated_confidence`: if `params.get("calibration_active") is False`, fail closed directly to the existing conservative haircut; otherwise use active `regime_models` or global (`"isotonic_pav"` via `pav_bins` OR `"platt_scaling"` with `space=params.get("platt_space", "logit")`).

### 4.2 Bayesian Beta-Binomial Live EV Decay Guard (`ev_rr_policy.py` & `macro_regime_grounding.py` & `_council_risk_helpers.py`)
- Pure `Decimal` `compute_bayesian_live_win_prob(prior_prob, live_wins=0, live_losses=0, prior_effective_n=Decimal("20")) -> Decimal`:
  - Returns `Decimal("0")` on invalid `prior_prob`, negative/bool counts, or invalid `prior_effective_n` (fail closed).
  - Otherwise computes $(\alpha_0 + w) / (n_0 + w + l)$ where $\alpha_0 = p_0 \cdot n_0$.
- Extend `resolve_effective_min_rr(..., live_wins: int = 0, live_losses: int = 0, prior_prob: Decimal | None = None) -> Decimal`:
  - When `live_wins + live_losses >= MIN_LIVE_TRADES_FOR_DECAY` (`5`): uses explicit `prior_prob` (or fail-closed `Decimal("0.50")` if `prior_prob is None`) -> if posterior `< MIN_CALIBRATED_WIN_PROB` (`0.80`), returns global `base_min` (`1.50`), neutralizing relaxed scoped R:R without triggering false-positive shutdown on $N < 5$ noise!
- Extend `validate_ev_positive_rr(..., live_wins: int = 0, live_losses: int = 0) -> tuple[bool, str]`:
  - Computes posterior `p_effective = compute_bayesian_live_win_prob(p_cal, live_wins=live_wins, live_losses=live_losses)` (`== p_cal` when `w=l=0`), passes `(live_wins, live_losses, p_cal)` into `resolve_effective_min_rr`, and enforces `p_effective >= required_wr` & `ev_r > 0`.
- **Wire Production Callers**:
  1. `macro_regime_grounding.py`: query `memory_store.list_settled_council_precedents(...)` BEFORE `validate_ev_positive_rr`, pass `live_wins=prec_wins, live_losses=len(precedents) - prec_wins`, and emit `live_wins` & `live_losses` in the returned council scorecard.
  2. `domain/risk/evaluators/_council_risk_helpers.py`: extract `live_wins = int(sc.get("live_wins") or 0)` / `live_losses = int(sc.get("live_losses") or 0)` cleanly inside `evaluate_min_rr_with_council` (supporting fallback derivation from `precedents_count` + `precedents_win_rate` if `live_wins` omitted) and pass them to BOTH `resolve_effective_min_rr(...)` and `validate_ev_positive_rr(...)`.

---

## 5. Workstream P5-D: MT5 Broker & MQL5 EA Bridge Hardening

### 5.1 Read-Only Filling Negotiation & Broker-Time Snapshot Reconciliation (`_order_reconciliation.py`, `order_ops.py`, `execution.py`, `self_healing_executor.py`)
- Create `src/monika/infrastructure/brokers/mt5/_order_reconciliation.py` containing:
  - `capture_pre_submit_snapshot(mt5, resolved_symbol, tick)`: captures `pre_pos_tickets: set[int]`, `pre_order_tickets: set[int]`, `pre_deal_tickets: set[int]` (`history_deals_get`), and `pre_submit_broker_time = float(getattr(tick, "time", 0) or 0.0)` immediately prior to submission.
  - `negotiate_filling_mode_order_check(mt5, request, format_mt5_error)`: invokes **only** read-only `mt5.order_check(request)`; on retcode `10030` (`TRADE_RETCODE_INVALID_FILL`), probes candidate filling modes `[ORDER_FILLING_FOK, ORDER_FILLING_IOC, ORDER_FILLING_RETURN]` via `order_check`, updating `request["type_filling"]` if a mode passes (`0`, `10008`, `10009`). Strictly never submits or retries `order_send()`.
  - `reconcile_post_submit_state(mt5, resolved_symbol, direction, expected_volume, expected_nonce, snapshot, format_time_window=(5.0, 60.0))`:
    1. Exact nonce `m:<hex>` lookup in `comment` across `positions_get`, `orders_get`, and `history_deals_get`.
    2. Fallback **Pre-Submit Ticket Snapshot Diff** + `magic == 20250101` + `symbol` + `direction` + `volume` on **only new tickets absent from `pre_*_tickets`**, filtering timestamps strictly in broker-tick coordinates (`[pre_submit_broker_time - 5.0, pre_submit_broker_time + 60.0]` when `pre_submit_broker_time > 0`, making it **100% immune to UTC-5/UTC+0/UTC+3 & DST**).
    3. **Order/Position Deduplication**: deduplicate deal/position candidates by logical `(position_id or ticket, order_id or ticket)` so multi-clip partial fills belonging to ONE order resolve cleanly instead of false-tripping ambiguity; only if **> 1 distinct logical fills** appear, fail closed returning `{"success": False, "status": "AMBIGUOUS_MULTIPLE_NEW_FILLS", ...}`!
    4. If zero candidates match, fail closed returning `{"success": False, "status": "AMBIGUOUS_RECONCILE_REQUIRED", ...}`.
- Keep `order_ops.py` & `execution.py` strictly `<= 800` lines by delegating pre-submit snapshot, check negotiation, and post-`None`/timeout reconciliation directly into `_order_reconciliation.py`.
- In `application/execution/service/self_healing_executor.py`, expand `_is_ambiguous_failure` / status check to explicitly catch `"ambiguous"` tokens and `status in ("AMBIGUOUS_RECONCILE_REQUIRED", "AMBIGUOUS_MULTIPLE_NEW_FILLS")`, arming `self.effect_gate.require_reconciliation(...)` fail-closed.

### 5.2 MQL5 EA Bridge (`AIAgent_EA.mq5`) Hardening
- **Preserve ALL `test_ea_bridge_contract.py` Assertions**: retain exact constants (`HEARTBEAT_TIMEOUT_SECONDS = 240;`, `CHECK_INTERVAL_SECONDS = 15;`), `void ExportActiveChartObjects()`, exact literal line `string fileName = "chart_objects_" + sym + ".json";`, all JSON keys (`"symbol"`, `"timeframe"`, `"timestamp"`, `"objects"`, `"name"`, `"type"`, `"price1"`, `"price2"`, `"time1"`, `"time2"`, `"color"`), `CountRemainingAIPositionsAndOrders`, `AtomicWriteCommonText`, `FileMove(`, `JsonEscape(`, `SymbolSelect(sym, true)`, `else if(res.retcode == 10010)`, and `|magic=` heartbeat format.
- **Multi-Chart Objects & Indicators Export**: Update `ExportActiveChartObjects()` cleanly to iterate open terminal charts (`long cid = ChartFirst(); while(cid >= 0) { ... cid = ChartNext(cid); }`), exporting `OBJ_HLINE`, `OBJ_TREND`, `OBJ_FIBO`, `OBJ_RECTANGLE`, `OBJ_CHANNEL`, `OBJ_VLINE`, `OBJ_TEXT`, `OBJ_LABEL`, and active indicator names (`ChartIndicatorsTotal` / `ChartIndicatorName`) under `"indicators"` array per chart symbol cleanly to `"chart_objects_" + sym + ".json"`.
- **Non-Blocking Command Handler (`ProcessEACommandsNonBlocking`)**: Runs cleanly at the **end** of `OnTimer()` strictly AFTER `WriteEAHeartbeat()`, `CheckPythonHeartbeat()`, and `EnforceSLOnAIPositions()` finish (so idle headless terminals process `"CAPTURE_SCREENSHOT"` -> `ChartScreenShot()` reliably without ever blocking or delaying heartbeat writes/safety checks; cleans up `monika_ea_cmd.json` atomically after execution).
- **Drift-Immune SL Guardian (`EnforceSLOnAIPositions`)**: Maintain per-ticket first-seen missing-SL `TimeGMT()` tracking array (immune to broker `TimeCurrent()` timezone/rollover shifts!); attempt at most 1x emergency `TRADE_ACTION_SLTP` re-apply if an optional local `sl_guard_<ticket>.txt` sidecar exists in `FILE_COMMON` (never bloating the 31-char broker `comment`), and immediately fail closed via `OrderSend` `"GuardianClose"` whenever SL remains unset > 10s GMT.
