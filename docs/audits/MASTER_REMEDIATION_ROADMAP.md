# Master Architecture Remediation Roadmap (Fase 1 – Fase 10)

> **Tanggal Sintesis**: 2026-11-22
> **Baseline Commit (`HEAD`)**: `7badaee6` (`test(frontend): add Vitest and RTL regression suites for 8 critical panels and wire CI`)
> **Tujuan**: Rencana eksekusi perbaikan total dalam **6 Tahap (*Bisect-Safe*) — 29 PR Atomik**, menutup **100% dari 285 temuan live `OPEN`/`PARTIAL` (`66 CRIT`, `115 HIGH`, `72 MED`, `32 LOW`)** lintas Fase 1–10 tanpa menyisakan celah keamanan finansial, kebocoran layer, *split-brain* DI, *God Modules*, maupun kontradiksi test & dokumentasi.

---

## 1. Ringkasan Eksekutif Lintas 10 Fase & Rekonsiliasi Live `HEAD 7badaee6`

Antara commit `dc9c0947` hingga `7badaee6`, sebanyak **301 temuan** telah diselesaikan atau menjadi N/A (termasuk penghapusan `models_resolver.py`, `0` pelanggaran `core -> outer`, `0` `domain -> outer`, `0` `Decimal(float)` di `src/`, `0` `TODO/FIXME`, `0` `any`/`@ts-ignore` di `frontend/`, dan `143` OpenAPI routes `0 drift`). Namun verifikasi langsung pada `HEAD 7badaee6` membuktikan masih tersisa **285 temuan live `OPEN`/`PARTIAL`** plus pelanggaran *runtime hygiene* (`20` `unittest.mock` di `src/`, `13` `PYTEST_CURRENT_TEST`, `60` `sys.modules` proxy hijacks, `7` `datetime.now()` naif, `44` `print()` non-CLI, dan `851` `except: pass`).

### 1.1 Matriks Status Live Fase 1 s/d Fase 10 (`HEAD 7badaee6`)
| Fase | Cakupan | Total | Fixed / N/A | Live `OPEN`/`PARTIAL` | Rincian (`C / H / M / L`) | Sisa Kritis yang Masih Live di `HEAD 7badaee6` |
|---:|:---|---:|---:|---:|:---:|:---|
| **F1** | `core/`, Rust, Config Root | 21 | 9 | **12** | `2C / 6H / 4M / 0L` | `rust_bridge` CSCV & `panic="abort"`, `settings.yaml` read bypass, NaN price, `.good` read-write, `paper_tracker`/`paper_suspension` |
| **F2** | `domain/` non-`indicators` | 33 | 19 | **14** | `4C / 6H / 3M / 1L` | Spread short-circuit, stale `VIX=25`, `macro_gate_exempt`/`max_hold_hours` bypass, case-sensitive heat, 7 manual `RiskGate()`, `BoundedMandate` RAM-only |
| **F3** | `domain/indicators/` | 26 | 21 | **5** | `0C / 4H / 1M / 0L` | `classic.py` 863 LOC, `order_flow`/`regime_detector` `datetime.now()`, `chart_patterns` tanpa `confirmed_at`, 3 fungsi microstructure orphan |
| **F4** | `infrastructure/` I (DB, EA, Broker) | 62 | 41 | **21** | `3C / 11H / 5M / 2L` | `round()` partial fill, `idempotency_guard` fallback 120s, EA retcode `10010`, `rpyc_classic` fallback, `journal_helper` YAML/atomic, `*_num` sync |
| **F5** | `infrastructure/` II (LLM, MCP, Scrapers) | 95 | 74 | **21** | `8C / 9H / 2M / 2L` | SSRF `central_bank_doc_scraper`, `oauth_store` `fail_closed=False`, `credential_pool` fail-open, `gemini_rate_limiter` double-sum, `http_retry` `SSL_CERT_FILE` |
| **F6** | `application/` I (Bootstrap, Exec, Sched, Plugins) | 125 | 45 | **80** | `15C / 30H / 24M / 11L` | `1.056` `app->infra` + `334` `sqlalchemy`, `multi_account` bypass `EffectGate`, `order_reconciler` `MID_ORDER_AMBIGUOUS->CANCELLED`, `exec()` sinkron, `is_paper` filter, stub plugins |
| **F7** | `application/` II (Agent, Graph, Tools) | 50 | 4 | **46** | `12C / 18H / 10M / 6L` | `unified_agent_loop` 4.059 LOC, `is_admin=None` default, single risk veto di-downgrade, `allow_synthetic_atr_fallback=True`, KV-cache mutation, triple tool registry |
| **F8** | `application/` III (Analysis, Backtest, Eval) | 58 | 24 | **34** | `8C / 13H / 9M / 4L` | Notional/0.1-lot fallback, H4 `+4h` lookahead di `candle_sim`, `_MockFundamental`, 15 alpha tanpa `as_of`, `mock_llm` skor `9.0`, `ToolExecutor` monkeypatch |
| **F9** | `interfaces/` & `frontend/` | 78 | 64 | **14** | `2C / 4H / 6M / 2L` | Wizard `<50` trades, shared `ChatAgent` di gateway, raw `str(exc)` di routes, `useAgentChatWs` ID, `PGSQL` label hardcoded, `retro_vintage` theme |
| **F10** | `scripts/`, `deploy/`, `docs/`, `tests/` | 38 | 0 | **38** | `12C / 14H / 8M / 4L` | `install_vps.*` env mati & BOM, `rpyc_classic` RCE, `Dockerfile` rusak, 44 modul mati, 28 skrip untracked, CI PG non-pgvector, 113 private-SUT tests, 15 doc drift |
| **TOTAL** | **Fase 1 – Fase 10** | **586** | **301** | **285** | **`66C / 115H / 72M / 32L`** | **100% dari 285 temuan live dipetakan ke PR R1.1–R6.5 pada §3** |

### 1.2 Arsitektur Target Modern (*Industry-Standard Hexagonal Monika*)
```mermaid
flowchart TD
    subgraph Outer ["Lapisan Luar (Presentation & Delivery)"]
        CLI["CLI / TUI (Thin Adapter)"]
        WEB["FastAPI + React 19 (OpenAPI 3.1 SSOT)"]
        TG["Telegram / Gateway (Thin Adapter)"]
    end

    subgraph CompRoot ["Single Composition Root"]
        BOOT["application/bootstrap.py -> ServiceContainer"]
    end

    subgraph App ["Application Layer (Use-Cases & Orchestration)"]
        SVC["TradingService / PortfolioService / AnalysisService"]
        SCHED["Schedulers & Cognitive Graph (0 SQLAlchemy, 0 Infra Imports)"]
    end

    subgraph Dom ["Domain Layer (100% Pure Python + NumPy + Decimal)"]
        RISK["Mechanical Fortress (Composed Evaluators, Fail-Closed)"]
        IND["Indicators & Alpha Catalog (Pure Math, Explicit as_of)"]
        PORTS["8 Canonical Domain Ports (Protocols & Typed DTOs)"]
    end

    subgraph Core ["Core Layer (Pure Config, Security, Primitives, Rust C-ABI)"]
        CORE["core/ (0 outer imports, 0 mock-sniffing)"]
    end

    subgraph Infra ["Infrastructure Layer (Adapters & Sidecars)"]
        DB["SQLAlchemy Repositories + UnitOfWork (PG16+pgvector / SQLite WAL)"]
        BRK["MT5 / Authenticated Wine Bridge / IBKR / Simulated"]
        LLM["Providers + ACP Server + TimesFM Server"]
    end

    Outer --> App
    App --> Dom
    Dom --> Core
    Infra --> Dom
    Infra --> Core
    CompRoot -.->|Wires Concrete Adapters| Infra
    CompRoot -.->|Injects into| App
    CompRoot -.->|Injects into| Outer
```

---

## 2. Peta Ketergantungan Eksekusi 6 Tahap — 29 PR Atomik (*Bisect-Safe*)

```mermaid
flowchart LR
    R1["Tahap R1 (7 PR)<br/>Safety, Security, Hygiene & Deploy"] --> R2["Tahap R2 (4 PR)<br/>44 Dead Modules, Dupes, Scripts & Deps"]
    R2 --> R3["Tahap R3 (6 PR)<br/>True Hexagonal Architecture (0 app->infra)"]
    R3 --> R4["Tahap R4 (3 PR)<br/>Single Composition Root & DI"]
    R4 --> R5["Tahap R5 (4 PR)<br/>65 God Modules & 75 Mixins"]
    R5 --> R6["Tahap R6 (5 PR)<br/>Tests, UX/Frontend, CI & Docs SSOT"]
```

Setiap PR wajib menjaga seluruh applicable Quality Gates (`AGENTS.md §3.2`) tetap hijau dan *bisect-safe* sebelum lanjut ke PR berikutnya.

---

### Tahap R1 — Darurat: Keselamatan Finansial (`Mechanical Fortress`), Keamanan, Fail-Closed Runtime & Deploy Production Fix (`R1.1` – `R1.7`)

#### `PR R1.1` — Perbaikan Deploy Env Vars, Compose Security, VPS Installers & `Dockerfile`
- **Cakupan**: `deploy/install_vps.sh`, `deploy/install_vps.ps1`, `deploy/monika.service`, `deploy/tradeagent.service`, `Dockerfile`, `.dockerignore`, `deploy/docker-compose.vps.yml`, `deploy/vps_deployment_guide.md`, `start_monika.bat`, `start_monika.sh`, `src/monika/core/native/rust_bridge.py`.
- **Perbaikan Konkret**:
  1. `install_vps.sh`: ganti `PAPER_TRADING_ENABLED` -> `PAPER_TRADING_MODE` dan `TELEGRAM_CHAT_ID` -> `TELEGRAM_ADMIN_CHAT_ID`; tulis `.env` secara literal aman tanpa `sed |`; default `DASHBOARD_BIND_IP=127.0.0.1`; hindari `curl | sh` tanpa verifikasi.
  2. `install_vps.ps1`: tulis `.env`/`.monika_tier` sebagai UTF-8 **tanpa BOM** (`[System.IO.File]::WriteAllText` dengan `UTF8Encoding($false)`); ganti `-replace` regex dengan penulisan key-value literal aman; hapus pembukaan Firewall `0.0.0.0/0:8000`; turunkan Scheduled Task dari `NT AUTHORITY\SYSTEM` ke akun service terdedikasi dengan flag non-interaktif `--non-interactive` pada `start_monika.bat` (tanpa `pause`).
  3. `monika.service`: tambahkan `MONIKA_HOME` / `%h/.monika` ke `ReadWritePaths`; **hapus** `deploy/tradeagent.service`.
  4. `Dockerfile` & `.dockerignore`: pindahkan `COPY src/ ./src/` sebelum `pip install --no-cache-dir --no-deps .` (non-editable); samakan builder frontend ke `node:24-alpine`; tambahkan `ENV MONIKA_RUST_LIB_PATH` & dukungan lookup di `rust_bridge.py`; pisahkan `weasyprint` ke optional `[doc]` atau instal dependensi native cairo/pango bila diaktifkan; tambahkan `.dockerignore`.
  5. `docker-compose.vps.yml` & `vps_deployment_guide.md`: wajibkan `${POSTGRES_PASSWORD:?Error}` tanpa fallback `monika_postgres_secret`; hapus `version: '3.8'` usang; default `${DASHBOARD_BIND_IP:-127.0.0.1}:8000:8000`; hapus publish port host `18812` pada `mt5-wine` (cukup jaringan internal Docker); hapus `:ro` pada `settings.yaml` atau mount direktori config terkelola; perbarui `vps_deployment_guide.md` menghapus `ufw allow 8000/tcp` dan mewajibkan reverse proxy TLS / SSH tunnel.
  6. `start_monika.sh` & `start_monika.bat`: samakan nama container (`monika-vps-agent` / `monika-core`), cek Python `>=3.14`, cek `clean_shutdown.flag` melalui `MONIKA_HOME`/`get_data_dir()`, dan hapus opsi legacy "9Router AI Gateway".

#### `PR R1.2` — Penutupan Celah RCE `rpyc_classic` & Relokasi Sidecar Produksi
- **Cakupan**: `deploy/entrypoint_mt5.sh`, `deploy/Dockerfile.mt5-wine`, `src/monika/infrastructure/brokers/mt5_compat.py`, `scripts/antigravity_bridge_server.py`, `scripts/timesfm_sidecar.py`, `src/monika/infrastructure/auth/acp_server.py`, `src/monika/infrastructure/ml/timesfm/server.py`.
- **Perbaikan Konkret**:
  1. Ganti `rpyc.cli.rpyc_classic --host 0.0.0.0` di `entrypoint_mt5.sh` dan fallback unauthenticated `rpyc.classic.connect` di `mt5_compat.py:351` dengan server RPC khusus fungsi MT5 yang terotentikasi token HMAC / mutual TLS dan socket timeout eksplisit.
  2. Wajibkan checksum SHA-256 `mt5setup.exe` atau mount `/opt/mt5`; selaraskan target runtime Python di `Dockerfile.mt5-wine`.
  3. Pindahkan logika produksi `scripts/antigravity_bridge_server.py` (set `BUSY_WAIT_SEC` default `2.0s` sesuai kontrak `F5-HIGH-15`, deduplikasi 3 helper dari `antigravity_bridge.py`) ke `src/monika/infrastructure/auth/acp_server.py`, dan `scripts/timesfm_sidecar.py` (ganti `time.sleep(2.0)` + `os._exit(0)` dengan `threading.Event.wait()` & shutdown bersih, gunakan `get_data_dir()`) ke `src/monika/infrastructure/ml/timesfm/server.py`; sisakan hanya wrapper CLI `<=15 LOC` di `scripts/`.

#### `PR R1.3` — Keselamatan Finansial *Core*, *Mechanical Fortress* & Indikator (`F1`, `F2`, `F3`)
- **Perbaikan Konkret**:
  1. **Core/Rust/Config (`F1`)**: `rust_bridge.py:1018` validasi `chunk_sq_sums.shape == chunk_sums.shape` & `Cargo.toml:13` ganti `panic="abort"` ke unwind agar C-ABI tidak membunuh proses Python; `terminal_guard.py:357,412` masukkan `settings.yaml` ke blokir baca sensitif; `tool_response_validator.py:114-116` tambahkan `math.isfinite()` untuk harga bar; `settings.py:645,655` hapus efek samping penulisan `.good` saat `load_settings()` read; `pricing.py:330` hapus `groq-compound` usang; `paper_tracker.py:1229-1245` wajibkan `OutcomeLinker` pada `max_holding_time` & `L1716-1725` filter `accounting_status == 'ok'` + cutoff clock; `paper_suspension.py:51-59,245,326` fail-closed timestamp malformed & normalisasi `strategy_id`; `cds_outcome_tracker.py` & `cds_threshold_calibrator.py` samakan definisi win & injeksi clock; `chart_generator.py:352,428` pakai `get_data_dir()` (bukan relatif `results/charts`); `fast_json.py:43-44` hapus fallback `obj.__dict__`; `us_equities_303.json:813` perbaiki `#HON` `"med_sp_pct": 0.0`.
  2. **Mechanical Fortress (`F2`)**: `execution_checks.py:407-411,518-522` hapus short-circuit spread `0.05%`; `market_checks.py:116` fail-closed saat VIX stale (hapus default `25.0`), `L490/514/524` perbaiki satuan ADV, `L361-374` hapus bypass Plane-1 `macro_gate_exempt` dari metadata proposal & sambungkan setting YAML `macro_gate_exempt_strategies`; `intelligence_checks.py:79-86` hapus bypass `max_hold_hours` TimesFM; `portfolio_checks.py:69-73,305,320,468,529,658,685-727` normalkan `.lower()` pada arah posisi, fail-closed NaN drawdown/heat, sertakan `PaperTrade` di `pair_group`, dan terapkan scalar cap; `position_sizing.py:373,645,1140` & `portfolio_checks.py:245,299` bungkus panggilan `_mt5` dalam `asyncio.timeout(...)`; `approval_hub.py:183-197` sertakan `status` di byte tanda tangan HMAC `BoundedMandate` & persistensi mandate lintas restart; `sizing_calculator.py:16,82` ubah ke `Decimal` `ROUND_DOWN`.
  3. **Indicators (`F3`)**: `order_flow.py:40` & `regime_detector.py:70` wajibkan parameter `as_of` tanpa fallback `datetime.now(UTC)`; `chart_patterns.py:37,53,66` emit `confirmed_at` timestamp untuk mencegah *lookahead*.

#### `PR R1.4` — Broker, EA MQL5, Database, Storage, Auth, Scrapers & LLM Fail-Closed (`F4`, `F5`)
- **Perbaikan Konkret**:
  1. **Broker/EA/DB/Storage (`F4`)**: `broker_adapter.py:763` pakai `quantize_volume_down`; `idempotency_guard.py:409-424` hapus fallback match timestamp 120s tanpa nonce; `AIAgent_EA.mq5:432` tangani partial close retcode `10010` & `L94,515` pindahkan `ExportActiveChartObjects()` keluar dari loop watchdog 30s; `db.py:318-319` pisahkan session read-only agar tidak memicu `BEGIN IMMEDIATE`; `cleanup.py:418-419` fail-closed saat `is_forex_market_closed()` gagal; `backup.py:53-58` gunakan `get_database_url()`; `repair_ledger.py:152` sisipkan synthetic tool response tepat setelah pesan orphan (bukan akhir session); `broker_time.py:117` jalankan `symbol_info_tick` via MT5Worker STA & `market_data.py:656` hapus margin fallback `0.20`; `heartbeat_writer.py:41` tetapkan satu konstanta SSOT threshold stale EA lintas kode & dokumentasi; `pending_action.py:295-296` fail-closed pada JSON korup; `journal_helper.py:42-82,126,186` pakai `yaml.safe_dump`, guard `is_relative_to`, guard `confidence=None`, dan atomic `wb.save`; `position_repository.py:164,183-185` sinkronkan kolom mirror `*_num`; `playbook_catalog_repository.py:40` hapus `parents[4]`; `migrations/env.py:34` & `alembic.ini:87` hapus fallback URL relatif `data/monika.db`.
  2. **Auth/Scrapers/LLM (`F5`)**: `central_bank_doc_scraper.py:314` wajibkan `validate_request_url()` SSRF guard pada link dinamis; `oauth_store.py:433` & `auth_ctrl.py:259` default `fail_closed=True`; `pricing.py:530-534` & `slot_selector.py:193` fail-closed tier berbayar & cap biaya ketat; `reasons.py:17-50` & `classifier.py:61,201` berantas tabrakan nilai Enum, perketat regex `413`, dan redaksi `str(exc)`; `credential_pool.py:106-111,354,366,538` fail-closed saat kosong/unknown dan clamp 60s; `gemini_rate_limiter.py:229,246,293-308` hapus double-write mirror canon, simpan `key_id` ke DB, dan perbaiki double sum; `fear_greed.py:51` tandai `is_synthetic=True`; `nine_router_provider.py:455` ganti `time.sleep` -> `asyncio.sleep` & `claude_agent_provider.py:533` -> `asyncio.to_thread(shutil.rmtree)`; `http_retry.py:24-25,310` hapus mutasi `os.environ["SSL_CERT_FILE"]` saat import & tidur pasca-percobaan terakhir; `typesafe_provider.py:171` tolak `api_key` kosong; `prompt_compressor.py:651` cast `float()`; `spill_subsystem.py:81-83` gunakan session pemanggil; `streaming.py:131-132,140` re-raise `CancelledError` & pensiunkan `stop()` sinkron; `groq_rate_limiter.py:161,199,211` & `openrouter_rate_limiter.py:184,225,238` pakai UTC; `instruction_budgeter.py:50-59` sisakan byte untuk notice omisi; `bond_yields_fetcher.py:87,104` cache monotonic per-instance; `dxy_yfinance.py:211,226` fail-closed saat query DB gagal.

#### `PR R1.5` — Execution, Schedulers, Plugins, Skills & Interfaces Safety/Security (`F6`, `F9`)
- **Perbaikan Konkret**:
  1. **Execution & Services (`F6`)**: `multi_account_adapter.py:138` wajibkan rute lewat `OrderSubmissionGateway`, `EffectGate`, `IdempotencyGuard`, dan logging order DB; `order_executor.py:82` pisahkan `_EXECUTED_ANALYSIS_IDS` per mode (`is_paper`) & `emergency_manager.py:109,172,489,560` hapus race `ticket_lock.locked()`, gunakan `quantize_volume_down`, perbaiki double-count paper close, dan catat breakeven ke `OrderLog`; `tranche_executor.py:405` ganti `copy` -> `deepcopy(analysis)`; `proposal_executor.py:112-315` bungkus lock idempotency dalam `try/finally`; `trading_service.py:85-91,245,587` ambil leverage broker aktual (bukan `1:100`), lock per-instance, dan generator ticket bebas tabrakan; `system_status_service.py:32-42` cek probe DB & broker nyata; `context_verifier.py:215,223` fail-closed `0.0`; `analysis_submission.py:1003-1007` & `multi_account_adapter.py:94` pakai `volume_step` instrumen; `preplanned_executor.py:335-336` & `analysis_preflight.py:1020-1021` fail-closed spread/slot-decay; `portfolio_service.py:118-166` `Decimal`; `market_structure_service.py:599,696` digits instrumen; `order_lifecycle_service.py:90` `if ticket is not None:`.
  2. **Schedulers & Orchestrator (`F6`)**: `order_reconciler.py:426-437,497,542-567` gunakan `broker_adapter`, fail-closed deal error, **dilarang** menandai `MID_ORDER_AMBIGUOUS` sebagai `CANCELLED`, dan hitung `holding_hours` aktual; `flash_crash_detector.py:82,544,574` preload state saat startup & deduplikasi `CircuitBreakerEvent`; `cycle_scheduler.py:190-191,229,247` selaraskan default `50/55%` PRD, terapkan WR gate di mode demo, hapus cek `sys.argv`; `graph_cycle_scheduler.py:637,709,858` & `adhoc_proxy.py:34-41` jaga weekend leases & async checkpointer; `strategy_synthesis_scheduler.py:104,303` lazy `SYNTHESIZED_DIR` & isolasi `exec()` dalam subprocess ber-timeout; `trailing_stop_manager.py:96`, `state_cache.py:186`, `trigger_checker.py:419` wajib filter `is_paper`; `unified_cron_engine.py:1339` jangan tandai outbox terkirim tanpa dispatcher; `macro_data_scheduler.py:250` jadwal EIA sadar-libur; `alpha_discovery_scheduler.py:136-635` perketat gerbang promosi WFO; `entrypoints.py:114-159` panggil `init_process_runtime()`/`build_interface_overrides()` & 1x `close_db()`; `builder.py:448-462` atomic settings swap di bawah lock & perbaiki `cycle_interval`; `monitors.py`/`recovery.py`/`lifecycle.py` lacak semua task & hormati `shutdown_event`.
  3. **Plugins, Skills & Med/Low Ops (`F6`)**: `SupplyChainQuarantine:141,204` & `installer.py:163` default fail-closed (`require_catalog=True`, wajib `expected_sha256` + `release_date`); `mt5_plugin.py:181,188,195` tolak volume `<=0`/hilang; `hooks.py:215-220` `emit_waterfall` fail-closed; `skill_manager.py:416,439-450` normalisasi kebab->snake sebelum cek `PROTECTED_SKILLS` & hentikan mutasi `self.base_dir`; `usage_tracker.py:38-41,73` lindungi dengan lock; `workspace_chart/presets.py:16-27` lazy load; `health_check.py:36` kunci TTL; `wall_clock.py` TZ eksplisit; selesaikan bounded caches/executors (`market_data_service.py`, `trading_skill_linter.py`, `post_release_analyzer.py` — menutup sisa `F6-MED-01..35`).
  4. **Interfaces (`F9`)**: `steps_paper_telegram.py:93` paksa `min_paper_trades >= 50` (sama seperti API); `gateway/agent_runtime.py:111` isolasi instance `ChatAgent` per caller/session (hindari kebocoran konteks lintas klien); `config_ctrl.py:333-338` validasi `$EDITOR` & path export; `telegram/formatters/report_builders.py:29` bungkus `yaml.safe_load` dengan `asyncio.to_thread`; `observability.py:221`, `system.py:114`, `uploads.py:66`, `market_data.py:167` sanitasi `detail=str(exc)` via global error handler.

#### `PR R1.6` — Agent Harness, Cognitive Graph, Tools & Backtest/Eval Integrity (`F7`, `F8`)
- **Perbaikan Konkret**:
  1. **Agent, Graph & Tools (`F7`)**: `execution_node.py:40-42` fail-closed saat `approved_trades is None`; `code_execution_rpc.py:838-847` Win32 Job Object kill; `position_mgmt.py:319` wajibkan rute `set_trailing_stop` lewat `RiskGate`; `chat_tool_router.py:808-830,1552,1621` ubah default `is_admin: bool = False`; `unified_agent_loop.py:358,698-777,1080,1512,1771,2319` fail-closed tool tak terdaftar, hentikan fabrikasi sizing ledger (juga di `analysis_validation.py:1236`) & mutasi SL/TP di `analysis_submission.py:132-209`, stabilkan KV-cache list tool, dan hentikan mutasi `SessionSurface._event_by_seq` in-place; `reactive_graph.py:231` hapus import rusak `application.calibration` & pasang OTel `node_span` (juga di `team_compiler.py`); `trading_tools.py:101-118` ambil slippage historis nyata; `level_synthesizer.py:202-215` `allow_synthetic_atr_fallback=False`; `team_compiler.py:582-608` 1 veto Risk Manager langsung blokir trade; `round_robin_risk_nodes.py:177`, `bull_advocate_node.py:89,177`, `quant_arbitration.py:384` copy state immutable & pisahkan swarm dari bull node; `sentiment_data.py:16-25` hapus handler rusak bertabrakan; `turn_deliverables:74`, `tier2_kernel:98`, `turn_journal:65`, `todo_tool:64`, `fs_observation_policy:63` bungkus I/O sinkron ke `asyncio.to_thread`; `startup_checks.py:145,461` hapus AST scan seluruh `src/` & subprocess `alembic` saat runtime; `chat_compaction.py:103-104` gabung/perbaiki consecutive `assistant` role; `chat/action_execution.py:50,101` wajib lewat validator proposal; `analytical_query_builder.py:263` `Decimal` & time-series Sharpe; `terminal_process_engine.py:108` `shell=False` & `terminal_tools.py:93` `RUNNING_BACKGROUND`; `harness_state.py:97-98` persistensi antrean steering; `context_compressor.py` estimator token tile gambar; `fundamental_node.py:67-69` backoff terikat `deadline`; `verified_snapshot.py:150-168` `snapshot_strict_fail_closed=True`; `macro/calendar.py:91,201` XML escape & `clock.now().year`; `subagent_coordinator.py:91` default timeout eksplisit; `working_scratchpad.py` `asyncio.Lock`; aktifkan TTL reaper di `spill_store` (`F7-HIGH-15`).
  2. **Analysis, Backtest & Benchmark (`F8`)**: `outcome_evaluator.py:132,602,713` fail-closed saat equity/lot hilang (hapus fallback notional & `0.1` lot); `isolated_harness_candle_sim.py:108` guard bar H4 `+4h`; `pit_replay_runner.py:202` wajib Stage 1 nyata di mode parity; `evidence_store.py` tambahkan seed terverifikasi atau jaga `london_gold_breakout` tetap terblokir; 15 strategi `synthesized/alpha_*.py` terima parameter `as_of`; `news_digest/verification.py:111` panggil `sanitize_untrusted_news_text`; `fundamental_stage_finalize.py:106,186` immutable `deepcopy` shadow context; `benchmark/runner.py:269-272` tandai `judge_overall=None` pada `mock_llm`; `alpha_arena:186`, `prompt_evolution:512`, `reflector:125`, `memory_lifecycle_gc:183`, `library:169,270,393` bungkus ke `to_thread`; `batch_scenario_runner.py:116,143,149` normalisasi DD ke persen ekuitas; `strategies/registry.py:651` ganti `copy.copy` -> `deepcopy`; `invariant_calculator.py:394` & `output_verifier.py:261,282` pakai SSOT tunggal ADR & `min_rr`; `counterfactual_simulator.py:347-348` samakan unit USD vs persen; `prober.py:169` verifikasi via PIT backtest bukan substring; `benchmark/db_access.py:620-652` ganti monkeypatch class `ToolExecutor` dengan callback terinjeksi; `spawner_worker.py:281-283` hormati timeout caller; `decision_model_scorer.py:120` fail-closed Brier kosong & `audit_e2e_core.py:83` store nyata; `copula_tail_risk.py:144` tangani tau negatif & `garch:83` guard log returns; `stage2_cases.py:99` & `verifiers.py:204-229` paksa `read_only`; `provenance_tagger.py:318` kurs USDJPY live (bukan `150.0`); 4 strategi (`london_trend`/`london_gold`/`crude_london`/`btc_us_momentum:24`) pakai Wilder ATR kanonik; `report_generator.py:233` Calmar geometrik & guard `%` MC; `sharegpt_exporter.py:46` lock penuh; `macro_preprocessor.py:59,74,475` `clock.now()`; `prompt_evolution.py:534` `days_since` aktual; `isolated_harness.py:164` default `keep_tool_schema_invariant=False`; `simulation_clock.py:220` digits instrumen; `statistical_tests.py:54` hitung `sr_std` empiris.

#### `PR R1.7` — Pembersihan Total *Test-Pollution* di Produksi & Burn-Down 851 `except: pass`
- **Perbaikan Konkret**:
  1. **20 Situs `unittest.mock` / `MagicMock` / `_mock_name` di `src/monika/`**: bersihkan total dari `core/primitives/decision_primitives.py:1203-1207`, `unified_agent_loop.py:848-882`, `chat/tiers.py:127`, `recursive_harness/library.py:45`, `post_verifications.py:191`, `spawner_worker.py:267`, `structured_fallback.py:286-297`, `gateway/{agent_runtime.py:161,api_server.py:175}`, `telegram/controllers/media.py:47,54` (ganti dengan `Protocol`/typed interface).
  2. **13 Situs `PYTEST_CURRENT_TEST` / `"pytest" in sys.modules` di `src/monika/`**: bersihkan dari `process_guardian.py:398`, `startup_watchdog.py:31,171,197`, `task_registry.py:230`, `application/main.py:30`, `activity_logger.py:101`, `database/db.py:106`, `migrations/env.py:41`, `timesfm/sidecar.py:95`, `cli/commands/inspect_ctrl.py:67`, `cli/context.py:265,424` (ganti dengan flag konfigurasi/DI eksplisit).
  3. **60 Situs `sys.modules` Lookup/Hijack**: hapus proxy hijacking `_ChatAgentFacadeModule` (`chat_agent.py:54`), `_EstopFacadeModule` (`estop.py:62`), `macro_tools.py:125-128`, `market_data_tools.py:112-115`, `mt5_client.py:83-86`, fake `six` (`chart_generator.py:40-41`), `startup_checks.py:21-22`, `task_registry.py:91-94`, `single_asset_helpers.py:25`, `debate/helpers.py:503,522`, `pairing_service.py:64,76`.
  4. **7 `datetime.now()` Naif** (`execution_handlers:119`, `chart_generator:354,430`, `atomic_writer:150`, `mt5/execution:504`, `cleanup:121`, `tui_app/controllers/data_sync:182`) -> wajib `datetime.now(UTC)` atau `clock.now()`.
  5. **44 `print()` Non-CLI** (`lifecycle:204`, `recovery:84-211`, `report_generator:446-470`, `evals/runner:494-505`, `trading_skill_linter:243-258`, dan blok `__main__` di `vix_yfinance`, `fred_treasury_yield`, `cftc_cot`, `calendar_investing`) -> ganti dengan `logger.info` / formatter CLI.
  6. **Burn-Down 851 `except Exception/BaseException/bare: pass` di Seluruh `src/monika/`** (2 wave + AST ratchet guard):
     - *Wave 1a (Kritis & Keuangan)*: `domain/risk` (8), `application/execution` (15), `application/scheduler` (58), `application/orchestrator` (10), `application/bootstrap.py` (8), `infrastructure/brokers` (24), `infrastructure/database` (43), `core/security` (8), `core/config` (11).
     - *Wave 1b (Sisa Lapisan)*: `application/analysis` (212), `interfaces/cli` (69), `application/agent` (58), `infrastructure/data_ingestion` (46), `application/services` (36), `interfaces/dashboard` (28), `application/graph` (27), `infrastructure/providers` (27), `interfaces/telegram` (20), `application/benchmark` (19), `infrastructure/llm` (19), `infrastructure/sandboxes` (14), `application/analytics` (11), `infrastructure/browser` (11), `core/telemetry` (9), `infrastructure/mcp` (7), plus 37 sisanya (`F5-MED-02`, `F8-MED-02`, `F9-MED-03`).
- **Verification Gates R1**: `ruff check .`, `docker build .`, `tests/deploy/`, `tests/security/`, `doctor --offline`, Gate 11 production-parity simulation, `pytest tests -q -m "not live and not network"`.

---

### Tahap R2 — Pembersihan 44 Modul Mati Terverifikasi, Konsolidasi Duplikat, 89 Skrip & Dependensi SSOT (`R2.1` – `R2.4`)

#### `PR R2.1` — Triage & Penghapusan 44 Modul Mati Terverifikasi (Zero False Positives) + 74 Dead Tests
- **Daftar Eksak 23 Modul Nol-Pemanggil (`2.501 LOC`)**:
  - *Delete (Mati/Usang)*: `bounded_response.py` (71), `deadline.py` (95), `goal_driver.py` (183), `structured_output.py` (55), `moa_loop.py` (693), `socket_lifecycle_guard.py` (157), `thinking_timeout_guidance.py` (20), `trajectory_compressor.py` (192), `turn_preflight_gate.py` (30), `turn_tool_round.py` (26), `declared_figures.py` (262), `loop_guard.py` (103), `tool_plugin.py` (69), `tool_spill.py` (106), `graph/grounding.py` (53), `runtime_services.py` (33), `task_plugin.py` (229), `domain/execution/base.py` (25), `domain/ports/interface_ports.py` (24), `ws_ticket.py` (21), `omnichannel_streamer.py` (17), `gateway/pairing.py` (23).
  - *Wire jika disetujui, else Delete*: `turn_liveness.py` (14).
- **Daftar Eksak 21 Modul Mati di Balik `__init__.py` (`2.019 LOC`)**:
  - `shadow_extractor.py` (119), `tier1_inprocess.py` (199), `tier3_docker.py` (219 — kandidat *Wire* untuk sandbox Docker), `quant_sandbox/rpc_server.py` (251), `plugins/manager/manager.py` (28), `pdf_report_generator.py` (256), `event_publisher.py` (32), `harness_ports.py` (71), `local_backend.py` (194), `worktree_manager.py` (186), 5 file `tui_app/mixins/{actions,data_sync,navigation,plugins_benchmark,websocket}.py` (146), `gateway/acp_server.py` (22 — bila dikonsolidasi ke `acp_service`), 5 file `telegram/handlers/{admin_commands,callback_handler,market_commands,media_handlers,system_commands}.py` (259).
- **Plus Simbol/Sub-modul Mati Lain**: `session_plan.py` (`SessionPlan`), `pricing.py:19,34` (`PricingTier`), 4 stub contrib plugins (`discord_alert.py`, `custom_indicator.py`, `example_scraper.py`, `paper_plugin.py`), `width_budget.py`, `agent_loop.py`, serta `microstructure.py:144,167,186` (Roll spread, Amihud, Kyle lambda — sambungkan ke screener atau hapus).
- **Modul Aktif yang DILINDUNGI (Dilarang Dihapus)**: `benchmark/task_specs/*` (termasuk `registry.py` dipakai `runner.py:17`), `token_drift_tracker.py`, `dashboard/routes/{backtest,mcp_server,trace_search,uploads}.py` (terpasang di `ALL_ROUTERS`), `cli/chat/session.py`, dan `mcp/servers/*` (entrypoint subprocess).

#### `PR R2.2` — Konsolidasi Subsistem Paralel, Shim & Duplikat
- Pensiunkan shim `brokers/mt5_client.py` (migrasi 42 pemanggil ke `brokers/mt5/client.py`); gabungkan `model_discipline.py` + `prompt_disciplines.py`; satukan triple Tool Registry (`registry.py`, `tool_registry.py`, `tool_executor.py`, `tools_definitions.py`) ke `UnifiedToolRegistry` dan hapus fallback `default_tool_registry` di `executor.py:522-525,735-737`; satukan 3 sistem spill ke `SpillStore`; satukan dual `TodoItem`; hapus fallback legacy `debate_node`/`risk_evaluator_node` di `workflow.py:24,397`; deduplikasi `OrderStateMachine`, `dynamic_correlation.py`, dan `EMA50` Supertrend di `playbook_screener.py:1023`; rapikan `agent/__init__.py:6-21`, `workspace_chart/__init__.py:23-24` (hapus ekspor privat `_clamp_*`), `protocol/__init__.py:13`, dan `database/models.py` barrel; ganti nama `tools/domain/execution_handlers.py` agar tidak bertabrakan dengan `handlers/execution_handlers.py`; bersihkan `harness/`, `utils/plugins/`, `SafeDict` (`loader.py:587`), `coherence_flag_tracker.py`, dan `ssvp_coordinator.py`.

#### `PR R2.3` — Konsolidasi Total 89 File `scripts/` & `.gitignore`
- Hapus `consolidate_sqlite_dbs.py`, `update_index_toc.py`, `codemod_legacy_imports.py`; audit & arsipkan/hapus **28 skrip untracked** lalu ganti pola blacklist terbalik `.gitignore:107-150`; perbaiki **14 `BAD_SYSPATH`** & **14 `MISSING_SYSPATH`**; wajibkan `--dry-run` default + `--confirm` + deduplikasi idempoten `SessionToolRecord` pada `migrate_sqlite_to_canonical.py` & `sync_deep_history_mt5.py`; ubah `llm_debate_ab_tester.py:73` memakai `--fixtures` di `tests/fixtures/` (bukan `~/.gemini`); perbaiki `check_env_keys.py` (mode Trial vs Full); tambah `ensure_utf8_streams()` di `benchmark_debate_openrouter.py`, `generate_benchmark_leaderboard.py`, `reset_paper_trades.py`; hapus `PYTEST_CURRENT_TEST=1` & tambah marker CI di `run_tests.{bat,sh}`; delegasikan `scripts/empirical_alpha/evaluator.py` (indikator + `get_pip_size` + `ddof=1` + `vwap`) ke `monika.domain.indicators.classic` & `monika.domain.risk.instruments`.

#### `PR R2.4` — Sinkronisasi Dependensi, Artefak Root, CRLF & Logger SSOT
- Samakan `pyright==1.1.414` di `pyproject.toml` & `requirements.txt`, pisahkan `requirements-dev.txt` + optional `[doc]`, audit `requirements-timesfm.txt`; arsipkan/hapus `benchmark_report.md` & `model_quadrant_analysis.html` dari root; pindahkan 2 fixture `.txt` keluar dari `src/monika/application/benchmark/fixtures/macro/`; normalisasi 21 file CRLF `infrastructure/` via `.gitattributes` LF (`F4-LOW-01`); ubah `logging.getLogger("TradingAgent.*")` di `domain/` ke `logging.getLogger(__name__)` (`F2-LOW-03`).
- **Verification Gates R2**: `ruff check .`, `pyright`, `pytest tests -q -m "not live and not network"`, `generate_ast_docs.py --check`.

---

### Tahap R3 — Penegakan Clean Architecture Sejati (`1.056` `application -> infrastructure` & `334` `sqlalchemy` -> `0`) (`R3.1` – `R3.6`)

#### `PR R3.1` — 8 Canonical Domain Ports & `UnitOfWorkPort` di `src/monika/domain/ports/`
1. `UnitOfWorkPort` & Repository Ports (`695` refs `infrastructure/database`)
2. `BrokerGatewayPort` (`82` refs `brokers` — satukan `BrokerPort` vs `BrokerPlugin`)
3. `MarketDataFeedPort` (`80` refs `data_ingestion`)
4. `NotificationPort` (`65` refs `notifications`)
5. `ModelProviderPort` (`48` refs `providers`)
6. `LlmRuntimePort` (`41` refs `llm`)
7. `SandboxAndStoragePort` (`23` refs `storage`/`sandboxes`/`ml`)
8. `AuthAndMcpPort` (`22` refs `auth`/`mcp`/`credentials`/`graph`/`network`/`browser`/`lsp`/`catalogs`)

#### `PR R3.2`–`PR R3.5` — Migrasi Bertahap 4 Wave (196 File Referensi `get_session`/`AsyncSession`)
- **PR R3.2 (*Wave A*)**: `application/services/` (`250` — selesaikan `F6-CRIT-23` memutus pewarisan domain analyzer & dirty session post-rollback), `application/execution/` (`80`), `application/analytics/` (`41`).
- **PR R3.3 (*Wave B*)**: `application/scheduler/` (`205`), `application/orchestrator/` (`38` — `F6-HIGH-06`), `application/protocol/` (`12` — selesaikan `F6-CRIT-30` N+1 SQL).
- **PR R3.4 (*Wave C*)**: `application/analysis/` (`157`, `92` `sqlalchemy`), `application/backtest/` (hapus 4 `__import__` circular di `pit_*_runner.py`), `benchmark/`, `evals/`, injeksikan `AlphaCatalogLoader` dari `bootstrap.py` agar `_PHASE3_STATIC_CATALOG_IO_FILES` terhapus.
- **PR R3.5 (*Wave D*)**: `application/graph/` (`100` — satukan 19 blok `get_session()` di `data_node.py` ke 1 `UnitOfWork`, hapus commit mid-flight & `_session_lock`), `application/agent/` (`95` — pindahkan `memory_supervisor.py:104` `PRAGMA shrink_memory` ke port repo), `diagnostics/`/`validation/`/`calibration/`/`plugins/`, dan hapus `importlib` di `heartbeat_writer.py:189`, `lifecycle.py:348`, `admin_strategies.py:27` (hanya 5 lazy loader CLI & `unified_registry` yang tetap terdokumentasi).

#### `PR R3.6` — Kunci Permanen `.importlinter` & AST Guards 5 Layer
- Perketat `[importlinter:contract:3]` melarang `monika.infrastructure`, `sqlalchemy`, `aiosqlite`, `asyncpg`, `MetaTrader5` di `monika.application` (hanya mengecualikan `monika.application.bootstrap`); hapus seluruh `ignore_imports` di `.importlinter:50,244-248` (`interfaces -> gateway/telegram` cross-imports `F9-HIGH-27`); perluas `tests/architecture/test_layer_contracts.py` melarang lintas-layer `importlib`, `unittest.mock`, `PYTEST_CURRENT_TEST`, naive `datetime.now()`, non-CLI `print()`, `sys.modules` hijacking, serta memasang *ratchet guard* `except: pass`.
- **Verification Gates R3**: `lint-imports`, `test_layer_contracts.py`, `pyright`, full `pytest`, Gate 11 simulation.

---

### Tahap R4 — Single Composition Root & Dependency Injection (`R4.1` – `R4.3`)

#### `PR R4.1` — Eliminasi 28 Instansiasi Manual & Factory Nol-Argumen
- Wajibkan `TradingAgent`, `CycleScheduler`, `ReactiveGraph`, `ExecutionNode`, `TelegramController`, dan `PointInTimeBacktestEngine` menerima `ExecutionService` (11 situs), `PositionSizer` (10 situs), dan `RiskGate` (7 situs) dari `ServiceContainer` (`bootstrap.py`); hapus factory nol-argumen di `bootstrap.py:433,436`; sambungkan `BrokerAdapterRegistry`; hapus properti mati `event_store`/`plugin_manager` di `core/container.py:129,137`.

#### `PR R4.2` — Refactor Dashboard `_dependencies` Global Dict & Gateway Isolation
- Pindahkan seluruh state route FastAPI dari dict global `_dependencies` di `interfaces/dashboard/routes/` ke `app.state.container` dengan `Depends(get_container)`; perkeras/konsolidasikan `gateway/acp_server.py` (`F9-HIGH-12`); hapus akses privat `hub._listeners` di `user_approval_service.py:154`.

#### `PR R4.3` — Pensiunkan `RiskPortRegistry` (`55` Refs) & Seluruh 42 Singleton `get_instance()`
- Pensiunkan `RiskPortRegistry`, `AgentNotifier._shared_bot`, `PluginEngine._instance`, dan satukan `PluginManager`/`HookDispatcher` ke dalam `ServiceContainer` untuk seluruh **42 modul singleton** terverifikasi:
  `readonly_replay_cache`, `task_registry`, `turn_lease_manager`, `frozen_snapshot`, `prompt_section_registry`, `decay_monitor`, `adhoc_manager`, `isolated_harness`, `interactive_question`, `tools/registry`, `tool_result_storage`, `plugins/engine/engine`, `plugins/engine/hooks`, `unified_cron_engine`, `market_snapshot_service`, `pairing_service`, `unified_runtime`, `config_manager`, `core/container`, `activity_logger`, `operator_feedback`, `token_budgeter`, `trading_cycle_event_log`, `vector_factor_engine`, `regime_detector`, `candle_ring_buffer`, `market_data_bus`, `approval_hub`, `invariants/registry`, `risk_rule_plugin`, `idempotency_guard`, `mt5/client`, `credential_pool`, `circuit_breaker`, `web_search`, `cycle_budget_guard`, `llmlingua_compressor`, `mcp/client`, `http_client_factory`, `runtime_model_registry`, `spill_store`, `webhook_ingress`.
- **Verification Gates R4**: `doctor --offline`, full `pytest`, Gate 11 simulation (memverifikasi hanya 1 instance `RiskGate` & `Settings` aktif lintas CLI, Dashboard, Telegram, dan Scheduler).

---

### Tahap R5 — Dekomposisi Seluruh 65 God Modules (`>=800 LOC`) & Eliminasi 75 Mixins (`R5.1` – `R5.4`)

#### `PR R5.1` — Tier 1 (`>1.500 LOC`, 7 File)
1. `unified_agent_loop.py` (`4.059`) -> `TurnRunner`, `ToolDispatchCoordinator`, `ContextBudgetManager`, `StreamRelay`.
2. `rust_bridge.py` (`3.282`) -> `_ffi_loader.py`, `_indicators_ffi.py`, `_smc_ffi.py`, `_risk_ffi.py`, `_portfolio_ffi.py`.
3. `paper_tracker.py` (`1.736`) -> `PaperPositionBook`, `PaperFillEvaluator`, `PaperEquityProjector`.
4. `chat_tool_router.py` (`1.676`) -> `ChatToolPolicy`, `ChatToolDispatcher`.
5. `risk_gate.py` (`1.629`) -> koordinator tipis mengkomposisikan 4 evaluator terinjeksi.
6. `analysis_submission.py` (`1.576`) -> `SubmissionValidator`, `SubmissionPersister`.
7. `context_compressor.py` (`1.561`) -> `MessageBudgeter`, `SummaryCompactor`, `MediaTokenEstimator`.

#### `PR R5.2` — Tier 2 (`1.000–1.499 LOC`, 27 File Produksi; Kecualikan Migrasi Historis `0001_initial_schema.py` 1.492 LOC)
`cycle_scheduler` (1.496), `unified_cron_engine` (1.486), `decision_primitives` (1.477), `brief_submission` (1.476), `graph_cycle_scheduler` (1.473), `position_sizing` (1.445 — sekaligus gabungkan `calculate_with_session` & `calculate` yang duplikat `F2-HIGH-04`), `broker_adapter` (1.400), `analysis_preflight` (1.350), `analysis_validation` (1.350), `news_watcher` (1.331), `trigger_checker` (1.309), `strategy_synthesis_scheduler` (1.287), `playbook_screener` (1.276), `executors/analysis_submission` (1.246), `plugins/engine/engine` (1.204), `trading_service` (1.197), `approval_hub` (1.172), `trailing_stop_manager` (1.170), `turn_tool_pipeline` (1.162), `schemas.py` (1.137 — pecah per domain config), `tool_repair` (1.134), `startup_checks` (1.120), `memory_store_repository` (1.077), `edge_strategy_runner` (1.072), `file_patch_engine` (1.059), `preplanned_executor` (1.038), `advanced_quant_tools` (1.033).

#### `PR R5.3` — Tier 3 (`800–999 LOC`, 30 File)
`bootstrap.py` (994), `tools/executor` (994), `chat/coordinator` (992), `technical_indicator_service` (944), `unified_registry` (943), `tool_guardrails` (936), `chart_generator` (930), `dashboard_trading_service` (918), `position_guardian` (917), `smc_tools` (915), `definitions/system` (910), `order_reconciler` (903), `analysis_data_repository` (902), `ibkr_adapter` (886), `tool_classification` (880), `_risk_state_mixin` (872), `code_execution_rpc` (865), `chat/tiers` (865), `domain/indicators/classic` (863), `doctor` (860), `mt5/market_data` (858), `market_structure_service` (851), `portfolio_checks` (836), `system_info` (836), `system_tools` (831), `core/analytics/pricing` (828), `market_workspace_service` (827), `position_synchronizer` (807), `database/cleanup` (800), `emergency_manager` (800).

#### `PR R5.4` — Eliminasi Seluruh 75 Kelas Mixin di 14 Hierarki Host + Guard Ceiling LOC
- Ubah komposisi 14 hierarki host: `ChatAgent` [7], `NewsDigest` [7], `Stage2Formatters` [1], `PerAssetRunner` [10], `ToolExecutor` [5], `ExecutionService` [12], `AgentOrchestrator` [4], `domain/execution/base` [1], `RiskGate` [5], `MT5Client` [4], `RiskRepository` [3], `OpenAIChat` [1], `TradingDashboard TUI` [7 — hapus duplikat definisi `_TuiMixinBase` di `tui_app/base.py:20,81`!], dan `TelegramBot` [8 — termasuk `TelegramFormatterMixin` -> `TelegramFormatter`].
- **Verification Gates R5**: `ruff`, `pyright`, `lint-imports`, full `pytest`, Gate 12 Rust parity, Gate 11 simulation.

---

### Tahap R6 — Test Suite Honesty & Restructuring (`1.001` Files), Frontend/TUI/UX Real Fixes, CI Hardening & 100% Docs SSOT (`R6.1` – `R6.5`)

#### `PR R6.1` — Restrukturisasi Direktori & Penamaan `tests/`
- Migrasikan seluruh `1.001` file ke struktur cermin `tests/{unit,integration,architecture,e2e}/` mengikuti `src/monika/`: gabungkan **9 klaster direktori ganda** (`provider`/`providers`, `agent`, `strategies`, `memory`, `mcp`, `services`, `skills`, `llm`, `analysis/tools`), bongkar grab-bag `tests/utils/` (64 file), pindahkan **121 file root**, dan ganti nama **102 file historis** (`test_phase*`/`wave*`/`cycle*`/`fase*`/`audit*`/`p0*`).

#### `PR R6.2` — Reformasi Kejujuran Test & Detoks `tests/conftest.py` (`778 -> ~200 LOC`)
- Tulis ulang **113 file** yang mem-patch method privat (`_*`, dimulai dari `test_application_execution_full_coverage.py` 96 patch & `test_domain_risk_full_coverage.py` 53 patch), **3 file `mock-dominated`** (`test_cleanup.py` termasuk hapus duplikat import `timezone`, `test_backtest_command.py`, `test_scraper_language_isolation.py`), `test_web_reader.py:101`, `test_schema_completeness_and_migrations.py` (`MockOp0012/0015/0016`), **21 fungsi `def test_*` tanpa assert**, ubah nama fixture berawalan `test_*` (`test_timeout_watchdog`, `test_db_session`, `test_client`, `test_container`), tambah perbandingan numerik Python murni di `test_yang_zhang_parity`, hapus **6 baris `# type: ignore`/`# noqa`**, ganti **21 `time.sleep`** ke clock palsu, dan ganti **9 `pytest.skip`** (ubah `test_api_frontend_contract.py` dari regex `api.ts` ke `openapi.ts`).
- Pangkas `tests/conftest.py` pasca R4: hapus fake `six`, monkeypatch privat `asyncpg`, registrasi `RiskPortRegistry` saat import, dan 14+ `autouse` patch; pertahankan hanya watchdog 30s (`per_test_timeout_watchdog`), isolasi `tmp_path`, `db_session` SQLite, dan blokir network/Telegram eksternal.

#### `PR R6.3` — Perbaikan Nyata Frontend, TUI & UX Audit Iteration 04 (`F9` + `UX-04`)
- `frontend/src/hooks/useAgentChatWs.ts:13`: ganti `Date.now() + Math.random()` -> `crypto.randomUUID()`.
- `frontend/src/components/layout/header/HeaderTelemetryAndModals.tsx:52`: tampilkan engine DB aktual dari `/api/v1/health` (SQLite vs PGSQL).
- `src/monika/interfaces/cli/tui_app/controllers/actions.py:49,87,136,196`: pakai ulang `ClientSession` & base URL dari config; `theme.py` & `chat/completer.py` default ke tema `swiss_precision` (hapus default `retro_vintage`); `tui_app/constants.py:40-55` ambil status cek risiko live & ganti warna hardcoded `#141820` dengan token.
- **Perbaikan Nyata Temuan UX Audit Iterasi 04**: berantas `6` pelanggaran tipografi `<11px` -> `0`, `72` touch targets `<24px` -> `0`, `176 (Dark) / 143 (Light)` kegagalan kontras WCAG 2.2 AA -> `0`, dan optimalkan kebocoran heap 20-tab switch dari `+17.09 MB` menjadi `<=10 MB`.

#### `PR R6.4` — Hardening `.github/workflows/ci.yml` & `Makefile`
- CI: samakan database ke `pgvector/pgvector:pg16` (`monika_trading`); tambahkan job `docker-build-smoke` (`docker build .`), `python scripts/generate_design_tokens.py --check`, `test_rust_risk_parity.py` & `test_rust_simulation_parity.py` pada Gate 12, tes validasi env-var `deploy/install_vps.*`, tes paritas dependensi `pyproject.toml` vs `requirements.txt`, dan cek import seluruh skrip aktif `scripts/`.
- `Makefile`: pakai `venv\Scripts\python.exe`, `$env:NODE_OPTIONS='--max-old-space-size=4096'`, `PYTHONIOENCODING=utf-8`, serta tambahkan target `lint-imports`, `frontend`, dan `cargo`.

#### `PR R6.5` — Sinkronisasi 100% Dokumentasi, ADR, Desain, UX-Audit & Aset
- Selesaikan **15 kontradiksi keras** di `PRD.md`, `OVERVIEW.md`, `ADR-001..005`, `README.md`, `SETUP_GUIDE.md`, `CONTRIBUTING.md`, `CHANGELOG.md`, dan `polars_adoption_architecture.md:239-241` (`calculate_*_pl` fiktif).
- Sinkronkan **12 status `docs/designs/` & `SITEMAP.md`**; arsipkan/hapus `docs/design_system.html`; otomasi `docs/quality/baseline.json` di CI; perbaiki `docs/ux-audit/` (`collect_evidence.py`, path `frontend/`, laporan `OPEN: 0` jujur setelah `PR R6.3`); deduplikasi byte PNG di `docs/images/`; jalankan `scripts/generate_ast_docs.py` & verifikasi `--check`.
- **Verification Gates R6**: Seluruh Gates 1–12 (`ruff`, `ruff format --check`, `lint-imports`, `pyright`, full `pytest`, `generate_ast_docs.py --check`, `generate_openapi_types.py --check --check-coverage`, `generate_design_tokens.py --check`, `doctor --offline`, `npm run build`, Rust parity, Gate 11 simulation).

---

## 3. Matriks Keterlacakan 100% Temuan -> PR (`Finding-to-PR Traceability Matrix`, Fase 1–10)

Tabel berikut memetakan **seluruh 285 temuan live (`OPEN`/`PARTIAL`)** dari Fase 1 sampai Fase 10 (dari `CRITICAL` hingga `LOW`) ke PR targetnya.

| Fase | Daftar ID Temuan Live (`OPEN`/`PARTIAL`) | PR Target | Gate Verifikasi Wajib |
|:---|:---|:---|:---|
| **F1** (12) | `F1-CRIT-03`, `F1-CRIT-04`, `F1-HIGH-01`, `F1-HIGH-02`, `F1-HIGH-04`, `F1-HIGH-07`, `F1-HIGH-08`, `F1-MED-02`, `F1-MED-03`, `F1-MED-05` | `R1.3` | `ruff`, `pyright`, Gate 12 Rust parity, Gate 11 sim |
| **F1** (sisa) | `F1-HIGH-05` (`PricingTier` dead schema), `F1-MED-04` (`test_yang_zhang_parity`) | `R2.1`, `R6.2` | `pytest`, Gate 12 Rust parity |
| **F2** (14) | `F2-CRIT-06`, `F2-CRIT-08`, `F2-CRIT-09`, `F2-HIGH-01`, `F2-HIGH-02`, `F2-HIGH-03`, `F2-HIGH-10`, `F2-MED-06` | `R1.3` | `pytest tests/risk/`, `hypothesis`, Gate 11 sim |
| **F2** (sisa) | `F2-CRIT-07`, `F2-HIGH-08`, `F2-HIGH-04`, `F2-MED-01`, `F2-MED-03`, `F2-LOW-03` | `R4.1`/`R4.3`, `R5.2`, `R2.2`, `R2.4` | `lint-imports`, `doctor --offline`, Gate 11 sim |
| **F3** (5) | `F3-HIGH-07`, `F3-MED-05` (`confirmed_at`); `F3-HIGH-04` (microstructure); `F3-HIGH-09` (`classic.py`); `F3-HIGH-05` (`polars_adoption` doc) | `R1.3`, `R2.1`, `R5.3`, `R6.5` | `test_layer_contracts.py`, `pytest`, Gate 7 docs |
| **F4** (21) | `F4-CRIT-05`, `F4-CRIT-07`, `F4-CRIT-15`, `F4-HIGH-02..04`, `F4-HIGH-08`, `F4-HIGH-13`, `F4-HIGH-14`, `F4-HIGH-19..21`, `F4-MED-06`, `F4-MED-08`, `F4-MED-13` | `R1.4` | `pytest tests/execution/ tests/database/`, Gate 11 sim |
| **F4** (sisa) | `F4-HIGH-11` (`mt5_compat`), `F4-HIGH-22` (`MockOp`), `F4-MED-02`, `F4-MED-16`, `F4-LOW-01`, `F4-LOW-08` | `R1.2`, `R6.2`, `R2.2`, `R4.3`, `R2.4` | `pytest`, `git diff --check` |
| **F5** (21) | `F5-CRIT-10..12`, `F5-CRIT-19..21`, `F5-CRIT-23`, `F5-HIGH-01..02`, `F5-HIGH-06`, `F5-HIGH-11..13`, `F5-HIGH-16..17`, `F5-LOW-10..11` | `R1.4` | `pytest tests/llm/ tests/auth/ tests/scrapers/` |
| **F5** (sisa) | `F5-HIGH-15` (`antigravity_bridge_server`), `F5-CRIT-27` (`test_web_reader`), `F5-MED-02` (`except: pass`), `F5-MED-09` (`model_discipline`) | `R1.2`, `R6.2`, `R1.7`, `R2.2` | `ruff`, `pytest`, AST ratchet |
| **F6** (80) | `F6-CRIT-03,05,07,10,11,13,18,19,24,25,26,28`; `F6-HIGH-02..05,08,09,12,13,15..22,25,28,32..36,40`; `F6-MED-01..14,17,21..34`; `F6-LOW-01..03,06,07,15` | `R1.5` | `pytest tests/execution/ tests/scheduler/ tests/plugins/`, Gate 11 sim |
| **F6** (sisa) | `F6-CRIT-23,30`, `F6-HIGH-06,11,31,43`, `F6-HIGH-07,30,37`, `F6-CRIT-27`, `F6-HIGH-10,14`, `F6-HIGH-39`, `F6-MED-15,16,18..20,35`, `F6-LOW-08..10,13,14`, `F6-HIGH-44` | `R3.2..R3.5`, `R4.1`/`R4.3`, `R5.1..R5.4`, `R2.1`/`R2.2`, `R1.7`, `R6.2` | `lint-imports`, `doctor --offline`, full `pytest` |
| **F7** (46) | `F7-CRIT-01..04,06,08..12,14`; `F7-HIGH-04,06..10,13..17`; `F7-MED-01,02,06..12`; `F7-LOW-05` (`memory_supervisor` -> `R3.5`) | `R1.6` | `pytest tests/agent/ tests/graph/ tests/analysis/` |
| **F7** (sisa) | `F7-CRIT-13` (`mock`/`sys.modules`), `F7-LOW-02` (`_EMERGENCY_EXIT_CODE`), `F7-HIGH-01` (God files), `F7-HIGH-02` (352 infra), `F7-HIGH-03,05,11`, `F7-HIGH-18`, `F7-MED-03..05`, `F7-LOW-01,04,06`, `F7-LOW-03` | `R1.7`, `R5.1..R5.3`, `R3.4..R3.5`, `R2.1..R2.2`, `R4.2`, `R6.2` | `lint-imports`, `test_layer_contracts.py`, full `pytest` |
| **F8** (34) | `F8-CRIT-01,03,04,05,08,12,14,16`; `F8-HIGH-02,03,05,07,10..14,16..18`; `F8-MED-05..10,12,13`; `F8-LOW-07` | `R1.6` | `pytest tests/backtest/ tests/benchmark/ tests/analysis/`, Gate 11 sim |
| **F8** (sisa) | `F8-HIGH-01` (157 infra), `F8-MED-02` (391 `except`), `F8-LOW-03` (`PYTEST_CURRENT_TEST`), `F8-LOW-04,05,08` | `R3.4`, `R1.7`, `R2.1`/`R2.2` | `lint-imports`, `pytest`, AST ratchet |
| **F9** (14) | `F9-CRIT-04,10`, `F9-HIGH-25,26,28`; `F9-HIGH-12` (`acp_server`), `F9-MED-01` (mixins), `F9-MED-03` (`163 except`), `F9-MED-12,15,16,20`, `F9-LOW-03`, `F9-LOW-01` (`width_budget`) | `R1.5`, `R4.2`, `R5.4`, `R1.7`, `R6.3`, `R2.1` | `npm run build`, `npm test`, `pytest tests/interfaces/ tests/gateway/` |
| **F10** (38) | `F10-CRIT-01..03`, `F10-CRIT-06`, `F10-CRIT-10` + `F10-HIGH-06,07,14`; `F10-CRIT-07,09`, `F10-HIGH-01..05,08`, `F10-MED-01,02`, `F10-LOW-01,02`; `F10-CRIT-04`, `F10-MED-03,04`; `F10-CRIT-05`; `F10-CRIT-11`; `F10-CRIT-08,12`, `F10-HIGH-09..13`, `F10-MED-05..08`, `F10-LOW-03,04` | `R1.1..R1.7`, `R2.1..R2.4`, `R3.1..R3.6`, `R4.1..R4.3`, `R5.1..R5.4`, `R6.1..R6.5` | Seluruh Gates 1–12 (`AGENTS.md §3.2`) |

> **Status Keterlacakan**: `285 / 285` temuan live (`100.0%`) + seluruh *UX Audit Iteration 04* (`6` `<11px`, `72` touch targets, `176/143` contrast, `+17.09 MB` heap) dan *runtime hygiene* (`20` mock, `13` pytest, `60` `sys.modules`, `7` naive `datetime`, `44` `print()`, `851` `except: pass`) **terpetakan tanpa satu pun celah tersisa**.
