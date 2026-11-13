# Monika — SOTA Unified Harness Architecture & Hardening Delta (Post-`v5.1.0`)

> **Version**: 1.2.0 | **Date**: 2026-11-13
> **Status**: `Approved` *(Owner-Approved 2026-11-13; builds incrementally on [`v5.1.0`](monika_unified_general_and_trading_harness.md), `HEAD = 373b9775`)* | **EGM Stage**: Stage 4 (Owner Gate Locked; Ready for Execution When Authorized)
> **Author**: Antigravity AI Engine
> **Target Subsystems**: `core/`, `domain/risk/`, `application/agent/`, `application/analysis/`, `application/execution/`, `application/orchestrator/`, `application/plugins/`, `application/scheduler/`, `application/skills/`, `application/evals/`, `infrastructure/`, `interfaces/`, `frontend/`, `skills/`
> **Anchored Documents**: [PRD.md](../../PRD.md) (Mechanical Fortress, Budget Governors & Latency Budgets), [AGENTS.md](../../AGENTS.md) v3.1 (§1 Safety, §2 Truthfulness, §3 Quality Gates, §4 Workflow, §5 Engineering Standards, §6 Git Protocol), [Approved `v5.1.0` Spec](monika_unified_general_and_trading_harness.md), [.importlinter](../../.importlinter), [pyproject.toml](../../pyproject.toml), [requirements.txt](../../requirements.txt)

---

## 0. Governance Reconciliation & Locked `v5.1.0` Invariants

This specification does **NOT** replace or silently overturn Owner-Approved [`monika_unified_general_and_trading_harness.md`](monika_unified_general_and_trading_harness.md) (`v5.1.0`, P0a–P5 foundations partially landed in `HEAD = 373b9775`, e.g., `0019_add_idempotency_in_flight.py`, `src/monika/core/security/tool_classification.py`, `PromptSectionRegistry`, `CostTrackingConfig`, `TaskRoleConfig`, and `HarnessConfig.unified_loop_enabled`). Instead, `v1.2.0` closes newly audited structural, safety, concurrency, KV-cache, general-engineering, and boundary gaps while **honoring all four locked `v5.1.0` Owner Decisions**:

1. **Decision A1 (Locked — Flexible Isolated Budgets)**: Retain user-configurable, isolated `cost_tracking.trading` (optional default `$3.00/day`) vs. `cost_tracking.general`, `harness.domain_budgets`, per-role `TaskRoleConfig`, and `llm.cycle_budget` across YAML/CLI/Dashboard (`PRD.md §NFR-4`).
2. **Decision A2 (Locked — Core `Pillow` & UIA Desktop CUA)**: Promote `Pillow>=10.3.0` from `[project.optional-dependencies] doc` (`pyproject.toml:101`) to core `dependencies`, and add `uiautomation` + `comtypes` to **both** `pyproject.toml` and `requirements.txt` (`AGENTS.md §5.8`) when implementing semantic UIA CUA. Until those two packages are pinned in `pyproject.toml` and `requirements.txt`, CUA falls back gracefully to Win32 `ctypes` + `PIL.ImageGrab`.
3. **Decision A3 (Locked — Mandatory Playwright Scraper Parity Gate)**: Strip `--no-sandbox` and Turnstile auto-clicking from `src/monika/infrastructure/data_ingestion/scrapers/base_scraper.py` immediately in Track A, and keep `BaseScraper`/`DrissionPage` operational until a dedicated Playwright Scraper Parity Verification Suite passes across 100% of active scrapers.
4. **Decision A4 (Locked — Retain & Harden `AcpServer`)**: Retain `src/monika/interfaces/gateway/acp_server.py`, enforce fail-closed authentication in Track A, and wire IDE stdio ACP runtime onto `UnifiedAgentLoop` in Phase 4.
5. **Preserved `v5.1.0` Architectural Boundaries**: Non-package prior rejections (`ReactLoopInbox` / separate `agent_inbox.py`, kernel `landlock-run`, NTFS `S-1-4-*` ACL mutations, external `TranslationService`, and unnecessary micro-subsystems) remain **excluded** to preserve architectural simplicity.
6. **Locked EGM Owner Gate Decisions (`2026-11-13`)**:
   - **Decision R1 (`recursive_harness/*`)**: Keep subsystem and rebuild `prober.py` onto deterministic `PointInTimeBacktestEngine` (Research-to-Live Parity).
   - **Decision P1 (`AGENTS.md §5.8` Packages & Runtimes)**: Owner approved core Decision A2 packages (`Pillow>=10.3.0` core, `uiautomation`, `comtypes`), `vitest` (`frontend/package.json`), AND all §7 runtime extensions (`opentelemetry-exporter-otlp-proto-http`, `pywinpty`, `ripgrep` (`rg`), `sherpa-onnx` + Silero VAD, and LibreOffice `soffice` headless visual QA) — detailed constraints in [Section 7](#7-owner-approved-package--runtime-extensions-agentsmd-58).
   - **Decision C1 (Legacy Cutover)**: Hard-delete legacy loops (`AgentHarness`, provider `run_chat_loop`), `GeneralHarnessService`, `PTCHandler`, and `infrastructure/api/*` shims atomically with migrated tests once **Gate A + Phase parity** passes.
   - **Decision G1 (Coding Forge)**: Keep git mutations 100% local inside isolated `WorktreeManager` branches pending manual Owner push (`gh` CLI excluded).

---

## 1. Track A — Urgent Standalone P0 Security & Fail-Closed Hotfixes

Track A executes immediately as small single-concern PRs **independent of Phases 1–4 refactoring**. Track A fixes are **non-rollbackable safety invariants** (`AGENTS.md §1`):

1. **Execution Lock & Submission Fail-Closed (`src/monika/application/execution/effect_gate.py`, `service/executors/{analysis_submission.py,analysis_preflight.py}`, `analysis/tools/mixins/analysis_submission.py`)**:
   - Refactor `EffectGate.admit()` (`effect_gate.py:98-112`) to acquire `self._lock` only for atomic abort/in-flight registration, **release `self._lock` before `await effect_fn()`**, synchronize `request_abort()` (`:66-70`) and `reset()` (`:72-76`) under `self._lock`, and track in-flight tasks for cancellation + mandatory `order_reconciler.reconcile_once()`.
   - Remove fail-open `EffectGate is None` skips in `analysis_submission.py:552-559` and fail-open `except Exception` catches at `analysis/tools/mixins/analysis_submission.py:483,548-549` and `analysis_preflight.py:253,417,1053`.
2. **Parallel Tool Barrier & Hook Abort (`src/monika/application/agent/harness/{tool_batch_planner.py,turn_tool_pipeline.py,unified_agent_loop.py}`)**:
   - Flip `ToolBatchPlanner.is_parallel_safe` (`tool_batch_planner.py:79`) from fail-open `return True` to **fail-closed `return False`**. Only `ToolRegistry`/`UnifiedToolRegistry` entries explicitly audited `parallel_safe=True` with `ToolCapability in {READ, PURE_COMPUTE}` (`src/monika/core/security/tool_classification.py`) may run concurrently.
   - Delete duplicate `PROTECTED_FINANCIAL_TOOLS` in `UnifiedAgentLoop` (`unified_agent_loop.py:106-117`) and consume `is_broker_write_tool` / `PTC_ALLOWED_CAPABILITIES` from `core/security/tool_classification.py`.
   - Fix `turn_tool_pipeline.py:776-781` so `PRE_TOOL_CALL` hook `abort=True` blocks execution fail-closed before dispatch; fix `:805-812` so plain-string errors (`Error:`, `Exit code ...`, `[FAILED`) never produce `is_tool_err=False`.
3. **Approval Service, Hub Binding & Durable Secret (`src/monika/application/agent/harness/user_approval_service.py`, `src/monika/domain/risk/approval_hub.py`)**:
   - Eliminate `_try_domain_approval_hub()` orphan `PENDING` request leak (`user_approval_service.py:122-154`): never create an `ApprovalRequest` unless a live channel/waiter (`await_decision()`) is bound; replace `_GLOBAL_APPROVAL_SERVICE._answerer` single-slot overwrite race (`:63-74`) with session/surface-scoped callback routing (`dict[str, ApprovalResponder]`) and remove silent `except Exception: return None`.
   - In `ApprovalHub`: add pending-future collision check and synchronize timeout `EXPIRED` state inside `_lock` (`approval_hub.py:543-556`); enforce `dec_payload` and `ApprovalTransport.verify_binding` inside `verify_request_binding` (`:617-645`); replace process-ephemeral `_EPHEMERAL_MANDATE_SECRET` fallback with explicit `MONIKA_MANDATE_SECRET` (or `0o600` persisted keyfile under `core.paths.get_data_dir()` when non-live, failing closed if absent in live mode); publish request notifications via an injected `ApprovalEventPort` (`domain/ports.py`).
4. **Webhook Raw-Body HMAC, Pre-`202` Persistence & Gateway Fail-Closed (`src/monika/interfaces/gateway/{api_server.py,webhook_ingress.py,acp_server.py}`)**:
   - Fix `WebhookIngressRouter.get_instance()` (`webhook_ingress.py:158-159`) factory defaults from `False` to `enforce_signature=True, enforce_timestamp=True` (`503` if webhook enabled without secret).
   - Verify HMAC signature on **raw HTTP request body bytes** BEFORE JSON parsing on **BOTH** `POST /webhooks/tradingview` (`api_server.py:317-349`, stop calling `json.dumps(normalized)` before verification!) AND `POST /webhooks/ingress` (`api_server.py:366-386`).
   - Return HTTP `202` ONLY AFTER HMAC validation, timestamp drift check, off-loop SQLite nonce insert (`webhook_nonces.db` via `asyncio.to_thread`), and durable enqueue into `HarnessState.steering_queue`/outbox ALL succeed. Fail-close unauthenticated `api_server.py` and `acp_server.py` routes.
5. **Browser `file://` CVE, Async SSRF & Scraper Safety (`src/monika/infrastructure/browser/session_browser.py`, `src/monika/core/security/ssrf_guard.py`, `src/monika/infrastructure/data_ingestion/{sources/web_reader.py,scrapers/base_scraper.py}`)**:
   - Enforce an unconditional **hard fail-closed ban** on `file://`, `javascript:`, `data:`, `vbscript:`, `ftp://`, `gopher://`, and `view-source:` (ZERO opt-in escape hatch) and apply SSRF URL checks inside `session_browser.py:182-243` (with atomic update to `tests/unit/infrastructure/browser/test_session_browser.py:50`!) until Phase 2 retires `session_browser.py`.
   - Move blocking `socket.getaddrinfo()` (`ssrf_guard.py:169`) off the event loop via `asyncio.to_thread`, fail CLOSED on `gaierror`, and verify every HTTP redirect hop IP.
   - Disable automatic `web.archive.org` third-party URL lookup (`web_reader.py:270`) unless explicit `data_sources.web_reader.allow_wayback_fallback: true`; add CSS-hidden DOM node stripping, `max_dom_depth=512`, `colspan <= 64`, `MIME` check before BeautifulSoup, and align `max_chars` cleanly.
   - Strip `--no-sandbox` (`base_scraper.py:438`) and Turnstile auto-clickers (`:532-582`).
6. **MCP Auth, Guardrails & Offline Kill-Switch Fail-Closed (`src/monika/interfaces/dashboard/routes/mcp_server.py`, `src/monika/infrastructure/mcp/{server.py,dispatcher.py,client.py}`)**:
   - Require `Role.OPERATOR` or `Role.ADMIN` on `POST /api/v1/mcp/messages` (`routes/mcp_server.py:97-110`, remove `Role.VIEWER`).
   - Fail-close `monika_get_status` (`mcp/server.py:168-178`) returning `kill_switch: True` and `status: "degraded"` when DB/state probe fails.
   - Route `_quant_server` in `MonikaMcpDispatcher` (`mcp/dispatcher.py:128-130`) through `ToolGuardrailPort` (`domain/ports.py`) and strip child envs in `mcp/client.py` with allowlist sanitization + SSRF validation on SSE endpoint discovery URLs.
7. **Desktop CUA Schema, Double-Approval Hang & Win32 UIPI (`src/monika/application/analysis/tools/domain/computer_use_tool.py`, `definitions/system.py:621-639`)**:
   - Expose `target_window` and `snapshot_id` in LLM schema (`definitions/system.py`), remove `"metatrader"` implicit default, fix multi-monitor negative coordinates (`SM_XVIRTUALSCREEN..SM_CYVIRTUALSCREEN`), fix unnotified 30s double-approval hang by unifying UI/Telegram approval cards onto single `ApprovalHub` flow, offload desktop calls onto `asyncio.to_thread`, and perform a Windows **UIPI TokenIntegrityLevel preflight check** (`sys.platform == "win32"`) returning explicit `CUA_ELEVATED_TARGET_DENIED` rather than letting `SendInput` silently drop.
8. **Hot-Reload Fail-Closed (`src/monika/core/config/hot_reload.py:55-58`) & Credential Masking (`src/monika/infrastructure/credentials/credential_pool.py:113,569`)**:
   - Delete fail-open raw `yaml.safe_load` fallback in `hot_reload.py`; validate atomically and preserve prior valid snapshot on failure. Replace `key[:6]` logging with `mask_credential()` (`log_redactor.py`). Enforce Win32 `0o600` ACLs on `credential_vault.py:217` (and `cross_process_auth_lock` in `infrastructure/auth/{claude_oauth.py,antigravity_bridge.py}`).
9. **Canonical Usage Normalization & Decimal Pricing (`src/monika/core/analytics/{pricing.py,cost_tracker.py}`, `src/monika/infrastructure/providers/{base_provider.py,anthropic_provider.py}`, `src/monika/application/agent/harness/unified_agent_loop.py`)**:
   - Fix root-cause mismatch: `anthropic_provider.py:536` sums `raw_inp + cached_in + cache_create` into `inp`, then `base_provider.py:1048` calls `cost_usd(...)` WITHOUT `cache_creation_tokens` or `is_already_uncached=True`, while `unified_agent_loop.py:666-671` passes ALREADY-uncached `CanonicalUsage` input tokens (`is_already_uncached=True`). Blindly subtracting `cached_tokens + cache_creation_tokens` in `pricing.py:696` would clamp `CanonicalUsage` callers to zero!
   - **Contract**: Normalize raw provider token counts strictly at provider ingress into `CanonicalUsage(uncached_input_tokens, cache_read_tokens, cache_creation_tokens, output_tokens, thinking_tokens)`. Update `anthropic_provider.py` to pass uncached `raw_inp` + explicit `cache_read_tokens` + `cache_creation_tokens` + `is_already_uncached=True`, compute via `Decimal` `cost_decimal_from_canonical`, and keep `pricing.py:696` legacy subtraction strictly for OpenAI-inclusive raw paths (`is_already_uncached=False`) until removed. Purge `_is_mock` from `cost_tracker.py`.
10. **PTC Process Group, Win32 Job Breakaway & Terminal Background Status (`src/monika/application/analysis/tools/handlers/ptc_handler.py:221,247`, `src/monika/infrastructure/sandboxes/local_backend.py:81,170`, `src/monika/application/analysis/tools/domain/terminal_tools.py:93`, `src/monika/application/scheduler/unified_cron_engine.py:746`)**:
    - Fix `ptc_handler.py` (`start_new_session=True` on POSIX; Win32 Job kill instead of nonexistent `os.killpg`; patch `globals()`/`__subclasses__`/subscript AST bypasses).
    - Strip `_JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK` in `local_backend.py:81` and eliminate `Popen(cmd, shell=True)` (`:170`), spawning suspended (`CREATE_SUSPENDED`) -> `AssignProcessToJobObject` -> `ResumeThread`.
    - Fix `terminal_tools.py:93` so `promoted_to_background` returns explicit `RUNNING_BACKGROUND` handle instead of `[FAILED - EXIT None]`.
    - Fix `unified_cron_engine.py:746` so `target_delivery == "session"` enqueues durably into `cron_deliveries` (`PENDING -> DELIVERING -> SENT`), never silently discarded.

---

## 2. Clean Architecture Boundaries & `.importlinter` Remediation

Draft checks revealed existing violations contradicting `.importlinter` Contracts 1–4. These MUST be resolved cleanly alongside feature phases, adding Contract 5:

| Current Violation (`file:line`) | Root Cause | Exact Architectural Remediation |
|---|---|---|
| `src/monika/domain/risk/evaluators/portfolio_checks.py:211` (`from sqlalchemy import select`) | Domain check directly queries ORM. | Move query into `RiskStateQueryPort` protocol (`src/monika/domain/ports.py [Create]`) implemented in `infrastructure/database/repositories/`. |
| `src/monika/domain/risk/risk_gate.py:32-67` (`resolve_model`, `bind_module_models`) | Domain `RiskGate` binds ORM classes directly. | Inject typed read-only repository port + domain DTOs via `application/orchestrator/builder.py`. |
| `src/monika/domain/risk/approval_hub.py` direct infra/UI coupling | `user_approval_service.py` calls singleton `ApprovalHub.get_instance()`. | Define `ApprovalRepositoryPort` + `ApprovalEventPort` in `src/monika/domain/ports.py`; inject at composition root. |
| `src/monika/application/agent/harness/unified_agent_loop.py:34` (`AsyncSession`) | Loop couples directly to SQLAlchemy async session. | Inject abstract session/telemetry persistence port (`UnitOfWorkPort` / `SessionStorePort`). |
| `src/monika/infrastructure/mcp/dispatcher.py:30-31` (`application.analysis.tools.*`) | Infrastructure imports application guardrails & registry. | Define `ToolDispatchPort` + `ToolGuardrailPort` in `src/monika/domain/ports.py`; bind via `builder.py` / `routes/mcp_server.py`. |
| `src/monika/infrastructure/providers/fallback_wrapper.py:541,556` (`PluginEngine`, `prompt_sections`) | Infrastructure imports application plugin & prompt layers. | Inject `PluginHookPort` + `PromptSectionPort` from `core/contracts/` or `domain/ports.py` at client construction (`llm_factory.py`). |

**Mandatory `.importlinter` Additions (Phase 4)**:
- Extend Contract 2 (`Domain Layer Boundary`) `forbidden_modules` with `sqlalchemy`.
- Add `[importlinter:contract:5] Infrastructure Layer Application Isolation` (`source_modules = monika.infrastructure`, `forbidden_modules = monika.application`, `monika.interfaces`).

---

## 3. Target Subsystems & Resolved Design Specifications (Phases 1–4)

> **Notation**: Every new file is explicitly marked **`[Create]`**; existing modified files are marked **`[Modify]`**; retired files are listed in [Section 6](#6-verified-delete--consolidation-manifest). All paths are relative to repo root.

### 3.1 Phase 1: Unified Agent Spine, Crash-Safe `SessionSurface`, KV-Cache Lock & 62-Role Taxonomy

1. **Unified Loop Spine & Safe Cutover Ordering (`[Modify] src/monika/application/agent/harness/{unified_agent_loop.py,harness_state.py,session_surface.py,turn_tool_pipeline.py}`)**:
   - **No premature switch**: Do **NOT** flip `harness.unified_loop_enabled: true` or delete legacy `AgentHarness` / provider `run_chat_loop` paths until `UnifiedAgentLoop` achieves 100% behavioral parity AND passes **Gate A** (`Section 5`).
   - **Required integrations inside `UnifiedAgentLoop` BEFORE Gate A**:
     1. `HarnessState.steering_queue` + `follow_up_queue` + `when_idle()` barrier (`harness_state.py`, zero separate `agent_inbox.py`) prioritizing `ESTOP > STEERING > CRON > TEAM` with strict user/assistant/tool alternation.
     2. `TurnToolPipeline` enforcing `ToolBatchPlanner` (fail-closed `False`), `ObservedStateGate`, `ToolGuardrailController`, `StallGuard` (`repeat_tool_reminder` capped at max 3 reminders before blocking identical/mutated no-progress loops), `PlanModeGuard`, unified `SpillStore`, and `TurnJournal` financial crash barrier (`asyncio.shield` at outermost broker-write boundary).
     3. `TurnStopAuditor` (`TradeStopGate`, `PhysicalDeliverableGate`, `AntiSlopQualityGate`, `VerificationEvidenceLedger`) scoped by `domain_profile`.
     4. `IsolatedSubagentRunner` (`subagent/isolated_harness.py:20,209`) routed onto `UnifiedAgentLoop`.
     5. Atomic pre-flight cost reservation & `Decimal` tracking (`cost_decimal_from_canonical`).
2. **`SessionSurface` Persistence & Crash-Repair Matrix (`[Modify] src/monika/application/agent/harness/session_surface.py`)**:
   - **Resolved Format (Fork Closed)**: Primary append-only JSONL at `core.paths.get_data_dir() / "sessions" / f"{session_id}.events.jsonl"` (`O_CREAT|O_WRONLY|O_APPEND`, `0o600`, `fsync` per batch, serialized by per-session `asyncio.Lock` via `asyncio.to_thread`), indexed by SQLite table `session_stream_index` (`Section 4`) storing `(session_id, seq, turn_id, byte_offset, epoch)` for bounded `seek(byte_offset)` WS reconnects (`?since_seq=`).
   - **Event Mapping (`SurfaceEvent -> SessionEvent`)**:
     ```python
     class SessionEvent(BaseModel):
         seq: int
         epoch: int
         session_id: str
         turn_id: str
         step_id: str
         kind: Literal[
             "request_header", "user_delta", "assistant_msg", "tool_call",
             "tool_result", "compaction_summary", "image_offload", "turn_end"
         ]
         surface_op: Literal["append", "compact", "offload", "repair"] = "append"
         source_event_seqs: list[int] = Field(default_factory=list)
         created_at_utc: str
         payload: dict[str, Any]  # redacted via redact_sensitive_text before disk flush
     ```
   - **Crash-Repair Decision Table (`recover_session()`)**:

     | Last Journal / Surface Marker | Tool Capability | Deterministic Startup Repair Action |
     |---|---|---|
     | `INTENT_LOGGED`, no `DISPATCHED` | Any | Emit `TOOL_NOT_STARTED` synthetic tool result (`cancelled=True`); resume or close cleanly. |
     | `ABORTED_BEFORE_DISPATCH` | Any | Emit `ABORTED_BEFORE_DISPATCH`; halt turn without retry. |
     | `DISPATCHED`, no `COMMITTED` | `READ`, `PURE_COMPUTE`, `EXTERNAL_NET`, `WORKSPACE_WRITE` | Emit `TOOL_OUTCOME_UNKNOWN` (`retry_recommended=False` unless `READ`); unlock files. |
     | `DISPATCHED`, no `COMMITTED` | `BROKER_WRITE` | Emit `BROKER_RECONCILIATION_REQUIRED`; block further trading until `order_reconciler.reconcile_once()` clears state. |

3. **Strict Prefix-Cache Invariance & Prompt Assembly (`[Modify] src/monika/application/analysis/prompt/{prompt_section_registry.py,prompt_assembler.py}`, `src/monika/infrastructure/providers/fallback_wrapper.py`, `src/monika/application/agent/chat/streaming.py`, `src/monika/application/orchestrator/builder.py`, `[Create] src/monika/application/skills/instruction_loader.py`)**:
   - Unify `application/analysis/prompt_sections.py` -> `application/analysis/prompt/prompt_section_registry.py` (`PromptSectionPort`), migrating `builder.py:549` and `fallback_wrapper.py:557` atomically.
   - Split Frozen Zone A `CORE_PERSONA`: `CANONICAL_TRADING_CONSTITUTION` (trading roles) vs. `CANONICAL_GENERAL_CONSTITUTION` (coding/research/CUA roles — zero MT5 leakage).
   - **Append-Only Order-Locked Tool Catalog**: Fix `chat/streaming.py:591` (`route_tools_for_query`) and `turn_tool_pipeline.py:846-869` (`load_tool_category`) so tool JSON schemas are NEVER removed or re-sorted mid-session. Tool routing injects lightweight hints only inside tail `<system-reminder>`.
   - **Render-Time Tail `<system-reminder>` & Breakpoint Ceiling (`<= 4`)**: Volatile deltas (time, equity, CWD, active goal, todos, active file observations) are NOT mutated into `SessionSurface` history; `derive_messages()` attaches a single merged `<system-reminder>` block exclusively onto the latest user-turn tail while respecting Anthropic's `<= 4` `cache_control` breakpoint budget (`[Tier-0 System, Tools Schema, Skill Catalog Index, Forked Prefix / History Tail]`).
   - **Recursive `AGENTS.md` Loader (`instruction_loader.py [Create]`)**: Discovers `AGENTS.md` / `.monika/instructions.md` upward from CWD -> git root with `(mtime_ns, sha256)` cache, injecting into session-start context.
   - **Replay-Prefix Compaction & 4-Stage Overflow Recovery (`src/monika/application/agent/harness/context_compressor.py`, `src/monika/infrastructure/llm/context_compaction.py`)**: Compute vision block token estimates cleanly (fixing `0`-token blind spot at `:636`), never stringify base64 blobs into summarizer prompts, execute ordered recovery (`1: image/offload -> 2: prune stale tool outputs -> 3: replay-prefix LLM summary preserving MechanicalAnchorIndex -> 4: balanced message halving`) preserving valid tool-call/result pairs.
4. **Canonical `RoleCapabilityProfile` & Frozen `PreparedCall` (`[Modify] src/monika/core/config/schemas.py`, `src/monika/infrastructure/llm/adaptive_thinking.py`, `src/monika/infrastructure/providers/{base_provider.py,deepseek_provider.py,openai_provider.py,provider_registry.py}`, `[Create] src/monika/core/config/role_profiles.py`)**:
   - Define Pydantic `RoleCapabilityProfile`:
     ```python
     class RoleCapabilityProfile(BaseModel):
         role_id: str
         domain_profile: Literal["trading", "coding", "research", "cua", "chat", "subagent"]
         cost_bucket: Literal["trading", "general"]
         constitution: Literal["trading", "general"]
         allowed_toolsets: tuple[str, ...]
         require_quantitative_grounding: bool = False
         require_deliverable_files: bool = False
         default_thinking_level: Literal["none", "low", "medium", "high", "max"] = "medium"
         min_thinking_budget: int = 1024
         max_output_tokens_floor: int = 4096
         fail_closed_fallback_role: Literal["trading_default", "general_default"] = "trading_default"
     ```
   - Register all **56 trading roles** (`market_analyst` .. `position_exit_reviewer`) + **6 general roles** (`coding_agent`, `code_reviewer`, `repo_researcher`, `plan_architect`, `cua_desktop_operator`, `deep_research_synthesizer`), plus explicit mapping for `subagent` workers (`SubagentCoordinator` inherits narrowed subset of parent toolsets, never `ADMIN_CONTROL` unless root). Unmapped roles fail closed to explicit `fail_closed_fallback_role` policy instead of silently routing into `chat_telegram`, and map `TradingAgentConfig` untyped `dict[str, Any]` fields (`schemas.py:351-379`) incrementally to typed submodels.
   - Freeze `PreparedCall` before dispatch, unify `_get_session_affinity_headers` + `prompt_cache_key` in `BaseProvider`, and classify errors strictly (`401`/`403`/5xx/network vs per-model `400`/`404`) before rolling into `provider`-level `ProviderCircuitBreaker` health (honoring bounded `Retry-After`).

### 3.2 Phase 2: Coding Engine, ConPTY, OS-Confined PTC 2.0, Hardened Browser/Web, CUA & Multimodal

1. **Tool Contracts, `ObservedStateGate` & CRLF-Safe Patching (`[Modify] src/monika/application/analysis/tools/{file_patch_engine.py,unified_registry.py,domain/file_tools.py,domain/code_search_tool.py}`, `src/monika/application/agent/harness/{fs_observation_policy.py,spill_store.py}`, `src/monika/application/agent/chat_tool_router.py`, `src/monika/core/paths.py`)**:
   - **`ToolOutcome` Schema & Compatibility**: Define `ToolOutcome(output: str, is_error: bool = False, concludes_turn: bool = False, deferred_contexts: list[str] = [], attachments: list[MediaAttachment] = [], truncated: bool = False)` and normalize plain string/dict tool returns via an adapter inside `TurnToolPipeline` so existing handlers (`file_tools.py`, `terminal_tools.py`, `code_execution_tool.py`) remain backward compatible during migration.
   - **`ObservedStateGate` (`fs_observation_policy.py`)**: **NO `WeakKeyDictionary`**. Store state in a bounded `dict[str, SessionObservedFiles]` (`MAX_TRACKED_SESSIONS = 256`, LRU eviction + explicit cleanup on `SessionSurface.close_session`), keyed by `(session_id, canonical_resolved_path)` tracking `ReadRecord(mtime_ns, size_bytes, truncated)`. Reads with `truncated=True` block `patch`/`apply_file_patch` until the target line range is read untruncated.
   - **Atomic CRLF/Unicode-Safe Patching + Registered `apply_file_patch`**: Fix `FuzzyMatcher` (`file_patch_engine.py:318-328,700`) to map normalized comparison lines back to exact original line offsets (zero CRLF slice drift), write via `tempfile(0o600)` + `fsync` + `os.replace` with bounded Windows `WinError 5 / 32` backoff (`[10ms, 25ms, 50ms, 100ms, 200ms]`, max 5 retries), implement + register `apply_file_patch` in `unified_registry.py`, and synchronize `DEVELOPER_TOOLSET` & `CODING_TOOL_NAMES` (`chat_tool_router.py:68-75`) to include `search_files`, `lsp_query`, `apply_file_patch`, `present_deliverables`.
   - **Single Redacted `SpillStore` & Dynamic Paths**: Add dynamic `get_data_dir()` to `core/paths.py` resolving `MONIKA_DATA_DIR` -> `MONIKA_HOME/data` -> `DATA_DIR` at call time (`AGENTS.md §5.6` test hermeticity). Consolidate all spill paths onto `application/agent/harness/spill_store.py` (`redact_sensitive_text` before inline slice AND `O_CREAT|O_EXCL` write; periodic background reaper; `SessionSurface` GC refcounting).
   - **Accelerated `code_search_tool.py` (`rg` + Pure-Python Fallback)**: Prefer local `ripgrep` (`rg`, `--no-ignore` disabled, binary-skip, 30s timeout, match caps) via `asyncio.create_subprocess_exec`, automatically falling back cleanly to hardened `asyncio.to_thread` chunked NUL-byte Python search when `rg` binary is absent on minimal CI hosts.
2. **LSP, Real OS PTY/`pyte`, `-I` PTC 2.0 & Hardened Worktrees (`[Modify] src/monika/infrastructure/lsp/lsp_service.py`, `src/monika/infrastructure/sandboxes/{local_backend.py,pty_bridge.py,worktree_manager.py}`, `src/monika/application/analysis/tools/kernel/{persistent_session_kernel.py,code_execution_rpc.py}`, `src/monika/application/analysis/tools/domain/{code_execution_tool.py,terminal_tools.py}`, `src/monika/core/security/env_sanitizer.py`, `src/monika/core/telemetry/reporting/{docx_report_generator.py,pptx_deck_generator.py,pdf_report_generator.py}`)**:
   - **`LspService`**: Add TS/JS support (`typescript-language-server` resolved strictly via local `.bin`/venv `shutil.which`, ZERO `npx` remote downloads), negotiate `capabilities.positionEncoding` (`utf-16` / `utf-8` / `utf-32`), cap `Content-Length <= 16 MiB`, send `didClose`, fail open/reject pending futures cleanly on server EOF with bounded restart backoff.
   - **Cross-Platform PTY (`local_backend.py` + `pty_bridge.py` + `pyte`)**: Replace fake RAM-buffered `_h_pc=None` PTY with Owner-approved Win32 `pywinpty` (with stdlib `ctypes` `CreatePseudoConsole` fallback, Job `ActiveProcessLimit >= 4`, NEVER `1`) and POSIX `pty.openpty()` (`os.setsid()`, `TIOCSCTTY`, symmetric master/slave FD closure), piping output into existing `pyte.Screen` off-thread (`asyncio.to_thread`) + unified `env_sanitizer.py` (allowlist stripping secrets while retaining `SYSTEMROOT`, `COMSPEC`, `TEMP`, isolated child `LOCALAPPDATA`).
   - **Unified `-I -B` PTC 2.0 (`persistent_session_kernel.py` + `code_execution_rpc.py`)**: Retire legacy `ptc_engine.py`, `ptc_handler.py`, and `persistent_kernel.py` after parity. Spawn `-I -B` Python inside a per-session temp workspace with Win32 `CREATE_SUSPENDED -> AssignProcessToJobObject -> ResumeThread` / POSIX `RLIMIT_AS` + `RLIMIT_CPU` + `SIGXCPU`, length-prefixed `4-byte BE + orjson` RPC over OS-native Windows Named Pipe / POSIX `AF_UNIX` with CSPRNG HMAC auth (`hmac.compare_digest`), strict `NaN`/`Infinity` rejection (`PTC_INVALID_NUMBER`), unified AST validator, and `PTC_ALLOWED_CAPABILITIES = {READ, PURE_COMPUTE}` server-side enforcement.
   - **Worktrees & Deliverables**: Wire `WorktreeManager` (`-c filter.*=`, private `GIT_INDEX_FILE` + SHA-1 non-git baseline) at `UnifiedAgentLoop` turn start (git stays 100% local pending manual Owner push per **Decision G1**), remove silent `.md`/`.html` downgrade in `core/telemetry/reporting/*` (raise typed `MissingDependencyError` when `[doc]` optional extras missing), and integrate headless LibreOffice `soffice --headless --convert-to pdf` + page image QA when `soffice` is present on OS `PATH`.
3. **DNS-Pinned Playwright Browser, Decision A3 Scraper Parity Gate, Multimodal, Local STT & CUA (`[Modify] src/monika/infrastructure/browser/playwright_controller.py`, `src/monika/application/analysis/tools/domain/{browser_session_tools.py,multimodal_tools.py,computer_use_tool.py}`, `src/monika/application/agent/chat/prompt_builder.py`, `src/monika/interfaces/dashboard/routes/`, `src/monika/interfaces/telegram/{voice_safety_gate.py,handlers/media_handlers.py}`, `[Create] src/monika/infrastructure/browser/ssrf_proxy.py`, `[Create] src/monika/interfaces/dashboard/routes/uploads.py`)**:
   - **SSRF-Enforcing Local HTTP/CONNECT Proxy (`ssrf_proxy.py [Create]` + `playwright_controller.py`)**: Because Playwright `page.route()` cannot pin raw TCP destination IPs against DNS rebinding, route all Chromium traffic through an authenticated `127.0.0.1` loopback CONNECT/HTTP proxy that resolves DNS asynchronously via `ssrf_guard`, blocks private/link-local/metadata IPs, and connects directly to the validated IP (preserving TLS SNI), while blocking WebRTC/service workers/non-HTTP(S) schemes. Add `_browser_lock` + clean async teardown in `PlaywrightBrowserController`.
   - **ARIA Interactive Refs (`e1, e2...`) + Decision A3 Scraper Parity Gate**: Wire `browser_session_tools.py` onto `PlaywrightBrowserController` producing compact ARIA snapshot element refs (`e1`, `e2`...). Execute automated **Playwright Scraper Parity Verification** across all active scrapers before retiring `BaseScraper`/`DrissionPage` + `session_browser.py`.
   - **Real Vision Attachments & Web Dashboard Uploads (`multimodal_tools.py`, `routes/uploads.py [Create]`)**: Stop dumping up to 349 KB `"image_data_uri"` text into JSON tool outputs; store validated uploads/renders in bounded per-session `spill_store.py` cache (max upload 10 MiB, allowlisted PNG/JPEG/WebP, full `Pillow` decode + `exif_transpose()` + EXIF/GPS/XMP strip, `media_type` detected accurately instead of hardcoded `image/jpeg` at `prompt_builder.py:289`), emit native image content blocks + `image/offload` events, and expose `POST /api/v1/uploads` (`multipart/form-data` -> `UploadRefResponse`).
   - **Hardened Desktop CUA (`computer_use_tool.py`)**: Bind `snapshot_id` to `(hwnd, rect, dpi)` with focus-free `PrintWindow`, `WindowFromPoint` occlusion verification, UIPI integrity check, and Decision A2 `uiautomation` + `comtypes` semantic element actions pinned with `; sys_platform == "win32"`.
   - **Question-Safe `VoiceSafetyGate` & Local `sherpa-onnx` STT (`interfaces/telegram/voice_safety_gate.py`)**: Distinguish analytical questions (*"should I buy XAUUSD?"*) from imperative execution commands; enforce pre-download file size/duration limits + `PromptInjectionScanner` on transcripts (`media_handlers.py`); wire Owner-approved local `sherpa-onnx` + Silero VAD offline STT under `voice.local_stt.enabled` with mandatory SHA-256 checksum pinning on downloaded model weights.

### 3.3 Phase 3: Deadlock-Free Subagents, TaskBoard DAG, Plan Mode, Cron & Skills

1. **Container-Scoped `SubagentCoordinator` (`[Modify] src/monika/application/analysis/subagent/isolated_harness.py`, `src/monika/application/analysis/tools/domain/delegate_tool.py`, `[Create] src/monika/application/agent/harness/subagent_coordinator.py`)**:
   - **Eliminate `TreeBudgetTracker` Deadlock**: Remove process-global `_semaphore` (`isolated_harness.py:39,50`) and replace blocking recursive permit acquisition (`:225-236`) with container-scoped non-blocking task accounting: active execution slots (`max_concurrent_llm_calls = 8`) are acquired only during active LLM/tool steps and **released while a parent awaits `wait_subagent()`** (`max_total_agents_per_tree = 24`, `depth <= 3`). Always `await` cancelled `_hb_task` (`:322`) inside `finally:`.
   - Support non-blocking `spawn` vs. KV-preserving `fork` (shared Zone A+B prefix cache), `steer`, deduplicated `wait`, and ancestor-checked `interrupt`, persisted in `subagent_runs` SQLite table (`Section 4`), delegating role-scoped toolsets (`toolset != []`).
   - **Compiler & YAML Validation (`src/monika/application/graph/team_compiler.py`, `src/monika/application/graph/presets/*.yaml`)**: Preserve configured desk roles instead of collapsing all nodes to `debate_bull`/`debate_bear`, and verify every YAML tool name against `UnifiedToolRegistry` at startup/`doctor --offline`.
   - **Locked Decision R1 — `src/monika/application/analysis/recursive_harness/*` Parity Rebuild**: Retain all 9 modules, 6 live callers (`builder.py:548`, `layered_memory.py`, `skill_crystallizer.py`, `graph_cycle_scheduler.py`, `playbook_curator.py`, `routes/intelligence.py`), and 7 test files; replace `prober.py`'s `pnl * 1.15` random-walk heuristic with deterministic `PointInTimeBacktestEngine` evaluation enforcing Research-to-Live Parity.
2. **Session-Scoped `SharedTaskBoard`, Plan Mode & Question Routing (`[Modify] src/monika/application/agent/harness/{shared_task_board.py,tool_guardrails.py}`, `src/monika/application/agent/team/team_messaging.py`, `src/monika/application/analysis/tools/handlers/interactive_question.py`, `src/monika/application/agent/chat/streaming.py`, `src/monika/application/analysis/tools/definitions/system.py`)**:
   - Partition `SharedTaskBoard` by `(session_id, team_id)` in SQLite (`Section 4`) with `expected_revision` CAS, Kahn cycle detection, dependency-existence validation, FSM state transitions, owner verification, and `Path.is_relative_to` write-scope advisories. Retire `manage_kanban_board` and duplicate todo stores onto single `TaskPlanProjection`.
   - Prune dead `goal_driver.py` and `action_reviewer.py` (migrate `tests/unit/application/agent/harness/test_tool_scheduler_and_guards.py` atomically).
   - Expose `enter_plan_mode`, `propose_plan`, `exit_plan_mode` activating `PlanModeGuard` (`tool_classification.PLAN_MODE_EXTRA_TOOLS` + `READ`/`PURE_COMPUTE` only) cleanly without empty `[SESSION PLAN]` spam (`streaming.py:576-589`). Unify `ask_question` (`interactive_question.py`, deleting `clarify_tool.py`) with `TimedQuestionWait` pausing timeouts while a UI/Telegram `claim` lease is active.
3. **`UnifiedCronEngine` (`[Modify] src/monika/application/scheduler/unified_cron_engine.py`) & Single `SkillsHub` (`[Modify] src/monika/application/skills/{skills_hub.py,skills_guard.py}`, `skills/`)**:
   - Retire JSON `CronRegistry` (`cron_tool.py`) and shim `universal_cron_scheduler.py`; add `tzid` (analytical IANA `zoneinfo` DST/RRULE calculation, replacing 525,600-min brute force), enforce `interval >= 60s`, disallow subagent cron creation (`is_subagent=True` rejected), store real `asyncio.Task` handles for `check_hung_jobs` cancellation, run headless cron turns under **`is_admin=False`**, and deliver `"session"` outputs into `HarnessState.steering_queue` via transactional `cron_deliveries`.
   - Consolidate onto single `SkillsHub` (`built-in < user < workspace`), extend `SkillsGuard` to mark `SYNTAX_ERROR` `HIGH` and block inline `!cmd` shell execution; migrate `skills/trading/playbooks/.backups/blobs/` -> `core.paths.get_data_dir() / "playbook_backups"`, repair broken tool refs (`get_fear_greed_sentiment`, `timesfm_engine.py`, `focus_mt5_window`, `view_file`) across `skills/`, and split `skills/general/intent-resolution/SKILL.md` (`933` lines) into focused sub-files (`<= 300` lines index).

### 3.4 Phase 4: Single DI `PluginEngine`, Resumable WS, Async OTel, Keyless CI Corpus & Final Cutover

1. **Single DI `PluginEngine` (`[Modify] src/monika/application/orchestrator/{builder.py,lifecycle.py}`, `src/monika/application/plugins/engine/engine.py`, `src/monika/interfaces/cli/commands/`, `src/monika/interfaces/dashboard/routes/plugins.py`)**:
   - Remove direct `PluginEngine(...)` construction in `builder.py:575` (`Orchestrator` pulls the single `ServiceContainer`-managed `PluginEngine`), wire exclusively onto `UnifiedToolRegistry` (deleting legacy `PluginLoader`/`PluginManager`), implement real `set_plugin_enabled` + LIFO `on_stop()`/`teardown()` on disable/uninstall and real `EventBus` dispatch in `emit_plugin_event`, and migrate `application/bootstrap.py:443`.
2. **Purge Gateway Graveyard & Checkpoint-Resumable WebSockets (`[Modify] src/monika/interfaces/dashboard/{api.py,routes/websocket.py,routes/system.py,routes/common.py}`, `src/monika/interfaces/gateway/{api_server.py,acp_server.py}`, `src/monika/core/telemetry/operator_feedback.py`, `frontend/src/`)**:
   - Remove fake `AVAILABLE_MODELS` & shadowed routes in `api_server.py`; delete unwired gateway stubs (`delivery_ledger.py`, `omnichannel_router.py`, `omnichannel_streamer.py`, updating `tests/gateway/test_omnichannel*.py` atomically).
   - Back `/ws/agent-chat` & `/ws/live-feed` with persistent monotonic `(epoch, seq)` events + `session_stream_index` byte checkpoints supporting bounded `?since_seq=` delta resume (NO cancel-on-disconnect for active agent turns); authenticate CLI/TUI via `POST /api/v1/ws/ticket`; update React `useWebSocket.ts` / `useAgentChatWs.ts` & Zustand store to apply incremental deltas instead of `fetchQuick`/`fetchAll` polling storms; wire `OperatorFeedbackManager` to `POST /api/v1/feedback`.
   - Bind IDE stdio `acp_server.py` (Decision A4) cleanly onto `UnifiedAgentLoop` + `SessionSurface`.
3. **Async OTLP/HTTP Telemetry & Keyless Multi-Turn CI Corpus (`[Modify] src/monika/core/telemetry/tracing/otlp_exporter.py`, `src/monika/application/evals/`, `.github/workflows/ci.yml`, `frontend/package.json`)**:
   - Wire Owner-approved `opentelemetry-exporter-otlp-proto-http` inside `BatchSpanProcessor` with bounded `4 MiB` pre-queue drop counter, secret redaction, and graceful `aiohttp` transport adapter when optional instrumentation is toggled off in stripped test envs; scrub fake `$10,000` seeds in `metrics_exporter`.
   - Build keyless multi-turn recorded-session + SSE/HTTP fault-injection corpus in `src/monika/application/evals/` (exercising `ExecutionService + RiskGate` crashes, Trading, Coding, Browser/CUA without global `ToolExecutor` monkeypatching). Promote `harness_audit --strict` into `.github/workflows/ci.yml`.
   - Add Owner-approved `vitest` devDependency + `"test"` script in `frontend/package.json` + dashboard WS readiness-marker checks in `ci.yml`, while noting Windows-only `pywinpty`/ConPTY/UIA/Win32-Job suites execute locally/manual Gate 5+11 (`.github/workflows/ci.yml` uses `ubuntu-latest` exclusively unless a Windows runner is approved).
   - **Final Legacy Cleanup Commit (Decision C1 — ONLY after all Phase 1–4 Gates + Gate A pass)**: Atomically hard-delete legacy `AgentHarness`, provider `run_chat_loop` duplicates, `GeneralHarnessService`, `PTCHandler`, `session_browser.py`, and shims listed in Section 6 alongside migrated unit tests; re-run `scripts/generate_ast_docs.py` + full Gates 1–12.

---

## 4. Pinned Storage, SQLite DDL, Concurrency & Configuration Contracts

1. **Unified Off-Loop SQLite WAL Helper (`[Create] src/monika/infrastructure/database/sqlite_wal.py`)**:
   - Every local operational DB resolves paths at call-time via `core.paths.get_data_dir()` (`MONIKA_DATA_DIR` overrides all DB/JSONL/spill dirs for hermetic tests), enforces `PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL; PRAGMA busy_timeout=5000; PRAGMA foreign_keys=ON;`, serializes writes via a per-DB async mutex, and executes all `sqlite3` calls inside `asyncio.to_thread(...)` (`AGENTS.md §5.4`). Never run `sqlite3.connect` on the event loop (`webhook_ingress.py:199` defect).

2. **Exact Local Sidecar SQLite DDLs (Idempotent Startup Migrations)**:
   ```sql
   -- 1. data/sessions/index.db (SessionSurface & WS ?since_seq= Checkpoints)
   CREATE TABLE IF NOT EXISTS session_stream_index (
       session_id TEXT NOT NULL,
       epoch INTEGER NOT NULL,
       seq INTEGER NOT NULL,
       turn_id TEXT NOT NULL,
       byte_offset INTEGER NOT NULL,
       created_at_utc TEXT NOT NULL,
       PRIMARY KEY (session_id, epoch, seq)
   );
   CREATE TABLE IF NOT EXISTS session_epochs (
       session_id TEXT PRIMARY KEY,
       current_epoch INTEGER NOT NULL DEFAULT 1,
       last_seq INTEGER NOT NULL DEFAULT 0,
       updated_at_utc TEXT NOT NULL
   );

   -- 2. data/subagents/runs.db (SubagentCoordinator Lifecycle & Budget)
   CREATE TABLE IF NOT EXISTS subagent_runs (
       run_id TEXT PRIMARY KEY,
       parent_run_id TEXT NULL,
       session_id TEXT NOT NULL,
       depth INTEGER NOT NULL CHECK(depth BETWEEN 1 AND 3),
       mode TEXT NOT NULL CHECK(mode IN ('spawn', 'fork')),
       role_id TEXT NOT NULL,
       status TEXT NOT NULL CHECK(status IN ('QUEUED','RUNNING','WAITING','COMPLETED','FAILED','INTERRUPTED')),
       worktree_path TEXT NULL,
       branch_name TEXT NULL,
       cost_usd_decimal TEXT NOT NULL DEFAULT '0',
       created_at_utc TEXT NOT NULL,
       finished_at_utc TEXT NULL
   );
   CREATE INDEX IF NOT EXISTS ix_subagent_runs_session ON subagent_runs(session_id, status);

   -- 3. data/tasks/shared_tasks.db (SharedTaskBoard Partitioning & CAS)
   CREATE TABLE IF NOT EXISTS shared_tasks (
       task_id TEXT PRIMARY KEY,
       session_id TEXT NOT NULL,
       team_id TEXT NOT NULL,
       revision INTEGER NOT NULL DEFAULT 1,
       status TEXT NOT NULL CHECK(status IN ('pending','in_progress','completed','blocked','failed')),
       owner_agent_id TEXT NULL,
       write_scope_paths_json TEXT NOT NULL DEFAULT '[]',
       lease_expires_at REAL NULL,
       updated_at_utc TEXT NOT NULL
   );
   CREATE TABLE IF NOT EXISTS shared_task_deps (
       task_id TEXT NOT NULL REFERENCES shared_tasks(task_id) ON DELETE CASCADE,
       depends_on_task_id TEXT NOT NULL REFERENCES shared_tasks(task_id) ON DELETE CASCADE,
       PRIMARY KEY (task_id, depends_on_task_id)
   );
   CREATE INDEX IF NOT EXISTS ix_shared_tasks_scope ON shared_tasks(session_id, team_id, status);

   -- 4. data/scheduler/universal_cron.db (UnifiedCronEngine + Delivery Outbox)
   -- Migration: ALTER TABLE cron_jobs ADD COLUMN tzid TEXT NOT NULL DEFAULT 'UTC';
   CREATE TABLE IF NOT EXISTS cron_deliveries (
       delivery_id TEXT PRIMARY KEY,
       schedule_id TEXT NOT NULL,
       session_id TEXT NOT NULL,
       state TEXT NOT NULL CHECK(state IN ('PENDING','DELIVERING','SENT','FAILED')),
       lease_until REAL NULL,
       attempts INTEGER NOT NULL DEFAULT 0,
       payload_json TEXT NOT NULL,
       created_at_utc TEXT NOT NULL
   );
   CREATE INDEX IF NOT EXISTS ix_cron_deliveries_state ON cron_deliveries(state, lease_until);

   -- 5. data/security/approvals.db (ApprovalHub Persistence + Replay Protection)
   CREATE TABLE IF NOT EXISTS approval_requests (
       token TEXT PRIMARY KEY,
       session_id TEXT NOT NULL,
       channel TEXT NOT NULL,
       level INTEGER NOT NULL,
       status TEXT NOT NULL CHECK(status IN ('PENDING','APPROVED','DENIED','EXPIRED')),
       payload_hash TEXT NOT NULL,
       hmac_tag TEXT NOT NULL,
       expires_at REAL NOT NULL,
       created_at_utc TEXT NOT NULL
   );
   CREATE TABLE IF NOT EXISTS webhook_nonces (
       nonce TEXT PRIMARY KEY,
       seen_at REAL NOT NULL
   );
   CREATE INDEX IF NOT EXISTS ix_webhook_nonces_seen ON webhook_nonces(seen_at);
   ```

3. **New Configuration Keys (`src/monika/core/config/schemas.py` + `config/settings.example.yaml`)**:
   - `harness.unified_loop_enabled: bool = False` (flips to `True` ONLY after Phase 1 **Gate A** passes).
   - `harness.ptc_v2`: `enabled: bool = False`, `timeout_seconds: float = 15.0`, `max_calls_per_turn: int = 25`, `max_memory_mb: int = 512`.
   - `harness.subagents`: `max_depth: int = 3`, `max_concurrent_llm_calls: int = 8`, `max_tree_agents: int = 24`, `allow_cron_creation: bool = False`.
   - `harness.uploads`: `max_bytes: int = 10485760`, `allowed_mime: list[str] = ["image/png", "image/jpeg", "image/webp"]`, `session_cache_mb: int = 64`.
   - `data_sources.web_reader`: `allow_wayback_fallback: bool = False`, `max_body_bytes: int = 2097152`, `max_chars: int = 16000`, `max_dom_depth: int = 512`.
   - `lsp`: `enabled: bool = True`, `max_message_bytes: int = 16777216`, `server_paths: dict[str, str] = {}` (explicit local binary paths, never remote auto-install).
   - `telemetry.otlp`: `enabled: bool = False`, `endpoint: str = ""`, `pre_queue_max_bytes: int = 4194304`, `flush_interval_ms: int = 5000`.
   - `voice.local_stt`: `enabled: bool = False`, `model_id: str = ""`, `model_sha256: str = ""` (must match pinned SHA-256 checksum before load/download).

---

## 5. Quantified Phase Gates & `AGENTS.md §3.2` Verification Mapping

No phase transitions to complete until ALL applicable `AGENTS.md §3.2` gates (`1–12`) plus phase-specific Gate 11 thresholds pass against recorded baseline:

1. **Track A Exit Gate**:
   - `ruff check .` (0 new issues), `lint-imports.exe` (Contracts 1–4 pass), `npx pyright` (0 new errors), targeted security & concurrency tests (`tests/security/`, `tests/risk/`, `tests/execution/`) + `scratch/verify_track_a_hotfixes.py` (Gate 11): verifies `EffectGate` non-blocking I/O abort cancellation, raw-body webhook HMAC reject & pre-`202` SQLite nonce durability, `session_browser.py` `file://` rejection, `CanonicalUsage` Anthropic cache-write pricing parity within `Decimal("1e-6")`, and CUA UIPI denial.
2. **Gate A & Phase 1 Exit Gate (Mandatory Before `unified_loop_enabled: true`)**:
   - **Definition of Gate A**:
     1. Across a deterministic 3-symbol Stage-2 replay (`EURUSD`, `XAUUSD`, `BTCUSD`), serialized system-prompt Zone A+B bytes have `100.0%` SHA-256 identity and tail `<system-reminder>` deltas contain all volatile fields cleanly; offline KV-prefix replay benchmark achieves `>= 85%` prefix cache reuse across multi-turn coding and trading trajectories.
     2. Crash-recovery simulation (`scratch/verify_phase1_spine_parity.py`) injects `SIGKILL`/exception at pre-dispatch, mid-tool (`READ`), and mid-`BROKER_WRITE` points: confirms `TOOL_NOT_STARTED`, `TOOL_OUTCOME_UNKNOWN`, and `BROKER_RECONCILIATION_REQUIRED` emit deterministically and block follow-on orders until `order_reconciler.reconcile_once()` resolves.
     3. All `TurnStopAuditor` gates (`TradeStopGate`, `PhysicalDeliverableGate`, `VerificationEvidenceLedger`) block ungrounded claims cleanly inside `UnifiedAgentLoop` with parity across all 62 `RoleCapabilityProfile` definitions.
     4. Full Gate 6 (`pytest tests -q -m "not live and not network"`) + Gate 7 (`generate_ast_docs.py --check`) + Gate 8 (`doctor --offline` `SYSTEM HEALTHY`).
3. **Phase 2 Exit Gate**:
   - Property-based Hypothesis CRLF/LF/Unicode patch suite (`>= 200` generated seeds/file variants, `0` byte-offset corruption, atomic rollback verified, `tests/unit/application/analysis/test_file_patch_fuzz.py [Create]`), Windows `os.replace` retry simulation, Win32 Job / POSIX PTY zero-orphan-PID leak test (`0` lingering children after timeout across 10 forced kills), `-I` PTC named-pipe capability denial test, **Decision A3 Playwright Scraper Parity Verification Suite** across all listed scrapers, `LspService` UTF-16 & EOF test, and `scratch/verify_phase2_coding_browser_cua.py` (Gate 11).
4. **Phase 3 Exit Gate**:
   - `SubagentCoordinator` depth=3 (`24` tree tasks across `8` concurrent LLM slots) zero-deadlock stress run (`<= 15s` simulated completion vs prior 600s hang), `SharedTaskBoard` CAS conflict & cycle-rejection suite, `UnifiedCronEngine` DST transition + `is_admin=False` enforcement test, `doctor --offline` validating 100% of `src/monika/application/graph/presets/*.yaml` tool names against `UnifiedToolRegistry` (`exit code != 0` on stale names), plus Gate 6 & Gate 7.
5. **Phase 4 Final Cutover Gate**:
   - Contract 5 (`.importlinter` `infrastructure -> application` + `domain -> sqlalchemy`) green (`lint-imports.exe`), `?since_seq=` WS reconnect replay drop-zero test, keyless multi-turn snapshot + 24-mode HTTP/SSE fault corpus green (`harness_audit --strict`), `frontend` `npm run build` + `npm test` (`vitest`, Gate 9), Gate 10 Postgres Alembic check, Gate 7 (`generate_ast_docs.py --check`), Gate 8 (`doctor --offline`), and full Gate 6 suite green AFTER final deletion commit (`Decision C1`).

---

## 6. Verified Delete & Consolidation Manifest

Every module below was verified via `git ls-files` and `git grep`. **Rule**: test files asserting deleted symbols MUST be migrated to canonical replacements atomically in the exact commit that deletes the module (`AGENTS.md §5.2`).

1. **Verified Pure Re-Export / Alias Shims (Migrate callers & delete in parallel commit)**:
   - `src/monika/application/analysis/prompt_sections.py` (migrate `builder.py:549`, `fallback_wrapper.py:557` -> `prompt/prompt_section_registry.py`)
   - `src/monika/infrastructure/api/*` (all 9 files mirroring `infrastructure/llm/rate_limiting/*`: `__init__.py`, `claude_rate_limiter.py`, `credential_pool.py`, `credit_balance_tracker.py`, `gemini_rate_limiter.py`, `groq_rate_limiter.py`, `http_retry.py`, `openrouter_rate_limiter.py`, `streaming.py`)
   - `src/monika/infrastructure/llm/{credential_pool.py,prompt_assembler.py,context_compressor.py,prompt_tiering.py,prompt_tiers.py}` + `src/monika/infrastructure/credentials/credential_pool.py` (consolidate credential pool onto one module, update `tests/analysis/providers/test_credential_pool_routing.py`, `tests/provider/test_credential_pool.py`, `tests/utils/test_prompt_*.py`)
   - `src/monika/application/agent/harness/error_classifier.py` (shim over `agent/error_classifier.py`; consolidate both onto `infrastructure/credentials/error_taxonomy.py` + update `tests/analysis/test_error_classifier.py`, `tests/analysis/recursive_harness/test_error_classifier.py`)
   - `src/monika/application/analysis/tools/tool_executor.py` -> collapse into `executor.py` (`tests/analysis/test_tool_executor*.py`)
   - `src/monika/application/analysis/tools/domain/deliverables_tool.py` -> collapse into `turn_deliverables.py`
2. **Duplicate / Unwired / Superseded Implementations (Retire incrementally across Phases 2–4)**:
   - **MCP Duplicates**: `src/monika/infrastructure/mcp/{mcp_serve.py,event_bridge.py,oauth_handler.py}` (**KEEP & harden `infrastructure/mcp/dispatcher.py` `MonikaMcpDispatcher`**; migrate `tests/analysis/tools/test_ptc_and_sandboxes.py:33,229` off `McpServerDispatcher`).
   - **Spill Stores**: Retire `application/analysis/tools/{tool_result_storage.py,tool_spill.py}`, `application/analysis/tools/kernel/output_spiller.py`, `infrastructure/llm/spill_subsystem.py` (verify DB backup path first), and `infrastructure/storage/spill_store.py` -> consolidate solely onto `application/agent/harness/spill_store.py` (migrate `tests/analysis/tools/{test_unified_registry.py,test_tool_catalog_and_spill.py}`).
   - **Tool Registries & Legacy Runners**: Retire `application/analysis/tools/{registry.py,tool_registry.py,tool_catalog.py,tool_search_engine.py,tool_selector.py,ptc_engine.py}`, `application/analysis/tools/core/*`, `application/analysis/tools/kernel/persistent_kernel.py`, `application/analysis/tools/handlers/ptc_handler.py` (post Phase 2 parity) -> consolidate onto `unified_registry.py` + `persistent_session_kernel.py` (update `tests/test_consolidation_audit.py:90-100`, `tests/analysis/test_tool_registry.py`, `tests/analysis/tools/test_*` atomically!).
   - **Compressors, Stop Gates, Plan/Goal/Cron/Skills/Plugins Duplicates**: Retire `application/agent/{error_classifier.py,turn_stop_gates.py,three_part_context_compressor.py,trajectory_compressor.py}`, `infrastructure/llm/{memory_compressor.py,prompt_compressor.py,context_tracker.py}`, `core/streaming/streaming_lease.py`, `core/primitives/worktree.py`, `application/agent/harness/{goal_driver.py,action_reviewer.py}` (update `test_tool_scheduler_and_guards.py`), `application/analysis/tools/domain/{clarify_tool.py,cron_tool.py}`, `application/analysis/tools/handlers/skills_tools.py`, `application/scheduler/universal_cron_scheduler.py` (`test_universal_cron.py`), `application/skills/unified_runtime.py` (`test_unified_skills.py`), `application/plugins/{loader.py,manager/*}`, `application/analysis/subagent/{subagent_blackboard.py,subagent_spawner.py}` (`test_subagent_spawner.py`, `test_subagent_blackboard.py`).
   - **Final Cutover Deletions (Phase 4 ONLY after Gate A & Parity)**: `interfaces/gateway/{delivery_ledger.py,omnichannel_router.py,omnichannel_streamer.py}` (`tests/gateway/test_omnichannel*.py`), `infrastructure/browser/session_browser.py` (`test_session_browser.py`), `application/services/general_harness_service.py` (`test_general_harness_integration.py`, `test_architecture_parity.py`), `application/agent/harness/agent_harness.py`, and provider `run_chat_loop` forks.
3. **Resolved Disposition on `src/monika/application/analysis/recursive_harness/*` (`9` files — Decision R1 Locked)**:
   - Retain all 9 modules + 6 active callers (`builder.py`, `layered_memory.py`, `skill_crystallizer.py`, `graph_cycle_scheduler.py`, `playbook_curator.py`, `routes/intelligence.py`) + 7 test files; rebuild `prober.py` onto deterministic `PointInTimeBacktestEngine` (eliminating `pnl * 1.15` synthetic heuristics).

---

## 7. Owner-Approved Package & Runtime Extensions (`AGENTS.md §5.8`)

At the **2026-11-13 EGM Owner Gate**, the Owner explicitly approved unlocking both core Decision A2 dependencies AND all listed runtime extensions for Phases 2–4. **Mandatory `AGENTS.md §5.8` safety gates before `pip install` during implementation**:
1. Verify every PyPI package name against typosquatting and confirm Python `>=3.14` wheel compatibility (`venv\Scripts\python.exe -m pip index versions <pkg>`).
2. Pin identical versions & PEP 508 platform markers in **both** `pyproject.toml` and `requirements.txt` so `ubuntu-latest` CI never installs Windows COM/ConPTY wheels.
3. Preserve deterministic fallbacks when optional OS binaries (`rg`, `soffice`) or offline STT models are absent on minimal CI hosts, and pin SHA-256 digests on all downloaded STT weights.

| Extension (`Owner Approved 2026-11-13`) | Package / Binary Requirement & Marker | Phase | Runtime Fallback / Safety Invariant |
|---|---|---|---|
| **Local UIA CUA (Decision A2)** | `Pillow>=10.3.0` -> core `[dependencies]`; `uiautomation`, `comtypes` (`; sys_platform == "win32"`) in `pyproject.toml` + `requirements.txt` | Phase 2 | Win32 `ctypes` `SendInput`/`PrintWindow` fallback on non-UIA windows; UIPI integrity check required. |
| **Frontend Component Test Harness** | `vitest` (`frontend/package.json` `devDependencies` + `"test"` script) | Phase 4 | Unit-tests React Zustand delta sync + WS `?since_seq=` reconnect alongside Playwright smoke. |
| **Standard OTLP SDK Exporter** | `opentelemetry-exporter-otlp-proto-http` in `pyproject.toml` + `requirements.txt` | Phase 4 | Bounded `4 MiB` `BatchSpanProcessor` queue + secret redaction; disabled unless `telemetry.otlp.enabled=true`. |
| **High-Speed Code Search (`ripgrep`)** | System/bundled `rg` binary probed via `shutil.which("rg")` | Phase 2 | Clean automatic fallback to hardened `asyncio.to_thread` pure-Python search when `rg` missing on host. |
| **Native Windows ConPTY (`pywinpty`)** | `pywinpty` (`; sys_platform == "win32"`) in `pyproject.toml` + `requirements.txt` | Phase 2 | Cross-platform wrapper falling back to POSIX `pty.openpty()` on Linux and `ctypes` `CreatePseudoConsole` if Win32 wheel unavailable on Python 3.14. |
| **Local Offline STT (`sherpa-onnx` + Silero VAD)** | `sherpa-onnx` in `pyproject.toml` + `requirements.txt` + SHA-256 pinned Silero VAD/model files | Phase 2 | Bounded audio pre-check + `PromptInjectionScanner`; refuses unverified/missing-SHA256 weight downloads fail-closed. |
| **Headless Document Visual QA (`LibreOffice`)** | OS `soffice` (`--headless --convert-to pdf`) probed via `shutil.which("soffice")` | Phase 2 | Reports explicit skipped/unavailable status cleanly in minimal Linux CI; never silently downgrades `.docx`/`.pptx` to `.md`. |
