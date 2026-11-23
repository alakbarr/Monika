# Monika — Next-Generation Autonomous Agent Harness Architecture

> **Document Status**: `Deprecated` (Superseded by Unified & SOTA Harness Specs)
> **Author**: Antigravity Core
> **Date**: 2026-11-13
> **Target Subsystems**: `application/agent/harness`, `application/analysis/tools`, `domain/risk`
> **Primary Grounding**: [PRD.md](../../PRD.md) & The Mechanical Fortress Invariants

---

## 1. Executive Summary & Architectural Motivation

Monika's agent execution loop ([unified_agent_loop.py](file:///D:/monika/src/monika/application/agent/harness/unified_agent_loop.py)) is the cognitive engine of the autonomous trading system. While fortified with financial domain invariants ([risk_gate.py](file:///D:/monika/src/monika/domain/risk/risk_gate.py) with 30+ checks, Financial Shielding, and verification evidence ledgers), deep benchmarking against modern agent harness engineering has identified four targeted operational bottlenecks:

1. **Turn vs. Step Semantics Conflation**: Intermediate tool-call rounds increment `turns += 1`, exhausting `max_tool_turns=10` prematurely on multi-step analytical tasks.
2. **Disconnected In-Flight Steering**: Steering queues exist on `AgentHarness` ([harness_state.py](file:///D:/monika/src/monika/application/agent/harness/harness_state.py)), but `unified_agent_loop.py` fails to drain or inject pending operator directives between inner reasoning steps.
3. **Serial Tool Execution Bottleneck**: Independent read-only tools (market prices, indicators, order books) are executed strictly sequentially in a `for` loop, multiplying turn latency by 5x to 10x.
4. **Ad-Hoc Compaction & Token Drift**: Context compaction produces conversational XML rather than a structured, anti-slop Markdown schema, risking qualitative drift on long-running sessions.

### EGM Audit Resolutions (Zero-Bloat Minimalist Design)
Following the Elephant-Goldfish Model (EGM) adversarial review:
- **REJECTED (Cut under YAGNI & Security)**:
  - *Programmatic Tool Calling (PTC)*: Banned to preserve the Mechanical Fortress. In Monika, all tool calls must be discrete, typed, deterministic JSON payloads that can be inspected, logged to the ledger, and intercepted by pre-flight risk checks.
  - *Kernel-Level Sandboxing (Win32 Tokens / Landlock)*: Rejected as unnecessary complexity. Monika uses native structured tools, not arbitrary code execution. Existing Docker and AST sandboxes remain the standard.
  - *Numeric Priority Middleware (-1000..+10000)*: Replaced with clean Python list concatenation.
  - *Tool-Touch Rule Hot-Reloading*: Banned as a severe prompt-injection attack vector. System rules remain immutable during sessions.
- **ACCEPTED & STREAMLINED (Surgical Focus)**:
  - Macro Turn vs. Micro Step separation with financial governor ceilings.
  - In-flight steering drainage with provider-compliant role normalization.
  - Wiring existing [tool_scheduler.py](file:///D:/monika/src/monika/application/agent/harness/tool_scheduler.py) (`OrderedToolScheduler`) for bounded parallel reads and barrier writes.
  - Standardized 8-section anti-slop Markdown compaction with Replay-Prefix KV-cache preservation.
  - Immediate emergency cancellation with a strict 1.0s quiescence timeout.

---

## 2. Architecture & Data Flow

```mermaid
flowchart TD
    subgraph Ingestion ["1. Dual-Target Ingestion & Turn Boundary"]
        Input[User / Cron Prompt] --> TurnBoundary[Macro Turn Start: turns += 1]
        TurnBoundary --> StaticPrompt[Static System Prompt: Replay-Prefix Cached]
    end

    subgraph StepLoop ["2. Micro ReAct Reasoning Cycle (steps <= max_steps_per_turn)"]
        StaticPrompt --> PreStepHook{Pre-Step Hook}
        SteeringQueue[Operator Steering Queue] -. drain .-> PreStepHook
        PreStepHook --> FinancialGov{Financial & Freshness Governor<br/>Cost < $0.25 & Data < 15s}
        FinancialGov -- Ok --> LLMCall[LLM Model Generation]
        FinancialGov -- Exceeded --> FailClosed[Fail Closed / Force Synthesis]
        LLMCall --> NormParser[Response Normalizer & Pseudo-Tool Parser]
    end

    subgraph ToolEngine ["3. Guarded Ordered Tool Execution"]
        NormParser --> Scheduler[OrderedToolScheduler<br/>src/monika/application/agent/harness/tool_scheduler.py]
        Scheduler -->|Parallel Concurrency-Safe Reads| WorkerPool[Bounded Semaphore Pool: maxParallel=8]
        Scheduler -->|Exclusive Mutating Barrier| BarrierExec[Sequential Barrier Execution]
        WorkerPool --> HeadOfLine[Model-Ordered Result Finalization]
        BarrierExec --> HeadOfLine
    end

    subgraph Settlement ["4. Quality Gates & Surface Event Store"]
        HeadOfLine --> ToolRecovery[ToolCallRecovery: Anti-Orphan Synthesis]
        ToolRecovery --> AntiSlop[AntiSlopQualityGate: Strip AI Filler & Demand Numerical Density]
        AntiSlop --> EventStore[SessionSurface Append: tool/result]
    end

    EventStore -.->|No Tools or Terminal Tool| TurnEnd[Turn Conclusion & PhysicalDeliverableGate]
    EventStore -.->|Next Tool Step Needed| PreStepHook
    TurnEnd -.->|Context >= 50% Window| Compaction[Replay-Prefix Markdown Compaction]
```

---

## 3. Surgical Component Specifications

### 3.1 Macro Turn vs. Micro Step Decoupling & Financial Governor
- **Location**: [src/monika/application/agent/harness/unified_agent_loop.py](file:///D:/monika/src/monika/application/agent/harness/unified_agent_loop.py)
- **Macro Turn (`turn`)**: Governs conversational cycles (default `max_turns = 15`).
- **Micro Step (`step`)**: Governs ReAct tool iteration rounds (default `max_steps_per_turn = 20`, configurable).
- **Financial & Data Freshness Governor (EGM Safeguard)**:
  - To prevent token budget runaway, the loop tracks cumulative turn cost:
    ```python
    MAX_TURN_COST_USD = 0.25  # Hard financial ceiling per macro turn
    MAX_TURN_WALL_CLOCK_SECONDS = 45.0  # Max wall clock time for market analysis turns
    ```
  - If turn cost exceeds `$0.25` or market data age exceeds 15 seconds, the loop forces early termination to prevent executing orders on stale tick data.
- **Sticky `TurnEndReason`**: `completed`, `max_tokens`, `blocked`, `aborted`, `error`. If any step hits `max_tokens`, subsequent cleanup steps cannot downgrade the status to `completed`.

---

### 3.2 In-Flight Steering Drainage with Provider Role Compliance
- **Location**: [src/monika/application/agent/harness/unified_agent_loop.py](file:///D:/monika/src/monika/application/agent/harness/unified_agent_loop.py)
- **Problem Solved**: Operator steering was ignored while an agent loop was executing; injecting raw `user` messages mid-tool sequence causes HTTP 400 (`invalid_request_error`) on Anthropic Claude and OpenAI.
- **Mechanism**:
  - At the beginning of each step (before LLM invocation), drain `harness._steering_queue`.
  - **Role Normalization**:
    - If steering occurs when the preceding message is a `tool` result, append a synthetic `tool` result or a `<system-reminder>` user envelope that preserves valid role alternation (`user -> assistant -> tool -> user`).
    - Immediate emergency directives (`ESTOP`, `HALT`, `ABORT`) trigger instant task cancellation.

---

### 3.3 High-Throughput Parallel Tool Execution via Existing `OrderedToolScheduler`
- **Location**: Reuse [src/monika/application/agent/harness/tool_scheduler.py](file:///D:/monika/src/monika/application/agent/harness/tool_scheduler.py)
- **Codebase Reuse**:
  - Replace the serial `for tc in tool_calls:` loop in `unified_agent_loop.py` with `OrderedToolScheduler`.
  - Concurrency-safe read tools (`get_price_history`, `get_indicators`, `get_smc_zones`) run in parallel via `asyncio.Semaphore(8)`.
  - Mutating and broker tools (`place_order`, `submit_asset_analysis`, `write_file`) act as sequential barriers.
  - **Intra-Batch Resource Protection (EGM Safeguard)**:
    - If two tools in the same batch touch identical resources (e.g. `write_file('x')` and `read_file('x')`), they are automatically placed behind a sequential barrier.
  - **Model-Ordered Finalization**: Results are appended to `active_surface` in the exact sequence requested by the model, preserving deterministic replay and KV cache.

---

### 3.4 Strict 1.0s Quiescence Timeout on Emergency Cancellation
- **Location**: [src/monika/application/agent/harness/unified_agent_loop.py](file:///D:/monika/src/monika/application/agent/harness/unified_agent_loop.py)
- **EGM Safeguard**:
  - When an emergency cancel or kill-switch triggers, waiting indefinitely for background tools to finish can hang the trading daemon.
  - Enforce a strict 1.0-second timeout:
    ```python
    try:
        await asyncio.wait_for(asyncio.gather(*in_flight_tasks, return_exceptions=True), timeout=1.0)
    except asyncio.TimeoutError:
        for t in in_flight_tasks:
            t.cancel()
    ```
  - Protected financial tools continue using `asyncio.shield` coupled with mandatory broker reconciliation via `order_reconciler.reconcile_once()`.
  - Unstarted tools are marked with `TOOL_ABORTED_BEFORE_DISPATCH`.

---

### 3.5 Replay-Prefix KV-Cache Compaction with Anti-Slop Markdown Schema
- **Location**: [src/monika/application/agent/harness/context_compressor.py](file:///D:/monika/src/monika/application/agent/harness/context_compressor.py)
- **Cache Invariant**:
  - The system prompt remains 100% static across the session.
  - Dynamic runtime context (equity, open tickets, clock) is injected exclusively into the dynamic message trail directly before the active turn prompt, achieving >80% KV-cache hit rate.
- **8-Section Anti-Slop Schema**:
  ```markdown
  ## Primary Objective & Active Thesis
  - [Asset, direction, core hypothesis, invalidation level]

  ## Quantitative & Macro Regime
  - [DXY, VIX, ATR_14, key rate / COT readings - exact numbers only]

  ## Market Structure & Liquidity POIs
  - [BOS/ChoCH timeframes, unmitigated OBs, unfilled FVGs, session levels]

  ## Completed Actions & Established Evidence
  - [Tool calls executed, files read, verified facts - no re-fetching needed]

  ## Open Positions & Risk Gate Status
  - [Tickets, entry, SL, TP, current drawdown consumption, max risk %]

  ## Pending Jobs & Deferred Tasks
  - [Explicitly requested tasks not yet completed]

  ## Next Step
  - [Single immediate action or "(none)"]

  ## Critical Constraints & Context
  - [Decisions, risk boundaries, user preferences, open questions]
  ```
- **Anti-Slop Directives**: Terse engineering bullets only; write `(none)` for empty sections; preserve exact numerical prices and timestamps; do not mention that context was compacted.
- **Shadow-Price Telemetry**: Log `compaction/prune` events tracking `shadowed_tokens`, `replacement_tokens`, and `net_tokens_saved`.

---

### 3.6 Scoped Delivery Gate Wiring
- **Location**: [src/monika/application/agent/harness/unified_agent_loop.py](file:///D:/monika/src/monika/application/agent/harness/unified_agent_loop.py)
- **Anti-Slop Gate**: Every turn response passes through `AntiSlopQualityGate.evaluate()`; rejected responses are remediated before emitting final text.
- **Physical Deliverable Gate**: Scoped strictly to coding and file-manipulation turns (verifying disk file presence via `git status --porcelain`). Quantitative and market analysis turns output structured Pydantic schemas (`SubmitAssetAnalysisSchema`) directly into the database.

---

## 4. Implementation Phasing & File Changes

| Phase | Files Touched | Rationale | Risk |
| :--- | :--- | :--- | :--- |
| **Phase 1** | `src/monika/application/agent/harness/unified_agent_loop.py`<br>`src/monika/application/agent/harness/harness_state.py` | Turn vs. Step decoupling, financial governor ($0.25 cap), in-flight steering drainage, and 1.0s quiescence timeout. | Low (Pure control flow refactor) |
| **Phase 2** | `src/monika/application/agent/harness/unified_agent_loop.py` | Wire existing `OrderedToolScheduler` from `tool_scheduler.py` for parallel reads and sequential barriers. | Low (Reusing tested class) |
| **Phase 3** | `src/monika/application/agent/harness/context_compressor.py` | Upgrade compaction template to 8-section Markdown and add shadow-price telemetry. | Low (Template enhancement) |
| **Phase 4** | `tests/application/agent/harness/test_unified_agent_loop_nextgen.py`<br>`scratch/verify_nextgen_harness.py` | Comprehensive unit tests and production-parity behavioral simulation. | Zero (Test & verification only) |

---

## 5. Verification Plan

1. **Lint, Format & Layering Gates**:
   ```powershell
   venv\Scripts\python.exe -m ruff check src tests
   venv\Scripts\python.exe -m ruff format --check src tests
   venv\Scripts\lint-imports.exe
   npx pyright
   ```
2. **Targeted Unit Tests**:
   ```powershell
   venv\Scripts\python.exe -m pytest tests/application/agent/harness/ -q
   ```
3. **Full Non-Live Test Suite**:
   ```powershell
   venv\Scripts\python.exe -m pytest tests -q -m "not live and not network"
   ```
4. **Behavioral Production-Parity Simulation** (`scratch/verify_nextgen_harness.py`):
   - Proves 8 concurrent read tools execute in < 500ms.
   - Proves operator steering injected mid-turn updates agent behavior without HTTP 400 errors.
   - Proves financial governor aborts turn if cost exceeds $0.25 or data age > 15s.
   - Proves emergency cancellation terminates within 1.0s and invokes broker reconciler.
