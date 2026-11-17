# EGM-021: Hybrid 8-Asset Profile-B Safety Calibration & Parallel Antigravity ACP (Option 3)

> **Status:** `Implemented` (Goldfish Audits Complete, Owner Decisions Confirmed, All Gates & Gate 11 Verified `2026-11-18`)
> **Confirmed Owner Decisions:**
> 1. Keep `asset_universe` = `CLASSIC_ASSET_UNIVERSE` (8 assets) **AND** retain Tier-2 `quant_universe_file: config/universes/us_equities_303.json` (`connors_rsi2_equity: true`, `slot_decay_weights`, `us_equity_max_concurrent: 12`).
> 2. Allow `XAUUSD` up to `3.0%` (`metals_risk_multiplier: 1.5`), strictly blocking double-compounding (`3.45%–3.75%`) and strictly capping FX/Oil/BTC/Equities `<= 2.0%` (`dynamic_risk_max_pct`).
> 3. Antigravity 7-role split: `gemini-4-hydrogen` (`xhigh`) on `stage1_fundamental` & `debate_judge`; `gemini-3.8-flash` on Stage 2 (`high`/`medium`) & `news_digest*` (`thinking: none`); clean fallback chain `gemini-3.5-flash-lite` -> `gemini-3.1-flash-lite` -> `openrouter/free`.
> 4. Enable `trading.paper_trading.enabled: true` (`force_live_override: false`) until paper graduation passes, update `PRD.md`, repair `data/cron_schedules.json`, and run kill-switch pause recovery.
> **Supersedes / Extends:** [Antigravity Bridge ACP Hardening](antigravity_bridge_acp_hardening.md) (`Option 3` concurrency upgrade), [Multi-Asset Quantitative Strategy Profiles](multi_asset_quant_profiles.md) (Hybrid 8-Asset Risk Governance)
> **Scope:** `scripts/antigravity_bridge_server.py`, `src/monika/infrastructure/providers/antigravity_provider.py`, `src/monika/application/analysis/prefetch/news_digest/generation.py`, `src/monika/application/execution/service/executors/{analysis_preflight,analysis_submission,preplanned_executor}.py`, `src/monika/application/graph/nodes/risk_gate_node.py`, `src/monika/domain/risk/{position_sizing,portfolio_correlation_gate}.py`, `src/monika/domain/risk/evaluators/portfolio_checks.py`, `src/monika/core/config/{settings,schemas}.py`, `src/monika/infrastructure/ml/timesfm_engine.py`, `config/settings.yaml`, `PRD.md`, `docs/architecture/OVERVIEW.md`
> **Note on Operational Commit Split (`AGENTS.md` §6):** `data/cron_schedules.json` repair (`cot_scan`), live pause recovery (`manual_trading_paused` / `risk_state`), and MT5 backfill are handled separately with explicit owner confirmation rather than bundled into core feature commits.
> **Safety Anchor:** Strictly preserves Mechanical Fortress (`RiskGate`), fail-closed sizing/concentration invariants, `Decimal` precision, paper-trading governance, non-blocking event loop, and `/api/v1/kill` responsiveness (`PRD.md`, `AGENTS.md` §1).

---

## 1. Problem Statement & Empirical Baseline Evidence

The repository owner requested two coupled runtime behaviors before resuming 24/7 operation:
1. **Execution Mode, Universe & Risk:** Keep **`decision_mode: hybrid`**, restore **`asset_universe` to the 8 classic multi-asset symbols** (`CLASSIC_ASSET_UNIVERSE`: `XAUUSD`, `EURUSD`, `GBPUSD`, `USDJPY`, `AUDUSD`, `XTIUSD`, `BTCUSD`, `XBRUSD`), and **align risk parameters with `profile_b_optimal`** (`risk_percent_per_trade: 2.0`, `max_portfolio_heat_pct: 21.5`, `max_daily_drawdown_percent: 10.5`, `max_weekly_drawdown_percent: 18.0`, `max_concurrent_positions: 14`, `max_daily_trades: 30`, `metals_risk_multiplier: 1.5`, `max_risk_amount_usd: null`, `dynamic_risk_scaling: false`), **proven genuinely safe via comprehensive verification**.
2. **LLM Concurrency (Option 3):** Upgrade the local `agy acp` HTTP bridge (`scripts/antigravity_bridge_server.py`) from strict single-lock serialization (`N=1`) to bounded parallel session workers (`--process-per-session`, `N=2`) with safe overflow failover and clean Lite/Free fallback routing (`gemini-3.5-flash-lite` / `gemini-3.1-flash-lite` via `GEMINI_API_KEYS`, `openrouter/free` fallback).

### 1.1 Empirical Findings From Live PostgreSQL, Code Audit & Goldfish Reviews (`2026-11-17`)

1. **Why Profile B Raw Risk Needs Hardening on the 8 Classic Assets:**
   - **No `slot_decay_weights` protection:** In `profile_b_optimal`, 12 of 14 slots are 303 US equities decayed by `[1.0, 0.85, ..., 0.28]` (`~1.0%` average equity risk). On the 8 classic assets (`is_equity_cfd_symbol == False`), zero slot-decay applies; every trade enters at full `2.0%+` risk.
   - **Compounding risk leaks (`3.45%–4.0%` per trade):**
     - `analysis_preflight.py:932` pre-multiplies `risk_percent_override = base_risk_pct * analysis_risk_multiplier` (concordant `1.15`–`1.25`, LLM up to `2.0`), then `L1007` passes `slot_decay_multiplier = metals_risk_multiplier (1.5)` into `PositionSizer.calculate_with_session` (`position_sizing.py:312`), yielding **`3.45%`** (`$345/$10k`) on one `XAUUSD` trade (`3.75%` at `1.25x`). Furthermore, LLM-only trades can emit `risk_multiplier` up to `2.0` (`4.0%`), non-quant `EURUSD`/`BTCUSD` trades expanded to **`2.20%`** under positive dynamic regime/TimesFM skew (`position_sizing.py:337-377`), and `orthogonal_multi` (`edge_strategy_runner.py:429-439`) allows `asia_brk_metals` + `metals_donchian_trend` on `XAUUSD` simultaneously (`6.0%` single-symbol exposure).
     - `risk_gate_node.py:243-252` pre-sizes `RiskGate.evaluate_proposal` using baseline `PositionSizer` without `risk_percent_override` or `slot_decay_multiplier`, creating pre-gate vs execution sizing mismatch.
   - **Concentration & Paper-Mode Exposure Blind Spots:**
     - Live 30d DB correlations (`as_of 2026-11-12`): **`XTIUSD`/`XBRUSD` = `0.971`**, **`EURUSD`/`GBPUSD` = `0.943`**, **`GBPUSD`/`USDJPY` = `-0.624`**, **`XAUUSD`/`XBRUSD` = `-0.622`**.
     - `EdgeStrategyRunner` routes symbol-by-symbol (`edge_strategy_runner.py:233`) through `reactive_risk_gate_node` (`risk_gate_node.py:95`), so `filter_correlated_proposals()` only inspects a 1-item batch each call and queries ONLY `Position` (`portfolio_correlation_gate.py:77-83`). Likewise `portfolio_checks.py:425-428` (`_check_correlation`) queries ONLY `Position`. In paper mode (`PaperTracker.open_paper_trade`, `paper_tracker.py:318-341`), NO `Position` row exists — only `PaperTradeRecord(status="open")` and in-flight `Order`s — so open paper trades are invisible to both correlation and concentration gates! Additionally, `_EXECUTION_LOCK` (`analysis_submission.py:230-298`) re-checks `max_concurrent_positions` (`14`) but not group/USD concentration.
     - `_get_usd_directional_delta` (`portfolio_correlation_gate.py:35-51`) counts BUY `XTIUSD`/`XBRUSD`/`BTCUSD` as `-1` USD, distorting FX USD concentration checks when oil or BTC is open; and `DynamicCorrelationMatrix._is_fused` (`correlation_matrix.py:121-128`) latches permanently once 3 correlated positions hit `edge_density >= 0.32` until dropping `<= 0.18`.
   - **Monte Carlo Risk-of-Ruin comparison (`10,000 runs x 250 trades`, realistic 52% WR / 1.6 RR FX/Commodity distribution):**
     - Profile B original US Equities (`WR=64.6%`, avg decayed risk `1.1%`): `P(>25% DD) = 0.05%`, `P(>40% DD) = 0.00%`, `Median MaxDD = 9.3%`.
     - Classic 8 Uncapped (`2.0%` FX + `3.45%` XAU + `4–5` correlated slots): `P(>25% DD) = 63.34%`, `P(>40% DD) = 11.11%`, `Median MaxDD = 27.6%`, `P95 MaxDD = 45.2%`.
     - Classic 8 Hardened (no double-compounding + `<=3` correlated cap): `P(>25% DD) = 24.29%`, `P(>40% DD) = 1.08%`, `Median MaxDD = 20.2%`, `P95 MaxDD = 33.2%`.
   - **Classic-8 Data & Strategy Coverage + Startup Blockers:**
     - All 8 symbols have deep DB OHLCV history (`W1`: 502, `D1`: 1400, `H4`: 4501, `H1`: 9006–9134 through `2026-11-12`) and non-toxic `VALIDATED` quant strategies on `XAUUSD`, `GBPUSD`, `USDJPY`, `AUDUSD`, `BTCUSD`, `XBRUSD`, while `EURUSD` & `XTIUSD` route primarily via Stage 2 LLM / hybrid signals due to `TOXIC_PAIRS`.
     - `analysis_preflight.py:170-185` scopes paper-graduation queries strictly to Equity/Metals strategy IDs whenever `strategy_profile != "ai_only"`, ignoring Classic-8 trades.
     - `config/settings.yaml:33-35, 345` has `trading.paper_trading.enabled: false`, `auto_execute: true`, and `force_live_override: true` (overriding root `paper_trading.enabled: true` via `settings.py:288-292`) with `5 < 50` closed paper trades (`StartupChecker._check_paper_trading_gate` fails `ok=False`), alongside active flash-crash/manual pause (`manual_trading_paused` / `risk_state id=39`).

2. **Why Option 3 ACP Bridge & Supporting Configs Need Hardening:**
   - **ACP Worker Lifecycle & FIFO Reordering (`scripts/antigravity_bridge_server.py`):**
     - `L1022-1024` calls `session_q.put(upd_params)` when `rpc_waiter.get()` times out, reordering streaming tokens out of FIFO order.
     - Under `N=2` (`--process-per-session`), `ensure_ready()` (`L802-804`), `probe_auth_session()` (`L831-876`), and single-turn error/cleanup paths (`L1009, 1015, 1066, 1080`) call `self.shutdown()` / `recycle_if_epoch()` unconditionally and can kill healthy sibling turns; `_handle_server_request` replies run on `_stdout_reader_loop` (`L647`), risking bidirectional pipe deadlock on `_write_lock`.
   - **Streaming Timeout Amplification (`antigravity_provider.py`, `fallback_wrapper.py`, `news_digest/generation.py`):**
     - `AntigravityProvider.supports_non_streaming` is `True` (`antigravity_provider.py:33`), causing `FallbackClientWrapper._handle_timeout_failure` (`fallback_wrapper.py:841-860`) to fire a second 25s non-streaming request on timeout and trip `ProviderCircuitBreaker` (`FAILURE_THRESHOLD=3`) across all 7 Antigravity roles.
     - `news_digest/generation.py:646-652` launches 8 concurrent `asyncio.gather` calls with no semaphore, saturating shared `_slot_cooldowns` on overflow.
   - **Model Catalog, Fallbacks & TimesFM Config:**
     - `gemini-4-hydrogen` is absent from `llm.model_catalog` (`settings.yaml:1850-1868`), which fails `test_all_task_role_models_exist_in_catalog()` and `StartupChecker._check_model_roles()`.
     - Antigravity roles still route fallbacks to `gemini:gemini-3.8-flash` (5 RPM) and paid OpenRouter models (`gemini-4-argon`, `glm-5.3-flash`, `fallback_4..9` chains). `news_digest` / `news_digest_macro_overview` are in `_ZERO_THINKING_SET` (`role_profiles.py:101-102`) and must retain `thinking: none, thinking_budget: 0`.
     - `timesfm` lives under `trading.timesfm` while `timesfm_engine.py:179,220`, `intelligence_checks.py:73`, `doctor.py:282`, `daemon_ctrl.py:646`, `trailing_stop_manager.py:350`, and `monitors.py:470` read root `settings.get("timesfm", {})`. `sidecar_url` collides on Guardian port `8001` (`settings.yaml:292`), and `device: cuda` lacks local CUDA.

---

## 2. Target Architecture

### 2.1 Pillar 1 — Antigravity ACP Option 3 (`N=2` Parallel + Bounded Concurrency + Clean Fallbacks)

1. **`scripts/antigravity_bridge_server.py` (Minimal Primitives, Zero Cross-Kill):**
   - **Worker Flag:** Spawn `agy.exe acp --include-default-customizations=false --gemini-dir <isolated_dir> --sandbox --stdio --process-per-session`.
   - **Standard-Library Concurrency & Admission (`BridgeState`):**
     - Replace `execution_lock` with **`execution_sem = threading.BoundedSemaphore(MAX_CONCURRENT_SESSIONS)`** (`ANTIGRAVITY_MAX_CONCURRENT`, default `2`, clamped `1..4`) and optional **`admission_sem = threading.BoundedSemaphore(MAX_CONCURRENT_SESSIONS + MAX_QUEUE)`** (`ANTIGRAVITY_MAX_QUEUE`, default `4`, clamped `0..16`, acquired non-blocking -> immediate `429 antigravity_bridge_busy` when saturated; always released in `finally` before any early returns).
     - Tune **`ANTIGRAVITY_BUSY_WAIT_SEC` to `120.0s` default (clamped `0.5..240.0s`)** for queued requests (empirically required by Gate 11 live `agy.exe --process-per-session` runs where real thinking turns take `~60–90s`, so admitted queue slots `3..6` wait through one active turn instead of premature `429` downgrade, while `>6` requests still shed in `<10ms` via `admission_sem.acquire(blocking=False)` and stay within `FallbackClientWrapper` `180s..900s` / `first_chunk_timeout=300s` budgets with `Retry-After: 5` -> `RATE_LIMIT_MODEL`), without manual `_queue_lock` / `_queued_requests` polling.
     - Preserve `MIN_SPACING_SEC = 1.5s` and `SPACING_JITTER_SEC = 0.5s` anti-ban inter-start pacing: check `auth_halted` and cooldowns *before* pacing; inside `execution_sem`, atomically reserve `next_start_mono` under `_STATE.state_lock`, release lock, then sleep the remaining delta outside all locks.
   - **Single Turn Event Queue (Eliminates FIFO Bug):**
     - Replace dual `(rpc_waiter, session_q)` polling at `L1019-1028` with one per-turn `queue.Queue` receiving tagged tuples `("update", params)`, `("rpc", msg)`, and `("eof", None)` directly from `_stdout_reader_loop`, deleting `session_q.put(upd_params)` outright and processing chunks in exact wire order.
   - **Atomic `_active_turns` + `_recycle_pending` + Non-Blocking Server Replies:**
     - Offload `_handle_server_request` RPC replies off `_stdout_reader_loop` onto a dedicated daemon/executor write path so `_stdout_reader_loop` never blocks on `_write_lock`.
     - Manage `(_proc, _epoch, _active_turns, _recycle_pending)` atomically under `_lifecycle_lock` + `threading.Condition(_lifecycle_lock)` across **`ensure_ready` (`L802`), `run_turn` (`L915`), `probe_auth_session` (`L831`), `shutdown`, and `recycle_if_epoch`**:
       - Increment `_active_turns` inside `_lifecycle_lock` before returning `proc` in `run_turn()` and `probe_auth_session()`, and decrement in `finally`.
       - When `self._requests_served >= self._max_requests`, set `_recycle_pending = True`; new `run_turn` admissions wait on `_lifecycle_cond` while `_recycle_pending` drains (`_active_turns -> 0`) before one thread respawns `proc` cleanly (`0` infinite bounce starvation).
       - Never call `recycle_if_epoch(epoch)` on single-session `499`/`504`, client socket `BrokenPipeError` in `on_chunk`, or transient `session/close` timeouts: send `_cancel_session(proc, sid)` + `_close_session(proc, sid)` for that `sid` only. Only set `_recycle_pending = True` or respawn when `_proc.poll() is not None` or stdio pipe writes fail (`BrokenPipeError`).
     - Pass optional `model_id` into `_map_rpc_error` (`L750`) so `session/new`/`session/set_model` errors attribute model family cooldowns accurately.
   - **Read-Only `/v1/health`:** Keep existing contract unchanged plus additive `max_concurrent` and `active_sessions` (read under locks).

2. **Client-Side Timeout & Burst Alignment (`antigravity_provider.py`, `news_digest/generation.py`, `config/settings.yaml`):**
   - Set **`AntigravityProvider.supports_non_streaming = False`** (`antigravity_provider.py:33`, restoring the original `antigravity_bridge_acp_hardening.md` contract so timeouts never trigger duplicate 25s non-streaming requests against the saturated bridge).
   - Bound concurrent `asyncio.gather` dispatch in **`news_digest/generation.py:646-652`** with `asyncio.Semaphore(2)` when targeting Antigravity/local roles so 8-currency digests flow cleanly through `N=2` + `admission_sem(6)` without triggering `429` shared `_slot_cooldowns` stampedes.
   - Set **`trading.parallel_max_concurrency: 2`** in `config/settings.yaml` (aligned with `N=2` so 8-asset Stage 2 runs in 4 clean parallel pairs).
   - Update `llm.model_catalog` in `config/settings.yaml` (and `settings.example.yaml`) to include `gemini-4-hydrogen` / `gemini-4-hydrogen-antigravity` alongside `gemini-3.8-flash-antigravity`.
   - On the 6 non-clean Antigravity roles (`stage1_fundamental`, `stage2_per_asset_primary`, `stage2_per_asset_secondary`, `debate_judge`, `news_digest`, `news_digest_macro_overview` — `stage2_session_trigger` already uses lite/free):
     - Set `primary` per Owner Gate (`gemini-3.8-flash` vs `gemini-4-hydrogen`), preserving existing thinking tiers (`high` on `stage1_fundamental`, `medium` on Stage 2/Judge, `none` / `thinking_budget: 0` on `_ZERO_THINKING_SET` roles `news_digest` & `news_digest_macro_overview`).
     - Update BOTH model keys (`fallback_1..3`) and nested `provider` dict (`primary: antigravity`, `fallback_1: gemini`, `fallback_2: gemini`, `fallback_3: openrouter`) to `gemini-3.5-flash-lite` -> `gemini-3.1-flash-lite` -> `openrouter/free`, and explicitly delete `fallback_4..9` keys so stale paid/5 RPM routes never fire. Keep `antigravity.max_retries: 0`. Keep `config/settings.example.yaml` clean-install safe (`antigravity.enabled: false`, `ai_only`).

---

### 2.2 Pillar 2 — Mechanical Fortress Hardening for Hybrid 8-Asset Profile-B Risk

1. **Canonical Single-Place Risk Multiplier & Ceiling Enforcement (`PositionSizer` + `analysis_preflight.py` + `risk_gate_node.py`):**
   - **Rule:** Re-use existing config knob **`trading.risk.dynamic_risk_max_pct`** (`schemas.py:46`, `settings.yaml:93`, `2.0` under Profile B) as the authoritative single-trade base risk ceiling whenever `dynamic_risk_scaling` is `false` (or strictly cap upward multipliers cleanly in one place).
   - **`analysis_preflight.py:914-933 & 1006-1013`:** Stop pre-multiplying `risk_percent_override = risk_percent_override * clamped_mult` before `PositionSizer` AND stop passing `slot_decay_multiplier` on top of an already-boosted `risk_percent_override`:
     - Pass base `risk_percent_override = base_risk_pct`, `signal_risk_multiplier = clamped_mult`, and `slot_decay_multiplier = slot_decay_mult` cleanly to `PositionSizer.calculate_with_session(...)`.
     - Include `london_gold_breakout` (validated Classic-8 `XAUUSD` strategy) alongside profile strategies only if `metals_risk_multiplier` is active per Owner Gate; if `orthogonal_multi` signals trigger simultaneously on one symbol, enforce symbol-level max combined risk <= single-trade ceiling (`max_risk_per_symbol` / `no_duplicate_symbol` per-symbol aggregate check in RiskGate!).
   - **`PositionSizer` (`position_sizing.py:301-462` & sync `calculate` `L763-805`):** Resolve `configured_base = self._current_risk_percent()` and `max_pct_cap = float(risk_cfg.get("dynamic_risk_max_pct") or configured_base)` cleanly inside `PositionSizer`:
     - Apply `< 1.0` downward scaling (`connors_rsi2_equity` `slot_decay_multiplier < 1.0`, `VIX` defensive, `EVT` tail risk, `streak_loss`, `churn`, `signal_risk_multiplier < 1.0`, `regime < 1.0`) unconditionally and multiplicatively (capital preservation never attenuated).
     - Apply upward boosts (`signal_risk_multiplier > 1.0`, `slot_decay_multiplier > 1.0`, `regime > 1.0`, `TimesFM skew > 1.0`) WITHOUT compounding on top of each other: compute `effective_boost = max(signal_mult_gt1, slot_mult_gt1)` and clamp the final pre-sizing FX/Energy/Crypto risk% to `min(..., max_pct_cap)` when `not dynamic_risk_scaling` (while permitting up to `max_pct_cap * metals_risk_multiplier` strictly for Metals ONLY if Owner selects `metals_risk_multiplier = 1.5`). Parity-align `calculate()` and pass `risk_percent_override` + `slot_decay_multiplier` in `risk_gate_node.py:243-252` so pre-gate matches execution sizing.
     - Note existing tests: verify against `tests/risk/test_position_sizing.py`, `test_fase4_fortress_and_exits.py`, and `tests/analysis/test_signal_arbitrator_timesfm.py`.

2. **Paper-Aware Exposure Collection & Non-Breaking Concentration Guard (`portfolio_correlation_gate.py`, `portfolio_checks.py`, `analysis_submission.py`, `preplanned_executor.py`):**
   - **Shared Pure Domain Helpers (`portfolio_correlation_gate.py`, keeping `.importlinter` clean):**
     - Deduplicate `GROUP_POSITION_LIMITS` (`L25-32`) vs `eff_group_limits` (`L101-109`) into one helper resolving config-aware caps (`USD_MAJORS: 3`, `METALS: metals_max_concurrent`, `US_EQUITIES: us_equity_max_concurrent`, `ENERGY: 1`, `CRYPTO: 1`, `INDICES: 2`, `OTHER: 2`).
     - In `portfolio_optimizer.py` / `instrument_identity.py`: map canonical broker oil/metals aliases (`USOIL`, `UKOIL`, `WTI`, `BRENT`, `GOLD`) cleanly so broker aliases cannot fall into unbounded `"OTHER"`.
     - Fix `_get_usd_directional_delta`: restrict non-neutral USD delta counting strictly to FX currency pairs (plus optional Gold FX proxy, excluding `ENERGY` `XTIUSD`/`XBRUSD` and `CRYPTO` `BTCUSD` so oil/crypto trades never distort or hide G10 USD directional exposure).
     - Extract `check_single_proposal_concentration(...)` taking already-fetched open positions + candidate `(symbol, direction)`.
   - **Paper vs Live Query Routing (`B2` Fix — Preserving Mock Tests):**
     - Match `execution_checks.py:489-515`: when `is_paper is True`, collect open `PaperTradeRecord(status="open")` + active `Order`s (`ACCEPTED`, `SUBMITTED`, `INTENT_COMMITTED`, `PARTIALLY_FILLED`); when `is_paper is False`, collect `Position(status="open", is_paper=False)` + active live `Order`s; when `is_paper is None`, query ONLY `Position(status="open")` (single query, preserving `tests/risk/test_risk_gate.py`'s `_setup_mock_session` mock behavior). Also update `risk_gate_node.py:93` to read `get_paper_trading_config(sched_settings)`.
   - **Ordering & Safe Attribute Access (`B1` Fix):**
     - Inside `RiskGate._check_correlation()` (`portfolio_checks.py:403-572`), read `self.correlation_limit` safely via `int(getattr(self, "correlation_limit", 3) or 3)`.
     - Execute continuous `DynamicCorrelationMatrix` and `correlated_exposure > eff_corr_limit` checks **FIRST** (preserving `tests/risk/test_risk_gate.py:183-204`'s `"Correlated exposure limit exceeded"` assertion), and run `check_single_proposal_concentration(...)` immediately **AFTER** `L570` (or as fallback check), blocking `XTIUSD`+`XBRUSD` (`ENERGY: 1`) and excess `USD_MAJORS` / net USD exposure even when rolling correlation is temporarily below threshold or on single-symbol `EdgeStrategyRunner` calls!
     - Re-run `check_single_proposal_concentration(...)` inside `_EXECUTION_LOCK` (`analysis_submission.py:230-298` and `preplanned_executor.py:507-551`) right alongside `max_concurrent` so concurrent executions cannot race past group/USD caps.
   - **Clear `scope_to_profile` Graduation Filter (`analysis_preflight.py:170-185`):** Only restrict `PaperTradeRecord` graduation counting to equity/metals strategy IDs when `decision_mode == "quant_profile"` — in `hybrid` mode across the 8 classic assets, count all closed paper trades cleanly.

3. **8-Asset Hybrid + Profile-B Config Calibration (`config/settings.yaml`):**
   - `trading.asset_universe`: `["XAUUSD", "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "XTIUSD", "BTCUSD", "XBRUSD"]`
   - `trading.decision_mode`: `"hybrid"`
   - `trading.strategy_profile`: Owner-confirmed explicit classic-8 override (note `StrategyProfileService.apply_profile("profile_b_optimal")` overwrites to Equities if manually invoked later).
   - `trading.quant_universe_file`: per Owner Gate fork (`null` + `connors_rsi2_equity.enabled: false` + `slot_decay_weights: null` Recommended, vs keeping `us_equities_303.json`).
   - `trading.risk`: Aligned with Profile B (`risk_percent_per_trade: 2.0`, `dynamic_risk_scaling: false`, `dynamic_risk_max_pct: 2.0`, `max_risk_amount_usd: null`, `max_daily_drawdown_percent: 10.5`, `daily_drawdown_limit: 10.5`, `max_weekly_drawdown_percent: 18.0`, `max_portfolio_heat_pct: 21.5`, `max_concurrent_positions: 14`, `max_daily_trades: 30`, `metals_max_concurrent: 2`, `metals_risk_multiplier`: Owner-selectable `1.0` [Recommended 2.0% uniform] vs `1.5` [3.0% capped Gold]).
   - `trading.paper_trading.enabled` / `force_live_override`: per Owner Gate (`true` / `false` Recommended per `AGENTS.md` §1 until `>= 50` closed paper trades pass!).

---

### 2.3 Pillar 3 — Supporting TimesFM Config Normalization & `PRD.md` Alignment

1. **TimesFM Config Normalization (`src/monika/core/config/settings.py` & callers):**
   - Implement `get_timesfm_config(settings)` safely (`isinstance(..., dict)` + `_deep_merge`) matching `get_paper_trading_config()` (`settings.py:137-163`), and normalize `trading.timesfm <-> timesfm` inside `load_settings()`.
   - Update direct readers (`timesfm_engine.py:179,220`, `intelligence_checks.py:73`, `core/telemetry/doctor.py:282`, `daemon_ctrl.py:646`, `trailing_stop_manager.py:350`, `application/orchestrator/monitors.py:470`) to call `get_timesfm_config(settings)`.
   - Set `trading.timesfm.sidecar_url: "http://127.0.0.1:8002"` and `device: "cpu"` in `config/settings.yaml` (and `device: "cpu"` in `config/settings.example.yaml:275`).
2. **`PRD.md` & `docs/architecture/OVERVIEW.md` Amendments (For Owner Approval per `AGENTS.md` §1):**
   - `PRD.md` `FR-3.5`: Document Hybrid Classic-8 execution governance alongside `quant_profile`.
   - `PRD.md` `FR-4.1`: Document profile-parameterized DD/heat/concurrency bounds, non-compounding risk ceiling, per-strategy duplicate scope, and universal paper/live group + USD concentration enforcement.
   - `PRD.md` `FR-6.3`: Document `--process-per-session` `N=2` bounded concurrent ACP worker lifecycle and clean Lite/Free spillover.

---

## 3. Comprehensive Verification Matrix (Gates 1–12)

1. **Standard Repo Gates (1–8):** `ruff check .`, `ruff format --check <changed>`, `lint-imports`, `npx pyright`, full `pytest tests -q -m "not live and not network"`, `scripts/generate_ast_docs.py --check`, `monika doctor --offline` -> `SYSTEM HEALTHY`.
2. **Targeted Regression Suites:** `tests/risk/test_risk_gate.py`, `test_position_sizing.py`, `test_portfolio_correlation_gate.py`, `test_fase4_fortress_and_exits.py`, `test_execution_fortress_hardening.py`, `test_timesfm_decoupled_risk_gate.py`, `test_property_sizing_hypothesis.py`, `tests/analysis/test_signal_arbitrator_timesfm.py`, `tests/analysis/providers/test_fallback_wrapper_cooldown.py`, `tests/unit/application/analysis/test_stage2_session_concurrency.py`, `tests/auth/test_antigravity_bridge.py`, `tests/config/{test_settings_task_roles,test_strategy_profiles}.py`, `tests/indicators/test_timesfm_engine.py`, `tests/architecture/test_docs_parity.py`.
3. **New Unit & `Hypothesis` Property Tests:**
   - Bridge tests: `--process-per-session` spawn, `N=2` parallel turns without sibling kill on `499`/`504`/`session/close` timeout/`_recycle_pending` drain, strict FIFO chunk order under simulated timeouts, bounded `admission_sem` `429` overflow + cleanup, inter-start pacing without holding locks across sleeps.
   - Risk & Hypothesis tests: `(signal_mult, slot_decay_mult, VIX, TimesFM skew)` property proof that FX/Oil/Crypto risk% `<= configured_ceiling` and equity `slot_decay < 1.0` never erases; arbitrary open `Position` / `PaperTradeRecord` / active `Order` + candidate sequence property proof that `group_counts <= limit` and FX `abs(net_usd_exposure) <= 3`; `risk_gate_node` parity check.
4. **Gate 11 Production-Parity Simulations (`scratch/`, ephemeral):**
   - **Sim 1 (ACP `N=2` 8-Asset Concurrency Burst + Failover):** Offline deterministic worker test + live ACP `N=2` verification through `AntigravityProvider` + `FallbackClientWrapper` under 8-asset + 8-currency `NewsDigest` bursts (`supports_non_streaming=False`, `< 180s` failover, FIFO chunk accuracy, `0` leaked child PIDs).
   - **Sim 2 (8-Asset Hybrid Profile-B Full Pipeline + Monte Carlo Parity):** Point-in-time historical evaluation over real PostgreSQL `PriceOHLCV` (`2025-05`..`2026-11`) through real `PositionSizer`, `RiskGate`, `ExecutionService` + `PaperTracker` (`PaperTradeRecord` + `SimulatedBrokerAdapter`), proving `XTIUSD`+`XBRUSD` co-open prevention, `XAUUSD` cap, zero orphaned state, and Monte Carlo Risk-of-Ruin comparison.
