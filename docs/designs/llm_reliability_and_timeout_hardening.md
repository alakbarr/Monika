# LLM Reliability, Monotonic Timeout & Concurrency Hardening Specification

> **Status**: `Approved` (EGM Goldfish Audited via 4-worker `/swarm` `gemini-4-neon-xhigh`)
> **Date**: 2026-12-01
> **Primary Subsystems**: `core/config`, `core/primitives`, `application/agent/harness`, `application/analysis/tools`, `application/analysis/prefetch/news_digest`, `application/graph/nodes/debate`, `application/scheduler`, `infrastructure/auth`, `infrastructure/providers`

---

## 1. Purpose & Empirical Grounding

Live production-parity testing across all 7 critical LLM roles (`stage1_fundamental`, `stage2_per_asset_primary`, `debate_bear`, `debate_bull`, `debate_judge`, `news_classification`, `news_digest`) using actual `config/settings.yaml`, 25 rotating `GEMINI_API_KEYS`, and local Antigravity ACP Bridge v3.0.0 revealed 8 structural failure modes:

1. **Domain Wall-Clock Under-Allocation (`R1`)**: `harness.domain_budgets.trading.max_wall_clock_seconds = 180.0s` lacked thinking-level floors and per-role overrides, terminating `stage1_fundamental` (`antigravity/gemini-4-neon xhigh`) at Turn 3 (`305.5s`) and forcing downgrade to `fallback_1`.
2. **Turn vs Loop Deadline Coupling (`R2`)**: `TurnRunner` used `per_turn_timeout_seconds` (`360s`) as the total multi-turn loop deadline without an 80% wrap-up notice, mandatory-tool grace turn, or remaining-budget step clamping.
3. **Timeout Inversions (`R3`)**: ACP Bridge (`420s`), `first_chunk_timeout_seconds` (`180s` < `238.53s` buffered header wait), `AsyncOpenAI` read timeout, and `TurnLivenessWatchdog` (`stall=60s`, `timeout=480s`) had inverted inner/outer bounds.
4. **Antigravity Bridge Concurrency Contention (`R4`)**: `BUSY_WAIT_SEC = 2.0s`, `MAX_CONCURRENT_SESSIONS = 2`, `HOT_PATH_ROLES` eager failover/5s cap on thinking role `debate_judge`, 15s worker-recycle drain cap, and no in-process per-HTTP-turn queue caused immediate HTTP `429 antigravity_bridge_busy` on the 3rd concurrent request (`3.8s`).
5. **`DenialCircuitBreakerGuard` Dead-End (`R5`)**: A single parallel batch of read-only tool errors tripped the breaker permanently and blocked mandatory terminal submission (`submit_fundamental_brief`).
6. **Turn-1 Prefetch Thinking Downgrade (`R6`)**: `TurnRunner` passed only `ctx.called_tools` (omitting `ctx.prefetch_tools`) to `apply_turn_thinking_budget`, causing `stage2_per_asset_primary` (`xhigh`) to execute Turn 1 at `thinking=low (1024)` despite 66k-token prefetched context.
7. **Gemini 503 Storm & Decision Timeout Mismatch (`R7`)**: `execute_with_gemini_lease` lacked an overall loop deadline and consecutive-503 cap/jittered backoff (risking `slot_timeout=30s` opening the global `gemini` `ProviderCircuitBreaker`), while `FallbackClientWrapper.decide` and `_decision_batch.py` hardcoded `timeout=15.0`.
8. **News & Debate Outer Timeout Gaps (`R8`)**: `NewsWatcher` `watcher_timeout_seconds=90s < max_pass_seconds=120s`, 8 untimeouted LLM calls across `classification.py` and `verification_escalation.py`, `NewsClassificationConfig.batch_size=25` shadowing `task_roles.news_classification.batch_size=10`, and `resolve_debate_timeout=600s == slot_timeout=600s` starving `fallback_1`.

---

## 2. Safety & Architecture Invariants

- **Mechanical Fortress Untouched (`AGENTS.md` §1)**: Zero changes to `RiskGate`, `TradeProposal.MAX_PROPOSAL_AGE_SECONDS` (`300s`), `paper_trading.enabled: true`, `POST /api/v1/kill`, or MQL5 `AIAgent_EA.mq5`.
- **Fail-Closed Circuit Breaker**: When `DenialCircuitBreakerGuard` is tripped, `submit_fundamental_brief` (+ aliases) is permitted, and `submit_asset_analysis` (+ aliases) is permitted **ONLY** when `decision == "wait"`; `BUY`/`SELL` and missing-decision calls remain strictly rejected.
- **Clean Architecture (`.importlinter`)**: Single pure wall-clock resolution helper lives in `monika.core.config.role_wall_clock` (importable by both `application` and `infrastructure`), and terminal submission tool constants live in `monika.core.primitives.constants`.
- **800-LOC & 100% Honest Branch Coverage**: All touched modules stay strictly below 800 lines with 100% statement+branch coverage and zero `# pragma: no cover`.

---

## 3. Strict Monotonic Timeout & Queue Architecture

### 3.1 Strict `Inner < Outer` Hierarchy
- **Antigravity Reasoning Turn**:
  `ACP DEFAULT_TIMEOUT_SEC (450s)` < `TurnRunner step_timeout (480s)` ≤ `first_chunk_timeout (480s)` < `TurnLivenessWatchdog (540s)` < `AsyncOpenAI timeout (780s = BUSY_WAIT 300s + ACP 450s + 30s)` < `safety_timeout (840s)`.
- **Multi-Turn Agentic Loop**:
  `80% wrap-up notice (WallClockBudgetManager)` < `wall_clock` < `loop_budget (wall_clock + 180s)` < `slot_timeout (loop_budget + 60s)`.
  - `stage1_fundamental`: wall `780s` → loop `960s` → slot `1020s`.
  - `stage2_per_asset_primary`: wall `480s` → loop `660s` → slot `720s` (bounded for quote freshness; `submission_bracket_validator` enforces live proximity & indicator staleness on non-`WAIT`).
- **Debate Judge (Single-Turn)**:
  `ACP (450s)` < `first_chunk (480s)` < `slot_timeout (600s)` < `resolve_debate_timeout (720s)` (leaves headroom for in-process queueing and `fallback_1`).
- **News Classification (Decision Model)**:
  `Decision per-call (20s)` < `slot_timeout (30s)` < `batch_timeout (45s)` < `max_pass_seconds (120s)` < `NewsWatcher watcher_timeout_seconds (150s)`.

### 3.2 Deadlock-Free Per-HTTP-Turn Antigravity Semaphore
- `AntigravityProvider.get_profile_semaphore(base_url, profile_id, max_concurrent)` maintains per-event-loop semaphores via `weakref.WeakKeyDictionary` with fail-closed clamping `max(1, min(4, int(...)))`.
- `AntigravityProvider.acquire_transport_slot(queue_timeout)` uses a `ContextVar` of currently held `(base_url, profile_id)` keys to guarantee re-entrancy/double-acquire safety.
- Pre-acquired **outside** execution timers at two boundaries:
  1. `slot_runner.py` for single-turn HTTP methods (`method_name not in ("run_agent", "run_agent_from_messages")`), outside `asyncio.wait_for(..., timeout=slot_timeout)`.
  2. `TurnRunner` per LLM step, outside `asyncio.timeout(step_timeout)` (releasing bridge slots during local DB/tool I/O).
- Universal safety net inside `AntigravityProvider._create_chat_completion`, where `X-Monika-Busy-Wait-Sec: "5"` is also injected **only** for zero-thinking `HOT_PATH_ROLES`.

### 3.3 Gemini 503 Resilience & `antigravity_bridge_busy` Isolation
- `execute_with_gemini_lease` tracks an overall `loop_deadline` and `consecutive_503` (0s delay on 1st 503; jittered exponential backoff `0.5–3.0s` clamped to deadline on 2nd–5th; breaks at cap 5 or `remaining <= 1.5s` when `timeout_seconds >= 2.0` to raise `APIStatusError(503)` before `slot_timeout` can trip the global `gemini` `ProviderCircuitBreaker`).
- `handle_slot_exception` intercepts `antigravity_bridge_busy` before `classify_error`/`HOT_PATH_ROLES`, retrying up to 2x (for non-zero-thinking roles) with clamped `retry_after` (`5–10s`) and skipping `ProviderCircuitBreaker`, `_candidate_skipper`, and long cooldowns on exhaustion.
