# Monika — 24/7 High-Performance Runtime & Architectural Hardening Specification

> **Status**: `Approved (Audited & Refined by EGM Swarm)` | **Author**: Antigravity Core Architect | **Date**: 2026-11-11
> **Auditors**: Hostile Design Critic (`egm-design`), Skeptical Architect (`egm-zoom-out`), Implementation Readiness Lead (`egm-implementation-readiness`)
> **Target Subsystems**: `infrastructure/database`, `infrastructure/ml`, `domain/indicators`, `application/orchestrator`, `core/native`, `application/scheduler`, `interfaces/dashboard`
> **Primary Contracts**: `PRD.md` §1 (Executive Summary), §2 (Core Architectural Principles), §5 (NFR-1 Reliability & Bounded Memory), `AGENTS.md` §1 (Safety), §2 (Truthfulness), §3 (Quality Gates)

---

## 1. Forensic Root Cause Analysis: Why Monika Bogs Down After Hours

An exhaustive architectural and empirical investigation across Monika's codebase has uncovered **7 compounding structural bottlenecks** that cause severe performance degradation, memory ballooning (2.4 GB – 3.4 GB RSS), and CPU event loop starvation after continuous execution:

```
┌──────────────────────────────────────────────────────────────────────────────────────────────┐
│                                MONIKA 24/7 RUNTIME BOTTLENECKS                                │
├─────────────────────────────────┬────────────────────────────────────────────────────────────┤
│ Subsystem                       │ Root Cause & Empirical Mechanism                           │
├─────────────────────────────────┼────────────────────────────────────────────────────────────┤
│ 1. Database (SQLite / aiosqlite)│ • PRAGMA cache_size = -64000 (64 MB per connection).       │
│                                 │ • QueuePool with pool_size=10, max_overflow=20 (30 conns). │
│                                 │   => 30 conns * 64 MB = ~1.92 GB C-heap unmanaged memory.  │
│                                 │ • aiosqlite runs sync sqlite3 via thread pool, causing      │
│                                 │   thousands of thread context switches & GIL contention.   │
│                                 │ • No PRAGMA shrink_memory executed during maintenance.     │
├─────────────────────────────────┼────────────────────────────────────────────────────────────┤
│ 2. Deep ML / PyTorch (TimesFM)  │ • PyTorch + google/timesfm-3.0-pytorch loaded in-process.  │
│                                 │ • Baseline footprint = ~2.1 GB unmanaged PyTorch heap.     │
│                                 │ • Forward passes on CPU with 8 threads spike CPU to 100%   │
│                                 │   and starve the asyncio event loop.                       │
├─────────────────────────────────┼────────────────────────────────────────────────────────────┤
│ 3. Event Loop Scheduling Churn  │ • 43+ concurrent asyncio background loops run on one GIL.  │
│                                 │ • Timers fire every 1s-5s simultaneously, creating extreme │
│                                 │   event loop queue buildup and thread handoff storms.      │
├─────────────────────────────────┼────────────────────────────────────────────────────────────┤
│ 4. Sub-Second Tick Flooding     │ • 250ms MT5TickPoller + 5s TickStream publish to EventBus. │
│                                 │ • broadcast_live_event serializes JSON and queues events   │
│                                 │   even when 0 WebSocket clients are connected.             │
│                                 │ • Up to 200 coroutines dispatched per second onto loop.    │
├─────────────────────────────────┼────────────────────────────────────────────────────────────┤
│ 5. ORM Identity Map Bloat       │ • expire_on_commit=False keeps thousands of PriceOHLCV,   │
│                                 │   TechnicalIndicator, and SMC ORM rows pinned in memory.   │
│                                 │ • Indicators written to DB every 2 min and read back,      │
│                                 │   generating massive disk I/O instead of in-memory caching.│
├─────────────────────────────────┼────────────────────────────────────────────────────────────┤
│ 6. Incomplete Compaction        │ • Only 1 class (ReadOnlyReplayCache) registered in         │
│                                 │   CompactionRegistry. 95% of caches never compacted.       │
├─────────────────────────────────┼────────────────────────────────────────────────────────────┤
│ 7. Windows Heap Fragmentation   │ • High churn of Pandas/NumPy/JSON allocations causes the   │
│                                 │   Windows CRT heap to fragment without releasing pages.    │
└─────────────────────────────────┴────────────────────────────────────────────────────────────┘
```

---

## 2. Target Invariants & Performance SLIs

Under this hardened architecture, Monika must strictly achieve and sustain the following Service Level Indicators (SLIs) over 72+ hours of continuous execution:

| Metric | Current State (Bloated) | Hardened Target | Verification Gate |
| :--- | :--- | :--- | :--- |
| **Idle Process RSS (Standard)** | 800 MB – 1,400 MB | **< 180 MB** | MemorySupervisor & Gate 11 |
| **Active Process RSS (w/ ML Sidecar)**| 2,800 MB – 3,400 MB | **< 280 MB (Core Engine)** | MemorySupervisor & Gate 11 |
| **Idle CPU Utilization** | 15% – 35% (Background jitter)| **< 1.5%** | Windows Performance Counter |
| **Tick Dispatch Latency** | 45ms – 250ms (Loop congestion)| **< 2.5ms (Sub-millisecond P95)**| EventBus Telemetry |
| **SQLite Connection Pool Memory**| ~1,920 MB potential | **< 24 MB max** | SQLite PRAGMA inspection |
| **Concurrent Event Loops** | 43 independent `while` loops | **Unified EventBus Reactor** | Orchestrator Registry |

---

## 3. Four-Pillar Architectural Hardening Blueprint (EGM Audited & Refined)

```mermaid
flowchart TD
    subgraph P1 ["Pillar 1: Decoupled Out-of-Process ML Architecture"]
        CoreEngine["Monika Trading Core<br>(Ultra-Lean Python < 180MB)"]
        Sidecar["monika-ml-sidecar<br>(PyTorch / TimesFM via Loopback HTTP / Job Object)"]
        StatFallback["Pure Statistical GARCH Volatility Engine<br>(Default, Zero-PyTorch, In-Process)"]
        CoreEngine <-->|Localhost HTTP / JSON-RPC (500ms Timeout)| Sidecar
        CoreEngine -->|Default Zero-PyTorch| StatFallback
    end

    subgraph P2 ["Pillar 2: Stateless Rust SIMD & In-Memory Indicators"]
        RustCore["monika_core_rs (Stateless Numerical Accelerator)"]
        SimdMath["SIMD Technical Indicators, VaR & Monte Carlo"]
        HotCache["In-Memory Indicator Hot Cache (_in_memory_indicators)"]
        RustCore --> SimdMath
        SimdMath --> HotCache
        HotCache -.->|Zero DB writes every 2m; sync on candle close only| SQLite
    end

    subgraph P3 ["Pillar 3: Database & Connection Pool Hardening"]
        DBEngine["SQLite Engine (WAL Mode)"]
        LeanPool["Lean Pool: 5 Connections (pool_size=5, overflow=5)"]
        LeanCache["PRAGMA cache_size = -4000 (4MB, Not 64MB)"]
        ShrinkMem["PRAGMA shrink_memory on Maintenance"]
        ReservedConn["Dedicated Bypass / High-Priority Channel for Kill-Switch"]
        DBEngine --> LeanPool
        DBEngine --> LeanCache
        DBEngine --> ShrinkMem
        DBEngine --> ReservedConn
    end

    subgraph P4 ["Pillar 4: Unified EventBus Reactor & Lazy WebSocket"]
        EventMaster["Unified Reactor Task (Emits Cadence Events)"]
        TickReactor["Sub-Second: MT5TickPoller -> ClientOrderEmulator (Throttled)"]
        BarReactor["Bar Close (M15/H1 + 500ms Grace): Indicators & Strategies"]
        AsyncFastPath["Immediate Async Fast Path: News Releases & Price Level Taps"]
        LazyWS["Lazy WebSocket: Bypass JSON encoding if 0 clients"]
        EventMaster --> TickReactor
        EventMaster --> BarReactor
        EventMaster --> AsyncFastPath
        TickReactor --> LazyWS
    end

    CoreEngine --> RustCore
    CoreEngine --> DBEngine
    CoreEngine --> EventMaster
```

---

### Pillar 1: Decoupled Out-of-Process ML Architecture

1. **Resolution of Audit Finding (No Bespoke IPC / Windows Zombie Prevention)**:
   - **Default Operational Profile**: Set `timesfm.mode: "statistical"` by default. `TimesFMEngine` executes `_generate_statistical_quantiles()` without importing `torch` or downloading weights. Downstream consumers receive symmetric confidence bands with `quantile_skew = 0.0` and `model_source = "garch_fallback"`, cleanly preventing false alpha assumptions.
   - **Sidecar Mode**: When `timesfm.mode: "sidecar"`, the foundation model runs in `scripts/timesfm_sidecar.py`.
   - **Windows Process Lifecycle**: Managed via Windows Job Object (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`), guaranteeing that if Monika stops or crashes, the 2.1 GB worker process is instantly reaped by Windows kernel.
   - **Communication Protocol**: Local loopback HTTP server (`http://127.0.0.1:8002/forecast`) with a strict 500ms timeout. If unavailable, falls back instantly to statistical mode. Zero SQLite IPC write-lock contention.

### Pillar 2: Stateless Rust SIMD & In-Memory Indicator Hot Cache

1. **Resolution of Audit Finding (YAGNI & Split-Brain Prevention)**:
   - **EGM Swarm Decision**: Do NOT build stateful ring buffers or Rust trailing stop managers. Moving position state machines into Rust creates dual-state synchronization bugs and risks broker rate bans (MT5 error 10016 / 10027).
   - Keep `monika_core_rs` strictly as a **stateless numerical accelerator** (SMA, EMA, RSI, ATR, MACD, Bollinger Bands, FVG, Order Blocks, Monte Carlo, GARCH).
   - `ClientOrderEmulator` in Python remains the single source of truth for in-memory trailing stops and breakeven evaluation, reinforced with strict rate limiting (maximum 1 modification per 5 seconds, minimum change $\ge 15$ points).
   - **In-Memory Indicator Hot Cache**: `TechnicalIndicatorService` maintains `_in_memory_indicators`. `get_latest()` and `get_snapshot()` read directly from memory. Discard the 2-minute DB dump loop; indicators are persisted to SQLite only upon candle close (Tier 3) or at decision snapshot time.

### Pillar 3: Database & Connection Pool Hardening

1. **Cache Size Right-Sizing**:
   Set `PRAGMA cache_size = -4000` (4 MB per connection). Reduces max potential SQLite cache memory from 1,920 MB to **20 MB**.
2. **Pool Sizing & Starvation Prevention**:
   Set `pool_size = 5` and `max_overflow = 5` (total 10 connections).
   Lower `pool_timeout = 15.0s` so contention fails fast with actionable logging.
   Background scrapers and analytics use `get_read_session()` or short-lived scopes.
   Kill-Switch (`/api/v1/kill`) and `RiskGate` have guaranteed fast-path execution.
3. **Active Memory Reclamation**:
   Add `PRAGMA shrink_memory;` to `run_post_cleanup_maintenance()` and `MemorySupervisor.compact_memory()`. Forces SQLite's native C allocator to return free pages to Windows virtual memory.
4. **Session Expunge Discipline**:
   In `MarketDataScheduler.sync_now()`, execute raw SQL batch inserts for price bars and immediately call `session.expunge_all()`.

### Pillar 4: Unified EventBus Reactor & Tick Streamlining

1. **Consolidate 43 Loops into EventBus Cadence**:
   - Single central ticker task emits cadence events onto Monika's existing `EventBus`:
     - `CadenceSecondEvent` (1 Hz): Order reconciler delta check, physical disk kill-switch flag check.
     - `CadenceMinuteEvent` (1/60 Hz): Paper trade monitoring, memory supervisor.
     - `BarClosedEvent` (M15, H1, H4 + 500ms broker drift grace period): Incremental indicator updates, strategy evaluation.
     - `CadenceHourlyEvent` (1/3600 Hz): DB cleanup, WAL checkpointing + `PRAGMA shrink_memory`, memory compaction, scraper runs.
2. **Immediate Event-Driven Fast Path**:
   Macroeconomic news releases (`HighImpactNewsReleasedEvent`) and price level touches (`PriceTriggerTappedEvent`) trigger immediate out-of-band evaluations without waiting for candle close.
3. **Lazy WebSocket Broadcasting**:
   In `broadcast_live_event()`, check `if not _active_websockets and not _client_queues: return` BEFORE formatting JSON, saving CPU cycles on every tick.

### Pillar 5: Comprehensive Compaction Registry

Register all long-lived memory structures with `CompactionRegistry`:
- `RingBufferHub` (prunes stale candles)
- `MarketDataBus` (cleans tick deques)
- `StrategyRegistry` (clears dynamic parameter and instance caches)
- `TechnicalIndicatorService` (evicts expired epochs)
- `MarketStructureService` (clears swing/candle signature caches)
- `SqliteCheckpointSaver` (prunes in-memory checkpoint graph)
- SQLite Database Engine (`PRAGMA shrink_memory`)

---

## 4. Verification & Testing Strategy

1. **Phase 1: Unit & Regression Verification**:
   - `venv\Scripts\python.exe -m pytest tests/unit tests/domain/risk -q`
2. **Phase 2: Full Repository Quality Gates**:
   - `venv\Scripts\python.exe -m ruff check .`
   - `venv\Scripts\lint-imports.exe`
   - `npx pyright`
   - `venv\Scripts\python.exe -m pytest tests -q -m "not live and not network"`
3. **Phase 3: Production-Parity Soak Simulation (Gate 11)**:
   - Execute `scratch/verify_stability_soak.py`:
     - Accelerated synthetic tick replay using `clock.frozen_time` pumping 14,400 ticks (simulating 4 hours of continuous trading flow) in **< 90 seconds**.
     - Asserts that Process RSS remains strictly **< 200 MB** with zero leaks, 0 unhandled exceptions, and zero event loop lag.
