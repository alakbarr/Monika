# Monika — Autonomous Agent Harness Evolution Specification

> **Version**: 2.0.0 | **Date**: 2026-11-12
> **Status**: `In Review` | **EGM Stage**: Stage 3 (Goldfish Multi-Agent Audit Resolved & Hardened)
> **Author**: Antigravity AI Engine
> **Target Subsystems**: `agent/harness/`, `analysis/tools/kernel/`, `analysis/tools/domain/`, `analysis/debate/`
> **Anchored Documents**: `PRD.md` (Mechanical Fortress & Latency Budgets), `AGENTS.md` v3.1 (§1 Financial Safety, §2 Truthfulness)

---

## 1. Context & Architectural Motivation

Monika operates as an institutional algorithmic trading harness with deterministic risk checks (`RiskGate`), cognitive graphs, and financial domain tools. To excel as a **dual-purpose autonomous agent harness**, Monika must seamlessly power:
1. **Financial Market Operations**: Running macro research, dialectical multi-agent debates, SMC market microstructure calculation, risk audits, and order lifecycle management.
2. **General-Purpose Coding & Computer Use**: Performing codebase refactoring, terminal shell execution, file patching with strict mechanical invariants, and desktop GUI automation (MetaTrader 5 terminal, browser portals, and arbitrary Windows applications).

Following an exhaustive Elephant-Goldfish Model (EGM) architectural audit across Design, Simplicity/YAGNI, and Implementation Readiness, this specification establishes a hardened, unified harness architecture that enforces fail-closed mechanical invariants with minimal net-new code and zero technical debt.

---

## 2. Hardened Core Architectural Pillars

### Pillar 1: Unified Pre-Execution Mechanical Invariant Enforcement (`ObservedStateGate`)
- **Root Cause & Race Conditions**:
  - `TurnToolPipeline.execute_tools` previously called `record_write` only after tool execution.
  - Furthermore, `ToolBatchPlanner.BARRIER_TOOLS` did not list file mutation tools, allowing `read_file` and `edit_file` within the same turn to run concurrently via `asyncio.gather`, causing race conditions and false `FS_UNREAD` rejections.
  - Multi-file patch tools (`apply_file_patch`) pass `patch_text: str` without a `path` parameter, bypassing naive path checks.
  - Post-execution tracking in `turn_tool_pipeline.py` previously appended to `mutated_files` and flagged `has_unverified_file_edits = True` even when a mutation was rejected by safety gates, contaminating StopGate state.
- **Hardened Specification**:
  1. **Barrier Tool Serialization**: Add all mutation tools (`write_file`, `patch`, `edit_file`, `create_file`, `patch_source_file`, `write_source_file`, `apply_file_patch`) directly to `ToolBatchPlanner.BARRIER_TOOLS`. Ensure tool calls sharing a target path are strictly serialized.
  2. **Single Source of Truth**: Deprecate and eliminate duplicate `_OBSERVED_FILES` and `StaleOverwriteGuard` in `file_patch_engine.py`. Consolidate all observation tracking into `ObservedStateGate` (`fs_observation_policy.py`), standardizing path canonicalization on `os.path.normcase(os.path.abspath(path))`.
  3. **Fail-Closed Path Validation & Multi-Patch Parsing**:
     - If `c_name in MUTATION_FILE_TOOLS`:
       - If `c_name == "apply_file_patch"`: Parse `patch_text` using `V4APatchParser` to extract all target paths. Assert `check_write_allowed(p)` returns `True` for **all** target files before dispatch.
       - Otherwise: Extract `target_file`. If `target_file` is missing or empty, reject immediately with `FS_INVALID_PATH`.
       - If `not allowed`: Return `{"error": f"Mechanical Invariant Rejection: {err_msg}", "code": err_code, "status": "blocked"}` and abort dispatch.
  4. **StopGate Contamination Guard**: Guard `turn_state.stop_gate_context.mutated_files.append(...)` and `has_unverified_file_edits = True` with `if not is_tool_err and target_file:`.

### Pillar 2: Lightweight Universal Programmatic Tool Calling (PTC) Engine
- **Simplicity & Concurrency Fixes**:
  - Reject the bloat of an independent AST generator module (`ptc_sdk_generator.py`). Instead, leverage `CodeExecutionRpcServer` directly.
  - Windows TCP socket churn (creating a new TCP connection per tool call) exhausts ephemeral ports due to 120s `TIME_WAIT` delays.
  - Replace short-lived TCP sockets with **persistent connection framing** (length-prefixed JSON-RPC) or **Windows Named Pipes** (`\\.\pipe\monika_ptc_{session_id}`), eliminating port exhaustion and avoiding OS thread-per-connection overhead.
  - Remove unsafe `asyncio.run()` fallbacks. Route all RPC dispatches through the active background `asyncio` event loop.
  - In `generate_monika_tools_client_code`, query `unified_tool_registry.list_tools()` dynamically to generate stubs for all available tools and inject an in-memory `inspect(*values, max_depth=2, max_items=20)` utility (~15 lines) that formats DataFrames and structures into concise summaries, slashing context tokens by up to 90%.

### Pillar 3: Domain-Aware Turn Enclosure & Anti-Orphan Recovery (`TurnJournal`)
- **Financial Safety & Storage Rigor**:
  - **Financial Mutation Recovery Rule**: Never blindly synthesize error completions for financial mutation tools (`execute_order`, `modify_position`, `close_position`). If a process crashed during order execution, synthesizing an error can induce the model to submit duplicate orders, violating `AGENTS.md` v3.1 §1.
  - If an unclosed financial mutation is found during crash recovery, transition the turn to a mandatory `BROKER_RECONCILIATION_REQUIRED` barrier that verifies live broker ticket state before closing the envelope.
  - Idempotent and read-only tools are safely closed with synthesized `tool_call_completed` envelopes.
  - **Storage Engine**: Commit strictly to **SQLite with WAL mode** (`PRD.md` SQLite WAL standard: `PRAGMA journal_mode=WAL; PRAGMA busy_timeout=5000`) and a linearized queue writer coroutine, or compact session JSONL with non-blocking `asyncio.to_thread` appends.
  - **Monotonic Immutability**: Active session journals must never undergo log rotation; causal history remains unbroken until session close.

### Pillar 4: Consolidated Two-Phase Compaction (Zero Wheel-Reinvention)
- **Eliminating Duplication**:
  - Scrap redundant `SpillStore` proposals. Monika already has `ToolResultStorage` ([tool_result_storage.py](file:///D:/monika/src/monika/application/analysis/tools/tool_result_storage.py)) and `ContextCompressor` ([context_compressor.py](file:///D:/monika/src/monika/application/agent/harness/context_compressor.py)).
  - **Phase 1 (Syntactic Pruning)**: Ensure `TurnToolPipeline` integrates `ContextCompressor.prune_tool_result_content(text, threshold_chars=8192, head_chars=4096, tail_chars=1024)` alongside `ToolResultStorage.maybe_persist`. Oversized payloads are persisted to `data/tool_results/` and returned as safe Unicode-sliced Head + Omission Sentinel + Tail.
  - **Phase 2 (Semantic Compaction)**: When context pressure rises, earlier turns (T-k to T-2) are summarized into the established 8-section domain memory schema (`TRADING_SUMMARY_SECTIONS`).

### Pillar 5: Robust Windows Computer Use Agent (CUA)
- **Win32 & DPI Hardening**:
  - Coordinates normalized in `0-999` space relative to the target window rect.
  - Initialize Per-Monitor DPI awareness (`SetProcessDpiAwarenessContext(-4)`) and calculate true visual window rects using `DwmGetWindowAttribute(hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, ...)` to strip invisible DWM drop shadow margins.
  - Remove hardcoded `focus_mt5_window()` snaps; support arbitrary target windows (`target_window="MetaTrader 5" | "Chrome" | "Visual Studio Code" | "desktop"`).
  - Cross-platform CI guard: All Win32 / COM imports guarded by `if sys.platform == "win32"`.
  - UIAutomation COM calls executed inside a dedicated `COINIT_MULTITHREADED` background thread with a strict 3.0s timeout and depth limit of 3 (`TreeScope_Children`), with seamless fallback to screenshot capture.

### Pillar 6: Fine-Grained Multi-Agent Task Board
- **CAS & DAG Hardening**:
  - Reject coarse board-level CAS revisions that induce thundering-herd aborts. Revisions are tracked **per task** (`task.revision: int`). Board-level revision is reserved for structural DAG topology changes.
  - Implement cycle detection (Kahn's algorithm) on task creation and dependency modification.
  - Explicit failure propagation: when a prerequisite fails, downstream dependent tasks transition to `blocked_by_failure`.
  - Canonicalize `write_scopes` to absolute paths with hierarchical prefix collision checks and attach a 180s lease TTL to prevent deadlocks from crashed workers.

### Pillar 7: Unified Plan Mode Guard & Goal Driver
- **Layering & Semantics**:
  - Place `PlanModeGuard` inside `ToolGuardrailController` ([tool_guardrails.py](file:///D:/monika/src/monika/application/analysis/tools/tool_guardrails.py)), unifying all tool-level safety gates.
  - Do not rely on string prefix matching. Classify tool purity using `UnifiedToolRegistry` tool categories and allow analytical calculation tools (`calculate_`, `eval_`, `simulate_`, `validate_`) during Plan Mode so agents can size risk and verify designs before requesting approval.
  - Plan Mode state stored on `AgentHarness` (`harness.is_plan_mode: bool`), toggled via `/plan` and requiring explicit user approval to exit.

---

## 3. Interfaces & Contracts

### 3.1 ObservedStateGate Invariant Contract
```python
class ObservedStateGate:
    def record_read(self, path: str | Path, truncated: bool = False) -> FsVersion | None: ...
    def check_write_allowed(self, path: str | Path) -> tuple[bool, str | None, str | None]: ...
    def record_write(self, path: str | Path) -> FsVersion | None: ...
```

### 3.2 Dynamic PTC Client Contract
```python
def call_tool(tool_name: str, **kwargs: Any) -> Any: ...
def inspect(*values: Any, max_depth: int = 2, max_items: int = 20) -> str: ...
```

### 3.3 Task Board CAS Contract
```python
class SharedTaskBoard:
    def create_task(self, title: str, description: str, blocked_by: list[str], write_scopes: list[str]) -> BoardTask: ...
    def update_task_cas(self, task_id: str, expected_task_revision: int, status: str, evidence: str | None = None) -> BoardTask: ...
    def get_snapshot() -> TaskBoardSnapshot: ...
```

---

## 4. Safety & Invariant Guarantees

1. **Non-Negotiable RiskGate Integrity**: No general-purpose tool or programmatic script bypasses or softens `RiskGate`. All order execution tools evaluate deterministic sizing and drawdown constraints.
2. **Fail-Closed File Mutators**: Missing observation state, unreadable files, or external disk edits reject edits immediately without touching disk.
3. **No Financial Order Leaks During Crash Recovery**: Unclosed financial orders are never blindly synthesized as errors without prior broker state reconciliation.
4. **Hermetic Test Isolation**: Tests run in `tmp_path` without polluting workspace tracked files.
