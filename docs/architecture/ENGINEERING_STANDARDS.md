# Monika Engineering Standards & Anti-Pattern Companion

> **Status**: Active Reference Companion to [AGENTS.md](../../AGENTS.md) v4.0 | **Last Updated**: 2026-12-20
> **Authority Notice**: All normative, binding rules live in `AGENTS.md`. This document provides concrete multi-stack patterns, bad-vs-good examples, the Canonical SSOT Lookup Table, the complete MUST DO / MUST NEVER DO playbook, and the Adversarial Diff Self-Review Rubric. It never overrides `AGENTS.md`.

---

## 1. Defense-in-Depth Governance Architecture

Monika enforces software engineering discipline across **4 independent layers** so correctness does not rely on memory or prose alone:

1. **Layer 1 — Always-Loaded Law (`AGENTS.md`, hard cap `≤22,000` bytes)**: Self-contained safety, truthfulness, workflow, and multi-stack engineering directives guaranteed never to truncate in agent context windows.
2. **Layer 2 — On-Demand Deep Reference (this document + `PRD.md` + `docs/adr/`)**: Detailed examples, SSOT lookup, and review checklists loaded when designing or auditing without bloating every prompt.
3. **Layer 3 — Fast Deterministic Mechanical Fortress (`<5s`)**:
   - `pyproject.toml`: Strict Ruff rules (including `RUF006`, `PLE`, `F602`, `PLW*`, `ASYNC*`, `S*`, `DTZ`, `B*`).
   - `.importlinter`: 21 Clean Architecture / Hexagonal boundary contracts.
   - `tests/architecture/test_layer_contracts.py`: 22 cached AST guards (layer smuggling, import cycles, ≤800 LOC, zero `*Mixin`, zero `# pragma: no cover`, zero `unittest.mock`/`PYTEST_CURRENT_TEST` in `src/`, financial math hygiene, sync-lock-over-await, unassigned `create_task`, test-honesty guards, single Alembic head, zero orphan Python modules).
   - `tests/architecture/test_engineering_ratchets.py`: 9 cross-stack ratchets (zero duplicate public classes, zero module-level `asyncio.*` primitives & frozen `WeakKeyDictionary` lock allowlist, monotonic `≤250 LOC` function ratchet, zero dead Rust C-ABI exports, zero unregistered Tauri commands & zero Tauri prod `.unwrap()`, Frontend `invoke()` ↔ Tauri command parity, Frontend ↔ Backend WebSocket route parity, zero orphan frontend modules, zero unsanitized frontend DOM sinks).
   - `tests/architecture/test_docs_parity.py`: `INDEX.md`/`STRUCTURE.md` sync, `AGENTS.md` byte-size cap, `GEMINI.md` import-only SSOT, and zero-drift verification of every repo path cited in `AGENTS.md`.
4. **Layer 4 — Behavioral & Production-Parity Gates**: 100% statement+branch coverage (Dual-OS Python + 22 ops scripts + Frontend V8 + Rust `llvm-cov`), Playwright E2E, Gate 11 Full-Pipeline Production-Parity Simulation, Hypothesis property tests, Tier-0 `mutmut >= 90%`, and independent Guardian watchdog.

---

## 2. Canonical SSOT Lookup Table

Before defining a new model, constant, helper, resolver, lock, or API client, look up the authoritative owner here:

| Domain / Concern | Authoritative SSOT Owner | Forbidden Alternative / Anti-Pattern |
|---|---|---|
| Trading Mode (`paper` vs `live`) | `resolve_trading_mode()` in `src/monika/core/config/trading_mode.py` | Raw `settings.get("paper_trading")` or duplicate boolean flags |
| Risk Defaults & Hard Limits | `src/monika/domain/risk/defaults.py` & `src/monika/domain/risk/risk_gate.py` | Local risk fallback constants, permissive `or 0.0`, shadow aliases |
| Position Sizing & Precision | `src/monika/domain/risk/position_sizing.py` (`Decimal(str(x))`, round DOWN) | Float lot math, `Decimal(float)`, rounding volume up |
| Dependency Injection & Ports | `ServiceContainer` (`src/monika/core/container.py`) + `src/monika/domain/ports/*` | Mutable module singletons (`_INSTANCE`/`_REGISTRY`), global `get_*_port()`, `-> Any` |
| Loop-Bound Async Concurrency | `src/monika/core/primitives/async_locks.py` (`LoopBoundAsync*`, `LoopBoundKeyedLocks`) | Module-level `asyncio.Lock()`, hand-rolled `WeakKeyDictionary` locks |
| Secret Redaction in Logs | `src/monika/core/security/log_redactor.py` + `logging.getLogger(__name__)` | Raw token/key logging, `print()` in non-CLI `src/` |
| Configuration & Env Parity | `src/monika/core/config/` ↔ `config/settings.example.yaml` ↔ `.env.example` ↔ Tauri seed | Undocumented config keys, reading `.env` directly in agents |
| REST API Backend ↔ Frontend | FastAPI `response_model` → `scripts/generate_openapi_types.py` → `frontend/src/types/openapi.ts` | Hand-maintained duplicate TS interfaces for backend endpoints |
| UI Design Tokens | `scripts/generate_design_tokens.py` | Hardcoded mismatched hex/spacing tokens across UI/CLI |
| Frontend HTTP Transport | `frontend/src/lib/apiClient.ts` | Ad-hoc `fetch(...)` bypassing auth/error/abort handling |
| Native Desktop/Mobile Bridge | `frontend/src/lib/nativeBridge.ts` ↔ `apps/monika-native/src-tauri/src/commands.rs` (`generate_handler![]`) | Unverified string `invoke()` names or unregistered `#[tauri::command]` |
| Rust Math Kernels | `src/monika/core/native/monika_core_rs/` ↔ `src/monika/core/native/rust_bridge.py` | Dead `extern "C" fn monika_*` exports or unverified Python divergence |
| MQL5 EA Watchdog | `src/monika/infrastructure/brokers/ea_bridge/AIAgent_EA.mq5` (`sync-ea`) | Stale `.ex5` or mismatched `ea_heartbeat.txt` `magic=<int>` |
| Codebase Map | Auto-generated `INDEX.md` & `STRUCTURE.md` (`scripts/generate_ast_docs.py`) | Hand-editing `INDEX.md` or `STRUCTURE.md` |

---

## 3. Ten Pillars: Concrete Bad vs Good Patterns

### Pillar 1 — SSOT, Typed Contracts & Anti-Split-Brain
- **BAD (Stringly-Typed Dict & Silent `getattr` Mismatch)**:
  ```python
  # Producer writes "risk_score"; consumer silently reads wrong key or stale attr
  payload: dict[str, Any] = {"risk_score": 0.42}
  score = payload.get("riskScore", 0.0)          # Silent 0.0 bug — pyright blind!
  cap = getattr(risk_cfg, "max_drawdown", None)  # Silent None after field rename!
  ```
- **GOOD (Shared Typed Contract & Direct Attribute Access)**:
  ```python
  @dataclass(frozen=True, slots=True)
  class RiskEvaluationPayload:
      risk_score: Decimal

  score = payload.risk_score       # Checked by pyright on every rename
  cap = risk_cfg.max_drawdown_pct  # Compile-time error if renamed
  ```

### Pillar 2 — Clean Architecture, Composition & Size Ceilings
- **BAD**: Adding a `FooMixin`, importing `sqlalchemy` inside `src/monika/domain/`, adding 60 lines to a 790-LOC file or 300-LOC function, or creating `_GLOBAL_CACHE: dict[str, Any] = {}` at module scope.
- **GOOD**: Extract a pure helper module (`<=800 LOC`, functions `<=100 LOC` / hard cap `<=250 LOC`), define a strictly typed `Protocol` in `src/monika/domain/ports/`, inject the implementation via constructor + `ServiceContainer` in `application/bootstrap`.

### Pillar 3 — Concurrency, Idempotency & Race-Safety
- **BAD (Cross-Loop Lock, Sync-Lock-Over-Await, TOCTOU, Unprotected PG IntegrityError)**:
  ```python
  _LOCK = asyncio.Lock()  # Fails across event loops in Python 3.14!

  async def submit(order_id: str) -> None:
      if await repo.exists(order_id):  # TOCTOU: two coroutines pass simultaneously!
          return
      with sync_threading_lock:        # Deadlocks event loop across await!
          await broker.place_order(order_id)
  ```
- **GOOD (`LoopBoundKeyedLocks`, Atomic Critical Section, PG16 `SAVEPOINT` Parity)**:
  ```python
  _ORDER_LOCKS = LoopBoundKeyedLocks()

  async def submit(order_id: str) -> None:
      async with _ORDER_LOCKS.acquire(order_id):
          async with session.begin_nested():  # SAVEPOINT keeps PG16 tx healthy on conflict
              inserted = await repo.insert_idempotency_key_if_absent(order_id)
          if not inserted:
              return
      async with asyncio.timeout(10.0):  # Never hold in-memory lock across external broker I/O
          await broker.place_order(order_id)
  ```
- **Frontend React 19 — GOOD (`AbortController` + In-Flight Submit Guard)**:
  ```tsx
  useEffect(() => {
    const controller = new AbortController();
    void api.getPositions({ signal: controller.signal }).then((res) => {
      if (!controller.signal.aborted) setPositions(res);
    });
    return () => controller.abort();
  }, []);
  ```
  Critical actions (submit order, close position, approve, kill) disable/guard via an `inFlightRef` ref-mutex (not just async React state!) so rapid double-clicks cannot fire two requests before re-render.

### Pillar 4 — End-to-End Wiring & Delete-on-Replace
- Trace **every** new artifact from an active entrypoint to its observable runtime effect before declaring done.
- When refactoring or replacing any component, FFI wrapper, script, or config key, delete the superseded code in the same commit (`git grep -n` confirms zero remaining callers).

### Pillar 5 — Financial Safety & Fail-Closed Invariants
- **BAD**: `price = tick.bid or 0.0`; `lots = round(raw_lots, 2)`; `now = datetime.now()`.
- **GOOD**: Reject if `tick is None or not math.isfinite(tick.bid) or tick.bid <= 0`; compute in `Decimal(str(x))`; quantize volume **DOWN** (`ROUND_DOWN`) to symbol `volume_step`; use `datetime.now(UTC)`.

### Pillar 6 — Trust Boundaries, Rust & Tauri Safety
- Python: narrow `except`, `logger.exception(...)`, re-raise `asyncio.CancelledError`, redact via `log_redactor`, `asyncio.timeout(...)` on external I/O.
- Rust C-ABI: validate non-null pointers, `len > 0`, valid window bounds before `slice::from_raw_parts`, return `-1` on invalid input, zero panics across FFI.
- Tauri Rust: zero `.unwrap()` on runtime paths; propagate typed errors via `Result<T, String>` / domain error enum; register every `#[tauri::command]` in `generate_handler![]`.
- Frontend: zero `dangerouslySetInnerHTML`, `.innerHTML =`, `.outerHTML =`, or `document.write(`.

### Pillar 7 — Full-Path Root-Cause Trace (No Symptom Patching)
- Never edit after reading a single isolated snippet. Trace the full lifecycle:
  `Ingress / Trigger -> Validation -> State / Lock / DB -> Execution / Side Effect -> Recovery / Shutdown -> UI / Telemetry`.
- Run the **Pre-Edit 6-Point Design Gate** (`AGENTS.md` §4.3) even for small bug fixes.

### Pillar 8 — Honest Testing & Production-Parity Simulation
- Reproduction test first (must fail before fix, pass after fix).
- Assert business outcomes (orders, balances, DB rows, rejections), not mock call counts.
- Run Gate 11 full-pipeline simulation (`SimulatedBrokerAdapter` / `PointInTimeBacktestEngine`) whenever touching strategies, execution, sizing, risk, or feeds.

### Pillar 9 — Cross-Stack Atomic Sync
- Update schema + migration (`upgrade()` & `downgrade()`) + Pydantic + `settings.example.yaml` + `.env.example` + OpenAPI (`generate_openapi_types.py`) + Design Tokens + `INDEX.md`/`STRUCTURE.md` (`generate_ast_docs.py`) + `PRD.md` in one coherent commit.

### Pillar 10 — Diff Hygiene & Honest Reporting
- Zero suppressions (`# noqa`, `# type: ignore`, `# pragma: no cover`, `cast()`).
- Record exact baseline, run gates sequentially on ≤16 GB hosts, report verbatim output and explicit `NOT VERIFIED` items.

---

## 4. Adversarial Diff Self-Review Rubric (Run Before Every Commit)

Before `git commit`, read `git diff` critically and answer **all 12 questions**:

1. **Duplicate / SSOT**: Did I introduce any new class, enum, constant, helper, or resolver whose concept already exists?
2. **Split-Brain / Dual-Path**: Is there any state now stored in two places, or an old `v1` path left alive beside `v2`?
3. **Key / Name Mismatch**: Did I introduce any raw `dict[str, Any]` key, `getattr("const")`, frontend `invoke("...")`, or `/ws/...` string that isn't shared or mechanically verified?
4. **Architecture & Size**: Did every touched module stay `≤800 LOC`, every new function stay `≤250 LOC` (ideally `≤100`), zero `*Mixin`, zero new global mutable singletons, and zero layer violations?
5. **Wiring & Deletion**: Is every new file/function/export/command/component reachable from a real runtime entrypoint, and did I delete all superseded code?
6. **Concurrency & Races**: Could two coroutines, threads, browser clicks, or restarts race here (TOCTOU, missing `LoopBoundAsync*`, lock held across external I/O, missing `SAVEPOINT`/`FOR UPDATE`, missing `AbortController` or ref-mutex)?
7. **Fail-Closed & Financial**: What happens if any price, equity, spread, stop distance, or broker response is `None`, `0`, `-1`, `NaN`, `Inf`, stale, or times out? Does volume round DOWN?
8. **Error & Cancellation**: Did I swallow any `Exception` or `asyncio.CancelledError`, leak secrets in logs, or omit `asyncio.timeout(...)`?
9. **Test Honesty**: Would my new tests actually fail if my production fix were reverted? Did I avoid mocking the unit under test, private-symbol patching, `time.sleep`, and tracked-path writes?
10. **Cross-Stack Contracts**: Are `INDEX.md`, `STRUCTURE.md`, `openapi.json`/`openapi.ts`, design tokens, `settings.example.yaml`, `.env.example`, and `PRD.md` 100% synced?
11. **Suppressions & Scope**: Zero new `# noqa` / `# type: ignore` / `# pragma: no cover` / `cast()` and zero unrelated drive-by edits?
12. **Clean Tree**: Is `git status --short` free of `.coverage*`, temp DBs, or `scratch/` leaks?
