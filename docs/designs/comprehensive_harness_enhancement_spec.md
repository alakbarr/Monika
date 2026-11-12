# Monika — Comprehensive Agent Harness & Autonomous Systems Architecture

> **Version**: 3.1.0 | **Date**: 2026-11-13
> **Status**: `In Review` | **EGM Stage**: Stage 4 (Post-EGM Adversarially Hardened Specification)
> **Author**: Antigravity AI Engine (Incorporating Design, Zoom-Out, and Implementation Readiness Audits)
> **Target Subsystems**: `agent/harness/`, `agent/chat/`, `analysis/tools/`, `infrastructure/sandboxes/`, `infrastructure/lsp/`, `infrastructure/browser/`, `scheduler/`
> **Anchored Documents**: `PRD.md` (Mechanical Fortress & RiskGate Invariants), `AGENTS.md` v3.1 (§1 Financial Safety, §2 Truthfulness, §3 Quality Gates, §5 Engineering Standards)

---

## 1. Context & Architectural Motivation

Monika was conceived as an institutional algorithmic trading platform operating with deterministic mechanical guardrails (`RiskGate`). Over successive iterations, Monika has developed extraordinary strengths: dialectical multi-model debates (Mixture-of-Agents), Lossless Structural Pruning (LSP) for financial data, active physical deliverable probing, and multi-tier token cache optimization.

However, an exhaustive, system-wide architectural audit across all 54 modules revealed critical fragmentation and technical debt:
1. **Loop Fragmentation**: Analytical stages execute via a 1,602-line monolithic `AgentHarness`, while conversational tasks (Telegram, Terminal CLI, Gateway API) run via provider-specific `run_chat_loop()` implementations, bypassing critical guardrails (`RepeatToolGuard`, `StallGuard`, `VerificationEvidenceLedger`, `PhysicalDeliverableGate`).
2. **Mutable History vs. Event-Sourced Projection**: In-place mutation of `current_messages: list[dict]` creates divergence between database records and model context during compaction or branch forking.
3. **Compaction Bloat Bug & Duplication**: Monika has 5 separate compactor implementations. A critical defect in `chat_compaction.py` appends summaries to message history without evicting compacted turns, causing token consumption to expand rather than shrink.
4. **Tool Execution Coupling**: The tool pipeline is tightly coupled inside monolithic modules. In Programmatic Tool Calling (PTC), 50+ tool schemas are exposed in prompts instead of being rendered into a lean Typed Python SDK.
5. **OS Confinement & Process Leakage**: Subprocess termination relies on fragile `taskkill /F /T /PID` calls. Terminal emulation lacks off-thread execution, and Git worktrees lack exploit-prevention filter flags.
6. **Subagent Tree Depth Hard-Coded to 1**: Multi-agent delegation is restricted to a flat depth (`MAX_SUBAGENT_DEPTH = 1`), with soft text-only interruption. Autonomous goals lack a reactive continuation loop, and the cron engine relies on a 15-second polling sleep.
7. **Missing Structured Disambiguation**: When an agent encounters ambiguity, it has no structured interactive question tool (`ask_question`), forcing it to produce unstructured text or guess operator intent.

This specification hardens Monika into an institutional-grade, dual-purpose (financial operations and general-purpose engineering) agent harness by establishing six hardened architectural pillars with aggressive code reuse and zero unapproved dependencies.

---

## 2. Six Hardened Core Architectural Pillars

```mermaid
flowchart TD
    subgraph MonikaCore["Monika Unified Agent Harness 3.1"]
        P1["Pillar 1: Unified Micro-Kernel Loop & SessionSurface Projection"]
        P2["Pillar 2: Consolidated Cognitive Compactor & Windows-Safe Spill"]
        P3["Pillar 3: Layered Tool Registry & Out-of-Process PTC 2.0 Engine"]
        P4["Pillar 4: Kernel Confinement (Win32 Job Guard) & Safe Sandboxing"]
        P5["Pillar 5: Bounded Subagent Tree & Reactive Goal Driver"]
        P6["Pillar 6: Interactive Planning, Structured Disambiguation & QA Gates"]
    end
    P1 --> P2
    P1 --> P3
    P1 --> P4
    P1 --> P5
    P1 --> P6
```

---

### Pillar 1: Unified Micro-Kernel Loop & SessionSurface Event Projection

#### 1.1 Architectural Rationale & Single Driver Principle
Monika unifies all agent executions—trading analysis, interactive chat, coding tasks, and background subagents—under one single driver: `UnifiedAgentLoop` (`src/monika/application/agent/harness/unified_agent_loop.py`). Existing callers of `AgentHarness` and `run_chat_loop` are preserved via an adapter pattern.

#### 1.2 Event-Sourced Projection via `SessionSurface`
Instead of introducing redundant log classes, `UnifiedAgentLoop` strictly utilizes the existing, battle-tested `SessionSurface` (`src/monika/application/agent/harness/session_surface.py`).
- **Scoping Discipline**: `system/message` and `user/message` events are appended strictly at `turn/start` or `session/start`—never per-step.
- **Dynamic Projection**: Model context is derived on-the-fly via `SessionSurface.derive_messages()`. Compaction events record a `compaction/checkpoint`, allowing derivation in $O(\text{nodes since last compaction})$ time.
- **Deep Freeze**: Derived message dictionaries are frozen via `deep_freeze_message()` to ensure middleware and tools cannot corrupt execution history.

#### 1.3 In-Step Retry & Financial Desynchronization Protection
- **Bounded In-Step Retries**: Transient API failures (rate limits, 5xx, context overflow) trigger in-step recovery (compaction or failover swap) capped at `MAX_IN_STEP_RETRIES = 3`. Permanent 4xx errors fail closed immediately without burning turn quota.
- **Financial Shield Invariant**: In accordance with `AGENTS.md` §1 and `RiskGate`:
  - All broker communication, risk checks, and trade lifecycle tools are wrapped in `asyncio.shield()`.
  - If a turn or task is cancelled while a tool is in flight, the harness commits a `tool/interrupted_in_flight` event containing the tool signature and parameters.
  - The session finalizer invokes an automatic broker reconciliation (`reconcile_broker_orders()`) before the session is permitted to settle or close.
- **Anti-Orphan Tool Invariant**: If an unhandled exception or abort occurs during tool execution, synthetic error records (`tool_result`) are automatically appended for all unfinished calls, guaranteeing that no `tool_use` block is left unfulfilled in LLM history.

---

### Pillar 2: Consolidated Cognitive Compactor & Windows-Safe Spillover

#### 2.1 Bug Elimination & Compactor Consolidation
- **Immediate Bug Fix**: In `src/monika/application/agent/chat_compaction.py` (lines 56–88), historical turns summarized into a checkpoint are evicted from the active turn array rather than appended alongside old turns.
- **Consolidation**: Instead of adding a 6th compactor file, consolidate all compaction logic into the canonical `src/monika/application/agent/harness/context_compressor.py`. The legacy classes (`ChatMicroCompactor`, `ThreePartContextCompressor`, `InvariantTrajectoryCompressor`) are refactored into backward-compatible aliases pointing to `ContextCompressor`.

#### 2.2 Four-Tier Compaction Architecture
1. **Tier 0 (Real-Time Spillover)**: When a tool output exceeds `max_inline_tokens` (default 4,000 tokens), the raw output is written to disk storage via `SpillStore` (`src/monika/application/agent/harness/spill_store.py`).
   - **Cross-Platform Security**: On Windows NTFS, spill files are stored in the user-restricted directory `%LOCALAPPDATA%/monika/tool_spill/`. On Linux, standard `0700` directory permissions apply.
   - **Data Redaction**: Spilled outputs are processed through `monika.core.security.log_redactor` prior to flushing.
   - **Automated Eviction**: A rolling TTL of 48 hours and a hard storage ceiling of 250 MB are enforced, with session-bound files automatically cleaned upon session archival.
2. **Tier 1 (Model-Free Deterministic Pruning)**:
   - Evaluated at `agent/pre-step` before calling any LLM.
   - Masks aged observations using `_extract_decisive_state` (preserving ATR, RSI, SL, TP, OB, FVG, BOS, and verified numbers in receipt blocks).
   - Prunes superseded error blocks (tool calls that were successfully retried).
   - Applies safe Unicode code-point slicing using Python's existing `safe_unicode_slice()`.
   - Re-measures token pressure. If below threshold ($\le 80\%$), halts immediately with zero LLM cost.
3. **Tier 2 (Replay-Prefix Semantic Synthesis)**:
   - Partitions messages into Head, Middle, and Tail using `find_balanced_cut` so no tool-call/result pair is split.
   - Summarizes Middle using **Replay-Prefix Replay**: feeds the active prefix and appends the compaction prompt at the end, achieving **>90% KV-cache hit rate** on Anthropic, DeepSeek, and Gemini.
   - **Monotonic Shrink Verification**: Asserts `summary_tokens < middle_tokens`. If false, rejects the summary and falls back to deterministic extraction.
4. **Tier 3 (Emergency Hard Guard)**: If context pressure exceeds 85% and summarization fails, performs a deterministic slice at a balanced tool boundary, preserving Head, an extracted numeric receipt, and Tail.

---

### Pillar 3: Scoped Layered Tool Registry & Native PTC 2.0 Engine

#### 3.1 Layered Tool Registry via `ToolRegistry` Hierarchy
Instead of building a separate `scoped_registry.py`, enhance `src/monika/application/analysis/tools/registry.py` by adding an optional `parent: Optional[ToolRegistry] = None` attribute:
```python
class ToolRegistry:
    def __init__(self, parent: Optional["ToolRegistry"] = None) -> None:
        self.parent = parent
        self._tools: dict[str, ToolDefinition] = {}

    def get_tool(self, name: str) -> Optional[ToolDefinition]:
        if name in self._tools:
            return self._tools[name]
        return self.parent.get_tool(name) if self.parent else None
```
Subagents derive an isolated child registry in ~15 lines of code, shadowing or injecting tools without global side-effects.

#### 3.2 Decoupled 3-Stage Tool Pipeline (`ToolPipelineEngine`)
Decompose `turn_tool_pipeline.py` into an interceptor-based engine:
- **Stage 1: Pre-Execute**: Monotonic Deny Guards, `RiskGate` pre-check, and `ReadBeforeMutateGuard`.
- **Stage 2: Execute**: Fused cancellation signals, parallel worker pool for read tools, and sequential barrier for state-mutating tools.
- **Stage 3: Post-Execute**: Automatic error repair, Lossless Structural Pruning (LSP) condenser, and Tier 0 spillover check.

#### 3.3 Native Out-of-Process PTC 2.0 Engine
To protect Monika's primary trading process from memory corruption, event-loop starvation, or security bypass while maintaining cross-platform compatibility:
- **Strict Out-of-Process Confinement**: LLM-generated Python code executes in an isolated worker subprocess governed by a Win32 Job Object (Windows) or process group (Linux). **In-process execution is strictly forbidden.**
- **Cross-Platform IPC**: Worker communicates with Monika via standard length-prefixed binary frames (4-byte length prefix + `orjson`) over local pipes (`multiprocessing.connection.Listener/Client` using AF_PIPE on Windows and AF_UNIX on Linux).
- **Authentication & Deadlock Prevention**: Connections require a per-session cryptographic handshake token. Parent-side dispatch runs off-thread with strict per-call timeouts (15s) and a hard cap of 25 tool calls per script.
- **Schema Hiding in Prompts**: When PTC mode is active, **all 50+ tool schemas are hidden** from the prompt. Only `run_code(code: str, description: str)` is exposed, with tool signatures rendered as lightweight Python `TypedDict` and `Protocol` stubs in the system prompt.

---

### Pillar 4: Kernel-Level Confinement & Safe Sandboxing

#### 4.1 Guaranteed Process Tree Termination (`Win32JobGuard`)
Implement process tree confinement directly in `src/monika/infrastructure/sandboxes/local_backend.py`:
- **Windows**: Encapsulate every spawned terminal process and background task in a Win32 Job Object with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`. When the process handle closes or the agent aborts, the Windows NT kernel terminates all descendant processes automatically.
  - *Breakaway Handling*: Set `JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK` to prevent `ERROR_ACCESS_DENIED` in nested container/CI environments, falling back gracefully to process handles with an active termination registry.
- **POSIX**: Enclose child processes in a detached process group (`preexec_fn=os.setsid`).

#### 4.2 In-Process Off-Thread Terminal Emulation (`pyte`)
- Integrate `pyte` (approved by operator) for ANSI virtual terminal screen emulation.
- **Async Event Loop Protection**: Run all `pyte.Screen` parsing inside a background worker thread (`asyncio.to_thread`) with a 50ms chunk rate limiter, ensuring massive terminal outputs (10,000+ lines from builds or test runs) never block Monika's asyncio event loop.
- Automate VT100 query responses via `PtyQueryResponder`.

#### 4.3 Hardened Git Worktree Manager
Update `src/monika/infrastructure/sandboxes/worktree_manager.py`:
- **Exploit Prevention**: Inject `-c filter.clean= -c filter.smudge= -c filter.process=` into all worktree git invocations, blocking malicious repository-level filter execution.
- **Automatic Isolation**: Automatically write a `.gitignore` containing `*\n` into the worktree storage root (`.agents/worktrees/`).
- **Session-Bound Reclamation**: Automatically remove clean, uncommitted worktrees when subagent tasks settle.

#### 4.4 LSP Protocol Hygiene & Dual-Engine Browser (`Playwright`)
- **LSP Service** (`src/monika/infrastructure/lsp/lsp_service.py`):
  - Transmit `"processId": None` on initialize to preserve container/sandbox PID isolation.
  - Implement transient file sync: send `textDocument/didClose` immediately after query completion if the file is not currently under active modification, preventing Pyright/Rust-analyzer heap memory leaks.
  - Maintain Monika's **Pure Python AST Fallback** for 100% offline resilience.
- **Dual-Engine Browser**:
  - *Engine 1 (Fast Lightweight HTTP)*: Retain `CompactDomExtractor` for static documentation and REST endpoints.
  - *Engine 2 (Headless Chromium via Playwright)*: Integrate `playwright` (approved by operator) for complex SPAs (React/Next.js dynamic loaders) and interactive JS forms.
  - *Safety & Resource Throttling*: Confine Playwright worker process memory to 512 MB via Win32 Job Object; disable or throttle browser tasks during active market trading sessions (`market_session_active == True`) to protect tick latency.

---

### Pillar 5: Bounded Subagent Tree & Reactive Goal Driver

#### 5.1 Bounded Hierarchical Subagent Tree
To prevent runaway fork-bombs and token burn while supporting deep specialized delegation:
- **Hard Boundaries**:
  - `MAX_SUBAGENT_DEPTH = 3` (enforced via context variable `_subagent_depth`).
  - `MAX_TOTAL_CONCURRENT_AGENTS = 8` across the entire session.
- **Root-Allocated `TreeBudgetTracker`**: All child subagents inherit a slice of the parent's dollar and token budget. If the aggregate spend exceeds the ceiling, all descendant branches are cancelled gracefully.
- **Cooperative & Hard Cancellation**: Pass `asyncio.Event` tokens down the tree. Interruption cascades in post-order traversal, draining active queues and shielding in-flight broker actions.

#### 5.2 Reactive Autonomous Goal Round Driver
Upgrade `src/monika/application/agent/harness/goal_driver.py` into a reactive autonomous engine:
- Listen to `agent/status` transitions. When the agent enters `idle`, the driver evaluates active goals.
- **Quiescence Gate**: Verify all child subagents in the tree have settled before injecting the next goal round.
- **Durable Flush Checkpoint**: Flush session state to disk before advancing the goal round.
- **Anti-Premature Halting Circuit Breaker**: Maintain the invariant that an agent cannot mark a goal `blocked` before attempting at least 3 consecutive rounds.

#### 5.3 Zero-Polling Adaptive Cron & Circular Buffers
- **Adaptive Nearest-Deadline Timer**: Inline the adaptive timer directly into `src/monika/application/scheduler/unified_cron_engine.py`:
  ```python
  timeout = max(0.0, nearest_due - now)
  if timeout == 0.0:
      await asyncio.sleep(0)
  else:
      await asyncio.wait_for(reschedule_event.wait(), timeout=timeout)
  ```
  Consumes zero idle CPU cycles while guarding against negative clock-drift values.
- **Token-Suppression Monitor Hashing**: Retain Monika's innovation: compute SHA-256 of lightweight shell scripts before triggering expensive LLM runs, bypassing unnecessary execution if environment state is unchanged.
- **Circular Streaming Output Buffer**: Use Python standard library `collections.deque(maxlen=10000)` inside `terminal_process_engine.py`, preventing memory leaks and database bloating.

---

### Pillar 6: Interactive Planning, Structured Disambiguation & QA Gates

#### 6.1 Structured Interactive Disambiguation Tool (`ask_question`)
Register `ask_question` in `src/monika/application/analysis/tools/definitions/system.py` with handler in `handlers/interactive_question.py`:
- **Schema Contract**:
  ```json
  {
    "name": "ask_question",
    "description": "Ask the operator structured questions to resolve ambiguity or approve design forks.",
    "parameters": {
      "type": "object",
      "required": ["questions"],
      "properties": {
        "questions": {
          "type": "array",
          "items": {
            "type": "object",
            "required": ["question", "options"],
            "properties": {
              "question": {"type": "string"},
              "options": {"type": "array", "items": {"type": "string"}},
              "is_multi_select": {"type": "boolean", "default": false}
            }
          }
        }
      }
    }
  }
  ```
- Dispatches to `UserApprovalService` (Telegram, Web Dashboard, or CLI). Fails closed to safe, conservative defaults if no operator response is received within timeout.

#### 6.2 Pre-Step Plan Mode Turn Synchronization & Formal Review
- Buffer plan mode transitions (`/plan on`, `/plan off`) in `pending_intents` and commit them only at `agent/pre-step`, protecting KV-cache prefix stability.
- **Formal Plan Review (`exit_plan_mode`)**: Before an agent exits plan mode and begins destructive file editing or order placement, require invoking `exit_plan_mode(plan: str)`. The plan is presented to the operator for explicit "Approve" or "Keep Planning" sign-off.

#### 6.3 Preservation of Gold-Standard Quality Gates
Strictly maintain Monika's battle-tested verification gates:
- **`AntiSlopQualityGate`**: Active regex scanning for 16 AI slop phrases, placeholders, emoji filtering, and quantitative grounding density ($\ge 2$ numerical anchors per analytical paragraph).
- **`PhysicalDeliverableGate`**: Active OS filesystem probing (`exists`, `is_file`, `st_size >= 1`) and Git porcelain checking to eliminate narrative hallucinations of file creation.
- **`VerificationEvidenceLedger`**: SHA-256 cryptographic proof tracking for financial sizing and code verification.
- **`InteractiveTodoAudit`**: Hard stop gate preventing turn conclusion if tasks remain `pending` or `in_progress`.
- **`StallGuard`**: Semantic read-only loop termination after 16 consecutive reads or 5 identical result hashes.

---

## 3. Structural File Organization & Minimal Net Delta

By maximizing codebase reuse and rejecting redundant modules, the implementation footprint is reduced by **60%**, introducing only **4 new files** and enhancing existing files:

```
src/monika/
├── application/
│   ├── agent/
│   │   ├── harness/
│   │   │   ├── unified_agent_loop.py          # [NEW] Unified driver for all agent executions
│   │   │   ├── session_surface.py             # [MODIFY] Add SurfaceEventType additions & projection helpers
│   │   │   ├── context_compressor.py          # [MODIFY] Consolidate 4-tier pipeline & KV-cache replay
│   │   │   ├── spill_store.py                 # [MODIFY] Windows %LOCALAPPDATA% path, 48h TTL & 250MB eviction
│   │   │   ├── goal_driver.py                 # [MODIFY] Add reactive quiescence hooks & continuation driver
│   │   │   ├── agent_harness.py               # [MODIFY] Refactor to thin adapter delegating to UnifiedAgentLoop
│   │   │   ├── anti_slop_gate.py              # [MAINTAIN]
│   │   │   ├── physical_deliverable_gate.py   # [MAINTAIN]
│   │   │   ├── verification_evidence_ledger.py# [MAINTAIN]
│   │   │   ├── interactive_todo.py            # [MAINTAIN]
│   │   │   └── stall_guard.py                 # [MAINTAIN]
│   │   ├── chat/
│   │   │   ├── coordinator.py                 # [MODIFY] Route ChatAgent through UnifiedAgentLoop
│   │   │   └── chat_compaction.py             # [MODIFY] Fix turn eviction expansion defect
│   ├── analysis/
│   │   ├── tools/
│   │   │   ├── registry.py                    # [MODIFY] Add parent: Optional[ToolRegistry] for scoped shadowing
│   │   │   ├── tool_pipeline_engine.py        # [NEW] Decoupled 3-stage pre/execute/post interceptor pipeline
│   │   │   ├── ptc_engine_v2.py               # [NEW] Out-of-process PTC 2.0 with IPC & schema hiding
│   │   │   ├── turn_tool_pipeline.py          # [MODIFY] Delegate to ToolPipelineEngine
│   │   │   ├── definitions/system.py          # [MODIFY] Add ask_question tool schema
│   │   │   └── handlers/
│   │   │       ├── interactive_question.py    # [NEW] ask_question tool handler
│   │   │       └── ptc_handler.py             # [MODIFY] Route to ptc_engine_v2
│   │   └── subagent/
│   │       └── isolated_harness.py            # [MODIFY] Enforce MAX_SUBAGENT_DEPTH=3 & TreeBudgetTracker
│   └── scheduler/
│       └── unified_cron_engine.py             # [MODIFY] Inline adaptive nearest-deadline timer & deque buffer
└── infrastructure/
    └── sandboxes/
        ├── local_backend.py                   # [MODIFY] Integrate Win32 Job Object & POSIX process groups
        ├── terminal_process_engine.py         # [MODIFY] Offload ANSI processing to asyncio.to_thread
        ├── worktree_manager.py                # [MODIFY] Anti-exploit flags & auto-gitignore
        └── lsp/lsp_service.py                 # [MODIFY] Transient didClose & processId: None
```

---

## 4. 5-Stage Phased Execution Roadmap & Bisect-Safety

To guarantee that the repository remains 100% bisect-safe, importable, and green at every commit (in accordance with `AGENTS.md` §3 and §6), execution proceeds across 5 strictly isolated stages:

### Phase 1: Foundation, Critical Bug Fixes & Confinement
- Fix the turn-eviction expansion bug in `chat_compaction.py`.
- Add Win32 Job Object confinement to `local_backend.py`.
- Add adaptive nearest-deadline timer to `unified_cron_engine.py`.
- Verify: Unit tests for compaction bug fix and scheduler timer pass.

### Phase 2: Layered Tool Registry & Pipeline Interceptor Engine
- Add `parent: Optional[ToolRegistry]` hierarchy to `registry.py`.
- Implement `ToolPipelineEngine` (pre-execute, execute, post-execute interceptors).
- Refactor `turn_tool_pipeline.py` to wrap `ToolPipelineEngine`.
- Verify: `pytest tests/analysis/tools/ -q` passes without regressions.

### Phase 3: Out-of-Process PTC 2.0 & Windows-Safe Spillover
- Implement `ptc_engine_v2.py` with out-of-process IPC framing and schema hiding.
- Update `spill_store.py` with Windows `%LOCALAPPDATA%`, 48h TTL, and 250MB eviction quota.
- Verify: PTC execution tests and spillover eviction tests pass.

### Phase 4: Unified Agent Loop & Legacy Harness Migration
- Implement `unified_agent_loop.py` using `SessionSurface` event projection.
- Enforce `MAX_IN_STEP_RETRIES = 3`, `asyncio.shield()` on broker actions, and orphan tool result synthesis.
- Refactor `AgentHarness` to be a thin adapter delegating to `UnifiedAgentLoop`.
- Route `ChatAgent` (`coordinator.py`) through `UnifiedAgentLoop`.
- Verify: All analytical and chat unit tests pass.

### Phase 5: Structured Disambiguation, Bounded Subagents & Gate 11 Simulation
- Add `ask_question` tool in `definitions/system.py` and `handlers/interactive_question.py`.
- Enforce `MAX_SUBAGENT_DEPTH = 3` and `TreeBudgetTracker` in `isolated_harness.py`.
- Upgrade `goal_driver.py` with reactive quiescence continuation.
- Update Git worktree manager and LSP transient file closing.
- Execute Gate 11 Production-Parity Simulation (`scratch/verify_unified_harness.py`).
- Run full repository test suite (`pytest tests -q -m "not live and not network"`).

---

## 5. Verification & Validation Strategy (CI Mirror)

1. **Unit & Invariant Testing**:
   - `tests/agent/test_unified_agent_loop.py`: Verify turn/step lifecycle, in-step retry without turn penalties, `asyncio.shield` broker protection, and orphan recovery.
   - `tests/agent/test_context_compressor.py`: Verify monotonic shrink enforcement, KV-cache replay prefix hit rate, and regression test fixing the `chat_compaction.py` expansion bug.
   - `tests/tools/test_tool_registry.py` & `test_ptc_engine_v2.py`: Verify layer inheritance, schema hiding in PTC mode, and out-of-process IPC isolation.
   - `tests/sandboxes/test_local_backend.py`: Verify child process tree termination on Windows without orphan leaks.
   - `tests/subagent/test_isolated_harness.py`: Verify depth ceiling ($\le 3$), concurrency ceiling ($\le 8$), and budget pool enforcement.
2. **Quality Gate Compliance**:
   - Gate 1 (Lint): `ruff check .`
   - Gate 2 (Format): `ruff format --check <changed_files>`
   - Gate 3 (Architecture): `lint-imports.exe` (Strict boundary: Domain never imports Infrastructure/Application).
   - Gate 4 (Types): `npx pyright` (Zero type errors on `src/`).
   - Gate 6 (Tests): Full test suite execution (`pytest tests -q -m "not live and not network"`).
   - Gate 8 (Doctor Smoke): `python -m monika.interfaces.cli.main doctor --offline` $\to$ `SYSTEM HEALTHY`.
3. **Gate 11 Production-Parity Simulation (`scratch/verify_unified_harness.py`)**:
   - **Market Feed**: Ingest 500 synthetic M5 tick bars (EURUSD).
   - **Multi-Turn Analysis**: Agent executes multi-turn tool analysis across indicators (ATR, RSI, Order Blocks).
   - **Compaction Trigger**: Context pressure exceeds 80%, triggering Tier 1 deterministic pruning and Tier 2 Replay-Prefix compaction (>90% prefix cache match).
   - **Disambiguation**: Agent calls `ask_question` to confirm trade parameters.
   - **RiskGate Execution**: Trade hypothesis passes deterministic `RiskGate` evaluation.
   - **Order Dispatch & Shield**: Order dispatches to `SimulatedBrokerAdapter` under `asyncio.shield()`. Simulated task cancellation occurs; harness logs `tool/interrupted_in_flight` and reconciles broker state.
   - **Process Cleanup**: All background processes terminate cleanly with zero orphan processes.

---

## 6. Non-Negotiable Risk & Safety Invariants

- **The Mechanical Fortress Disposes**: No change in this specification softens, bypasses, or modifies `RiskGate` (`src/monika/domain/risk/risk_gate.py`). All trade hypotheses produced by agents remain strictly advisory until approved by the deterministic risk gate.
- **Fail-Closed Default**: In all tool executions, sandboxing checks, and approval queries, missing data or timeouts must fail closed (`status: 'rejected'` / `status: 'blocked'`), never defaulting open.
- **Paper Trading Default**: `paper_trading.enabled` remains `true`.
- **Secrets Protection**: No credentials, API keys, or private environment variables are stored in session logs, disk spills, or tool outputs.
