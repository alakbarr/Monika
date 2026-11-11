# Monika — Autonomous Runtime Orchestration, Scheduled Cron Engine & Execution Sandbox Hardening

> **Document Status**: `Draft`
> **Author**: Antigravity AI Engine
> **Date**: 2026-11-12
> **Primary Subsystems**: `application/scheduler`, `application/orchestrator`, `infrastructure/database`, `application/analysis/tools`, `infrastructure/network`
> **Target Files**:
> - `src/monika/infrastructure/database/db.py`
> - `src/monika/application/scheduler/unified_cron_engine.py`
> - `src/monika/application/scheduler/trigger_checker.py`
> - `src/monika/application/analysis/tools/handlers/ptc_handler.py`
> - `src/monika/infrastructure/network/http_client_factory.py`
> - `src/monika/application/orchestrator/lifecycle.py`
> - `src/monika/application/scheduler/position_guardian.py`
> - `src/monika/application/scheduler/trailing_stop_manager.py`

---

## 1. Executive Summary & Root Cause Analysis

Following the successful hardening and production verification of **Area 1: Mechanical Fortress & Order Lifecycle (`ed9b7e7b`)** and **Area 2: Market Intelligence & Cognitive Graph (`4e20997f`)**, this specification targets **Area 3: Autonomous Runtime Orchestration, Scheduled Cron Engine, Task Queue Dispatch, Database Resilience & ReAct Tool Execution Sandbox**.

Deep empirical investigation across the codebase uncovered 6 critical architectural flaws, race conditions, memory leaks, and sandbox bypasses:

1. **SQLite Deadlock via `BEGIN DEFERRED` Lock Escalation in Asynchronous Coroutines**:
   - `get_session()` in `db.py` starts transactions with `BEGIN DEFERRED` by default.
   - Concurrent tasks (`OrderReconciler`, `PositionGuardian`, `TriggerChecker`, `MarketDataScheduler`, `PaperTradeMonitor`, `FlashCrashDetector`) all open sessions concurrently. When multiple coroutines acquire shared read locks and then simultaneously attempt to write (`INSERT` or `UPDATE`), neither can upgrade to an exclusive write lock without the other releasing its read lock, triggering `sqlite3.OperationalError: database is locked` deadlocks.
   - The in-memory `_get_write_lock()` in `db.py` is tied to an event loop and provides zero synchronization across threads (such as `UnifiedCronTick`) or external processes.

2. **UnifiedCronEngine Synchronous Blocking Ticker & Starved Watchdog**:
   - `UnifiedCronEngine._tick_loop` runs on a single worker thread. When jobs are due, `_evaluate_due_jobs()` synchronously dispatches jobs by calling `fut.result(timeout=job.timeout_seconds)` or `subprocess.run(timeout=job.timeout_seconds)`.
   - If a job takes 60–300s to execute (e.g. ChatAgent LLM turn or long scraper), all other scheduled tasks are completely blocked (Head-of-Line blocking).
   - Crucially, `check_hung_jobs()` is called in `_tick_loop` *after* `_evaluate_due_jobs()`. Because the thread blocks inside the job execution, the watchdog is starved and can never detect or terminate hung jobs while they are blocking the ticker.
   - The outbox delivery lease retry mechanism (`acquire_outbox_lease`) is implemented but never called by any background flusher in production, causing failed deliveries to permanently rot.

3. **Silent Trigger Destruction & Multi-Value Indicator Key Corruption in `TriggerChecker`**:
   - `TradeTrigger.analysis` relationship is configured with `lazy="raise"`.
   - In `TriggerChecker.run_once()`, triggers are queried without `selectinload(TradeTrigger.analysis)`.
   - Normal analysis submission (`analysis_submission.py`) saves `TradeTrigger` with `asset_analysis_id`, but does NOT duplicate `"symbol"` inside `condition_json`.
   - When `_check_price_level` evaluates `condition.get("symbol")`, it finds `None`. Because accessing `trigger.analysis` raises an exception (`lazy="raise"` on detached instance), `_check_price_level` returns `"invalid"`.
   - `TriggerChecker.run_once()` immediately marks the trigger in the DB as `status = 'invalid'`. Every single price trigger created by normal analysis cycles is destroyed without ever executing.
   - In `_check_indicator`, for dict indicators like `BBANDS` or `MACD`, it evaluates `next(v for v in value.values())`, blindly grabbing the first arbitrary dictionary key (e.g. `upper` instead of `lower`), comparing against the wrong threshold and generating completely erroneous trigger signals.

4. **AST Sandbox Escape & Host Compromise in `PTCHandler`**:
   - `PTCHandler._validate_code_ast()` inspects code submitted to `execute_analysis_code`.
   - `importlib`, `builtins`, `code`, `codecs`, `runpy` are NOT in `FORBIDDEN_MODULES`.
   - `getattr()` is NOT in `FORBIDDEN_CALLS`.
   - An attacker or rogue model prompt can easily run `import importlib; os = importlib.import_module("os"); getattr(os, "system")("...")` or `import builtins; getattr(builtins, "open")(".env").read()`, completely escaping the sandbox.
   - The localhost TCP RPC server bridge exposes administrative tools like `run_command`, `manage_cron`, `read_file`, and `write_file`, giving sandbox code unrestricted host shell access.

5. **Resource Leak & Concurrency Race in `HttpClientFactory`**:
   - `_lock = asyncio.Lock()` is instantiated at class definition time (module import time), binding to whatever loop is active or failing in older/newer Python loop contexts.
   - `_lock` is declared but NEVER acquired in `get_session()`, allowing concurrent coroutines on startup to race and spawn duplicate TCP connectors and client sessions.
   - `HttpClientFactory.close_all()` is never invoked in `lifecycle.py _shutdown()`, leaving TCP connectors open upon process termination.
   - Scrapers across `data_ingestion/` bypass `HttpClientFactory` and instantiate unmanaged `ClientSession` objects on every single scrape.

6. **State Fragmentation across `ActivePositionStateCache` Instances**:
   - `PositionGuardian` and `TrailingStopManager` construct isolated instances (`self.state_cache = state_cache or ActivePositionStateCache()`) rather than resolving `get_position_state_cache()`.
   - In standalone or test setups, position updates and kill-switch states updated in one component are invisible to others, leading to state desynchronization and database query storms.

---

## 2. Hard Empirical Verification Evidence

All 5 core defects were reproduced and confirmed in `scratch/verify_area3_vulnerabilities.py`:

```
=== TEST 1: TriggerChecker Symbol Invalidation & Detached Analysis ===
TriggerChecker._evaluate_trigger result: invalid
  -> CONFIRMED: Normal analysis submission triggers are evaluated as 'invalid' and killed!

=== TEST 2: TriggerChecker Multi-Value Indicator (BBANDS/MACD) Key Corruption ===
Indicator dict: {'upper': 2060.0, 'middle': 2045.0, 'lower': 2030.0}
Blindly selected first numeric value: 2060.0 (which is 'upper', even if testing for 'lower')
  -> CONFIRMED: Multi-value indicator comparison blindly picks arbitrary first key!

=== TEST 3: PTCHandler AST Sandbox Escape ===
Exploit 1 (importlib bypass) AST validation allowed: True, error: ''
Exploit 2 (builtins getattr open) AST validation allowed: True, error: ''
  -> CONFIRMED: PTCHandler AST sandbox is trivially bypassable!

=== TEST 4: UnifiedCronEngine Blocking Ticker & Watchdog Starvation ===
_evaluate_due_jobs execution duration on ticker thread: 1.57s
  -> CONFIRMED: UnifiedCronEngine synchronously blocks the ticker loop, starving subsequent jobs and watchdog!

=== TEST 5: HttpClientFactory Lock Hygiene ===
HttpClientFactory._lock: <asyncio.locks.Lock object at 0x0000023D6497BA80 [unlocked]>
Is _lock acquired in get_session(): False (source inspection confirms _lock is never used in get_session)
  -> CONFIRMED: HttpClientFactory defines an unacquired class-level asyncio.Lock!
```

---

## 3. Detailed Architectural Target State

```mermaid
flowchart TD
    subgraph Engine["Autonomous Runtime & Orchestration"]
        UC["UnifiedCronEngine<br>(Non-Blocking Task Pool)"]
        TC["TriggerChecker<br>(Eager Loading & Sub-key Safe)"]
        PTC["PTCHandler<br>(Zero-Escape AST & Whitelist RPC)"]
        HCF["HttpClientFactory<br>(Loop-Safe Pool & Shutdown Hook)"]
        PSC["ActivePositionStateCache<br>(Unified Global Singleton)"]
    end

    subgraph Database["Database Concurrency Layer"]
        DB["db.py (get_session)<br>Cross-Thread Mutex & Deadlock Retry"]
    end

    UC -->|"Non-Blocking Queue Dispatch"| DB
    TC -->|"Eager selectinload(analysis)"| DB
    PSC -->|"Atomic Shared Snapshot"| DB
    PTC -->|"Strict Whitelist Tool RPC"| Engine
    HCF -->|"Shared Pooled Sessions"| Engine
```

### 3.1 Module 1: SQLite Concurrency Resiliency & Deadlock Prevention
- **Cross-Thread & Cross-Loop Mutex**:
  Replace `_SQLITE_WRITE_LOCKS` with a re-entrant, cross-thread/loop lock or ensure `get_session()` automatically uses `BEGIN IMMEDIATE` when write operations are intended.
- **Deadlock Retry Decorator with Exponential Jitter**:
  Implement an automatic retry decorator in `monika.infrastructure.database.safe_ops` and `db.py` that intercepts `OperationalError: database is locked` or `busy_timeout` with 3 retries (50ms, 150ms, 400ms + random jitter).
- **Session Cleanup**:
  Ensure all `session.rollback()` operations cleanly clear broken transaction state to prevent `PendingRollbackError` cascading into subsequent operations.

### 3.2 Module 2: UnifiedCronEngine Non-Blocking Task Pool & Flusher Loop
- **Non-Blocking Dispatch**:
  In `_evaluate_due_jobs()`, rather than calling `_dispatch_job(job)` synchronously on the ticker thread, dispatch jobs asynchronously using a bounded worker pool (`asyncio.create_task` or `concurrent.futures.ThreadPoolExecutor`).
- **Unimpeded Watchdog**:
  With dispatch non-blocking, `check_hung_jobs()` executes on schedule every tick, inspecting `_running_jobs` and terminating jobs exceeding `max_runtime_sec`.
- **Outbox Flusher Loop**:
  Add `_run_outbox_flusher_loop()` running periodically (every 15–30s) to call `acquire_outbox_lease()`, retry failed messages up to 3 times with exponential backoff, and mark permanently failed messages with diagnostic reasons.

### 3.3 Module 3: TriggerChecker Eager Loading & Multi-Key Indicator Resolution
- **Eager Relationship Loading**:
  Update `_get_pending_triggers()` to query:
  `select(TradeTrigger).options(selectinload(TradeTrigger.analysis)).where(TradeTrigger.status == "pending")`
- **Fallback Symbol Resolution**:
  In `_check_price_level` and `_check_indicator`:
  If `symbol` is missing from `condition_json`, resolve symbol from `trigger.analysis.symbol` or query `AssetAnalysis` directly by `trigger.asset_analysis_id`.
  Update `analysis_submission.py` to always record `symbol` inside `reeval_trigger` JSON.
- **Deterministic Dict Indicator Resolution**:
  In `_check_indicator`, support `condition.get("field")` / `condition.get("key")` (e.g. `lower`, `upper`, `macd`, `hist`).
  If no field is specified, map default keys for common indicators:
  - `BBANDS`: `lower` for "above" (bouncing off lower band), `upper` for "below".
  - `MACD`: `macd` or `hist`.

### 3.4 Module 4: PTCHandler AST Hardening & Whitelist-Only RPC Sandbox
- **Comprehensive AST Blocklist**:
  Expand `FORBIDDEN_MODULES` to strictly prohibit:
  `{"subprocess", "ctypes", "shutil", "pty", "multiprocessing", "threading", "signal", "webbrowser", "winreg", "_winapi", "os", "sys", "metatrader5", "mt5linux", "execution", "socket", "requests", "urllib", "httpx", "aiohttp", "pathlib", "importlib", "builtins", "code", "codecs", "runpy", "pickle", "shelve", "marshal", "io", "tempfile", "inspect", "traceback"}`.
- **Prohibit Dynamic Reflection**:
  Ban all `getattr`, `setattr`, `delattr`, and `hasattr` calls in user code unless validated against a strict property whitelist.
- **Whitelist-Only Tool RPC Server**:
  In `_start_tool_rpc_server`, replace the blacklist approach with a strict **Whitelist**:
  Only allow read-only analytical tools:
  `ALLOWED_PTC_TOOLS = frozenset({"get_price_history", "get_technical_indicators", "get_market_quote", "get_economic_calendar", "get_atr", "get_spread"})`.
  Completely deny any system tools (`run_command`, `manage_cron`, `read_file`, `write_file`, `sql_query`, etc.).
- **Process Group Termination**:
  Use `taskkill /F /T /PID` (Windows) and `os.killpg` (POSIX) to kill the entire subprocess tree upon timeout.

### 3.5 Module 5: HttpClientFactory Loop-Safe Initialization & Lifecycle Teardown
- **Remove Class-Level Lock**:
  Remove `_lock = asyncio.Lock()` from class definition; instantiate locks lazily inside running event loops.
- **Thread/Loop Synchronization**:
  Synchronize `get_session()` so concurrent calls wait for session instantiation instead of creating duplicate sessions.
- **Graceful Shutdown**:
  Hook `HttpClientFactory.get_instance().close_all()` directly into `TradingAgent._shutdown()` in `lifecycle.py`.

### 3.6 Module 6: ActivePositionStateCache Singleton Unification
- Update default constructors in `PositionGuardian` and `TrailingStopManager` to use `get_position_state_cache()` rather than creating unlinked `ActivePositionStateCache()` instances.
- Ensure all cache updates propagate process-wide.

---

## 4. Architectural Boundaries (.importlinter)

The proposed changes strictly respect Monika's Clean Architecture layers:
- `src/monika/infrastructure/database/`: Domain & Infra models only.
- `src/monika/application/scheduler/`: Coordinates domain logic via execution & database services. No reverse imports.
- `src/monika/application/analysis/tools/`: Handlers operate on session & domain entities without leaking into interfaces.

---

## 5. Definition of Done & Quality Gates

1. **Gate 1 (Lint)**: `venv\Scripts\python.exe -m ruff check src/ tests/` (100% clean).
2. **Gate 2 (Format)**: `venv\Scripts\python.exe -m ruff format --check <changed_files>`.
3. **Gate 3 (Layers)**: `venv\Scripts\lint-imports.exe` (0 contract violations).
4. **Gate 4 (Types)**: `npx pyright src/` (0 errors, 0 warnings).
5. **Gate 5 & 6 (Tests)**: Unit and integration tests covering the hardened schedulers and sandbox pass cleanly.
6. **Gate 7 (Docs)**: `venv\Scripts\python.exe scripts/generate_ast_docs.py --check`.
7. **Gate 8 (Smoke)**: `venv\Scripts\python.exe -m monika.interfaces.cli.main doctor --offline` -> `SYSTEM HEALTHY`.
8. **Gate 11 (Simulation)**: Comprehensive simulation in `scratch/verify_area3_simulation.py` proving:
   - Zero deadlock under 50 concurrent mixed read/write DB transactions.
   - Non-blocking cron task dispatch and active watchdog hung-task recovery.
   - Successful trigger fire with eager-loaded analysis relationships.
   - Complete blockage of AST sandbox escapes and RPC system tool execution.
   - Zero unclosed client session warnings during graceful shutdown.
