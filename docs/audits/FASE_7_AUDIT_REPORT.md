# Laporan Audit Arsitektur Forensik — FASE 7: Application Layer II (Agent Runtime, Next-Gen Unified Harness, LangGraph Cognitive Workflow & Multi-Turn Tooling Engine)

> **Dokumen**: `docs/audits/FASE_7_AUDIT_REPORT.md`
> **Tanggal Audit**: 2026-11-21
> **Peran Pengaudit**: Hostile Principal AI Agent Runtime & Cognitive Graph Architect
> **Cakupan Terverifikasi 100%**: **248 File Python** (**83.247 LOC** — dipindai AST 100% dan dibaca langsung 100% baris demi baris termasuk seluruh 4.359 baris `unified_agent_loop.py`, 0% sampling) + **4 YAML Desk Presets** (`src/monika/application/graph/presets/*.yaml`) + **Audit Silang** terhadap 3 file tumpukan chat Telegram (`src/monika/interfaces/telegram/{chat_agent,chat_compaction,chat_tool_router}.py`), runtime introspection `UnifiedToolRegistry` / `ToolRegistry` / `ProgressiveToolRegistry` / `tools_definitions`, `core/security/tool_classification.py`, `core/config/role_profiles.py`, `.importlinter`, `PRD.md`, `docs/designs/monika_sota_unified_harness_architecture.md`, `docs/designs/monika_unified_general_and_trading_harness.md`, serta 306 file unit test terkait Fase 7 (2.118 fungsi test).
> **Prinsip Audit**: Zero-Trust Forensic Mindset (Hukum Besi 1–8 `.prompt_audit_10_fase.md`). Tidak satu pun file kode produksi di `src/` atau `tests/` diubah selama audit.

---

## 1. Ringkasan Eksekutif & Skor Kesehatan Arsitektur Fase 7

### 1.1 Diagnosis Jujur untuk Pemilik (Bahasa Awam)

Fase 7 adalah **otak dan tangan** dari Monika: tempat AI berpikir multi-langkah (`UnifiedAgentLoop`), tempat para analis AI berdebat sebelum mengambil keputusan trading (`LangGraph`), dan tempat AI memanggil 242 perkakas (*tools*) untuk membaca pasar, menjalankan kode, mengakses terminal, atau mengajukan order.

Berdasarkan pemeriksaan forensik 100% baris demi baris terhadap seluruh 248 file Python (83.247 baris kode) dan 4 file YAML preset, **lapisan otak dan perkakas Monika saat ini berada dalam kondisi KRITIS — BELUM AMAN untuk operasi live trading otonom 24/7**. Meski banyak fitur canggih sudah dibangun, tambal sulam antar-generasi (*legacy* vs *next-gen harness*) meninggalkan **celah keamanan RCE (*Remote Code Execution*), celah pembangkangan RiskGate yang dapat mengeksekusi trade yang sudah ditolak, serta telemetri palsu yang menyesatkan pemilik**:

1. **Trade yang Sudah Ditolak RiskGate Dapat "Hidup Kembali" dan Dieksekusi (`execution_node.py:38`)**:
   Di node eksekusi akhir LangGraph, kode menulis `actionable = state.get("approved_trades") or state.get("actionable_trades", [])`. Dalam bahasa Python, daftar kosong `[]` (artinya **0 trade disetujui RiskGate**) dianggap "palsu" (*falsy*), sehingga Python otomatis loncat ke sisi kanan dan **mengambil daftar `actionable_trades` sebelum disaring RiskGate**! Diperparah lagi, `reflection_node.py:296` sudah mengisi kunci `approved_trades` **sebelum `risk_gate_node` berjalan**. Ini pelanggaran langsung pilar keselamatan uang nyata.
2. **Sandbox Eksekusi Kode AI (`code_execution_rpc.py:752`) Tembus 100% (Remote Code Execution)**:
   Monika memeriksa kode Python buatan AI dengan AST validator untuk melarang modul `os` dan `socket`. **Namun setelah validasi lulus**, server justru menempelkan baris `import ... os as _rpc_os, socket as _rpc_socket` di bagian atas skrip yang sama! Kode apa pun yang dijalankan AI tinggal memanggil `_rpc_os.system(...)` atau `_rpc_socket` untuk mengambil alih komputer host sepenuhnya tanpa terdeteksi AST validator.
3. **LLM Bisa Mematikan Trailing Stop Semua Posisi Terbuka Tanpa RiskGate (`position_mgmt.py:287-309`)**:
   Tool `set_trailing_stop` dimasukkan ke dalam `TRADING_TOOLSET` (`unified_registry.py:63`). LLM cukup mengirim parameter `{"disabled": true}` tanpa nomor tiket, dan handler langsung mengubah `trailing_override_json` **semua posisi terbuka** lalu `commit()` ke database — tanpa melewati `RiskGate` dan tanpa persetujuan operator.
4. **Eskalasi Hak Akses di Chat Telegram (`chat_tool_router.py:1508-1585`)**:
   Saat pengguna chat mengetik kata umum seperti `mt5`, `metatrader`, `mql5`, atau pertanyaan sistem, router otomatis memasukkan tool berbahaya (`terminal`, `computer_use`, `compile_mql5_ea`, `manage_cron`) ke daftar tool LLM tanpa memeriksa apakah pengguna adalah admin.
5. **Kaos 242 Tool & "Amnesia Kapabilitas" (`unified_registry.py`)**:
   Terdapat **3 registry paralel** (`registry.py`, `tool_registry.py`, `unified_registry.py`), **2 executor** (`executor.py`, `tool_executor.py`), dan **2 pohon definisi** (`tools_definitions.py` vs `definitions/*`). Akibatnya:
   - **242 dari 242 tool** di `UnifiedToolRegistry` memiliki `capability = None` (tidak satu pun mengisi `ToolCapability`!).
   - Tool yang menulis ke database (`create_behavioral_alert`) dan memicu scan sistem (`trigger_market_scan`) ditandai `parallel_safe = True` sehingga bisa bertabrakan saat dieksekusi paralel.
   - `ProgressiveToolRegistry` memiliki **7 nama tool hantu** (`browser_click`, `browser_navigate`, `browser_snapshot`, `browser_type`, `list_dir`, `run_python_script`, `terminal_interactive_start`) yang tidak ada di `UnifiedToolRegistry`, sehingga memuat kategori `BROWSER` menghasilkan 0 tool.
   - `definitions/system.py` mendefinisikan `delegate_specialist_analysis` yang tidak terdaftar di `UnifiedToolRegistry`, dan `GetMarketCorrelationsHandler` terdaftar ganda di dua file yang saling menimpa (`sentiment_data.py` berisi stub rusak).
6. **Telemetri Palsu & Matematika yang Mengelabui Pemilik (`system_info.py:768-800`, `trading_tools.py:104-115`)**:
   Tool `get_latency_breakdown` mengembalikan **angka P50/P90/P99 fiktif yang di-hardcode** (`stage_1_macro: 420ms`, `overall_pipeline_p50_sec: 1.9s`), dan `get_slippage_summary` mengembalikan profil friksi statis palsu alih-alih data eksekusi nyata. Sementara `analytical_query_builder.py:247` mengalikan return per-trade dengan $\sqrt{252}$ sehingga angka *Sharpe Ratio* menggelembung secara menyesatkan.
7. **Monster 4.359 Baris (`unified_agent_loop.py`), 22 File Mati (*Dead Code*), & Kebocoran Kode Test di Produksi**:
   - `unified_agent_loop.py` membengkak menjadi **4.359 LOC** karena menampung 14 tanggung jawab berbeda sekaligus — bahkan mengimpor `from unittest.mock import MagicMock, AsyncMock` langsung di kode produksi (`L870, L879`) agar test lama tidak gagal!
   - **22 file Python** (5.100+ LOC) di Fase 7 adalah bangkai arsitektur mati (*true orphans*, 0 pemanggil produksi nyata), termasuk `moa_loop.py` yang berisi nama model fiktif (`GPT-6-Astra`, `DeepSeek-V4-Pro`), `interactive_question.py` yang belum pernah didaftarkan, dan `tier1_inprocess.py` / `tier3_docker.py` / `quant_sandbox/rpc_server.py` yang tidak pernah disambungkan.
   - `reactive_graph.py:231` mengimpor modul `monika.application.calibration.confidence_calibrator` yang **tidak ada** (seharusnya `monika.core.calibration.confidence_calibrator`), dan error-nya ditelan diam-diam oleh `except Exception`, sehingga kalibrasi confidence pada seluruh jalur reaktif **diam-diam mati 100%**.
   - **348 import langsung `application -> infrastructure`** dan **149 import langsung `sqlalchemy`** menjadikan Clean Architecture di Fase 7 sekadar slogan di kertas.

### 1.2 Metrik Kuantitatif Forensik & Skor Kesehatan Fase 7

| Metrik Forensik | Hasil Scan & Baca Aktual (2026-11-21) | Target Standar Industri Modern |
| :--- | ---: | ---: |
| Total File Python Fase 7 Terpindai & Terbaca 100% | **248 / 248 file (83.247 LOC)** | 100% |
| Total File YAML Preset Terverifikasi | **4 / 4 file YAML** (16/16 tool valid) | 100% |
| Audit Silang Tumpukan Chat Telegram | **3 / 3 file** (`interfaces/telegram/chat_*.py`) | 100% |
| Pelanggaran Layer Langsung `application -> infrastructure` | **348 import** | **0** (via Domain Ports & DI) |
| Pelanggaran Layer Langsung `application -> interfaces` | **0 import** | **0** |
| Import Langsung `sqlalchemy` di Application Layer Fase 7 | **149 import** | **0** (hanya di Repository Infra) |
| Penyelundupan `importlib` / `__import__` | **6 pemanggilan** | **0** (kecuali explicit plugin loader) |
| Manipulasi `sys.modules` / Metaclass Monkeypatch Hacks | **7 file** (termasuk Telegram facade) | **0** |
| Kebocoran `unittest.mock` di Kode Produksi | **2 tempat** (`unified_agent_loop.py:870,879`) | **0** |
| God Files (`>= 800 LOC`) | **21 file** (terbesar: `unified_agent_loop.py` 4.359 LOC) | **0** (`< 400–500 LOC`) |
| Kandidat 0 Static Prod Callers -> Verifikasi Forensik | **63 kandidat AST** -> **22 TRUE UNWIRED/ORPHAN FILES** + **1 kelas mati** (`TurnPhaseMachine`) -> diputuskan: **5 WIRE**, **7 EXTRACT & CONSOLIDATE**, **11 SAFE DELETE** + **41 aktif dinamis** (`domain/*`, `handlers/*`, `monitors/*`, `mixins/*`, `composite_tools.py`, `mcp_bridge.py`) | **0 unwired/dead/orphan** |
| Duplikat / Facade Shim / Subsistem Paralel | **29 file** (3 registry, 2 executor, 3 stack chat, 4 kompresor, 3 spill store, 2 debate engine) | **0 duplikat (SSOT)** |
| Tool Parity (`UnifiedToolRegistry` vs `definitions/*` vs `Progressive`) | **242 Unified** (242/242 `capability=None`!) \| **3 defined hilang** \| **7 phantom Progressive** \| **31 Unified tanpa schema di `definitions/*`** | **100% paritas & 100% `ToolCapability` terisi** |
| Blok `except Exception` Tertelan | **775 blok** | Terbatas, spesifik, fail-closed |
| Mutable Module-Level Globals | **50 variabel** (termasuk cache/dict tanpa batas OOM) | **0** (scoped via DI Container) |
| Suite Test Terkait Fase 7 (Dimensi A12) | **306 file / 2.118 test** (`23` zero-assert, `10` mock-only assert) | 0 zero-assert / mock-only test |
| **Total Temuan Audit Terverifikasi** | **14 CRITICAL \| 18 HIGH \| 12 MEDIUM \| 6 LOW (50 Temuan)** | **0 CRITICAL, 0 HIGH** |
| **Skor Kesehatan Arsitektur Fase 7** | **29 / 100 (UNSAFE FOR LIVE / CRITICAL REMEDIATION REQUIRED)** | **>= 90 / 100** |

### 1.3 Ringkasan Distribusi Per Sub-Paket Fase 7

| Sub-Paket | Jumlah File `.py` | Total LOC | Infra Imports | God Files (`>=800`) | True Orphans | Status Dominan |
| :--- | ---: | ---: | ---: | ---: | ---: | :--- |
| `application/agent/` (root) | 29 | 8.168 | 27 | 2 | 12 | `DEAD_CORPSES \| SECURITY_RISK \| GOD_FILE` |
| `application/agent/chat/` | 11 | 4.958 | 38 | 2 | 0 | `LAYER_VIOLATION \| KV_CACHE_BREAK \| MIXIN_SOUP` |
| `application/agent/harness/` | 34 | 15.533 | 16 | 4 | 3 | `GOD_MONSTER \| BLOCKING_IO \| CROSS_SESSION_BUG` |
| `application/agent/monitors/` | 9 | 1.599 | 13 | 0 | 0 | `LAYER_VIOLATION \| FLOAT_MATH` |
| `application/agent/team/` | 2 | 222 | 0 | 0 | 0 | `GLOBAL_SINGLETON` |
| `application/graph/` (root) | 6 | 2.139 | 9 | 0 | 1 | `BROKEN_IMPORT \| SPLIT_BRAIN \| NO_OTEL` |
| `application/graph/nodes/` | 10 | 3.482 | 50 | 0 | 0 | `CRITICAL_FAIL_OPEN \| IN_PLACE_MUTATION` |
| `application/graph/nodes/debate/` | 9 | 2.406 | 24 | 0 | 0 | `SPLIT_BRAIN \| SYS_MODULES_HACK \| PARTISAN_SWARM` |
| `application/graph/nodes/risk/` | 6 | 1.533 | 15 | 0 | 0 | `IN_PLACE_MUTATION \| FABRICATED_ATR` |
| `application/analysis/tools/` (root) | 20 | 7.160 | 7 | 4 | 2 | `TRIPLE_REGISTRY \| DUAL_EXECUTOR \| GOD_FILE` |
| `application/analysis/tools/definitions/` | 10 | 4.698 | 0 | 1 | 0 | `SCHEMA_DRIFT \| GOD_FILE` |
| `application/analysis/tools/domain/` | 29 | 6.138 | 32 | 0 | 0 | `LAYER_VIOLATION \| BLOCKING_IO \| DUPLICATES` |
| `application/analysis/tools/environments/` | 5 | 623 | 1 | 0 | 2 | `UNWIRED_TIERS \| BLOCKING_SUBPROCESS` |
| `application/analysis/tools/handlers/` | 53 | 17.189 | 105 | 3 | 1 | `LAYER_COLLAPSE \| FAKE_TELEMETRY \| RISKGATE_BYPASS` |
| `application/analysis/tools/kernel/` | 7 | 1.761 | 3 | 1 | 0 | `CRITICAL_RCE_ESCAPE \| NO_WIN32_JOB` |
| `application/analysis/tools/mixins/` | 6 | 5.382 | 8 | 4 | 0 | `GOD_MIXIN_SOUP \| MID_FLIGHT_COMMIT \| FAKE_LEDGER` |
| `application/analysis/tools/quant_sandbox/` | 2 | 256 | 0 | 0 | 1 | `TRUE_ORPHAN` |
| **TOTAL FASE 7** | **248** | **83.247** | **348** | **21** | **22** | **UNSAFE / CRITICAL REMEDIATION REQUIRED** |

---

## 2. Tabel Inventaris Forensik 100% File (Ledger Bukti Baca & Scan)

### 2.1 Inventaris 4 File YAML Desk Presets & 3 File Pembanding Chat Telegram

| # | Kategori | File (Klik untuk Buka) | LOC / Baris | Status Verifikasi | Catatan Forensik |
|---:|---|---|---:|---|---|
| Y1 | `graph/presets` | [`src/monika/application/graph/presets/crypto_trading_desk.yaml`](file:///D:/monika/src/monika/application/graph/presets/crypto_trading_desk.yaml) | 45 | `VERIFIED (8/8 tools valid)` | 4 role (`crypto_risk_manager`, dll.), protocol `majority_with_risk_veto`; namun single risk veto diturunkan jadi caution oleh `team_compiler.py:588`! |
| Y2 | `graph/presets` | [`src/monika/application/graph/presets/gold_commodity_desk.yaml`](file:///D:/monika/src/monika/application/graph/presets/gold_commodity_desk.yaml) | 43 | `VERIFIED (8/8 tools valid)` | 4 role, target `XAUUSD/XAGUSD/XTIUSD/XBRUSD`, protocol `unanimous_macro_confirmation`, min conf `0.70`. |
| Y3 | `graph/presets` | [`src/monika/application/graph/presets/investment_committee.yaml`](file:///D:/monika/src/monika/application/graph/presets/investment_committee.yaml) | 44 | `VERIFIED (6/6 tools valid)` | 4 role, target `ALL`, protocol `judicial_arbitration`, min conf `0.65`. |
| Y4 | `graph/presets` | [`src/monika/application/graph/presets/macro_rates_fx_desk.yaml`](file:///D:/monika/src/monika/application/graph/presets/macro_rates_fx_desk.yaml) | 42 | `VERIFIED (10/10 tools valid)` | 4 role, target `EURUSD/GBPUSD/USDJPY/AUDUSD`, protocol `pm_lead_synthesis`, min conf `0.60`. |
| C1 | `interfaces/telegram` | [`src/monika/interfaces/telegram/chat_agent.py`](file:///D:/monika/src/monika/interfaces/telegram/chat_agent.py) | 308 | `DUPLICATE/SHIM \| SYS_MODULES_HACK` | Tumpukan chat ke-3; memakai metaclass `_TelegramChatAgentMeta` (L57-78) dan `_TelegramChatAgentModule` (L282-308) yang membajak `sys.modules[__name__].__class__` demi test mock lama. |
| C2 | `interfaces/telegram` | [`src/monika/interfaces/telegram/chat_compaction.py`](file:///D:/monika/src/monika/interfaces/telegram/chat_compaction.py) | 9 | `DUPLICATE/SHIM` | Facade 9 baris re-export `application.agent.chat_compaction`. |
| C3 | `interfaces/telegram` | [`src/monika/interfaces/telegram/chat_tool_router.py`](file:///D:/monika/src/monika/interfaces/telegram/chat_tool_router.py) | 9 | `DUPLICATE/SHIM` | Facade 9 baris re-export `application.agent.chat_tool_router`. |

### 2.2 Seluruh 248 File Python Fase 7 (100,00% Dipindai AST & Dibaca Langsung)

| # | Subpaket | File (Klik untuk Buka) | LOC | Prod Callers | Test Callers | Infra/SA Imports | Swallowed Excepts | Klasifikasi Status |
|---:|---|---|---:|---:|---:|---:|---:|---|
| 1 | `agent` | [`src/monika/application/agent/__init__.py`](file:///D:/monika/src/monika/application/agent/__init__.py) | 30 | 1 (0 init) | 0 | 0/0 | 0 | `HEALTHY` |
| 2 | `agent` | [`src/monika/application/agent/agent_loop.py`](file:///D:/monika/src/monika/application/agent/agent_loop.py) | 378 | 2 (0 init) | 5 | 0/0 | 5 | `HEALTHY` |
| 3 | `agent` | [`src/monika/application/agent/bounded_response.py`](file:///D:/monika/src/monika/application/agent/bounded_response.py) | 71 | 0 (0 init) | 1 | 0/0 | 1 | `UNWIRED/ORPHAN` |
| 4 | `agent/chat` | [`src/monika/application/agent/chat/__init__.py`](file:///D:/monika/src/monika/application/agent/chat/__init__.py) | 53 | 1 (0 init) | 0 | 2/0 | 0 | `LAYER_VIOLATION` |
| 5 | `agent/chat` | [`src/monika/application/agent/chat/action_execution.py`](file:///D:/monika/src/monika/application/agent/chat/action_execution.py) | 778 | 2 (1 init) | 2 | 13/4 | 7 | `SECURITY/FINANCIAL_RISK | LAYER_VIOLATION` |
| 6 | `agent/chat` | [`src/monika/application/agent/chat/action_state.py`](file:///D:/monika/src/monika/application/agent/chat/action_state.py) | 376 | 1 (1 init) | 3 | 6/5 | 5 | `LAYER_VIOLATION` |
| 7 | `agent/chat` | [`src/monika/application/agent/chat/base.py`](file:///D:/monika/src/monika/application/agent/chat/base.py) | 277 | 8 (1 init) | 0 | 0/1 | 0 | `LAYER_VIOLATION` |
| 8 | `agent/chat` | [`src/monika/application/agent/chat/constants.py`](file:///D:/monika/src/monika/application/agent/chat/constants.py) | 70 | 4 (1 init) | 2 | 0/0 | 2 | `HEALTHY` |
| 9 | `agent/chat` | [`src/monika/application/agent/chat/coordinator.py`](file:///D:/monika/src/monika/application/agent/chat/coordinator.py) | 992 | 2 (1 init) | 8 | 3/1 | 9 | `SMELL/GOD_FILE | LAYER_VIOLATION` |
| 10 | `agent/chat` | [`src/monika/application/agent/chat/history.py`](file:///D:/monika/src/monika/application/agent/chat/history.py) | 163 | 2 (1 init) | 0 | 4/3 | 4 | `LAYER_VIOLATION` |
| 11 | `agent/chat` | [`src/monika/application/agent/chat/pending_actions.py`](file:///D:/monika/src/monika/application/agent/chat/pending_actions.py) | 60 | 6 (1 init) | 4 | 0/0 | 2 | `HEALTHY` |
| 12 | `agent/chat` | [`src/monika/application/agent/chat/prompt_builder.py`](file:///D:/monika/src/monika/application/agent/chat/prompt_builder.py) | 791 | 4 (1 init) | 9 | 2/2 | 9 | `LAYER_VIOLATION` |
| 13 | `agent/chat` | [`src/monika/application/agent/chat/streaming.py`](file:///D:/monika/src/monika/application/agent/chat/streaming.py) | 533 | 3 (1 init) | 5 | 2/0 | 3 | `SECURITY/FINANCIAL_RISK | LAYER_VIOLATION` |
| 14 | `agent/chat` | [`src/monika/application/agent/chat/tiers.py`](file:///D:/monika/src/monika/application/agent/chat/tiers.py) | 865 | 2 (1 init) | 3 | 6/1 | 2 | `SECURITY/FINANCIAL_RISK | SMELL/GOD_FILE | LAYER_VIOLATION` |
| 15 | `agent` | [`src/monika/application/agent/chat_agent.py`](file:///D:/monika/src/monika/application/agent/chat_agent.py) | 54 | 9 (0 init) | 2 | 0/0 | 0 | `DUPLICATE/SHIM` |
| 16 | `agent` | [`src/monika/application/agent/chat_compaction.py`](file:///D:/monika/src/monika/application/agent/chat_compaction.py) | 137 | 2 (0 init) | 2 | 1/0 | 0 | `SECURITY/FINANCIAL_RISK | LAYER_VIOLATION` |
| 17 | `agent` | [`src/monika/application/agent/chat_tool_router.py`](file:///D:/monika/src/monika/application/agent/chat_tool_router.py) | 1637 | 9 (0 init) | 8 | 1/0 | 1 | `SECURITY/FINANCIAL_RISK | SMELL/GOD_FILE | LAYER_VIOLATION` |
| 18 | `agent` | [`src/monika/application/agent/deadline.py`](file:///D:/monika/src/monika/application/agent/deadline.py) | 95 | 0 (0 init) | 1 | 0/0 | 3 | `UNWIRED/ORPHAN` |
| 19 | `agent` | [`src/monika/application/agent/empty_response_guard.py`](file:///D:/monika/src/monika/application/agent/empty_response_guard.py) | 198 | 1 (0 init) | 2 | 0/0 | 0 | `HEALTHY` |
| 20 | `agent` | [`src/monika/application/agent/error_classifier.py`](file:///D:/monika/src/monika/application/agent/error_classifier.py) | 281 | 1 (0 init) | 2 | 1/0 | 0 | `DUPLICATE/SHIM | LAYER_VIOLATION` |
| 21 | `agent` | [`src/monika/application/agent/estop.py`](file:///D:/monika/src/monika/application/agent/estop.py) | 73 | 16 (0 init) | 6 | 0/0 | 0 | `DUPLICATE/SHIM` |
| 22 | `agent/harness` | [`src/monika/application/agent/harness/__init__.py`](file:///D:/monika/src/monika/application/agent/harness/__init__.py) | 3 | 1 (0 init) | 0 | 0/0 | 0 | `HEALTHY` |
| 23 | `agent/harness` | [`src/monika/application/agent/harness/action_reviewer.py`](file:///D:/monika/src/monika/application/agent/harness/action_reviewer.py) | 79 | 0 (0 init) | 1 | 0/0 | 1 | `UNWIRED/ORPHAN` |
| 24 | `agent/harness` | [`src/monika/application/agent/harness/anti_slop_gate.py`](file:///D:/monika/src/monika/application/agent/harness/anti_slop_gate.py) | 263 | 6 (0 init) | 1 | 0/0 | 0 | `HEALTHY` |
| 25 | `agent/harness` | [`src/monika/application/agent/harness/context_compressor.py`](file:///D:/monika/src/monika/application/agent/harness/context_compressor.py) | 1474 | 5 (0 init) | 11 | 2/0 | 5 | `SMELL/GOD_FILE | LAYER_VIOLATION` |
| 26 | `agent/harness` | [`src/monika/application/agent/harness/error_classifier.py`](file:///D:/monika/src/monika/application/agent/harness/error_classifier.py) | 26 | 1 (0 init) | 1 | 1/0 | 0 | `DUPLICATE/SHIM | LAYER_VIOLATION` |
| 27 | `agent/harness` | [`src/monika/application/agent/harness/fs_observation_policy.py`](file:///D:/monika/src/monika/application/agent/harness/fs_observation_policy.py) | 133 | 1 (0 init) | 4 | 0/0 | 0 | `HEALTHY` |
| 28 | `agent/harness` | [`src/monika/application/agent/harness/general_tool_pruner.py`](file:///D:/monika/src/monika/application/agent/harness/general_tool_pruner.py) | 259 | 1 (0 init) | 2 | 0/0 | 2 | `HEALTHY` |
| 29 | `agent/harness` | [`src/monika/application/agent/harness/goal_driver.py`](file:///D:/monika/src/monika/application/agent/harness/goal_driver.py) | 183 | 0 (0 init) | 2 | 0/0 | 0 | `UNWIRED/ORPHAN` |
| 30 | `agent/harness` | [`src/monika/application/agent/harness/harness_state.py`](file:///D:/monika/src/monika/application/agent/harness/harness_state.py) | 386 | 2 (0 init) | 6 | 0/0 | 0 | `HEALTHY` |
| 31 | `agent/harness` | [`src/monika/application/agent/harness/interactive_todo.py`](file:///D:/monika/src/monika/application/agent/harness/interactive_todo.py) | 159 | 1 (0 init) | 2 | 0/0 | 0 | `HEALTHY` |
| 32 | `agent/harness` | [`src/monika/application/agent/harness/message_repair.py`](file:///D:/monika/src/monika/application/agent/harness/message_repair.py) | 388 | 1 (0 init) | 2 | 0/0 | 0 | `HEALTHY` |
| 33 | `agent/harness` | [`src/monika/application/agent/harness/physical_deliverable_gate.py`](file:///D:/monika/src/monika/application/agent/harness/physical_deliverable_gate.py) | 344 | 2 (0 init) | 5 | 0/0 | 4 | `HEALTHY` |
| 34 | `agent/harness` | [`src/monika/application/agent/harness/pseudo_tool_parser.py`](file:///D:/monika/src/monika/application/agent/harness/pseudo_tool_parser.py) | 208 | 2 (0 init) | 2 | 0/0 | 2 | `HEALTHY` |
| 35 | `agent/harness` | [`src/monika/application/agent/harness/repeat_tool_guard.py`](file:///D:/monika/src/monika/application/agent/harness/repeat_tool_guard.py) | 81 | 0 (0 init) | 1 | 0/0 | 0 | `UNWIRED/ORPHAN` |
| 36 | `agent/harness` | [`src/monika/application/agent/harness/repetition_guard.py`](file:///D:/monika/src/monika/application/agent/harness/repetition_guard.py) | 85 | 1 (0 init) | 1 | 0/0 | 0 | `DUPLICATE/SHIM` |
| 37 | `agent/harness` | [`src/monika/application/agent/harness/session_surface.py`](file:///D:/monika/src/monika/application/agent/harness/session_surface.py) | 678 | 1 (0 init) | 7 | 2/0 | 2 | `LAYER_VIOLATION` |
| 38 | `agent/harness` | [`src/monika/application/agent/harness/shared_task_board.py`](file:///D:/monika/src/monika/application/agent/harness/shared_task_board.py) | 572 | 1 (0 init) | 2 | 0/0 | 1 | `SECURITY/FINANCIAL_RISK` |
| 39 | `agent/harness` | [`src/monika/application/agent/harness/spill_store.py`](file:///D:/monika/src/monika/application/agent/harness/spill_store.py) | 94 | 1 (0 init) | 3 | 1/0 | 0 | `LAYER_VIOLATION` |
| 40 | `agent/harness` | [`src/monika/application/agent/harness/stall_guard.py`](file:///D:/monika/src/monika/application/agent/harness/stall_guard.py) | 202 | 1 (0 init) | 2 | 0/0 | 1 | `HEALTHY` |
| 41 | `agent/harness` | [`src/monika/application/agent/harness/structured_output.py`](file:///D:/monika/src/monika/application/agent/harness/structured_output.py) | 55 | 0 (0 init) | 2 | 0/0 | 1 | `HEALTHY` |
| 42 | `agent/harness` | [`src/monika/application/agent/harness/subagent_coordinator.py`](file:///D:/monika/src/monika/application/agent/harness/subagent_coordinator.py) | 159 | 3 (0 init) | 2 | 1/0 | 3 | `SECURITY/FINANCIAL_RISK | LAYER_VIOLATION` |
| 43 | `agent/harness` | [`src/monika/application/agent/harness/symbol_segment_planner.py`](file:///D:/monika/src/monika/application/agent/harness/symbol_segment_planner.py) | 102 | 1 (0 init) | 1 | 0/0 | 0 | `HEALTHY` |
| 44 | `agent/harness` | [`src/monika/application/agent/harness/tool_batch_planner.py`](file:///D:/monika/src/monika/application/agent/harness/tool_batch_planner.py) | 124 | 2 (0 init) | 3 | 0/0 | 2 | `HEALTHY` |
| 45 | `agent/harness` | [`src/monika/application/agent/harness/tool_repair.py`](file:///D:/monika/src/monika/application/agent/harness/tool_repair.py) | 1134 | 7 (0 init) | 8 | 0/0 | 8 | `SMELL/GOD_FILE` |
| 46 | `agent/harness` | [`src/monika/application/agent/harness/tool_scheduler.py`](file:///D:/monika/src/monika/application/agent/harness/tool_scheduler.py) | 495 | 3 (0 init) | 6 | 0/0 | 4 | `HEALTHY` |
| 47 | `agent/harness` | [`src/monika/application/agent/harness/trade_stop_gates.py`](file:///D:/monika/src/monika/application/agent/harness/trade_stop_gates.py) | 107 | 1 (0 init) | 2 | 0/0 | 0 | `HEALTHY` |
| 48 | `agent/harness` | [`src/monika/application/agent/harness/turn_deliverables.py`](file:///D:/monika/src/monika/application/agent/harness/turn_deliverables.py) | 241 | 1 (0 init) | 3 | 0/0 | 2 | `HEALTHY` |
| 49 | `agent/harness` | [`src/monika/application/agent/harness/turn_failure_diagnostics.py`](file:///D:/monika/src/monika/application/agent/harness/turn_failure_diagnostics.py) | 280 | 3 (0 init) | 2 | 0/0 | 1 | `HEALTHY` |
| 50 | `agent/harness` | [`src/monika/application/agent/harness/turn_journal.py`](file:///D:/monika/src/monika/application/agent/harness/turn_journal.py) | 408 | 4 (0 init) | 2 | 0/0 | 2 | `SECURITY/FINANCIAL_RISK` |
| 51 | `agent/harness` | [`src/monika/application/agent/harness/turn_stop_auditor.py`](file:///D:/monika/src/monika/application/agent/harness/turn_stop_auditor.py) | 627 | 1 (0 init) | 6 | 1/0 | 0 | `LAYER_VIOLATION` |
| 52 | `agent/harness` | [`src/monika/application/agent/harness/turn_tool_pipeline.py`](file:///D:/monika/src/monika/application/agent/harness/turn_tool_pipeline.py) | 1223 | 1 (0 init) | 3 | 1/1 | 10 | `DUPLICATE/SHIM | SMELL/GOD_FILE | LAYER_VIOLATION` |
| 53 | `agent/harness` | [`src/monika/application/agent/harness/unified_agent_loop.py`](file:///D:/monika/src/monika/application/agent/harness/unified_agent_loop.py) | 4359 | 12 (1 init) | 48 | 7/1 | 27 | `SECURITY/FINANCIAL_RISK | SMELL/GOD_FILE | LAYER_VIOLATION` |
| 54 | `agent/harness` | [`src/monika/application/agent/harness/user_approval_service.py`](file:///D:/monika/src/monika/application/agent/harness/user_approval_service.py) | 204 | 1 (0 init) | 1 | 0/0 | 2 | `SECURITY/FINANCIAL_RISK` |
| 55 | `agent/harness` | [`src/monika/application/agent/harness/verification_evidence_ledger.py`](file:///D:/monika/src/monika/application/agent/harness/verification_evidence_ledger.py) | 398 | 3 (0 init) | 6 | 0/0 | 0 | `HEALTHY` |
| 56 | `agent` | [`src/monika/application/agent/moa_alternation.py`](file:///D:/monika/src/monika/application/agent/moa_alternation.py) | 97 | 2 (0 init) | 1 | 0/0 | 0 | `UNWIRED/ORPHAN` |
| 57 | `agent` | [`src/monika/application/agent/moa_loop.py`](file:///D:/monika/src/monika/application/agent/moa_loop.py) | 693 | 0 (0 init) | 4 | 0/0 | 3 | `UNWIRED/ORPHAN` |
| 58 | `agent` | [`src/monika/application/agent/moa_trace.py`](file:///D:/monika/src/monika/application/agent/moa_trace.py) | 139 | 1 (0 init) | 1 | 0/0 | 2 | `UNWIRED/ORPHAN` |
| 59 | `agent/monitors` | [`src/monika/application/agent/monitors/__init__.py`](file:///D:/monika/src/monika/application/agent/monitors/__init__.py) | 32 | 1 (0 init) | 1 | 0/0 | 0 | `HEALTHY` |
| 60 | `agent/monitors` | [`src/monika/application/agent/monitors/db_health.py`](file:///D:/monika/src/monika/application/agent/monitors/db_health.py) | 41 | 0 (1 init) | 1 | 2/1 | 2 | `LAYER_VIOLATION` |
| 61 | `agent/monitors` | [`src/monika/application/agent/monitors/drawdown_monitor.py`](file:///D:/monika/src/monika/application/agent/monitors/drawdown_monitor.py) | 187 | 0 (1 init) | 2 | 3/1 | 3 | `SECURITY/FINANCIAL_RISK | LAYER_VIOLATION` |
| 62 | `agent/monitors` | [`src/monika/application/agent/monitors/margin_monitor.py`](file:///D:/monika/src/monika/application/agent/monitors/margin_monitor.py) | 92 | 0 (1 init) | 2 | 1/0 | 4 | `LAYER_VIOLATION` |
| 63 | `agent/monitors` | [`src/monika/application/agent/monitors/memory_supervisor.py`](file:///D:/monika/src/monika/application/agent/monitors/memory_supervisor.py) | 271 | 1 (1 init) | 2 | 1/0 | 8 | `LAYER_VIOLATION` |
| 64 | `agent/monitors` | [`src/monika/application/agent/monitors/paper_trade_monitor.py`](file:///D:/monika/src/monika/application/agent/monitors/paper_trade_monitor.py) | 45 | 0 (1 init) | 0 | 1/0 | 1 | `LAYER_VIOLATION` |
| 65 | `agent/monitors` | [`src/monika/application/agent/monitors/process_guardian.py`](file:///D:/monika/src/monika/application/agent/monitors/process_guardian.py) | 526 | 1 (1 init) | 2 | 0/0 | 14 | `SMELL` |
| 66 | `agent/monitors` | [`src/monika/application/agent/monitors/scraper_loop.py`](file:///D:/monika/src/monika/application/agent/monitors/scraper_loop.py) | 94 | 0 (1 init) | 0 | 5/1 | 3 | `LAYER_VIOLATION` |
| 67 | `agent/monitors` | [`src/monika/application/agent/monitors/startup_watchdog.py`](file:///D:/monika/src/monika/application/agent/monitors/startup_watchdog.py) | 311 | 5 (1 init) | 4 | 0/0 | 7 | `HEALTHY` |
| 68 | `agent` | [`src/monika/application/agent/readonly_replay_cache.py`](file:///D:/monika/src/monika/application/agent/readonly_replay_cache.py) | 151 | 1 (0 init) | 5 | 0/0 | 3 | `HEALTHY` |
| 69 | `agent` | [`src/monika/application/agent/repetition_guard.py`](file:///D:/monika/src/monika/application/agent/repetition_guard.py) | 98 | 1 (0 init) | 1 | 0/0 | 0 | `DUPLICATE/SHIM` |
| 70 | `agent` | [`src/monika/application/agent/scratchpad_guard.py`](file:///D:/monika/src/monika/application/agent/scratchpad_guard.py) | 113 | 2 (0 init) | 1 | 0/0 | 0 | `HEALTHY` |
| 71 | `agent` | [`src/monika/application/agent/socket_lifecycle_guard.py`](file:///D:/monika/src/monika/application/agent/socket_lifecycle_guard.py) | 157 | 0 (0 init) | 3 | 0/0 | 5 | `UNWIRED/ORPHAN` |
| 72 | `agent` | [`src/monika/application/agent/startup_checks.py`](file:///D:/monika/src/monika/application/agent/startup_checks.py) | 1116 | 2 (1 init) | 10 | 21/3 | 27 | `SECURITY/FINANCIAL_RISK | SMELL/GOD_FILE | LAYER_VIOLATION` |
| 73 | `agent` | [`src/monika/application/agent/state_rewind.py`](file:///D:/monika/src/monika/application/agent/state_rewind.py) | 167 | 1 (0 init) | 4 | 1/0 | 0 | `LAYER_VIOLATION` |
| 74 | `agent` | [`src/monika/application/agent/task_registry.py`](file:///D:/monika/src/monika/application/agent/task_registry.py) | 573 | 10 (1 init) | 8 | 2/0 | 6 | `LAYER_VIOLATION` |
| 75 | `agent/team` | [`src/monika/application/agent/team/__init__.py`](file:///D:/monika/src/monika/application/agent/team/__init__.py) | 23 | 0 (0 init) | 0 | 0/0 | 0 | `HEALTHY` |
| 76 | `agent/team` | [`src/monika/application/agent/team/team_messaging.py`](file:///D:/monika/src/monika/application/agent/team/team_messaging.py) | 199 | 1 (1 init) | 1 | 0/0 | 0 | `HEALTHY` |
| 77 | `agent` | [`src/monika/application/agent/thinking_timeout_guidance.py`](file:///D:/monika/src/monika/application/agent/thinking_timeout_guidance.py) | 68 | 0 (0 init) | 1 | 0/0 | 0 | `UNWIRED/ORPHAN` |
| 78 | `agent` | [`src/monika/application/agent/three_part_context_compressor.py`](file:///D:/monika/src/monika/application/agent/three_part_context_compressor.py) | 331 | 1 (0 init) | 4 | 0/0 | 2 | `UNWIRED/ORPHAN` |
| 79 | `agent` | [`src/monika/application/agent/trajectory_compressor.py`](file:///D:/monika/src/monika/application/agent/trajectory_compressor.py) | 183 | 0 (0 init) | 3 | 0/0 | 0 | `UNWIRED/ORPHAN` |
| 80 | `agent` | [`src/monika/application/agent/turn_lease_manager.py`](file:///D:/monika/src/monika/application/agent/turn_lease_manager.py) | 267 | 3 (0 init) | 2 | 0/0 | 0 | `HEALTHY` |
| 81 | `agent` | [`src/monika/application/agent/turn_liveness.py`](file:///D:/monika/src/monika/application/agent/turn_liveness.py) | 159 | 0 (0 init) | 2 | 0/0 | 1 | `UNWIRED/ORPHAN` |
| 82 | `agent` | [`src/monika/application/agent/turn_phase_machine.py`](file:///D:/monika/src/monika/application/agent/turn_phase_machine.py) | 296 | 3 (0 init) | 9 | 0/0 | 0 | `HEALTHY` |
| 83 | `agent` | [`src/monika/application/agent/turn_preflight_gate.py`](file:///D:/monika/src/monika/application/agent/turn_preflight_gate.py) | 147 | 0 (0 init) | 1 | 0/0 | 0 | `UNWIRED/ORPHAN` |
| 84 | `agent` | [`src/monika/application/agent/turn_stop_gates.py`](file:///D:/monika/src/monika/application/agent/turn_stop_gates.py) | 140 | 2 (0 init) | 2 | 0/0 | 0 | `DUPLICATE/SHIM` |
| 85 | `agent` | [`src/monika/application/agent/turn_tool_round.py`](file:///D:/monika/src/monika/application/agent/turn_tool_round.py) | 319 | 0 (0 init) | 3 | 0/0 | 3 | `UNWIRED/ORPHAN` |
| 86 | `graph` | [`src/monika/application/graph/__init__.py`](file:///D:/monika/src/monika/application/graph/__init__.py) | 1 | 0 (0 init) | 0 | 0/0 | 0 | `HEALTHY` |
| 87 | `graph` | [`src/monika/application/graph/grounding.py`](file:///D:/monika/src/monika/application/graph/grounding.py) | 53 | 0 (0 init) | 2 | 0/0 | 0 | `UNWIRED/ORPHAN` |
| 88 | `graph/nodes` | [`src/monika/application/graph/nodes/__init__.py`](file:///D:/monika/src/monika/application/graph/nodes/__init__.py) | 0 | 0 (0 init) | 0 | 0/0 | 0 | `HEALTHY` |
| 89 | `graph/nodes` | [`src/monika/application/graph/nodes/data_node.py`](file:///D:/monika/src/monika/application/graph/nodes/data_node.py) | 756 | 1 (0 init) | 5 | 16/12 | 22 | `LAYER_VIOLATION` |
| 90 | `graph/nodes/debate` | [`src/monika/application/graph/nodes/debate/__init__.py`](file:///D:/monika/src/monika/application/graph/nodes/debate/__init__.py) | 19 | 0 (0 init) | 0 | 0/0 | 0 | `HEALTHY` |
| 91 | `graph/nodes/debate` | [`src/monika/application/graph/nodes/debate/bear_dissent_node.py`](file:///D:/monika/src/monika/application/graph/nodes/debate/bear_dissent_node.py) | 151 | 2 (1 init) | 3 | 1/0 | 2 | `LAYER_VIOLATION` |
| 92 | `graph/nodes/debate` | [`src/monika/application/graph/nodes/debate/bull_advocate_node.py`](file:///D:/monika/src/monika/application/graph/nodes/debate/bull_advocate_node.py) | 180 | 2 (1 init) | 2 | 3/0 | 3 | `SECURITY/FINANCIAL_RISK | LAYER_VIOLATION` |
| 93 | `graph/nodes/debate` | [`src/monika/application/graph/nodes/debate/debate_judge_node.py`](file:///D:/monika/src/monika/application/graph/nodes/debate/debate_judge_node.py) | 606 | 2 (1 init) | 6 | 5/0 | 8 | `LAYER_VIOLATION` |
| 94 | `graph/nodes/debate` | [`src/monika/application/graph/nodes/debate/helpers.py`](file:///D:/monika/src/monika/application/graph/nodes/debate/helpers.py) | 556 | 10 (0 init) | 3 | 8/6 | 8 | `LAYER_VIOLATION` |
| 95 | `graph/nodes/debate` | [`src/monika/application/graph/nodes/debate/rebuttal_node.py`](file:///D:/monika/src/monika/application/graph/nodes/debate/rebuttal_node.py) | 159 | 2 (1 init) | 3 | 1/0 | 1 | `LAYER_VIOLATION` |
| 96 | `graph/nodes/debate` | [`src/monika/application/graph/nodes/debate/risk_evaluator_node.py`](file:///D:/monika/src/monika/application/graph/nodes/debate/risk_evaluator_node.py) | 234 | 2 (1 init) | 1 | 3/0 | 2 | `DUPLICATE/SHIM | LAYER_VIOLATION` |
| 97 | `graph/nodes/debate` | [`src/monika/application/graph/nodes/debate/round_robin_risk_nodes.py`](file:///D:/monika/src/monika/application/graph/nodes/debate/round_robin_risk_nodes.py) | 392 | 1 (0 init) | 1 | 3/0 | 6 | `LAYER_VIOLATION` |
| 98 | `graph/nodes/debate` | [`src/monika/application/graph/nodes/debate/subgraph.py`](file:///D:/monika/src/monika/application/graph/nodes/debate/subgraph.py) | 109 | 3 (1 init) | 3 | 0/0 | 0 | `HEALTHY` |
| 99 | `graph/nodes` | [`src/monika/application/graph/nodes/debate_node.py`](file:///D:/monika/src/monika/application/graph/nodes/debate_node.py) | 121 | 1 (0 init) | 3 | 3/0 | 0 | `DUPLICATE/SHIM | LAYER_VIOLATION` |
| 100 | `graph/nodes` | [`src/monika/application/graph/nodes/execution_node.py`](file:///D:/monika/src/monika/application/graph/nodes/execution_node.py) | 574 | 1 (0 init) | 4 | 6/1 | 13 | `SECURITY/FINANCIAL_RISK | LAYER_VIOLATION` |
| 101 | `graph/nodes` | [`src/monika/application/graph/nodes/fundamental_node.py`](file:///D:/monika/src/monika/application/graph/nodes/fundamental_node.py) | 395 | 1 (0 init) | 1 | 6/2 | 5 | `LAYER_VIOLATION` |
| 102 | `graph/nodes` | [`src/monika/application/graph/nodes/per_asset_node.py`](file:///D:/monika/src/monika/application/graph/nodes/per_asset_node.py) | 358 | 1 (0 init) | 1 | 9/2 | 6 | `LAYER_VIOLATION` |
| 103 | `graph/nodes` | [`src/monika/application/graph/nodes/plan_refinement_node.py`](file:///D:/monika/src/monika/application/graph/nodes/plan_refinement_node.py) | 263 | 2 (0 init) | 2 | 2/0 | 3 | `LAYER_VIOLATION` |
| 104 | `graph/nodes` | [`src/monika/application/graph/nodes/reflection_node.py`](file:///D:/monika/src/monika/application/graph/nodes/reflection_node.py) | 299 | 1 (0 init) | 1 | 4/2 | 3 | `SECURITY/FINANCIAL_RISK | LAYER_VIOLATION` |
| 105 | `graph/nodes/risk` | [`src/monika/application/graph/nodes/risk/__init__.py`](file:///D:/monika/src/monika/application/graph/nodes/risk/__init__.py) | 36 | 0 (0 init) | 1 | 0/0 | 0 | `HEALTHY` |
| 106 | `graph/nodes/risk` | [`src/monika/application/graph/nodes/risk/level_synthesizer.py`](file:///D:/monika/src/monika/application/graph/nodes/risk/level_synthesizer.py) | 272 | 3 (1 init) | 0 | 1/1 | 7 | `SECURITY/FINANCIAL_RISK | LAYER_VIOLATION` |
| 107 | `graph/nodes/risk` | [`src/monika/application/graph/nodes/risk/portfolio_synthesis.py`](file:///D:/monika/src/monika/application/graph/nodes/risk/portfolio_synthesis.py) | 303 | 1 (1 init) | 3 | 5/1 | 3 | `LAYER_VIOLATION` |
| 108 | `graph/nodes/risk` | [`src/monika/application/graph/nodes/risk/proposal_notifier.py`](file:///D:/monika/src/monika/application/graph/nodes/risk/proposal_notifier.py) | 446 | 3 (1 init) | 1 | 6/2 | 6 | `LAYER_VIOLATION` |
| 109 | `graph/nodes/risk` | [`src/monika/application/graph/nodes/risk/quant_arbitration.py`](file:///D:/monika/src/monika/application/graph/nodes/risk/quant_arbitration.py) | 400 | 1 (1 init) | 3 | 2/1 | 3 | `SECURITY/FINANCIAL_RISK | LAYER_VIOLATION` |
| 110 | `graph/nodes/risk` | [`src/monika/application/graph/nodes/risk/rejection_auditor.py`](file:///D:/monika/src/monika/application/graph/nodes/risk/rejection_auditor.py) | 76 | 2 (1 init) | 0 | 1/0 | 3 | `LAYER_VIOLATION` |
| 111 | `graph/nodes` | [`src/monika/application/graph/nodes/risk_gate_node.py`](file:///D:/monika/src/monika/application/graph/nodes/risk_gate_node.py) | 517 | 2 (0 init) | 4 | 4/0 | 7 | `SECURITY/FINANCIAL_RISK | LAYER_VIOLATION` |
| 112 | `graph/nodes` | [`src/monika/application/graph/nodes/state_pruner.py`](file:///D:/monika/src/monika/application/graph/nodes/state_pruner.py) | 199 | 1 (0 init) | 4 | 0/0 | 0 | `HEALTHY` |
| 113 | `graph` | [`src/monika/application/graph/reactive_graph.py`](file:///D:/monika/src/monika/application/graph/reactive_graph.py) | 655 | 5 (0 init) | 4 | 3/2 | 13 | `SECURITY/FINANCIAL_RISK | LAYER_VIOLATION` |
| 114 | `graph` | [`src/monika/application/graph/state.py`](file:///D:/monika/src/monika/application/graph/state.py) | 194 | 20 (0 init) | 8 | 0/0 | 2 | `HEALTHY` |
| 115 | `graph` | [`src/monika/application/graph/team_compiler.py`](file:///D:/monika/src/monika/application/graph/team_compiler.py) | 747 | 2 (0 init) | 10 | 3/0 | 2 | `SECURITY/FINANCIAL_RISK | LAYER_VIOLATION` |
| 116 | `graph` | [`src/monika/application/graph/workflow.py`](file:///D:/monika/src/monika/application/graph/workflow.py) | 489 | 4 (0 init) | 6 | 3/0 | 7 | `LAYER_VIOLATION` |
| 117 | `tools` | [`src/monika/application/analysis/tools/__init__.py`](file:///D:/monika/src/monika/application/analysis/tools/__init__.py) | 38 | 0 (1 init) | 2 | 0/0 | 0 | `HEALTHY` |
| 118 | `tools` | [`src/monika/application/analysis/tools/base_handler.py`](file:///D:/monika/src/monika/application/analysis/tools/base_handler.py) | 59 | 26 (0 init) | 2 | 0/1 | 0 | `LAYER_VIOLATION` |
| 119 | `tools` | [`src/monika/application/analysis/tools/composite_tools.py`](file:///D:/monika/src/monika/application/analysis/tools/composite_tools.py) | 408 | 7 (0 init) | 3 | 0/0 | 1 | `HEALTHY` |
| 120 | `tools/definitions` | [`src/monika/application/analysis/tools/definitions/__init__.py`](file:///D:/monika/src/monika/application/analysis/tools/definitions/__init__.py) | 22 | 1 (0 init) | 0 | 0/0 | 0 | `HEALTHY` |
| 121 | `tools/definitions` | [`src/monika/application/analysis/tools/definitions/base.py`](file:///D:/monika/src/monika/application/analysis/tools/definitions/base.py) | 105 | 9 (1 init) | 1 | 0/0 | 0 | `HEALTHY` |
| 122 | `tools/definitions` | [`src/monika/application/analysis/tools/definitions/files.py`](file:///D:/monika/src/monika/application/analysis/tools/definitions/files.py) | 62 | 1 (1 init) | 0 | 0/0 | 0 | `HEALTHY` |
| 123 | `tools/definitions` | [`src/monika/application/analysis/tools/definitions/groups.py`](file:///D:/monika/src/monika/application/analysis/tools/definitions/groups.py) | 699 | 5 (1 init) | 4 | 0/0 | 1 | `HEALTHY` |
| 124 | `tools/definitions` | [`src/monika/application/analysis/tools/definitions/intelligence.py`](file:///D:/monika/src/monika/application/analysis/tools/definitions/intelligence.py) | 506 | 2 (1 init) | 1 | 0/0 | 0 | `HEALTHY` |
| 125 | `tools/definitions` | [`src/monika/application/analysis/tools/definitions/macro.py`](file:///D:/monika/src/monika/application/analysis/tools/definitions/macro.py) | 611 | 2 (1 init) | 0 | 0/0 | 0 | `HEALTHY` |
| 126 | `tools/definitions` | [`src/monika/application/analysis/tools/definitions/market.py`](file:///D:/monika/src/monika/application/analysis/tools/definitions/market.py) | 733 | 2 (1 init) | 0 | 0/0 | 0 | `HEALTHY` |
| 127 | `tools/definitions` | [`src/monika/application/analysis/tools/definitions/smc.py`](file:///D:/monika/src/monika/application/analysis/tools/definitions/smc.py) | 279 | 2 (1 init) | 0 | 0/0 | 0 | `HEALTHY` |
| 128 | `tools/definitions` | [`src/monika/application/analysis/tools/definitions/system.py`](file:///D:/monika/src/monika/application/analysis/tools/definitions/system.py) | 910 | 2 (1 init) | 1 | 0/0 | 0 | `SMELL/GOD_FILE` |
| 129 | `tools/definitions` | [`src/monika/application/analysis/tools/definitions/trading.py`](file:///D:/monika/src/monika/application/analysis/tools/definitions/trading.py) | 771 | 2 (1 init) | 1 | 0/0 | 0 | `HEALTHY` |
| 130 | `tools/domain` | [`src/monika/application/analysis/tools/domain/__init__.py`](file:///D:/monika/src/monika/application/analysis/tools/domain/__init__.py) | 53 | 2 (1 init) | 2 | 0/0 | 0 | `HEALTHY` |
| 131 | `tools/domain` | [`src/monika/application/analysis/tools/domain/browser_session_tools.py`](file:///D:/monika/src/monika/application/analysis/tools/domain/browser_session_tools.py) | 191 | 0 (1 init) | 1 | 1/0 | 0 | `LAYER_VIOLATION` |
| 132 | `tools/domain` | [`src/monika/application/analysis/tools/domain/browser_tool.py`](file:///D:/monika/src/monika/application/analysis/tools/domain/browser_tool.py) | 204 | 0 (1 init) | 0 | 1/0 | 4 | `LAYER_VIOLATION` |
| 133 | `tools/domain` | [`src/monika/application/analysis/tools/domain/clarify_tool.py`](file:///D:/monika/src/monika/application/analysis/tools/domain/clarify_tool.py) | 60 | 0 (1 init) | 1 | 0/0 | 0 | `DUPLICATE/SHIM` |
| 134 | `tools/domain` | [`src/monika/application/analysis/tools/domain/code_execution_tool.py`](file:///D:/monika/src/monika/application/analysis/tools/domain/code_execution_tool.py) | 270 | 0 (1 init) | 3 | 0/0 | 3 | `HEALTHY` |
| 135 | `tools/domain` | [`src/monika/application/analysis/tools/domain/code_search_tool.py`](file:///D:/monika/src/monika/application/analysis/tools/domain/code_search_tool.py) | 346 | 0 (1 init) | 3 | 0/0 | 4 | `HEALTHY` |
| 136 | `tools/domain` | [`src/monika/application/analysis/tools/domain/computer_use_tool.py`](file:///D:/monika/src/monika/application/analysis/tools/domain/computer_use_tool.py) | 551 | 0 (1 init) | 7 | 0/0 | 9 | `SECURITY/FINANCIAL_RISK` |
| 137 | `tools/domain` | [`src/monika/application/analysis/tools/domain/cron_tool.py`](file:///D:/monika/src/monika/application/analysis/tools/domain/cron_tool.py) | 234 | 3 (1 init) | 3 | 0/1 | 6 | `LAYER_VIOLATION` |
| 138 | `tools/domain` | [`src/monika/application/analysis/tools/domain/delegate_tool.py`](file:///D:/monika/src/monika/application/analysis/tools/domain/delegate_tool.py) | 460 | 1 (1 init) | 5 | 0/0 | 2 | `SECURITY/FINANCIAL_RISK` |
| 139 | `tools/domain` | [`src/monika/application/analysis/tools/domain/deliverables_tool.py`](file:///D:/monika/src/monika/application/analysis/tools/domain/deliverables_tool.py) | 20 | 0 (1 init) | 0 | 0/0 | 0 | `DUPLICATE/SHIM` |
| 140 | `tools/domain` | [`src/monika/application/analysis/tools/domain/execution_handlers.py`](file:///D:/monika/src/monika/application/analysis/tools/domain/execution_handlers.py) | 98 | 2 (0 init) | 2 | 3/1 | 1 | `LAYER_VIOLATION` |
| 141 | `tools/domain` | [`src/monika/application/analysis/tools/domain/file_tools.py`](file:///D:/monika/src/monika/application/analysis/tools/domain/file_tools.py) | 180 | 0 (1 init) | 2 | 0/0 | 0 | `SECURITY/FINANCIAL_RISK` |
| 142 | `tools/domain` | [`src/monika/application/analysis/tools/domain/kanban_tools.py`](file:///D:/monika/src/monika/application/analysis/tools/domain/kanban_tools.py) | 168 | 0 (1 init) | 1 | 0/0 | 1 | `DUPLICATE/SHIM` |
| 143 | `tools/domain` | [`src/monika/application/analysis/tools/domain/lsp_tool.py`](file:///D:/monika/src/monika/application/analysis/tools/domain/lsp_tool.py) | 68 | 0 (1 init) | 1 | 1/0 | 0 | `LAYER_VIOLATION` |
| 144 | `tools/domain` | [`src/monika/application/analysis/tools/domain/macro_handlers.py`](file:///D:/monika/src/monika/application/analysis/tools/domain/macro_handlers.py) | 317 | 3 (0 init) | 2 | 6/2 | 6 | `LAYER_VIOLATION` |
| 145 | `tools/domain` | [`src/monika/application/analysis/tools/domain/multimodal_tools.py`](file:///D:/monika/src/monika/application/analysis/tools/domain/multimodal_tools.py) | 261 | 4 (1 init) | 4 | 0/0 | 3 | `HEALTHY` |
| 146 | `tools/domain` | [`src/monika/application/analysis/tools/domain/plan_mode_tools.py`](file:///D:/monika/src/monika/application/analysis/tools/domain/plan_mode_tools.py) | 104 | 0 (1 init) | 2 | 0/0 | 0 | `HEALTHY` |
| 147 | `tools/domain` | [`src/monika/application/analysis/tools/domain/position_handlers.py`](file:///D:/monika/src/monika/application/analysis/tools/domain/position_handlers.py) | 226 | 3 (0 init) | 1 | 6/2 | 7 | `LAYER_VIOLATION` |
| 148 | `tools/domain` | [`src/monika/application/analysis/tools/domain/sentiment_handlers.py`](file:///D:/monika/src/monika/application/analysis/tools/domain/sentiment_handlers.py) | 291 | 4 (0 init) | 4 | 7/3 | 8 | `LAYER_VIOLATION` |
| 149 | `tools/domain` | [`src/monika/application/analysis/tools/domain/skill_tools.py`](file:///D:/monika/src/monika/application/analysis/tools/domain/skill_tools.py) | 185 | 1 (1 init) | 3 | 0/0 | 0 | `HEALTHY` |
| 150 | `tools/domain` | [`src/monika/application/analysis/tools/domain/spill_reader_tool.py`](file:///D:/monika/src/monika/application/analysis/tools/domain/spill_reader_tool.py) | 318 | 0 (2 init) | 2 | 1/2 | 3 | `LAYER_VIOLATION` |
| 151 | `tools/domain` | [`src/monika/application/analysis/tools/domain/task_board_tools.py`](file:///D:/monika/src/monika/application/analysis/tools/domain/task_board_tools.py) | 193 | 0 (1 init) | 1 | 0/0 | 0 | `HEALTHY` |
| 152 | `tools/domain` | [`src/monika/application/analysis/tools/domain/team_messaging_tools.py`](file:///D:/monika/src/monika/application/analysis/tools/domain/team_messaging_tools.py) | 168 | 0 (1 init) | 1 | 0/0 | 0 | `HEALTHY` |
| 153 | `tools/domain` | [`src/monika/application/analysis/tools/domain/technical_handlers.py`](file:///D:/monika/src/monika/application/analysis/tools/domain/technical_handlers.py) | 264 | 1 (0 init) | 3 | 3/3 | 0 | `LAYER_VIOLATION` |
| 154 | `tools/domain` | [`src/monika/application/analysis/tools/domain/terminal_interactive_tool.py`](file:///D:/monika/src/monika/application/analysis/tools/domain/terminal_interactive_tool.py) | 276 | 0 (1 init) | 1 | 1/0 | 3 | `LAYER_VIOLATION` |
| 155 | `tools/domain` | [`src/monika/application/analysis/tools/domain/terminal_tools.py`](file:///D:/monika/src/monika/application/analysis/tools/domain/terminal_tools.py) | 186 | 0 (1 init) | 2 | 0/0 | 0 | `SECURITY/FINANCIAL_RISK` |
| 156 | `tools/domain` | [`src/monika/application/analysis/tools/domain/todo_tool.py`](file:///D:/monika/src/monika/application/analysis/tools/domain/todo_tool.py) | 176 | 0 (1 init) | 1 | 0/0 | 2 | `DUPLICATE/SHIM` |
| 157 | `tools/domain` | [`src/monika/application/analysis/tools/domain/tool_search_tools.py`](file:///D:/monika/src/monika/application/analysis/tools/domain/tool_search_tools.py) | 177 | 0 (1 init) | 4 | 0/0 | 1 | `HEALTHY` |
| 158 | `tools/domain` | [`src/monika/application/analysis/tools/domain/web_tools.py`](file:///D:/monika/src/monika/application/analysis/tools/domain/web_tools.py) | 93 | 0 (1 init) | 1 | 2/0 | 0 | `LAYER_VIOLATION` |
| 159 | `tools/environments` | [`src/monika/application/analysis/tools/environments/__init__.py`](file:///D:/monika/src/monika/application/analysis/tools/environments/__init__.py) | 23 | 0 (0 init) | 0 | 0/0 | 0 | `HEALTHY` |
| 160 | `tools/environments` | [`src/monika/application/analysis/tools/environments/base_environment.py`](file:///D:/monika/src/monika/application/analysis/tools/environments/base_environment.py) | 57 | 3 (1 init) | 0 | 0/0 | 0 | `HEALTHY` |
| 161 | `tools/environments` | [`src/monika/application/analysis/tools/environments/tier1_inprocess.py`](file:///D:/monika/src/monika/application/analysis/tools/environments/tier1_inprocess.py) | 199 | 0 (1 init) | 1 | 0/0 | 1 | `UNWIRED/ORPHAN` |
| 162 | `tools/environments` | [`src/monika/application/analysis/tools/environments/tier2_kernel.py`](file:///D:/monika/src/monika/application/analysis/tools/environments/tier2_kernel.py) | 165 | 1 (1 init) | 2 | 0/0 | 4 | `HEALTHY` |
| 163 | `tools/environments` | [`src/monika/application/analysis/tools/environments/tier3_docker.py`](file:///D:/monika/src/monika/application/analysis/tools/environments/tier3_docker.py) | 179 | 0 (1 init) | 2 | 1/0 | 0 | `UNWIRED/ORPHAN | LAYER_VIOLATION` |
| 164 | `tools` | [`src/monika/application/analysis/tools/executor.py`](file:///D:/monika/src/monika/application/analysis/tools/executor.py) | 994 | 3 (0 init) | 25 | 5/3 | 28 | `SECURITY/FINANCIAL_RISK | SMELL/GOD_FILE | LAYER_VIOLATION` |
| 165 | `tools` | [`src/monika/application/analysis/tools/file_patch_engine.py`](file:///D:/monika/src/monika/application/analysis/tools/file_patch_engine.py) | 1059 | 5 (0 init) | 9 | 0/0 | 13 | `SMELL/GOD_FILE` |
| 166 | `tools/handlers` | [`src/monika/application/analysis/tools/handlers/__init__.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/__init__.py) | 68 | 3 (0 init) | 3 | 0/0 | 0 | `HEALTHY` |
| 167 | `tools/handlers` | [`src/monika/application/analysis/tools/handlers/advanced_quant_tools.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/advanced_quant_tools.py) | 999 | 0 (1 init) | 2 | 2/2 | 7 | `SMELL/GOD_FILE | LAYER_VIOLATION` |
| 168 | `tools/handlers` | [`src/monika/application/analysis/tools/handlers/analysis_submit.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/analysis_submit.py) | 124 | 1 (1 init) | 0 | 0/1 | 0 | `DUPLICATE/SHIM | LAYER_VIOLATION` |
| 169 | `tools/handlers` | [`src/monika/application/analysis/tools/handlers/analytical_query_builder.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/analytical_query_builder.py) | 361 | 0 (1 init) | 1 | 1/2 | 2 | `LAYER_VIOLATION` |
| 170 | `tools/handlers` | [`src/monika/application/analysis/tools/handlers/behavioral_alert_tool.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/behavioral_alert_tool.py) | 94 | 0 (1 init) | 1 | 2/1 | 0 | `SECURITY/FINANCIAL_RISK | LAYER_VIOLATION` |
| 171 | `tools/handlers` | [`src/monika/application/analysis/tools/handlers/broker_profile_tool.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/broker_profile_tool.py) | 97 | 0 (1 init) | 1 | 0/1 | 0 | `LAYER_VIOLATION` |
| 172 | `tools/handlers` | [`src/monika/application/analysis/tools/handlers/category_loader.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/category_loader.py) | 229 | 0 (1 init) | 1 | 0/1 | 0 | `LAYER_VIOLATION` |
| 173 | `tools/handlers` | [`src/monika/application/analysis/tools/handlers/chart_bridge_tools.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/chart_bridge_tools.py) | 199 | 0 (1 init) | 0 | 2/0 | 4 | `LAYER_VIOLATION` |
| 174 | `tools/handlers` | [`src/monika/application/analysis/tools/handlers/db_tools.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/db_tools.py) | 427 | 1 (1 init) | 3 | 2/3 | 3 | `LAYER_VIOLATION` |
| 175 | `tools/handlers` | [`src/monika/application/analysis/tools/handlers/execution_handlers.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/execution_handlers.py) | 251 | 0 (1 init) | 0 | 1/1 | 5 | `LAYER_VIOLATION` |
| 176 | `tools/handlers` | [`src/monika/application/analysis/tools/handlers/intelligence.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/intelligence.py) | 384 | 0 (1 init) | 0 | 1/2 | 3 | `LAYER_VIOLATION` |
| 177 | `tools/handlers` | [`src/monika/application/analysis/tools/handlers/interactive_question.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/interactive_question.py) | 121 | 0 (1 init) | 2 | 0/0 | 0 | `UNWIRED/ORPHAN` |
| 178 | `tools/handlers/macro` | [`src/monika/application/analysis/tools/handlers/macro/__init__.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/macro/__init__.py) | 101 | 1 (0 init) | 0 | 0/0 | 0 | `HEALTHY` |
| 179 | `tools/handlers/macro` | [`src/monika/application/analysis/tools/handlers/macro/base.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/macro/base.py) | 65 | 7 (1 init) | 0 | 0/1 | 1 | `SECURITY/FINANCIAL_RISK | LAYER_VIOLATION` |
| 180 | `tools/handlers/macro` | [`src/monika/application/analysis/tools/handlers/macro/calendar.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/macro/calendar.py) | 230 | 3 (1 init) | 0 | 4/1 | 4 | `LAYER_VIOLATION` |
| 181 | `tools/handlers/macro` | [`src/monika/application/analysis/tools/handlers/macro/central_banks.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/macro/central_banks.py) | 689 | 3 (1 init) | 1 | 2/1 | 2 | `LAYER_VIOLATION` |
| 182 | `tools/handlers/macro` | [`src/monika/application/analysis/tools/handlers/macro/fixed_income.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/macro/fixed_income.py) | 306 | 3 (1 init) | 0 | 1/1 | 2 | `LAYER_VIOLATION` |
| 183 | `tools/handlers/macro` | [`src/monika/application/analysis/tools/handlers/macro/regime.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/macro/regime.py) | 187 | 2 (1 init) | 1 | 1/1 | 3 | `LAYER_VIOLATION` |
| 184 | `tools/handlers/macro` | [`src/monika/application/analysis/tools/handlers/macro/registration.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/macro/registration.py) | 392 | 1 (1 init) | 0 | 0/0 | 0 | `HEALTHY` |
| 185 | `tools/handlers/macro` | [`src/monika/application/analysis/tools/handlers/macro/sentiment_commodities.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/macro/sentiment_commodities.py) | 754 | 2 (1 init) | 1 | 6/1 | 12 | `LAYER_VIOLATION` |
| 186 | `tools/handlers` | [`src/monika/application/analysis/tools/handlers/macro_data.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/macro_data.py) | 360 | 0 (1 init) | 1 | 0/1 | 0 | `LAYER_VIOLATION` |
| 187 | `tools/handlers` | [`src/monika/application/analysis/tools/handlers/macro_tools.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/macro_tools.py) | 128 | 6 (1 init) | 5 | 0/0 | 0 | `DUPLICATE/SHIM` |
| 188 | `tools/handlers` | [`src/monika/application/analysis/tools/handlers/market_data.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/market_data.py) | 149 | 1 (1 init) | 1 | 0/1 | 0 | `LAYER_VIOLATION` |
| 189 | `tools/handlers/market_data_handlers` | [`src/monika/application/analysis/tools/handlers/market_data_handlers/__init__.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/market_data_handlers/__init__.py) | 85 | 1 (0 init) | 0 | 0/0 | 0 | `HEALTHY` |
| 190 | `tools/handlers/market_data_handlers` | [`src/monika/application/analysis/tools/handlers/market_data_handlers/base.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/market_data_handlers/base.py) | 28 | 5 (1 init) | 0 | 0/1 | 0 | `LAYER_VIOLATION` |
| 191 | `tools/handlers/market_data_handlers` | [`src/monika/application/analysis/tools/handlers/market_data_handlers/charts.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/market_data_handlers/charts.py) | 383 | 3 (1 init) | 0 | 2/1 | 11 | `LAYER_VIOLATION` |
| 192 | `tools/handlers/market_data_handlers` | [`src/monika/application/analysis/tools/handlers/market_data_handlers/quotes_prices.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/market_data_handlers/quotes_prices.py) | 576 | 2 (1 init) | 0 | 6/1 | 10 | `LAYER_VIOLATION` |
| 193 | `tools/handlers/market_data_handlers` | [`src/monika/application/analysis/tools/handlers/market_data_handlers/registration.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/market_data_handlers/registration.py) | 445 | 1 (1 init) | 0 | 0/0 | 0 | `HEALTHY` |
| 194 | `tools/handlers/market_data_handlers` | [`src/monika/application/analysis/tools/handlers/market_data_handlers/structures_smc.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/market_data_handlers/structures_smc.py) | 506 | 2 (1 init) | 2 | 1/1 | 4 | `LAYER_VIOLATION` |
| 195 | `tools/handlers/market_data_handlers` | [`src/monika/application/analysis/tools/handlers/market_data_handlers/technicals.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/market_data_handlers/technicals.py) | 605 | 2 (1 init) | 1 | 1/1 | 10 | `LAYER_VIOLATION` |
| 196 | `tools/handlers` | [`src/monika/application/analysis/tools/handlers/market_data_tools.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/market_data_tools.py) | 115 | 4 (1 init) | 3 | 0/0 | 0 | `DUPLICATE/SHIM` |
| 197 | `tools/handlers` | [`src/monika/application/analysis/tools/handlers/news_tools.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/news_tools.py) | 508 | 3 (1 init) | 2 | 6/4 | 11 | `LAYER_VIOLATION` |
| 198 | `tools/handlers` | [`src/monika/application/analysis/tools/handlers/pattern_similarity_tools.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/pattern_similarity_tools.py) | 73 | 0 (1 init) | 1 | 1/1 | 1 | `LAYER_VIOLATION` |
| 199 | `tools/handlers` | [`src/monika/application/analysis/tools/handlers/phase_transition.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/phase_transition.py) | 38 | 0 (1 init) | 0 | 0/1 | 0 | `LAYER_VIOLATION` |
| 200 | `tools/handlers` | [`src/monika/application/analysis/tools/handlers/position_mgmt.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/position_mgmt.py) | 337 | 5 (1 init) | 2 | 2/2 | 1 | `SECURITY/FINANCIAL_RISK | LAYER_VIOLATION` |
| 201 | `tools/handlers` | [`src/monika/application/analysis/tools/handlers/scratchpad.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/scratchpad.py) | 72 | 0 (1 init) | 0 | 0/1 | 0 | `LAYER_VIOLATION` |
| 202 | `tools/handlers` | [`src/monika/application/analysis/tools/handlers/sentiment_data.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/sentiment_data.py) | 126 | 0 (1 init) | 2 | 0/1 | 0 | `DUPLICATE/SHIM | LAYER_VIOLATION` |
| 203 | `tools/handlers` | [`src/monika/application/analysis/tools/handlers/sentiment_tools.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/sentiment_tools.py) | 145 | 1 (1 init) | 1 | 1/1 | 0 | `LAYER_VIOLATION` |
| 204 | `tools/handlers` | [`src/monika/application/analysis/tools/handlers/skills_tools.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/skills_tools.py) | 248 | 1 (1 init) | 1 | 0/1 | 3 | `LAYER_VIOLATION` |
| 205 | `tools/handlers` | [`src/monika/application/analysis/tools/handlers/smc_tools.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/smc_tools.py) | 915 | 0 (1 init) | 1 | 8/2 | 9 | `SMELL/GOD_FILE | LAYER_VIOLATION` |
| 206 | `tools/handlers` | [`src/monika/application/analysis/tools/handlers/system_info.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/system_info.py) | 817 | 1 (1 init) | 1 | 5/2 | 17 | `SECURITY/FINANCIAL_RISK | SMELL/GOD_FILE | LAYER_VIOLATION` |
| 207 | `tools/handlers` | [`src/monika/application/analysis/tools/handlers/timesfm.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/timesfm.py) | 153 | 1 (1 init) | 1 | 1/1 | 2 | `LAYER_VIOLATION` |
| 208 | `tools/handlers/trade_intel` | [`src/monika/application/analysis/tools/handlers/trade_intel/__init__.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/trade_intel/__init__.py) | 15 | 7 (1 init) | 5 | 0/0 | 0 | `HEALTHY` |
| 209 | `tools/handlers/trade_intel` | [`src/monika/application/analysis/tools/handlers/trade_intel/base.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/trade_intel/base.py) | 25 | 6 (1 init) | 0 | 0/1 | 0 | `LAYER_VIOLATION` |
| 210 | `tools/handlers/trade_intel` | [`src/monika/application/analysis/tools/handlers/trade_intel/debate.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/trade_intel/debate.py) | 723 | 2 (1 init) | 0 | 11/4 | 7 | `LAYER_VIOLATION` |
| 211 | `tools/handlers/trade_intel` | [`src/monika/application/analysis/tools/handlers/trade_intel/operations.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/trade_intel/operations.py) | 764 | 2 (1 init) | 0 | 11/3 | 9 | `SECURITY/FINANCIAL_RISK | LAYER_VIOLATION` |
| 212 | `tools/handlers/trade_intel` | [`src/monika/application/analysis/tools/handlers/trade_intel/performance.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/trade_intel/performance.py) | 691 | 2 (1 init) | 0 | 7/3 | 4 | `LAYER_VIOLATION` |
| 213 | `tools/handlers/trade_intel` | [`src/monika/application/analysis/tools/handlers/trade_intel/registry.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/trade_intel/registry.py) | 237 | 1 (1 init) | 0 | 0/0 | 0 | `HEALTHY` |
| 214 | `tools/handlers/trade_intel` | [`src/monika/application/analysis/tools/handlers/trade_intel/reporting.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/trade_intel/reporting.py) | 720 | 2 (1 init) | 0 | 9/2 | 7 | `LAYER_VIOLATION` |
| 215 | `tools/handlers/trade_intel` | [`src/monika/application/analysis/tools/handlers/trade_intel/simulation.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/trade_intel/simulation.py) | 724 | 2 (1 init) | 0 | 5/2 | 8 | `LAYER_VIOLATION` |
| 216 | `tools/handlers` | [`src/monika/application/analysis/tools/handlers/trade_intel.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/trade_intel.py) | 21 | 6 (1 init) | 5 | 0/0 | 0 | `DUPLICATE/SHIM` |
| 217 | `tools/handlers` | [`src/monika/application/analysis/tools/handlers/trading_tools.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/trading_tools.py) | 218 | 1 (1 init) | 0 | 0/0 | 2 | `SECURITY/FINANCIAL_RISK` |
| 218 | `tools/handlers` | [`src/monika/application/analysis/tools/handlers/verified_snapshot.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/verified_snapshot.py) | 161 | 1 (1 init) | 0 | 3/2 | 4 | `LAYER_VIOLATION` |
| 219 | `tools/kernel` | [`src/monika/application/analysis/tools/kernel/__init__.py`](file:///D:/monika/src/monika/application/analysis/tools/kernel/__init__.py) | 7 | 0 (0 init) | 0 | 0/0 | 0 | `HEALTHY` |
| 220 | `tools/kernel` | [`src/monika/application/analysis/tools/kernel/code_execution_rpc.py`](file:///D:/monika/src/monika/application/analysis/tools/kernel/code_execution_rpc.py) | 813 | 4 (0 init) | 9 | 0/0 | 4 | `SECURITY/FINANCIAL_RISK | SMELL/GOD_FILE` |
| 221 | `tools/kernel` | [`src/monika/application/analysis/tools/kernel/env_sanitizer.py`](file:///D:/monika/src/monika/application/analysis/tools/kernel/env_sanitizer.py) | 23 | 4 (0 init) | 1 | 0/0 | 0 | `DUPLICATE/SHIM` |
| 222 | `tools/kernel` | [`src/monika/application/analysis/tools/kernel/output_spiller.py`](file:///D:/monika/src/monika/application/analysis/tools/kernel/output_spiller.py) | 80 | 4 (0 init) | 1 | 0/0 | 1 | `DUPLICATE/SHIM` |
| 223 | `tools/kernel` | [`src/monika/application/analysis/tools/kernel/persistent_kernel.py`](file:///D:/monika/src/monika/application/analysis/tools/kernel/persistent_kernel.py) | 90 | 1 (1 init) | 1 | 0/0 | 1 | `DUPLICATE/SHIM` |
| 224 | `tools/kernel` | [`src/monika/application/analysis/tools/kernel/persistent_session_kernel.py`](file:///D:/monika/src/monika/application/analysis/tools/kernel/persistent_session_kernel.py) | 515 | 1 (0 init) | 1 | 3/0 | 12 | `LAYER_VIOLATION` |
| 225 | `tools/kernel` | [`src/monika/application/analysis/tools/kernel/sandbox_runner.py`](file:///D:/monika/src/monika/application/analysis/tools/kernel/sandbox_runner.py) | 233 | 2 (0 init) | 3 | 0/0 | 2 | `HEALTHY` |
| 226 | `tools` | [`src/monika/application/analysis/tools/loop_guard.py`](file:///D:/monika/src/monika/application/analysis/tools/loop_guard.py) | 103 | 0 (0 init) | 1 | 0/0 | 1 | `HEALTHY` |
| 227 | `tools` | [`src/monika/application/analysis/tools/mcp_bridge.py`](file:///D:/monika/src/monika/application/analysis/tools/mcp_bridge.py) | 76 | 1 (0 init) | 2 | 0/1 | 1 | `LAYER_VIOLATION` |
| 228 | `tools/mixins` | [`src/monika/application/analysis/tools/mixins/__init__.py`](file:///D:/monika/src/monika/application/analysis/tools/mixins/__init__.py) | 16 | 1 (0 init) | 0 | 0/0 | 0 | `HEALTHY` |
| 229 | `tools/mixins` | [`src/monika/application/analysis/tools/mixins/analysis_submission.py`](file:///D:/monika/src/monika/application/analysis/tools/mixins/analysis_submission.py) | 1558 | 0 (1 init) | 0 | 1/3 | 18 | `SECURITY/FINANCIAL_RISK | SMELL/GOD_FILE | LAYER_VIOLATION` |
| 230 | `tools/mixins` | [`src/monika/application/analysis/tools/mixins/analysis_validation.py`](file:///D:/monika/src/monika/application/analysis/tools/mixins/analysis_validation.py) | 1340 | 0 (1 init) | 2 | 2/2 | 12 | `SECURITY/FINANCIAL_RISK | SMELL/GOD_FILE | LAYER_VIOLATION` |
| 231 | `tools/mixins` | [`src/monika/application/analysis/tools/mixins/base.py`](file:///D:/monika/src/monika/application/analysis/tools/mixins/base.py) | 161 | 4 (1 init) | 1 | 0/1 | 0 | `LAYER_VIOLATION` |
| 232 | `tools/mixins` | [`src/monika/application/analysis/tools/mixins/brief_submission.py`](file:///D:/monika/src/monika/application/analysis/tools/mixins/brief_submission.py) | 1476 | 0 (1 init) | 3 | 2/3 | 21 | `SECURITY/FINANCIAL_RISK | SMELL/GOD_FILE | LAYER_VIOLATION` |
| 233 | `tools/mixins` | [`src/monika/application/analysis/tools/mixins/system_tools.py`](file:///D:/monika/src/monika/application/analysis/tools/mixins/system_tools.py) | 831 | 1 (1 init) | 2 | 3/2 | 7 | `SECURITY/FINANCIAL_RISK | SMELL/GOD_FILE | LAYER_VIOLATION` |
| 234 | `tools/quant_sandbox` | [`src/monika/application/analysis/tools/quant_sandbox/__init__.py`](file:///D:/monika/src/monika/application/analysis/tools/quant_sandbox/__init__.py) | 5 | 0 (0 init) | 0 | 0/0 | 0 | `HEALTHY` |
| 235 | `tools/quant_sandbox` | [`src/monika/application/analysis/tools/quant_sandbox/rpc_server.py`](file:///D:/monika/src/monika/application/analysis/tools/quant_sandbox/rpc_server.py) | 251 | 0 (1 init) | 1 | 0/0 | 3 | `UNWIRED/ORPHAN` |
| 236 | `tools` | [`src/monika/application/analysis/tools/registry.py`](file:///D:/monika/src/monika/application/analysis/tools/registry.py) | 711 | 44 (1 init) | 16 | 0/0 | 12 | `DUPLICATE/SHIM` |
| 237 | `tools` | [`src/monika/application/analysis/tools/session_scope.py`](file:///D:/monika/src/monika/application/analysis/tools/session_scope.py) | 130 | 8 (0 init) | 2 | 0/0 | 0 | `HEALTHY` |
| 238 | `tools` | [`src/monika/application/analysis/tools/terminal_process_engine.py`](file:///D:/monika/src/monika/application/analysis/tools/terminal_process_engine.py) | 538 | 1 (0 init) | 3 | 1/0 | 14 | `LAYER_VIOLATION` |
| 239 | `tools` | [`src/monika/application/analysis/tools/tool_executor.py`](file:///D:/monika/src/monika/application/analysis/tools/tool_executor.py) | 72 | 17 (0 init) | 20 | 1/1 | 0 | `DUPLICATE/SHIM | LAYER_VIOLATION` |
| 240 | `tools` | [`src/monika/application/analysis/tools/tool_guardrails.py`](file:///D:/monika/src/monika/application/analysis/tools/tool_guardrails.py) | 936 | 6 (0 init) | 12 | 0/0 | 4 | `SMELL/GOD_FILE` |
| 241 | `tools` | [`src/monika/application/analysis/tools/tool_plugin.py`](file:///D:/monika/src/monika/application/analysis/tools/tool_plugin.py) | 69 | 0 (0 init) | 1 | 0/0 | 2 | `UNWIRED/ORPHAN` |
| 242 | `tools` | [`src/monika/application/analysis/tools/tool_presentation.py`](file:///D:/monika/src/monika/application/analysis/tools/tool_presentation.py) | 95 | 0 (0 init) | 1 | 0/0 | 0 | `UNWIRED/ORPHAN` |
| 243 | `tools` | [`src/monika/application/analysis/tools/tool_registry.py`](file:///D:/monika/src/monika/application/analysis/tools/tool_registry.py) | 452 | 4 (1 init) | 10 | 0/0 | 3 | `DUPLICATE/SHIM` |
| 244 | `tools` | [`src/monika/application/analysis/tools/tool_result_storage.py`](file:///D:/monika/src/monika/application/analysis/tools/tool_result_storage.py) | 98 | 1 (0 init) | 0 | 0/0 | 2 | `DUPLICATE/SHIM` |
| 245 | `tools` | [`src/monika/application/analysis/tools/tool_search_engine.py`](file:///D:/monika/src/monika/application/analysis/tools/tool_search_engine.py) | 256 | 1 (0 init) | 3 | 0/0 | 0 | `DUPLICATE/SHIM` |
| 246 | `tools` | [`src/monika/application/analysis/tools/tool_spill.py`](file:///D:/monika/src/monika/application/analysis/tools/tool_spill.py) | 106 | 0 (0 init) | 1 | 0/0 | 2 | `DUPLICATE/SHIM` |
| 247 | `tools` | [`src/monika/application/analysis/tools/tools_definitions.py`](file:///D:/monika/src/monika/application/analysis/tools/tools_definitions.py) | 27 | 15 (0 init) | 28 | 0/0 | 0 | `DUPLICATE/SHIM` |
| 248 | `tools` | [`src/monika/application/analysis/tools/unified_registry.py`](file:///D:/monika/src/monika/application/analysis/tools/unified_registry.py) | 933 | 40 (1 init) | 30 | 0/0 | 12 | `SECURITY/FINANCIAL_RISK | SMELL/GOD_FILE` |

---

## 3. Pembongkaran 4 Target Investigasi Kritis & Evaluasi 12 Dimensi Audit (A1–A12)

### 3.1 Target Investigasi Kritis 1: Anatomi Monster `unified_agent_loop.py` (4.359 LOC) & Tumpukan Loop Lama vs Baru

`src/monika/application/agent/harness/unified_agent_loop.py` (**4.359 LOC**) adalah file terbesar di seluruh repositori Monika. Hasil bedah anatomi lengkap seluruh 4.359 baris membuktikan bahwa file ini merupakan **God Object anti-pattern** yang mencampur **14 tanggung jawab ortogonal** dalam satu kelas `UnifiedAgentLoop`:

| Rentang Baris | Tanggung Jawab yang Tercampur di `unified_agent_loop.py` | Masalah Arsitektural |
| :--- | :--- | :--- |
| `L106–174` | Resolusi konfigurasi budget domain/role (`resolve_domain_turn_budgets`) & kalkulasi biaya | Seharusnya layanan `TurnBudgetResolver` terpisah di `harness/budget.py` |
| `L177–241` | DTO `AgentExecutionResult` dengan adapter `Mapping` backward-compat | DTO tercampur dalam file runtime |
| `L353–391` | `_stub_exploration_tools`: memutasikan deskripsi tool di tengah sesi | **Merusak KV-Cache prefix invariance** (`monika_sota_unified_harness_architecture.md §3.1.3`) |
| `L427–471` | Perencanaan batch & deteksi dependensi intra-batch (`_is_tool_concurrency_safe`, `_detect_intra_batch_dependencies`) | Duplikasi parsial dari `tool_batch_planner.py` |
| `L474–521` | Klasifikasi error transient & billing (`_is_transient_error`, `_is_billing_error`) | **Duplikasi ke-3** selain `agent/error_classifier.py`, `harness/error_classifier.py`, dan `credentials/error_taxonomy.py` |
| `L523–606, L1839–2041` | Normalisasi respons multi-provider (OpenAI, Anthropic, Gemini, dict eval) | 300+ LOC parsing adapter provider yang seharusnya berada di `ProviderResponseNormalizer` |
| `L608–641` | `_apply_truncation_guardrail`: kompresor mini hardcoded | Duplikasi ke-5 konteks kompresor |
| `L686–810` | Hot-swap fallback client (`_try_fallback_swap`, `_adapt_surface_and_tools_for_client`) | **Memutasi langsung `evt.message["content"]` (`L730`) dan `evt.message.clear()` (`L798`)** serta memutasi `tools_target[:] = pruned` (`L745`) |
| `L868–906` | **`_is_auto_sync_mock`, `_get_real_client_method`** | **PELANGGARAN KRITIS `AGENTS.md §2`: Mengimpor `unittest.mock` (`MagicMock`, `AsyncMock`, `NonCallableMock`) langsung di kode produksi!** |
| `L974–1204` | Resolusi kategori role, filter tool dinamis, & LRU eviction `active_tools` | **Fail-Open** di `L1026` (`if tool_cat and not ...`) ketika kategori `None`; LRU pop (`L1163, L1190`) menghancurkan KV-Cache |
| `L1206–1465` | Adaptive thinking clamping & multi-signature LLM invocation (`run_tool_agent`, `generate_with_tools`, `generate_content`, `generate`, streaming) | Menggabungkan 6 protokol pemanggilan client berbeda tanpa interface port tunggal |
| `L1468–1830` | Safety Fortress (`_check_safety_fortress`), path checks, deliverable scoping, & operator approval | **Fail-Open** di `L1610` (`if ... resolved_cat and not ...`); 360+ LOC policy gate yang seharusnya `ToolSafetyPolicy` terpisah |
| `L2043–2177` | Financial Shield (`asyncio.shield`), fallback `ToolExecutor(session)`, & **auto-recalculate `calculate_lot_size` + injeksi bukti sintetis ke `verification_ledger` (`L2108-2137`)** | **Duplikasi ke-3** dari `_auto_verify_position_sizing` di `analysis_validation.py:1179` dan `turn_tool_pipeline.py:774`! |
| `L2307–4359` | Main ReAct loop (`run_loop` = **1.050 LOC tunggal!**), retry/compaction/anti-slop/stop-auditor/recovery/telemetry/EventStore/legacy wrappers (`run_agent`, `run_agent_from_messages`) | Kompleksitas siklomatik ekstrem; langsung mengimpor `AsyncSession` (`L39`), `ContextCompactionEngine` (`L321`), `TradingEventStore` (`L3839`), `prompt_tiers` (`L694`), `adaptive_thinking` (`L1258`) |

#### Perbandingan Generasi Lama (`application/agent/` root) vs Generasi Baru (`application/agent/harness/`)

| Pasangan Modul (`agent/` root vs `agent/harness/`) | Status Aktual di Produksi (Terverifikasi AST & `git grep`) | Diagnosis Patchwork |
| :--- | :--- | :--- |
| `agent/agent_loop.py` (378 LOC) vs `harness/unified_agent_loop.py` (4.359 LOC) | **Keduanya aktif tapi salah nama!** `agent_loop.py` bukan ReAct loop, melainkan *ad-hoc LangGraph runner* (`SystemAgentLoop.execute_ad_hoc_analysis` yang memanggil `build_trading_graph`). | Salah penamaan menyesatkan; seharusnya dipindah ke `application/graph/adhoc_runner.py`. |
| `agent/turn_tool_round.py` (319 LOC) vs `harness/turn_tool_pipeline.py` (1.223 LOC) vs `unified_agent_loop.py` | `turn_tool_round.py` = **100% BANGKAI MATI (0 prod callers)**. Sementara `turn_tool_pipeline.py` (1.223 LOC) hanya diimpor 5 fungsi pembantu kecilnya oleh `unified_agent_loop.py:82-88` — **>1.000 LOC tubuh pipeline `AgentHarness` lamanya sudah mati!** | Patchwork 3 lapis: v1 (`turn_tool_round`) mati, v2 (`turn_tool_pipeline`) 85% mati, v3 inline di `unified_agent_loop.py`. |
| `agent/turn_phase_machine.py` (296 LOC) | Kelas `TurnPhaseMachine` = **MATI (0 prod callers)** dan mengandung anti-pattern `ThreadPoolExecutor` + `asyncio.run` (`L264`). Hanya dataclass `TurnState` & `TurnPhase` yang masih diimpor oleh `unified_agent_loop.py:3380` & `turn_stop_auditor.py:26`. | Ekstrak `TurnState`/`TurnPhase` ke `harness/turn_state.py`, hapus `TurnPhaseMachine`. |
| `agent/turn_stop_gates.py` (140 LOC) vs `harness/trade_stop_gates.py` (107 LOC) + `harness/turn_stop_auditor.py` (627 LOC) | `turn_stop_gates.py` masih dipanggil `turn_stop_auditor.py:27`, padahal SOTA spec memerintahkan pensiun & konsolidasi ke `harness/trade_stop_gates.py`. | Duplikasi stop-gate di dua direktori. |
| `agent/error_classifier.py` (281 LOC) vs `harness/error_classifier.py` (26 LOC) vs `unified_agent_loop.py:474-521` | `agent/error_classifier.py` = duplikat legacy (281 LOC + `__import__('asyncio')` di `L233`). `harness/error_classifier.py` = facade 26 baris ke `credentials/error_taxonomy.py`. `unified_agent_loop.py` menulis ulang deteksi error sendiri! | 3 klasifikasi error paralel yang tidak konsisten. |
| `agent/repetition_guard.py` (98 LOC) vs `harness/repetition_guard.py` (85 LOC) vs `harness/repeat_tool_guard.py` (81 LOC) vs `harness/stall_guard.py` (202 LOC) | **4 modul anti-pengulangan paralel!** `repeat_tool_guard.py` hanya dipanggil tubuh mati `turn_tool_pipeline.py:447`. | Fragmentasi logika anti-loop di 4 file berbeda. |
| `agent/three_part_context_compressor.py` (331 LOC) + `agent/trajectory_compressor.py` (183 LOC) vs `harness/context_compressor.py` (1.474 LOC) + `agent/chat_compaction.py` (137 LOC) | `trajectory_compressor.py` (0 prod) -> memanggil `three_part_context_compressor.py` -> memanggil `moa_alternation.py` (hanya dipakai di sana & `moa_loop.py` yang juga mati!). Seluruh rantai ini adalah **pulau kode mati 5 file (1.443 LOC)**! | Bangkai arsitektur yang dipertahankan hanya oleh test lama. |
| `agent/{bounded_response, deadline, moa_loop, moa_trace, socket_lifecycle_guard, thinking_timeout_guidance, turn_liveness, turn_preflight_gate}.py` | **8 file tambahan dengan 0 pemanggil produksi nyata.** `moa_loop.py` (693 LOC) bahkan berisi model fiktif `GPT-6-Astra`, `Claude-Sonnet-5.5`, `DeepSeek-V4-Pro` (`L75-210`). | Dead weight eksperimental. |

---

### 3.2 Target Investigasi Kritis 2: Tiga Stack Chat Agent yang Tumpang Tindih

Hasil bedah 3 tumpukan chat membuktikan adanya **arsitektur tambal sulam berbasis pembajakan `sys.modules` dan metaclass** semata-mata agar test lama tidak perlu diperbarui:

1. **Stack 1 (`src/monika/application/agent/chat/*` — 11 file, 4.958 LOC)**:
   - Ini adalah mesin chat sejati (`coordinator.py` 992 LOC, `tiers.py` 865 LOC, `prompt_builder.py` 791 LOC, `action_execution.py` 778 LOC, `streaming.py` 533 LOC, `action_state.py` 376 LOC, `base.py` 277 LOC, `history.py` 163 LOC, `constants.py` 70 LOC, `pending_actions.py` 60 LOC, `__init__.py` 53 LOC).
   - **Cacat berat**: (a) Menggunakan **Mixin Soup 6 lapis** (`ChatCoordinator` mewarisi 6 mixin berbagi `self._xxx`), (b) **38 import langsung `application -> infrastructure`** (`get_session`, `ActivityLog`, `Position`, `RiskState`, `TelegramConversation`, `UserMarketIntel`, `llm_factory`), (c) `streaming.py:383-396` & `tiers.py:136-169` memutasi daftar tool tiap turn via `ChatToolRouter` sehingga **menghancurkan KV-Cache**, (d) `action_execution.py:81,98-122` memakai fallback ATR heuristik `curr_price * 0.005` dan membuat `AssetAnalysis` sintetis yang melewati tahap riset/debat.
2. **Stack 2 (`src/monika/application/agent/{chat_agent.py, chat_compaction.py, chat_tool_router.py}` — 3 file, 1.828 LOC)**:
   - `chat_agent.py` (54 LOC) adalah facade yang menginstal `_ChatAgentFacadeModule` (`L34-54`) dengan **menimpa `sys.modules[__name__].__class__`** untuk menyinkronkan monkey-patch test ke `application.agent.chat.*`.
   - `chat_compaction.py` (137 LOC) memiliki **bug role alternation (`L102-108`)**: menambahkan pesan `role: "assistant"` di belakang pesan `assistant` terakhir (memicu error HTTP 400 pada Anthropic/OpenAI ketat).
   - `chat_tool_router.py` (**1.637 LOC God File**) menginjeksi `terminal`, `computer_use`, `execute_code`, `compile_mql5_ea`, `manage_cron` ke sesi chat Telegram berdasarkan kecocokan regex kata kunci (`L1051-1052, L1508-1514, L1582-1584`) **tanpa pemeriksaan otorisasi admin**.
3. **Stack 3 (`src/monika/interfaces/telegram/{chat_agent.py, chat_compaction.py, chat_tool_router.py}` — 3 file, 326 LOC)**:
   - `interfaces/telegram/chat_agent.py` (308 LOC) mensubclass `CoreChatAgent` sambil memasang metaclass `_TelegramChatAgentMeta` (`L57-78`) DAN module proxy `_TelegramChatAgentModule` (`L282-308`) yang lagi-lagi **membajak `sys.modules[__name__].__class__`** agar patch test pada `telegram_bot.chat_agent` merambat ke `application.agent.chat.*`.
   - `interfaces/telegram/{chat_compaction.py, chat_tool_router.py}` hanyalah shim re-export 9 baris.

---

### 3.3 Target Investigasi Kritis 3: Kekacauan 132 File di `application/analysis/tools/`

#### A. Mengapa Ada 3 Registry, 2 Executor, 2 Definisi, dan 2 Pohon Handler?
Monika mengalami 3 era pembangunan tanpa pernah membersihkan era sebelumnya:
- **3 Registry**:
  1. `registry.py` (`ToolRegistry`, 711 LOC) — era dekorator `@register_tool`, memegang 121 tool dengan cache availability 30 detik & `importlib.import_module` (`L661, L678`).
  2. `tool_registry.py` (`ProgressiveToolRegistry`, 452 LOC) — era progressive disclosure, menyimpan `CATEGORY_MAP` statis berisi 84 nama tool (**7 di antaranya nama hantu**).
  3. `unified_registry.py` (`UnifiedToolRegistry`, 933 LOC) — era modern Pydantic v2 SSoT, memegang 242 tool dengan fallback dua arah ke `default_tool_registry` dan 32 alias hardcoded (`_COMPAT_TOOL_ALIASES`), namun **242/242 entri memiliki `capability = None`**.
- **2 Executor**:
  1. `executor.py` (`ToolExecutor`, 994 LOC) — mesin eksekusi kanonik yang mewarisi **4 God Mixins (5.205 LOC)** di `mixins/` dengan *4-tier fallback cascade* (`L688-780`) yang menelan `ValueError` dari `unified_tool_registry` lalu jatuh ke `default_tool_registry` sehingga menyembunyikan akar error.
  2. `tool_executor.py` (58 LOC) — facade subclass kosong dari `executor.py:ToolExecutor` yang diperintahkan dihapus oleh spesifikasi SOTA namun masih hidup.
- **2 Definisi**:
  1. `tools_definitions.py` (27 LOC) — facade `import *` ke `definitions/*`.
  2. `definitions/*` (10 file, 4.698 LOC) — definisi skema JSON manual (215 tool di `ALL_TOOLS`) yang **tidak sinkron** dengan Pydantic schema di `UnifiedToolRegistry` (242 tool).
- **2 Pohon Handler (`domain/*` vs `handlers/*`)**:
  - `domain/` (29 file, 6.138 LOC) berisi campuran tool modern self-registering (`file_tools.py`, `terminal_tools.py`, `computer_use_tool.py`) DAN 5 kelas bundle domain (`ExecutionToolHandlers`, `MacroToolHandlers`, `PositionToolHandlers`, `SentimentToolHandlers`, `TechnicalToolHandlers`).
  - `handlers/` (53 file, 17.189 LOC) berisi fungsi handler prosedural legacy dengan **105 import langsung ke `infrastructure/`**.
  - Perbandingan `domain/execution_handlers.py` vs `handlers/execution_handlers.py`: `domain/execution_handlers.py` (104 LOC) hanya melakukan kalkulasi matematika pre-trade (`calculate_lot_size`, `get_spread`, `calc_margin`), sedangkan `handlers/execution_handlers.py` (251 LOC) mengompilasi MQL5 (`metaeditor64.exe`) dan membaca log MT5 di disk! Penamaan identik keduanya sangat membingungkan.

#### B. Peta Empiris Paritas Nama Tool (Hasil Introspection Runtime Aktual)
- **Total di `UnifiedToolRegistry`**: **242 tool** (semua 242 memiliki objek handler, **0 tanpa handler**, tetapi **242/242 memiliki `capability = None`!**).
- **Total di `definitions/*` (`ALL_TOOLS`)**: **215 tool**.
  - **3 tool didefinisikan di `definitions/*` tetapi TIDAK ADA di `UnifiedToolRegistry`**: `delegate_specialist_analysis` (tidak ada di alias maupun registry!), `execute_analysis_code` (hanya terselamatkan oleh `_COMPAT_TOOL_ALIASES`), `todo_write` (hanya terselamatkan oleh `_COMPAT_TOOL_ALIASES`).
- **31 tool di `UnifiedToolRegistry` yang TIDAK ADA di `definitions/*`**: `browser_session_{click,close,navigate,snapshot,type}`, `chart_vision_analyze`, `claim_board_task`, `clarify_with_user`, `compare_broker_spread_profiles`, `complete_board_task`, `create_behavioral_alert`, `create_board_task`, `delegate_task`, `get_copula_tail_risk`, `get_digest_slices`, `get_garch_volatility`, `get_volume_profile`, `list_board_tasks`, `manage_kanban_board`, `manage_todo`, `schedule_cron_job`, `team_{broadcast,interrupt_agent,receive_messages,send_message}`, `terminal_interactive_{close,open,read,send,signal}`.
- **7 nama tool hantu di `ProgressiveToolRegistry.CATEGORY_MAP` (`tool_registry.py:163-167`) yang TIDAK ADA di `UnifiedToolRegistry` maupun `_COMPAT_TOOL_ALIASES`**: `browser_click`, `browser_navigate`, `browser_snapshot`, `browser_type`, `list_dir`, `run_python_script`, `terminal_interactive_start`. Memanggil `load_tool_category("BROWSER")` mengembalikan 0 skema!
- **Tabrakan Handler Ganda**: `GetMarketCorrelationsHandler` terdaftar di `handlers/sentiment_data.py:16` (memanggil `_tool_get_market_correlations` yang **tidak eksis**) DAN di `handlers/trade_intel/operations.py:246` — memicu *import-order race condition*.
- **Handler Yatim Piatu Sejati**: `handlers/interactive_question.py` (121 LOC) tidak pernah diimpor di `handlers/__init__.py` maupun didaftarkan di registry mana pun.

#### C. Audit Keamanan Tool Berbahaya & Eksposur pada Role Trading (`stage1`, `stage2`, `debate`)
- **Jalur Trading LangGraph (`stage1` / `stage2` / `debate` / YAML Desk Presets)**:
  - `ROLE_CAPABILITY_PROFILES` (`core/config/role_profiles.py`) secara deklaratif menetapkan `allow_cua=False`, `allow_filesystem_write=False`, `allow_broker_write=False` untuk role trading, dan 4 preset YAML hanya memuat 16 tool read-only (100% valid).
  - **NAMUN ADA 4 CELAH KRITIS NYATA**:
    1. **Celah Fail-Open Kategori `None` di `UnifiedAgentLoop` (`L1026`, `L1610`)**: Jika nama tool (misalnya alias baru, tool MCP, atau tool yang belum masuk `CATEGORY_MAP`) mengembalikan `resolved_cat = None` dari `_resolve_registered_tool_category()`, kondisi `if resolved_cat and not is_tool_category_allowed(...)` **MELEWATI BLOKIR (FAIL-OPEN)**!
    2. **`TRADING_TOOLSET` di `unified_registry.py:63-64` Berisi Broker-Write Tools**: `set_trailing_stop` (bisa menonaktifkan SL trailing semua posisi terbuka tanpa `RiskGate` di `position_mgmt.py:287-309`) dan `close_positions_batch` terdaftar di dalam `TRADING_TOOLSET`!
    3. **PTC Sandbox RCE Total (`kernel/code_execution_rpc.py:752-777`)**: Injeksi `import ... os as _rpc_os, socket as _rpc_socket` ke namespace global **sesudah** validasi AST memungkinkan eksekusi perintah OS arbitrary (`_rpc_os.system(...)`) pada siapa pun yang diizinkan memanggil `execute_code`.
    4. **Chat Telegram Privilege Escalation (`chat_tool_router.py:1508-1585`)**: Kata kunci trading umum (`mt5`, `metatrader`, `mql5`) otomatis menyuntikkan `terminal` dan `computer_use` ke toolset chat!

---

### 3.4 Target Investigasi Kritis 4: Audit LangGraph (`application/graph/`)

1. **Perbandingan `workflow.py` vs `reactive_graph.py` vs `team_compiler.py`**:
   - `workflow.py` (489 LOC): Graph terjadwal utama (`data_gathering -> fundamental_analysis -> prune_fundamental -> per_asset_analysis -> debate -> prune_debate -> reflection -> risk_gate <-> plan_refinement -> prune_execution -> execution`), terhubung di `graph_cycle_scheduler.py`, `agent_loop.py`, `point_in_time_engine.py`, dan `macro_to_asset_pipeline.py`. Memiliki OTel tracing (`_wrap_traced_node`).
   - `reactive_graph.py` (655 LOC): Graph jalur cepat untuk trigger harga/berita/edge (`edge_strategy_runner.py`, `news_watcher.py`, `post_release_analyzer.py`, `trigger_checker.py`, `graph_cycle_scheduler.py`). **Cacat**: (a) **0 OTel tracing** (`_wrap_traced_node` tidak dipakai), (b) **import rusak tersembunyi di `L231`** (`from monika.application.calibration.confidence_calibrator import get_calibrated_confidence` — modul tidak ada, ditelan `except Exception` di `L236` sehingga kalibrasi confidence mati 100%!), (c) **Split-Brain `ExecutionService(...)` manual di `L411`**, (d) menduplikasi logika `execution_node` alih-alih memakai node bersama.
   - `team_compiler.py` (747 LOC): Kompilator YAML Desk Swarm (4 preset). **Cacat**: (a) **0 OTel tracing**, (b) dipanggil secara keliru dari dalam node partisan `bull_advocate_node.py:89`, (c) **Fail-Open single risk veto di `L588`** (`veto_flag = len(veto_reasons) >= 2 or hard_risk_violation` menurunkan 1 veto dari `crypto_risk_manager` menjadi `caution_flag` yang diabaikan oleh `_evaluate_consensus`).
2. **`nodes/debate_node.py` vs `nodes/debate/subgraph.py`**:
   - Keduanya masih hidup berdampingan! `workflow.py:392-397` mencoba mengompilasi `build_debate_subgraph()` (memakai `round_robin_risk_nodes.py`), lalu jika gagal diam-diam jatuh ke `debate_node` prosedural (yang memakai `risk_evaluator_node.py` — kode berbeda!). Di `reactive_graph.py:311`, jalur `enable_debate=False` masih memanggil `risk_evaluator_node.py`. Untuk menjembatani test lama, `debate/helpers.py:501-556` menanamkan `sync_facade_patches()` yang mengutak-atik `sys.modules` di runtime!
3. **Keterhubungan 5 Modul di `nodes/risk/*` terhadap `risk_gate_node.py` & `workflow.py`**:
   - Seluruh 5 modul (`level_synthesizer.py`, `portfolio_synthesis.py`, `proposal_notifier.py`, `quant_arbitration.py`, `rejection_auditor.py`) **terhubung** dan dipanggil oleh `risk_gate_node.py` (yang terpasang di `workflow.py:400` dan `reactive_graph.py:363`).
   - **NAMUN** ditemukan 4 cacat serius di dalamnya: (a) `proposal_notifier.py:403` mengekspor `send_execution_notification()` tetapi **`execution_node.py` tidak pernah memanggilnya** (notifikasi eksekusi order hilang di jalur LangGraph!), (b) `quant_arbitration.py:387-398` melakukan **mutasi state in-place** (`actionable[:] = [...]` & `state["asset_analyses"][sym].update(r)`), (c) `level_synthesizer.py:178-186` **memfabrikasi ATR** (`entry_p * 0.02 / 0.01 / 0.005`) saat data volatilitas kosong, (d) `execution_node.py:38` membypass penolakan `risk_gate_node` via `approved_trades or actionable_trades`!

---

### 3.5 Evaluasi Lengkap 12 Dimensi Audit (A1 s/d A12)

| Dimensi | Skor | Status | Ringkasan Temuan Empiris Fase 7 |
| :--- | :---: | :---: | :--- |
| **A1 — Kemurnian Layer & Clean Architecture** | 2/10 | **CRITICAL FAIL** | **348 import langsung `application -> infrastructure`** + **149 import `sqlalchemy`** (terparah: `tools/handlers/` 105, `graph/nodes/` 50, `agent/chat/` 38, `tools/domain/` 32, `agent/` root 27, `startup_checks.py` 21). `unified_agent_loop.py:39` mengimpor `AsyncSession`; `data_node.py` membuka 19 sesi DB; `handlers/execution_handlers.py` mengeksekusi `metaeditor64.exe`. |
| **A2 — Patchwork, Duplikasi & Subsistem Paralel** | 2/10 | **CRITICAL FAIL** | 3 tool registry, 2 tool executor, 2 definisi tool, 3 stack chat agent, 4 kompresor konteks, 4 guard anti-repetisi, 3 spill store, 3 code execution engine, 2 debate engine, 3 tempat auto-sizing (`unified_agent_loop.py:2108`, `turn_tool_pipeline.py:774`, `analysis_validation.py:1179`), 2 `TodoItem` / todo store (`domain/todo_tool.py` vs `harness/interactive_todo.py`), duplikat `GetMarketCorrelationsHandler`. |
| **A3 — Kebenaran Wiring, DI & Integrasi E2E** | 3/10 | **FAIL** | Split-brain `ExecutionService(...)` di `reactive_graph.py:411`; singleton global `unified_tool_registry`, `default_tool_registry`, `_GLOBAL_APPROVAL_SERVICE`, `_GLOBAL_MESSAGING_ROUTER`, `global_empty_response_guard`; 4-tier cascade `executor.py:688-780` menyembunyikan error validasi; `send_execution_notification` tidak tersambung ke `execution_node.py`; `reactive_graph.py:231` mengimpor modul kalibrasi yang tidak eksis. |
| **A4 — Orphan Modules, Dead Code & Artefak Nyasar** | 3/10 | **FAIL** | **22 TRUE UNWIRED / ORPHAN FILES** (~4.036 LOC) + **1 kelas mati** `TurnPhaseMachine` (`turn_phase_machine.py:72`) + **>1.000 LOC tubuh mati** di `turn_tool_pipeline.py`. Audit baris-per-baris memilah 23 artefak ini menjadi **5 WIRE** (bernilai tinggi), **7 EXTRACT**, dan **11 SAFE DELETE**. (`composite_tools.py` & `mcp_bridge.py` terverifikasi 100% aktif; `mcp_bridge.py:63-71` hanya perlu tambahan `capability=ToolCapability.EXTERNAL_NET`.) Tidak ditemukan file data runtime nyasar di folder Fase 7. |
| **A5 — Anti-Patterns, God Objects, Mixin Soup & Globals** | 2/10 | **CRITICAL FAIL** | **21 God Files (`>= 800 LOC`)** dipimpin `unified_agent_loop.py` (4.359 LOC), `chat_tool_router.py` (1.637 LOC), 4 God Mixins `ToolExecutor` (5.205 LOC), `context_compressor.py` (1.474 LOC), `turn_tool_pipeline.py` (1.223 LOC), `tool_repair.py` (1.134 LOC), `startup_checks.py` (1.116 LOC), `file_patch_engine.py` (1.059 LOC). **50 mutable module globals** (termasuk `_ACTIVE_SUBAGENTS` dan `_SESSION_TERMINAL_ENGINES` tanpa batas). **7 file membajak `sys.modules`**. |
| **A6 — Inkonsistensi, Kontradiksi & Drift (Kode vs Spec/PRD)** | 3/10 | **FAIL** | Melanggar mandat `monika_sota_unified_harness_architecture.md` (masih mempertahankan `registry.py`, `tool_registry.py`, `tool_executor.py`, `clarify_tool.py`, `deliverables_tool.py`, `persistent_kernel.py`, `goal_driver.py`, `action_reviewer.py`, multi-spill store, dynamic tool pruning yang merusak KV-cache, dan belum menerapkan crash-repair matrix `SessionSurface`). `moa_loop.py` menyebut model fiktif (`GPT-6-Astra`); `macro/calendar.py:201` hardcode tahun `'2026'`. |
| **A7 — Mechanical Fortress, Presisi Finansial & Fail-Closed** | 1/10 | **CRITICAL FAIL** | (1) `execution_node.py:38` truthiness fallback membangkitkan trade yang ditolak RiskGate + `reflection_node.py:296` menerbitkan `approved_trades` prematur; (2) `position_mgmt.py:287-309` mematikan trailing stop semua posisi tanpa RiskGate; (3) `analysis_submission.py:148-209` mensnap SL/TP diam-diam; (4) `analysis_validation.py:1179` & `unified_agent_loop.py:2108` memfabrikasi bukti sizing di ledger; (5) `level_synthesizer.py:178` & `chat/action_execution.py:81` memfabrikasi ATR; (6) `team_compiler.py:588` mengabaikan 1 veto risk manager; (7) `drawdown_monitor.py:58` & `trade_intel/performance.py:299` memakai `float` bukan `Decimal`. |
| **A8 — Konkurensi `asyncio`, Blocking & Memori 24/7** | 3/10 | **FAIL** | SQLite sinkron di bawah `threading.Lock()` di event loop (`turn_journal.py`, `shared_task_board.py`, `subagent_coordinator.py`); `subprocess.run` sinkron di `turn_deliverables.py`, `tier2_kernel.py:98`, `startup_checks.py:456`; file/PIL/CSV/matplotlib sinkron di `file_tools.py`, `multimodal_tools.py`, `todo_tool.py`, `fs_observation_policy.py`, `quotes_prices.py`, `charts.py`; kebocoran proses anak Windows tanpa Job Object di `code_execution_rpc.py:789`; kebocoran memori tak terbatas di `_ACTIVE_SUBAGENTS`, `_SESSION_TERMINAL_ENGINES`, `_scoped_answerers`, `tool_call_log`; monkey-patch `_session_lock` pada `AsyncSession` di `macro/base.py:29`. |
| **A9 — Keamanan, Sandboxing, Otentikasi & Rahasia** | 1/10 | **CRITICAL FAIL** | (1) **RCE total PTC sandbox** via `_rpc_os` / `_rpc_socket` preamble di `code_execution_rpc.py:752`; (2) **Privilege escalation chat Telegram** menyuntikkan `terminal` & `computer_use` di `chat_tool_router.py:1508-1585`; (3) **Fail-open role capability gate** di `unified_agent_loop.py:1026, 1610` saat kategori `None`; (4) **242/242 tool `capability=None`** merusak penegakan `PTC_ALLOWED_CAPABILITIES`; (5) `terminal_process_engine.py:108` memakai `shell=True`; (6) `macro/calendar.py:91` membungkus XML untrusted tanpa escaping tag penutup. |
| **A10 — Skema Database & Konsistensi Transaksional** | 3/10 | **FAIL** | **Cross-session DB mutation bug** di `shared_task_board.py:310,386,447` (`WHERE task_id = ?` tanpa `session_id`/`team_id`); mid-flight `session.commit()` & `rollback()` di `analysis_submission.py`, `brief_submission.py`, `trade_intel/operations.py`, `macro/base.py:57`; 19 sesi DB terpisah di `data_node.py`; DDL/DML boot-time & subprocess Alembic di `startup_checks.py`; raw SQLite SQL di `state_rewind.py`. |
| **A11 — Ergonomi Pemilik, Observabilitas & Pemeliharaan** | 3/10 | **FAIL** | **Telemetri palsu** di `system_info.py:768-800` (hardcoded P50/P90/P99 latency) & `trading_tools.py:104-115` (slippage statis); **Sharpe Ratio salah** (`* sqrt(252)` pada return per-trade) di `analytical_query_builder.py:247`; **0 OTel tracing** di `reactive_graph.py` dan `team_compiler.py`; notifikasi eksekusi hilang di `execution_node.py`; error 400 role-alternation di `chat_compaction.py:102`. |
| **A12 — Kejujuran & Kualitas Test Suite Terkait** | 3/10 | **FAIL** | Dari 306 file test Fase 7 (2.118 fungsi test): **23 fungsi test tanpa assertion sama sekali (`zero_assert`)** dan **10 fungsi test hanya memeriksa `assert_called` (`mock_only`)**; 7 file produksi memasang **metaclass / `sys.modules` hack** & **`unittest.mock` import di `unified_agent_loop.py:870,879`** semata-mata agar test lama berbasis mock palsu tetap hijau saat wiring produksi menyimpang! |

---

## 4. Daftar Temuan Lengkap (*Exhaustive Findings Ledger*)

### 4.1 Temuan `CRITICAL` (14 Temuan — Wajib Diperbaiki Sebelum Live/Paper Otomatis)

#### `[F7-CRIT-01]` Truthiness Fallback di `execution_node.py` Membuka Celah Eksekusi Trade yang Sudah Ditolak `RiskGate`
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A7 (Mechanical Fortress)`
- **Lokasi Eksak**: [`execution_node.py`](file:///D:/monika/src/monika/application/graph/nodes/execution_node.py#L38) & [`reflection_node.py`](file:///D:/monika/src/monika/application/graph/nodes/reflection_node.py#L293-L299)
- **Bukti Kode & Akar Masalah**:
  ```python
  # execution_node.py:38
  actionable = state.get("approved_trades") or state.get("actionable_trades", [])

  # reflection_node.py:293-299 (SEBELUM risk_gate_node!)
  return {
      "summary": summary,
      "actionable_trades": actionable,
      "approved_trades": actionable,
      ...
  }
  ```
  Ketika `risk_gate_node` menolak 100% proposal trade dan mengembalikan `approved_trades = []`, operator `or` di Python menganggap `[]` bernilai `False`, lalu otomatis jatuh ke `state.get("actionable_trades", [])` — membangkitkan kembali trade yang ditolak! Selain itu, `reflection_node` menerbitkan kunci `approved_trades` sebelum `risk_gate_node` mengevaluasi apa pun.
- **Dampak bagi Pemilik & Dampak Finansial**: Sistem dapat tetap mengeksekusi posisi dengan uang sungguhan meskipun `RiskGate` (benteng modal) sudah menolak trade tersebut karena drawdown, berita besar, atau spread terlalu lebar.
- **Blueprint Perbaikan Konkret**:
  1. Hapus `"approved_trades": actionable` dari return `reflection_node.py:296`. Hanya `risk_gate_node` yang berwenang menerbitkan `approved_trades`.
  2. Ubah `execution_node.py:38` menjadi fail-closed eksplisit:
     ```python
     raw_approved = state.get("approved_trades")
     if raw_approved is None:
         logger.error("[ExecutionNode] Fail-closed: approved_trades absent in state (RiskGate did not run).")
         return {"summary": {**dict(summary), "execution": {"status": "blocked_missing_risk_gate", "executed": 0}}}
     actionable = list(raw_approved)
     ```

#### `[F7-CRIT-02]` Remote Code Execution (RCE) 100% Tembus Sandbox PTC via Injeksi `_rpc_os` & `_rpc_socket` Setelah AST Check
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A9 (Keamanan Sandbox) & A8`
- **Lokasi Eksak**: [`code_execution_rpc.py`](file:///D:/monika/src/monika/application/analysis/tools/kernel/code_execution_rpc.py#L745-L796)
- **Bukti Kode & Akar Masalah**:
  ```python
  is_safe, err = self._validate_code_ast(code)  # L745: hanya memeriksa `code` terhadap 'os', 'socket'
  ...
  script_body = (
      "import json, math, statistics, datetime, os as _rpc_os, socket as _rpc_socket\n"  # L752
      ...
      "tools = _ToolsProxy()\n" + code + "\n"  # L777: dieksekusi di namespace global YANG SAMA!
  )
  ```
  Selain itu `L789` memanggil `subprocess.run([sys.executable, "-I", "-B", tmp_path], timeout=30.0)` tanpa Windows Job Object (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`), sehingga proses anak yang dibuat skrip tetap hidup saat timeout.
- **Dampak bagi Pemilik & Dampak Teknis**: Prompt injection atau halusinasi AI di dalam sandbox kode cukup menulis `_rpc_os.system(...)` atau `_rpc_socket.create_connection(...)` untuk membaca file `.env`, mencuri API key broker, atau menjalankan malware di komputer pemilik, melumpuhkan total sandbox PTC.
- **Blueprint Perbaikan Konkret**:
  1. Isolasi klien RPC di fungsi closure tertutup (`def _build_tools_proxy(): import os, socket; ...; return proxy`), lalu `del _build_tools_proxy` sebelum `exec(compile(user_code, ...), restricted_globals)` sehingga `_rpc_os` dan `_rpc_socket` tidak pernah ada di namespace kode pengguna.
  2. Perluas AST validator untuk memblokir `getattr`, `globals`, `locals`, `vars`, `__builtins__`, dan akses atribut diawali `_`.
  3. Jalankan proses anak via Win32 `CreateProcessW(CREATE_SUSPENDED) -> AssignProcessToJobObject -> ResumeThread` (Windows) / `start_new_session=True` + `os.killpg` (POSIX).

#### `[F7-CRIT-03]` Tool `set_trailing_stop` Mematikan Proteksi SL Semua Posisi Terbuka Tanpa `RiskGate` & Berada di `TRADING_TOOLSET`
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A7 (Mechanical Fortress) & A9`
- **Lokasi Eksak**: [`position_mgmt.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/position_mgmt.py#L287-L310) & [`unified_registry.py`](file:///D:/monika/src/monika/application/analysis/tools/unified_registry.py#L62-L64)
- **Bukti Kode & Akar Masalah**: `unified_registry.py:63-64` mendaftarkan `set_trailing_stop` dan `close_positions_batch` di dalam `TRADING_TOOLSET`. Di `position_mgmt.py:287-309`, jika argumen `ticket` dan `symbol` kosong sementara `disabled=True`, query `select(Position).where(Position.status == "open")` mengambil **seluruh posisi terbuka**, menimpa `pos.trailing_override_json = '{"disabled": true}'`, lalu langsung `await effective_session.commit()` tanpa validasi `RiskGate`, tanpa `EffectGate`, dan tanpa persetujuan operator.
- **Dampak bagi Pemilik & Dampak Finansial**: Satu panggilan tool halusinasi oleh LLM dapat mencabut seluruh trailing stop di semua posisi live/paper secara instan.
- **Blueprint Perbaikan Konkret**:
  1. Keluarkan seluruh `BROKER_WRITE` tools (`set_trailing_stop`, `close_positions_batch`, `propose_action` eksekusi langsung) dari `TRADING_TOOLSET` baca-saja ke `EXECUTION_PROPOSAL_TOOLSET` yang membutuhkan `ApprovalHub` + `RiskGate`.
  2. Wajibkan `ticket` eksplisit (tolak operasi massal tanpa `ticket`), larang `disabled=True` melewati batas pengaman `RiskGate`, dan delegasikan penulisan ke `PositionManagementService` / `UnitOfWork`.

#### `[F7-CRIT-04]` Privilege Escalation di `chat_tool_router.py`: Kata Kunci Trading Memuat `terminal` & `computer_use` ke Chat Telegram
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A9 (Keamanan) & A5 (God File 1.637 LOC)`
- **Lokasi Eksak**: [`chat_tool_router.py`](file:///D:/monika/src/monika/application/agent/chat_tool_router.py#L69-L139), [`L1051-1052`](file:///D:/monika/src/monika/application/agent/chat_tool_router.py#L1051-L1052), [`L1508-1514`](file:///D:/monika/src/monika/application/agent/chat_tool_router.py#L1508-L1514), [`L1572-1585`](file:///D:/monika/src/monika/application/agent/chat_tool_router.py#L1572-L1585)
- **Bukti Kode & Akar Masalah**: `ChatToolRouter` tidak menerima parameter otorisasi peran (`is_admin` / `RoleCapabilityProfile`). Setiap pesan chat yang mengandung kata `mt5`, `metatrader`, `mql5`, `broker logs`, atau kata kunci sistem otomatis memuat `terminal`, `computer_use`, `compile_mql5_ea`, `manage_cron`, `execute_code`, dan `write_file` ke daftar tool aktif LLM.
- **Dampak bagi Pemilik & Dampak Teknis**: Pertanyaan awam seperti *"kenapa MT5 saya lambat?"* membuka akses shell OS (`terminal`) dan kendali mouse/keyboard (`computer_use`) bagi model AI yang merespons chat.
- **Blueprint Perbaikan Konkret**:
  1. Terapkan filter keras berbasis `RoleCapabilityProfile` & `ToolCapability` sebelum router memilih tool.
  2. Hapus `terminal`, `computer_use`, `execute_code`, `write_file`, `apply_file_patch`, `manage_cron` dari rute chat umum/non-admin. Hanya profil eksplisit `coding_agent` / `cua_desktop_operator` terotorisasi admin dengan `ApprovalHub` yang boleh mengaksesnya.

#### `[F7-CRIT-05]` 242/242 Tool di `UnifiedToolRegistry` Memiliki `capability = None` & Tool Mutasi Ditandai `parallel_safe = True`
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A9, A7 & A2`
- **Lokasi Eksak**: [`unified_registry.py`](file:///D:/monika/src/monika/application/analysis/tools/unified_registry.py#L280-L310), [`code_execution_rpc.py`](file:///D:/monika/src/monika/application/analysis/tools/kernel/code_execution_rpc.py#L450-L458), [`behavioral_alert_tool.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/behavioral_alert_tool.py#L84), [`trade_intel/operations.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/trade_intel/operations.py#L244)
- **Bukti Kode & Akar Masalah**: Hasil runtime introspection membuktikan distribusi `ToolEntry.capability` untuk seluruh **242 tool terdaftar** adalah `{'None': 242}` — nol tool yang mengisi `ToolCapability`! Akibatnya: (a) kontrak SOTA `core/security/tool_classification.py` lumpuh di level registry, (b) `create_behavioral_alert` (operasi WRITE ke DB) dan `trigger_market_scan` (operasi side-effect) ditandai `parallel_safe = True`, yang melanggar invarian `ToolBatchPlanner` (hanya `READ`/`PURE_COMPUTE` yang boleh paralel).
- **Dampak bagi Pemilik & Dampak Teknis**: Pengelompokan keamanan (PTC allowlist, PlanMode, parallel batching, Financial Shield) menjadi rapuh dan bergantung pada daftar string hardcoded yang saling menyimpang.
- **Blueprint Perbaikan Konkret**:
  1. Jadikan `capability: ToolCapability` parameter **wajib** (tanpa default `None`) pada `UnifiedToolRegistry.register()` dan migrasi seluruh 242 tool untuk mendeklarasikan `ToolCapability` eksplisit.
  2. Paksakan invarian di konstruktor `ToolEntry`: jika `capability not in (ToolCapability.READ, ToolCapability.PURE_COMPUTE)`, paksa `parallel_safe = False` (fail-closed) dan tolak registrasi dengan `ValueError` jika diminta `parallel_safe=True`.

#### `[F7-CRIT-06]` Celah Fail-Open pada `RoleCapabilityProfile` Gate di `UnifiedAgentLoop` Saat Kategori Tool `None`
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A9 (Keamanan) & A7 (Fail-Closed)`
- **Lokasi Eksak**: [`unified_agent_loop.py`](file:///D:/monika/src/monika/application/agent/harness/unified_agent_loop.py#L974-L1034), [`L1607-1629`](file:///D:/monika/src/monika/application/agent/harness/unified_agent_loop.py#L1607-L1629)
- **Bukti Kode & Akar Masalah**:
  ```python
  resolved_cat = self._resolve_registered_tool_category(tool_name)
  if not is_interactive_proposal and resolved_cat and not is_tool_category_allowed(...):
      return ToolCallOutcome(..., error_code="ROLE_CAPABILITY_DENIED")
  ```
  Jika `resolved_cat` bernilai `None` (misalnya tool dinamis MCP, tool baru, atau alias yang tidak ditemukan di registry), kondisi `and resolved_cat` mengevaluasi `False` sehingga **pemeriksaan kategori dilewati begitu saja (*fail-open*)**! Bug identik terjadi di `_filter_loaded_tools_for_role` (`L1026`).
- **Dampak bagi Pemilik & Dampak Teknis**: Role trading terbatas (`stage1`, `stage2`, `debate`) dapat mengeksekusi tool eksternal/MCP tak terkategori tanpa terblokir oleh `RoleCapabilityProfile`.
- **Blueprint Perbaikan Konkret**: Ubah kondisi menjadi **fail-closed**: jika `resolved_cat is None` pada role yang memiliki `allowed_tool_categories` terbatas, wajib blokir dengan `ROLE_CAPABILITY_DENIED` (kecuali explicit test-harness allowlist yang disuntikkan via DI di test, bukan di produksi).

#### `[F7-CRIT-07]` Bug Mutasi Lintas-Sesi di `SharedTaskBoard` (`WHERE task_id = ?` Tanpa `session_id`/`team_id`) + Blocking SQLite di Event Loop
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A10 (Integritas DB) & A8 (Konkurensi)`
- **Lokasi Eksak**: [`shared_task_board.py`](file:///D:/monika/src/monika/application/agent/harness/shared_task_board.py#L299-L315), [`L382-397`](file:///D:/monika/src/monika/application/agent/harness/shared_task_board.py#L382-L397), [`L447-452`](file:///D:/monika/src/monika/application/agent/harness/shared_task_board.py#L447-L452)
- **Bukti Kode & Akar Masalah**: Query `UPDATE board_tasks SET ... WHERE task_id = ?` di `update_dependencies`, `claim_task`, dan `update_task_status` sama sekali tidak memfilter `session_id` maupun `team_id`. Selain itu seluruh panggilan `conn.execute(...)` & `conn.commit()` adalah SQLite sinkron di bawah `threading.Lock()` yang dijalankan langsung di dalam coroutine `asyncio`.
- **Dampak bagi Pemilik & Dampak Teknis**: Dua sesi subagent atau chat yang berjalan bersamaan dapat saling menimpa/mengklaim tugas milik sesi lain, sekaligus membekukan *event loop* utama (memicu lag WebSocket & heartbeat MT5 EA).
- **Blueprint Perbaikan Konkret**:
  1. Tambahkan kolom komposit `(session_id, team_id, task_id)` pada semua `SELECT`/`UPDATE` di `board_tasks`.
  2. Pindahkan seluruh operasi SQLite WAL ke `infrastructure/database/sqlite_wal.py` dengan `await asyncio.to_thread(...)`.

#### `[F7-CRIT-08]` Import Modul Kalibrasi yang Tidak Eksis di `reactive_graph.py:231` Ditelan Diam-Diam — Kalibrasi Reaktif Mati 100%
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A3 (Wiring) & A7 (Fail-Closed)`
- **Lokasi Eksak**: [`reactive_graph.py`](file:///D:/monika/src/monika/application/graph/reactive_graph.py#L230-L237), [`L409-411`](file:///D:/monika/src/monika/application/graph/reactive_graph.py#L409-L411)
- **Bukti Kode & Akar Masalah**:
  ```python
  try:
      from monika.application.calibration.confidence_calibrator import get_calibrated_confidence  # TIDAK ADA!
      calibrated_conf = await get_calibrated_confidence(...)
  except Exception:
      calibrated_conf = conf  # Ditelan diam-diam -> selalu pakai raw uncalibrated confidence!
  ```
  Lokasi sebenarnya adalah `monika.core.calibration.confidence_calibrator`. Karena `ModuleNotFoundError` ditelan oleh `except Exception:`, seluruh trade reaktif (berita/trigger/edge) lolos menggunakan skor confidence mentah LLM tanpa kalibrasi! Di `L411`, `reactive_execution_node` juga membuat `ExecutionService(...)` baru secara manual (*Split-Brain DI*).
- **Dampak bagi Pemilik & Dampak Finansial**: LLM yang terlalu percaya diri (*overconfident*) di jalur reaktif cepat tidak pernah dikoreksi kalibrator, meningkatkan risiko trade buruk saat volatilitas berita.
- **Blueprint Perbaikan Konkret**:
  1. Perbaiki import menjadi `monika.core.calibration.confidence_calibrator` (atau injeksikan `ConfidenceCalibratorPort`), dan log/fail-closed jika kalibrator gagal.
  2. Wajibkan `ExecutionService` disuntikkan dari `ServiceContainer` melalui `RunnableConfig`, bukan diinstansiasi ulang di `L411`.

#### `[F7-CRIT-09]` Telemetri Palsu yang Di-Hardcode di `system_info.py` & `trading_tools.py`
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A11 (Kejujuran Observabilitas) & Hukum Besi Truthfulness`
- **Lokasi Eksak**: [`system_info.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/system_info.py#L763-L800), [`trading_tools.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/trading_tools.py#L104-L115)
- **Bukti Kode & Akar Masalah**:
  `handle_get_latency_breakdown` (`system_info.py:768-774`) mengembalikan angka fiktif hardcoded (`"stage_1_macro": {"p50_ms": 420.0, "p90_ms": 850.0, "p99_ms": 1400.0, "sample_count": 24}`, `"overall_pipeline_p50_sec": 1.9`). `handle_get_slippage_summary` (`trading_tools.py:104-115`) mengembalikan profil friksi statis palsu `0.5` alih-alih query slippage nyata.
- **Dampak bagi Pemilik**: Pemilik awam (dan AI agen sendiri) menerima laporan performa latensi & slippage yang sepenuhnya palsu seolah sistem sehat padahal bisa saja sedang melambat parah atau mengalami slippage besar.
- **Blueprint Perbaikan Konkret**: Hapus seluruh kamus hardcoded; hitung P50/P90/P99 nyata dari `TradingCycleEventLog` / OTel metrics store & slippage nyata dari tabel `Order`/`Position` (atau kembalikan `{"status": "insufficient_samples", "sample_count": 0}` secara jujur).

#### `[F7-CRIT-10]` Injeksi Bukti Sizing Sintetis & Mutasi SL/TP Diam-Diam di `analysis_submission.py`, `analysis_validation.py` & `unified_agent_loop.py`
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A7 (Mechanical Fortress) & A2 (Duplikasi 3 Tempat)`
- **Lokasi Eksak**: [`unified_agent_loop.py`](file:///D:/monika/src/monika/application/agent/harness/unified_agent_loop.py#L2086-L2137), [`analysis_validation.py`](file:///D:/monika/src/monika/application/analysis/tools/mixins/analysis_validation.py#L1179-L1243), [`analysis_submission.py`](file:///D:/monika/src/monika/application/analysis/tools/mixins/analysis_submission.py#L148-L209), [`turn_tool_pipeline.py`](file:///D:/monika/src/monika/application/agent/harness/turn_tool_pipeline.py#L774-L833)
- **Bukti Kode & Akar Masalah**: Ketika LLM melewatkan panggilan `calculate_position_size` atau mengajukan SL/TP tidak valid, ketiga lokasi tersebut secara diam-diam menghitung ulang lot dan menyuntikkan catatan `calculate_position_size` buatan ke `verification_ledger`, sementara `analysis_submission.py:148-209` memanggil `BracketOptimizer` untuk menggeser/menimpa SL/TP tanpa persetujuan ulang tesis AI.
- **Dampak bagi Pemilik & Dampak Finansial**: Merusak integritas bukti audit (*VerificationEvidenceLedger*) dan dapat memperketat SL secara sepihak sehingga order langsung terkena stop-out oleh spread normal.
- **Blueprint Perbaikan Konkret**: Hapus auto-fabrication di ketiga lokasi (`unified_agent_loop.py`, `analysis_validation.py`, `turn_tool_pipeline.py`). Jika proposal melanggar geometri/sizing atau belum memiliki bukti `calculate_position_size`, **tolak fail-closed** dengan error terstruktur agar LLM memperbaiki proposalnya sendiri (atau menyerahkan sizing final 100% ke `RiskGate`/`PositionSizer` tanpa memalsukan ledger).

#### `[F7-CRIT-11]` Fabrikasi ATR Heuristik Saat Data Volatilitas Hilang di `level_synthesizer.py` & `chat/action_execution.py`
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A7 (Fail-Closed Financial Math)`
- **Lokasi Eksak**: [`level_synthesizer.py`](file:///D:/monika/src/monika/application/graph/nodes/risk/level_synthesizer.py#L178-L186), [`chat/action_execution.py`](file:///D:/monika/src/monika/application/agent/chat/action_execution.py#L80-L82)
- **Bukti Kode & Akar Masalah**: Saat ATR gagal diambil dari indikator/OHLCV, `level_synthesizer.py:178-186` mengarang nilai `atr_val = entry_p * 0.02` (crypto), `0.01` (emas/minyak), atau `0.005` (forex). `chat/action_execution.py:81` melakukan hal sama (`or (curr_price * 0.005)`).
- **Dampak bagi Pemilik & Dampak Finansial**: Melanggar `AGENTS.md §1` (*Fail closed, never fail open on missing data*). Jarak SL/toleransi slippage menjadi angka tebakan yang tidak mencerminkan volatilitas aktual pasar.
- **Blueprint Perbaikan Konkret**: Tolak proposal/eksekusi dengan alasan `atr_unavailable` (fail-closed) setiap kali ATR valid `> 0` tidak tersedia dari data pasar segar.

#### `[F7-CRIT-12]` Single Risk-Manager Veto Diabaikan di `team_compiler.py:588`
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A7 (Fail-Closed) & A6`
- **Lokasi Eksak**: [`team_compiler.py`](file:///D:/monika/src/monika/application/graph/team_compiler.py#L579-L598)
- **Bukti Kode & Akar Masalah**:
  ```python
  if any(kw in vr.lower() for kw in ("r:r", "stale", "geometry", "atr floor", "invalid")):
      hard_risk_violation = True
  ...
  veto_flag = len(veto_reasons) >= 2 or hard_risk_violation
  caution_flag = len(veto_reasons) == 1 and not hard_risk_violation
  ```
  Pada desk seperti `crypto_trading_desk.yaml` yang hanya memiliki **1** `crypto_risk_manager`, veto darinya dengan alasan misal *"extreme funding squeeze / liquidity thin"* (tidak mengandung 5 kata Inggris hardcoded) diturunkan menjadi `caution_flag` yang **tidak memblokir konsensus**!
- **Dampak bagi Pemilik & Dampak Finansial**: Hak veto manajer risiko dalam komite desk dapat dilompati hanya karena perbedaan pilihan kata.
- **Blueprint Perbaikan Konkret**: Setiap `risk_veto=True` dari role bertipe risk manager (atau di protokol `majority_with_risk_veto` / `unanimous_macro_confirmation`) wajib langsung mengaktifkan `veto_flag = True` tanpa bergantung pada pencocokan substring kata.

#### `[F7-CRIT-13]` Kebocoran `unittest.mock` di Kode Produksi `unified_agent_loop.py` & Pembajakan `sys.modules` di 7 File Produksi
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A12 (Test Integrity) & A5 (Anti-Pattern)`
- **Lokasi Eksak**: [`unified_agent_loop.py`](file:///D:/monika/src/monika/application/agent/harness/unified_agent_loop.py#L868-L896), [`agent/chat_agent.py`](file:///D:/monika/src/monika/application/agent/chat_agent.py#L34-L54), [`interfaces/telegram/chat_agent.py`](file:///D:/monika/src/monika/interfaces/telegram/chat_agent.py#L57-L78), [`L282-308`](file:///D:/monika/src/monika/interfaces/telegram/chat_agent.py#L282-L308), [`debate/helpers.py`](file:///D:/monika/src/monika/application/graph/nodes/debate/helpers.py#L501-L556), [`agent/estop.py`](file:///D:/monika/src/monika/application/agent/estop.py#L45-L62), [`handlers/macro_tools.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/macro_tools.py#L125-L128), [`handlers/market_data_tools.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/market_data_tools.py#L112-L115)
- **Bukti Kode & Akar Masalah**: `unified_agent_loop.py:870,879` mengimpor `from unittest.mock import AsyncMock, MagicMock, DEFAULT, NonCallableMock` untuk menebak apakah client adalah mock test! Sementara 7 file lain menimpa `sys.modules[__name__].__class__` atau menyalin monkey-patch lintas 12 modul (`sync_facade_patches`).
- **Dampak bagi Pemilik & Dampak Teknis**: Melanggar langsung `AGENTS.md §2` (*never special-case test inputs in production code*) dan `.importlinter` spirit (Contract 8). Test menjadi hijau palsu sementara kode produksi penuh peretasan runtime yang rapuh.
- **Blueprint Perbaikan Konkret**: Hapus total import `unittest.mock` dari `unified_agent_loop.py` (ganti dengan `LLMClientPort` Protocol tegas), hapus seluruh metaclass/`sys.modules` proxy, dan perbaiki target mock pada unit test terkait dalam commit `test:` terpisah.

#### `[F7-CRIT-14]` Mutasi State In-Place Sistemik di Node LangGraph Merusak Checkpointing & Time-Travel Audit
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A5 & A7 (State Immutability Invariant)`
- **Lokasi Eksak**: [`quant_arbitration.py`](file:///D:/monika/src/monika/application/graph/nodes/risk/quant_arbitration.py#L387-L398), [`reflection_node.py`](file:///D:/monika/src/monika/application/graph/nodes/reflection_node.py#L281-L290), [`data_node.py`](file:///D:/monika/src/monika/application/graph/nodes/data_node.py#L23-L533), [`per_asset_node.py`](file:///D:/monika/src/monika/application/graph/nodes/per_asset_node.py#L22-L296), [`bull_advocate_node.py`](file:///D:/monika/src/monika/application/graph/nodes/debate/bull_advocate_node.py#L177), [`round_robin_risk_nodes.py`](file:///D:/monika/src/monika/application/graph/nodes/debate/round_robin_risk_nodes.py#L73)
- **Bukti Kode & Akar Masalah**: Node melakukan mutasi langsung pada referensi state (`actionable[:] = [...]`, `state["asset_analyses"][sym].update(r)`, `a_dict["decision"] = "wait"`, `summary["..."] = ...`), melanggar kontrak immutability LangGraph dan `StateFreezeGuard`.
- **Dampak bagi Pemilik & Dampak Teknis**: Checkpointer LangGraph menyimpan state yang sudah terkontaminasi; resume setelah crash atau audit pasca-insiden menampilkan jejak keputusan yang tidak konsisten.
- **Blueprint Perbaikan Konkret**: Setiap node wajib menyalin (copy-on-write) struktur nested sebelum memodifikasi dan mengembalikan *partial state diff* murni tanpa pernah mengubah parameter input `state`.

---

### 4.2 Temuan `HIGH` (18 Temuan — Risiko Operasional, Arsitektur & Performa Tinggi)

1. **`[F7-HIGH-01]` Monster God File `unified_agent_loop.py` (4.359 LOC, 14 Tanggung Jawab) + 20 God Files Lain (`>=800 LOC`)** — `A5`: [`unified_agent_loop.py`](file:///D:/monika/src/monika/application/agent/harness/unified_agent_loop.py#L1-L4359) (`run_loop` sendiri 1.050 LOC) + 20 file lain termasuk `chat_tool_router.py` (1.637), 4 God Mixins `ToolExecutor` (5.205 LOC total), `context_compressor.py` (1.474), `turn_tool_pipeline.py` (1.223), `tool_repair.py` (1.134), `startup_checks.py` (1.116), `file_patch_engine.py` (1.059), `advanced_quant_tools.py` (999), `executor.py` (994), `chat/coordinator.py` (992), `tool_guardrails.py` (936), `unified_registry.py` (933), `smc_tools.py` (915), `definitions/system.py` (910), `chat/tiers.py` (865), `system_info.py` (817), `code_execution_rpc.py` (813). **Fix**: Dekomposisi modular `<400 LOC/file` berbasis komposisi layanan (bukan Mixin inheritance).
2. **`[F7-HIGH-02]` 348 Import Langsung `application -> infrastructure` & 149 Import `sqlalchemy`** — `A1`: Pelanggaran masif Clean Architecture di `tools/handlers/` (105), `graph/nodes/` (50), `agent/chat/` (38), `tools/domain/` (32), `agent/` root (27), `graph/nodes/debate/` (24), `agent/harness/` (16), `graph/nodes/risk/` (15), `agent/monitors/` (13), `graph/` root (9), `tools/mixins/` (8), `tools/` root (7), `tools/kernel/` (3), `tools/environments/` (1). **Fix**: Definisikan Port Protocols di `domain/ports/` dan injeksikan implementasi repository/broker/LLM lewat `ServiceContainer`.
3. **`[F7-HIGH-03]` 3 Tool Registry, 2 Tool Executor, 2 Definisi & 7 Nama Tool Hantu di `ProgressiveToolRegistry`** — `A2 & A3`: [`tool_registry.py`](file:///D:/monika/src/monika/application/analysis/tools/tool_registry.py#L163-L167) memuat 7 nama tool hantu (`browser_click`, `browser_navigate`, `browser_snapshot`, `browser_type`, `list_dir`, `run_python_script`, `terminal_interactive_start`), `definitions/system.py:482` mendefinisikan `delegate_specialist_analysis` tanpa implementasi di `UnifiedToolRegistry`, dan 31 tool `UnifiedToolRegistry` tidak ada di `definitions/*`. **Fix**: Jadikan `UnifiedToolRegistry` satu-satunya registry & generator skema; hapus `registry.py`, `tool_registry.py`, `tool_executor.py`, `tools_definitions.py`.
4. **`[F7-HIGH-04]` Tabrakan Registrasi Ganda `GetMarketCorrelationsHandler` (Import-Order Race)** — `A2 & A3`: [`sentiment_data.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/sentiment_data.py#L13-L26) (memanggil `_tool_get_market_correlations` yang **tidak ada**) bertabrakan dengan [`trade_intel/operations.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/trade_intel/operations.py#L246-L263). **Fix**: Hapus stub rusak di `sentiment_data.py` dan tambahkan guard duplikat nama tool (`raise ValueError` saat double-register tanpa `override=True`).
5. **`[F7-HIGH-05]` 4-Tier Fallback Cascade `ToolExecutor.execute()` Menelan Error Validasi** — `A3 & A7`: [`executor.py`](file:///D:/monika/src/monika/application/analysis/tools/executor.py#L688-L780) menangkap `Exception` dari `unified_tool_registry.dispatch()` lalu jatuh ke `default_tool_registry`, menutupi error parameter asli dengan `ToolNotFoundError` palsu. **Fix**: Hapus 4-tier cascade setelah konsolidasi ke satu `UnifiedToolRegistry` + `ToolPipeline`.
6. **`[F7-HIGH-06]` Blocking Synchronous SQLite & Subprocess & File/PIL I/O di Dalam `asyncio` Event Loop** — `A8`: [`turn_journal.py`](file:///D:/monika/src/monika/application/agent/harness/turn_journal.py#L78-L380), [`shared_task_board.py`](file:///D:/monika/src/monika/application/agent/harness/shared_task_board.py#L117-L397), [`subagent_coordinator.py`](file:///D:/monika/src/monika/application/agent/harness/subagent_coordinator.py#L104-L145), [`turn_deliverables.py`](file:///D:/monika/src/monika/application/agent/harness/turn_deliverables.py#L74-L157) (`subprocess.run`), [`tier2_kernel.py`](file:///D:/monika/src/monika/application/analysis/tools/environments/tier2_kernel.py#L98), [`fs_observation_policy.py`](file:///D:/monika/src/monika/application/agent/harness/fs_observation_policy.py#L63-L65), [`file_tools.py`](file:///D:/monika/src/monika/application/analysis/tools/domain/file_tools.py#L53-L76), [`multimodal_tools.py`](file:///D:/monika/src/monika/application/analysis/tools/domain/multimodal_tools.py#L132), [`todo_tool.py`](file:///D:/monika/src/monika/application/analysis/tools/domain/todo_tool.py#L77), [`quotes_prices.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/market_data_handlers/quotes_prices.py#L283-L293), [`charts.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/market_data_handlers/charts.py#L277-L284). **Fix**: Bungkus seluruh I/O disk/SQLite/PIL/matplotlib/subprocess dengan `await asyncio.to_thread(...)` atau `asyncio.create_subprocess_exec`.
7. **`[F7-HIGH-07]` Penghancuran KV-Cache Prefix Invariance di `UnifiedAgentLoop` & `agent/chat/*`** — `A6 & NFR-4`: [`unified_agent_loop.py`](file:///D:/monika/src/monika/application/agent/harness/unified_agent_loop.py#L353-L391) (`_stub_exploration_tools`), [`L745`](file:///D:/monika/src/monika/application/agent/harness/unified_agent_loop.py#L745), [`L1099-1204`](file:///D:/monika/src/monika/application/agent/harness/unified_agent_loop.py#L1099-L1204) (`_promote_dynamic_tools_with_lru`), [`chat/streaming.py`](file:///D:/monika/src/monika/application/agent/chat/streaming.py#L383-L396), [`chat/tiers.py`](file:///D:/monika/src/monika/application/agent/chat/tiers.py#L136-L169), dan [`chat/prompt_builder.py`](file:///D:/monika/src/monika/application/agent/chat/prompt_builder.py#L765-L791) memutasi daftar tool & menanam data volatil di system prompt tiap turn, membakar biaya token input 3–5x lipat. **Fix**: Kunci katalog tool append-only order-locked per sesi; pindahkan konteks volatil dan petunjuk routing ke `<system-reminder>` di ekor user-turn terbaru.
8. **`[F7-HIGH-08]` Mutasi Langsung `evt.message` Pada `SessionSurface` yang Seharusnya Immutable** — `A5 & A6`: [`unified_agent_loop.py`](file:///D:/monika/src/monika/application/agent/harness/unified_agent_loop.py#L718-L733) & [`L789-800`](file:///D:/monika/src/monika/application/agent/harness/unified_agent_loop.py#L789-L800) melakukan `evt.message["content"] = compacted` dan `evt.message.clear(); evt.message.update(...)` pada struktur internal `_event_by_seq`. Selain itu [`session_surface.py`](file:///D:/monika/src/monika/application/agent/harness/session_surface.py) belum mengimplementasikan JSONL append-only + SQLite offset index + crash-repair matrix sesuai spec §3.1. **Fix**: Tambahkan operasi append-only `compact`/`repair` pada `SessionSurface` dan hapuskan akses ke atribut privat `_event_by_seq`.
9. **`[F7-HIGH-09]` `startup_checks.py` (1.116 LOC) Melakukan Mutasi DB, Subprocess Alembic & Full `src/` AST Scan Saat Boot** — `A1, A5, A8, A10`: [`startup_checks.py`](file:///D:/monika/src/monika/application/agent/startup_checks.py#L130-L170), [`L456`](file:///D:/monika/src/monika/application/agent/startup_checks.py#L456), [`L550`](file:///D:/monika/src/monika/application/agent/startup_checks.py#L550). Memperlambat startup daemon/CLI dan melanggar pemisahan tanggung jawab (*health check* tidak boleh bermutasi!). **Fix**: Pisahkan `StartupMigrator`/`BootMaintenance` dari `StartupHealthChecker` read-only; pindahkan pengecekan AST ke CI/test bukan runtime boot.
10. **`[F7-HIGH-10]` Inversi Tanggung Jawab: Partisan `bull_advocate_node.py:89` Mengeksekusi Seluruh 4-Role Desk Swarm** — `A2 & A5`: [`bull_advocate_node.py`](file:///D:/monika/src/monika/application/graph/nodes/debate/bull_advocate_node.py#L83-L92) memanggil `TeamCompiler.execute_desk_swarm(...)` lalu menanam hasilnya ke `fact_sheet` dari dalam node pro-Bull. **Fix**: Angkat `desk_swarm_node` menjadi node independen di `workflow.py` / `debate/subgraph.py` sebelum `bull_advocate` dan `bear_dissent` berjalan paralel.
11. **`[F7-HIGH-11]` Dual Debate Engine (`debate_node.py` + `risk_evaluator_node.py` vs `debate/subgraph.py` + `round_robin_risk_nodes.py`)** — `A2 & A3`: [`workflow.py`](file:///D:/monika/src/monika/application/graph/workflow.py#L392-L397), [`debate_node.py`](file:///D:/monika/src/monika/application/graph/nodes/debate_node.py#L76) (saat `enable_debate=False` mengembalikan `{}` tanpa evaluasi risiko wajib, berbeda dengan `reactive_graph.py:306-318`!). **Fix**: Hapus `debate_node.py` & `risk_evaluator_node.py`; jadikan `debate/subgraph.py` satu-satunya mesin debat dengan node `mandatory_risk_eval` ketika `enable_debate=False`.
12. **`[F7-HIGH-12]` Mid-Flight `session.commit()` & `session.rollback()` Merusak Transaksi Atomik + Monkey-Patch `AsyncSession`** — `A10 & A8`: [`analysis_submission.py`](file:///D:/monika/src/monika/application/analysis/tools/mixins/analysis_submission.py#L1200), [`brief_submission.py`](file:///D:/monika/src/monika/application/analysis/tools/mixins/brief_submission.py#L1361), [`trade_intel/operations.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/trade_intel/operations.py#L67), [`macro/base.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/macro/base.py#L29-L57) (menempelkan `_session_lock` / `_owner_task` ke objek `AsyncSession` dan memanggil `rollback()` saat retry). **Fix**: Kelola transaksi eksklusif lewat `UnitOfWork` di batas use-case; gunakan `session.begin_nested()` (savepoint) bila butuh isolasi lokal.
13. **`[F7-HIGH-13]` Session Thrashing di `data_node.py`: 19 Sesi DB Terpisah dalam 1 Eksekusi Node** — `A1 & A10`: [`data_node.py`](file:///D:/monika/src/monika/application/graph/nodes/data_node.py#L46-L734) membuka-tutup `async with get_session()` 19 kali beruntun, memicu tekanan pool Postgres & lock contention SQLite. **Fix**: Gunakan satu `UnitOfWork` / repository service terpadu per fase ingestion.
14. **`[F7-HIGH-14]` Bug Role Alternation di `chat_compaction.py:102-108` Memicu Error HTTP 400** — `A11 & A8`: [`chat_compaction.py`](file:///D:/monika/src/monika/application/agent/chat_compaction.py#L102-L108) menempelkan `{"role": "assistant", "content": "[Ringkasan ...]"}` di akhir list yang sudah diakhiri `role: "assistant"`. **Fix**: Sisipkan ringkasan sebagai `<system-reminder>` pada pesan `user` berikutnya atau lebur ke `harness/context_compressor.py` dengan verifikasi `repair_message_history()`.
15. **`[F7-HIGH-15]` Kebocoran Memori 24/7 Tak Terbatas di 4 Struktur Global** — `A8 & A5`: [`delegate_tool.py`](file:///D:/monika/src/monika/application/analysis/tools/domain/delegate_tool.py#L38) (`_ACTIVE_SUBAGENTS`), [`terminal_tools.py`](file:///D:/monika/src/monika/application/analysis/tools/domain/terminal_tools.py#L40) (`_SESSION_TERMINAL_ENGINES`), [`user_approval_service.py`](file:///D:/monika/src/monika/application/agent/harness/user_approval_service.py#L59) (`_scoped_answerers`), [`code_execution_rpc.py`](file:///D:/monika/src/monika/application/analysis/tools/kernel/code_execution_rpc.py#L320) (`tool_call_log`), dan [`spill_store.py`](file:///D:/monika/src/monika/application/agent/harness/spill_store.py) (tanpa reaper TTL berkala). **Fix**: Terapkan `BoundedLRUCache` / TTL reaper & cleanup di `SessionSurface.close_session()`.
16. **`[F7-HIGH-16]` Notifikasi Eksekusi Order Hilang di `execution_node.py` + 0 OTel Tracing di `reactive_graph.py` & `team_compiler.py`** — `A11 & A3`: [`proposal_notifier.py`](file:///D:/monika/src/monika/application/graph/nodes/risk/proposal_notifier.py#L403) (`send_execution_notification`) tidak pernah dipanggil di [`execution_node.py`](file:///D:/monika/src/monika/application/graph/nodes/execution_node.py); [`reactive_graph.py`](file:///D:/monika/src/monika/application/graph/reactive_graph.py#L594-L634) & [`team_compiler.py`](file:///D:/monika/src/monika/application/graph/team_compiler.py#L687-L747) berjalan tanpa `node_span`. **Fix**: Sambungkan `send_execution_notification` via `NotifierPort` di `execution_node.py` dan bungkus semua node graph dengan `_wrap_traced_node`.
17. **`[F7-HIGH-17]` Aritmetika `float` pada Uang & Rasio Risiko di `drawdown_monitor.py` & `trade_intel/performance.py` + Sharpe Ratio Salah** — `A7 & A11`: [`drawdown_monitor.py`](file:///D:/monika/src/monika/application/agent/monitors/drawdown_monitor.py#L58), [`trade_intel/performance.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/trade_intel/performance.py#L299-L304), dan [`analytical_query_builder.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/analytical_query_builder.py#L247) (`* sqrt(252)` pada return per-trade). **Fix**: Gunakan `Decimal(str(x))` untuk kalkulasi drawdown/PnL; hitung Sharpe dari daily equity return series (atau gunakan frekuensi trade tahunan terukur).
18. **`[F7-HIGH-18]` 22 File Unwired / Dead Code (~4.036 LOC) + Kelas Mati `TurnPhaseMachine` + >1.000 LOC Tubuh Mati di `turn_tool_pipeline.py`** — `A4`: Lihat Bagian 5 untuk klasifikasi baris-per-baris seluruh 23 artefak (5 modul bernilai tinggi yang harus di-**WIRE** ke runtime aktif, 7 modul untuk di-**EXTRACT** logika intinya lalu dihapus cangkangnya, dan 11 modul **SAFE DELETE** total).

---

### 4.3 Temuan `MEDIUM` (12 Temuan)

1. **`[F7-MED-01]` `terminal_process_engine.py:108` Memakai `shell=True` & Status Background `[FAILED - EXIT None]` di `terminal_tools.py`** — `A9 & A11`: [`terminal_process_engine.py`](file:///D:/monika/src/monika/application/analysis/tools/terminal_process_engine.py#L108) & [`terminal_tools.py`](file:///D:/monika/src/monika/application/analysis/tools/domain/terminal_tools.py#L93). **Fix**: Hindari `shell=True` dengan argumen list eksplisit dan kembalikan status `RUNNING_BACKGROUND` + `process_id`.
2. **`[F7-MED-02]` Eksekusi `asset_analysis` Sintetis di `chat/action_execution.py:98-122`** — `A7 & A1`: Membuat record `AssetAnalysis` baru langsung dari chat tanpa melalui Stage 1/2/Debate (walau tetap lewat `ExecutionService`/`RiskGate`). **Fix**: Tandai eksplisit `source_strategy_id="operator_chat_manual"` dengan batas risiko khusus & injeksi `ExecutionPort`.
3. **`[F7-MED-03]` 3 Sistem Output Spill Paralel (`tool_spill.py`, `tool_result_storage.py`, `kernel/output_spiller.py`, `harness/spill_store.py`)** — `A2 & A6`: Bertentangan dengan SOTA spec yang mewajibkan 1 `SpillStore` ter-redaksi. **Fix**: Konsolidasi penuh ke `harness/spill_store.py` dengan redaksi sebelum slicing & penulisan disk.
4. **`[F7-MED-04]` Split-Brain 2 Todo Store (`domain/todo_tool.py` -> `data/todos.json` vs `harness/interactive_todo.py` in-memory) & 2 `TodoItem` Class** — `A2`: [`todo_tool.py`](file:///D:/monika/src/monika/application/analysis/tools/domain/todo_tool.py#L43) vs [`interactive_todo.py`](file:///D:/monika/src/monika/application/agent/harness/interactive_todo.py#L24). **Fix**: Satukan ke satu `SessionTodoProjection` di `SessionSurface` / `SharedTaskBoard`.
5. **`[F7-MED-05]` `agent_loop.py` Salah Penamaan (Ad-Hoc LangGraph Runner di Folder `agent/`)** — `A6`: [`agent_loop.py`](file:///D:/monika/src/monika/application/agent/agent_loop.py) bukan agent loop melainkan wrapper `build_trading_graph`. **Fix**: Pindahkan ke `application/graph/adhoc_runner.py`.
6. **`[F7-MED-06]` `HarnessState` Steering/Follow-Up Queue Hanya In-Memory (Hilang Saat Crash)** — `A6 & A8`: [`harness_state.py`](file:///D:/monika/src/monika/application/agent/harness/harness_state.py). **Fix**: Persistensikan antrean steering/follow-up ke event stream `SessionSurface`.
7. **`[F7-MED-07]` `context_compressor.py:636` Mengestimasi 0 Token untuk Sebagian Payload Gambar Vision** — `A6 & A8`: [`context_compressor.py`](file:///D:/monika/src/monika/application/agent/harness/context_compressor.py#L636). **Fix**: Hitung estimasi token gambar berdasarkan dimensi/tile (`width * height / 750`, minimal 85 token) sebelum overflow.
8. **`[F7-MED-08]` Blocking Sleep 30–60 Detik di `fundamental_node.py:67-69`** — `A8`: [`fundamental_node.py`](file:///D:/monika/src/monika/application/graph/nodes/fundamental_node.py#L67-L69) tidur `30 * attempt` detik di tengah graph, memakan anggaran timeout. **Fix**: Gunakan exponential backoff pendek terikat `deadline` graph.
9. **`[F7-MED-09]` `verified_snapshot.py` Menandai Harga Stale (`>5 hari`) Namun Tetap Mengembalikan Harga Stale** — `A7`: [`verified_snapshot.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/verified_snapshot.py). **Fix**: Fail-closed (`status="stale_rejected"`) untuk keputusan eksekusi live jika umur bar melebihi ambang sesi aktif.
10. **`[F7-MED-10]` Unescaped XML Tag `<untrusted_external_content>` di `macro/calendar.py:91` & Hardcode Tahun `'2026'` di `L201`** — `A9 & A6`: [`macro/calendar.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/macro/calendar.py#L91), [`L201`](file:///D:/monika/src/monika/application/analysis/tools/handlers/macro/calendar.py#L201). **Fix**: Escape `</untrusted_external_content>` pada input mentah dan ganti `'2026'` dengan `clock.now().year`.
11. **`[F7-MED-11]` `subagent_coordinator.py` Tanpa Hard Execution Timeout & Memory/Cost Cap Subtree** — `A8`: [`subagent_coordinator.py`](file:///D:/monika/src/monika/application/agent/harness/subagent_coordinator.py). **Fix**: Terapkan `asyncio.timeout`, batas `max_total_agents_per_tree=24`, `depth<=3`, dan akumulasi biaya `Decimal` lintas subtree.
12. **`[F7-MED-12]` `handlers/skills_tools.py` & `handlers/scratchpad.py` Menulis File Disk Tanpa Mutex & Risiko Hermeticity Test** — `A8 & A12`: [`skills_tools.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/skills_tools.py), [`scratchpad.py`](file:///D:/monika/src/monika/application/analysis/tools/handlers/scratchpad.py). **Fix**: Resolve seluruh path dinamis melalui `core.paths.get_data_dir()` dan lindungi penulisan dengan `asyncio.Lock` + atomic replace.

---

### 4.4 Temuan `LOW` (6 Temuan)

1. **`[F7-LOW-01]` `agent/__init__.py:6-21` Duplikat Blok `try/except` Mengimpor Modul yang Sama** — `A5`: [`agent/__init__.py`](file:///D:/monika/src/monika/application/agent/__init__.py#L6-L21).
2. **`[F7-LOW-02]` `task_registry.py:88` `EmergencyExitCoordinator` Memutasi `sys.modules["main"]._EMERGENCY_EXIT_CODE`** — `A5`: [`task_registry.py`](file:///D:/monika/src/monika/application/agent/task_registry.py#L79-L88). Ganti dengan state objek eksplisit pada `ServiceContainer`.
3. **`[F7-LOW-03]` 23 Fungsi Unit Test Tanpa Assertion (`zero_assert`) & 10 Mock-Only Assert di Suite Fase 7** — `A12`: Terkonsentrasi di `tests/test_cli.py`, `tests/scheduler/test_edge_strategy_runner.py`, `tests/analysis/test_gemini_token_governance.py`, `tests/analysis/test_per_asset_stage_recovery.py`, `tests/agent/test_reactor_monitors_perf.py`, `tests/analysis/test_tool_executor_concurrency.py`.
4. **`[F7-LOW-04]` Penamaan Membingungkan `domain/execution_handlers.py` vs `handlers/execution_handlers.py`** — `A2`: Ganti nama menjadi `pretrade_math_handlers.py` dan `mt5_diagnostics_handlers.py`.
5. **`[F7-LOW-05]` `memory_supervisor.py:104` Menjalankan `PRAGMA shrink_memory;` Langsung pada Koneksi SQLite** — `A1 & A8`: Pindahkan ke method `shrink_memory()` pada adapter `infrastructure/database/sqlite_wal.py` via `asyncio.to_thread`.
6. **`[F7-LOW-06]` `user_approval_service.py:151` Mengakses Atribut Privat `hub._listeners` & Singleton `ApprovalHub.get_instance()`** — `A3 & A5`: Tambahkan property publik `has_active_listeners` pada `ApprovalHubPort` dan injeksikan melalui `ServiceContainer`.

---

## 5. Daftar Modul *Orphan*, *Dead Code*, dan Duplikat yang Wajib Dihapus / Dikonsolidasikan

### 5.1 Hasil Investigasi Baris-per-Baris 22 File *Unwired / Orphan* + 1 Kelas Mati (`TurnPhaseMachine`)

> **Koreksi Verifikasi Langsung**: Pembacaan langsung 100% baris kode membuktikan [`composite_tools.py`](file:///D:/monika/src/monika/application/analysis/tools/composite_tools.py) (408 LOC) dan [`mcp_bridge.py`](file:///D:/monika/src/monika/application/analysis/tools/mcp_bridge.py) (76 LOC) **100% AKTIF** (`CompositeToolExecutor` & `MCPClientBridge` tidak pernah ada; hanya `mcp_bridge.py:63-71` wajib diberi `capability=ToolCapability.EXTERNAL_NET` & `parallel_safe=False`).

#### A. **WIRE KE RUNTIME AKTIF (5 File — 633 LOC) — Memberikan Nilai Tambah Tinggi**

| # | File | LOC | Nilai Tambah & Rencana Wiring Produksi |
|---:|---|---:|---|
| 1 | `src/monika/application/agent/turn_liveness.py` | 159 | Deteksi **Windows Modern Standby / OS sleep** & *streaming stall* berbasis generation-counter. Pindahkan ke `harness/turn_liveness.py`, ganti jam ke `time.monotonic()` + delta wall-clock, `await` task di `__aexit__`, wire ke `AgentLoopEngine`/`LLMStepRunner`. |
| 2 | `src/monika/application/analysis/tools/handlers/interactive_question.py` | 121 | Implementasi `ask_question` yang bersih (mandat SOTA spec §3.3.2), gagal aktif hanya karena kurang dekorator `@unified_tool_registry.register`. Wire ke `UnifiedToolRegistry` (`ToolCapability.READ`), injeksikan `TimedQuestionWait` via DI + lease pause, lalu hapus duplikat `domain/clarify_tool.py`. |
| 3 | `src/monika/application/analysis/tools/environments/tier3_docker.py` | 179 | Backend sandbox Docker *fail-closed* (`allow_fallback=False`, eksekusi Python via stdin, delegasi ke `DockerTerminalBackend` `--network=none --read-only --cap-drop=ALL`). Hilangkan import infra via `ContainerSandboxPort`, wire `EnvironmentSelector` ke `code_execution_tool.py` & `terminal_tools.py` untuk `sandbox.backend: docker`. |
| 4 | `src/monika/application/analysis/tools/tool_presentation.py` | 95 | Kartu UI terstruktur (`TerminalCard`, `DiffCard`, `SearchCard`, `ReadCard`, `WebCard`, mandat SOTA spec Pillar 7). Tambahkan `build_presentation_card()` dengan `redact_sensitive_text()` sebelum serialisasi, wire ke `ToolCallOutcome` -> `/ws/agent-chat` & Textual TUI. |
| 5 | `src/monika/application/agent/harness/action_reviewer.py` | 79 | Pertahanan anti indirect prompt injection kelas frontier (`build_filtered_review_history` membuang 100% tool output & teks bebas LLM dari payload review). Escape tag XML `</message>`/`</PENDING_ACTION>`, wire ke `harness/tool_safety_policy.py` & payload `ApprovalHub` untuk aksi berisiko tinggi (`BROKER_WRITE`, `CUA_INPUT`, `ADMIN_CONTROL`). |

#### B. **EXTRACT LOGIKA BERNILAI -> KONSOLIDASI -> HAPUS CANGKANG (7 File — 1.191 LOC)**

| # | File | LOC | Logika yang Diekstrak -> Target Modul Aktif -> Cangkang Dihapus |
|---:|---|---:|---|
| 6 | `src/monika/application/agent/turn_preflight_gate.py` | 147 | Ekstrak `WallClockBudgetManager` (notice 80% budget via tail `<system-reminder>` KV-cache-safe, ganti ke `time.monotonic()`) -> `harness/turn_budget.py`; ekstrak `validate_context_floor()` & `compression_warrants_another_pass(0.05)` -> `harness/context_compressor.py`. |
| 7 | `src/monika/application/agent/thinking_timeout_guidance.py` | 68 | Ekstrak `detect_thinking_timeout()` (perbarui daftar keluarga model thinking modern `gemini-3/4`, `claude-sonnet/opus-4`, `o3/o4`, `deepseek-r1`) -> `harness/turn_failure_diagnostics.py` untuk auto step-down `thinking_budget` di `LLMStepRunner`. |
| 8 | `src/monika/application/agent/moa_alternation.py` | 97 | Ekstrak `is_role_alternation_rejection()` & multimodal-safe `merge_same_role_messages()` -> `harness/message_repair.py` (sekaligus memperbaiki bug HTTP 400 `chat_compaction.py:102`). |
| 9 | `src/monika/application/agent/turn_phase_machine.py` | 296 | Ekstrak `TurnState`, `TurnPhase`, dan `IterationBudget` (`refund()` + `derive_child()` untuk `SubagentCoordinator`) -> `harness/turn_state.py`; hapus kelas mati `TurnPhaseMachine` (mengandung anti-pattern `ThreadPoolExecutor + asyncio.run` di `L264`). |
| 10 | `src/monika/application/agent/turn_tool_round.py` | 319 | Ekstrak invarian **Persist-Before-Execute** (`L180-211`: flush durabel assistant `tool_calls` sebelum mutasi, fail-closed bila gagal) + mid-batch `is_estop_active()` (`L301-315`) -> `harness/tool_batch_executor.py`. |
| 11 | `src/monika/application/agent/trajectory_compressor.py` | 183 | Ekstrak 7 pola regex jangkar epistemik trading (`invalidation_price`, `strongest_counter_thesis`, `priced_in_score`, `confluence_score`, `vix`, `dxy`, `atr` + `<mechanical-invariants>`, `L60-81`) -> `harness/context_compressor.py` (`MechanicalAnchorIndex`). |
| 12 | `src/monika/application/agent/harness/repeat_tool_guard.py` | 81 | Gabungkan `canonicalize_tool_key()`, pengecualian bookkeeping (`excluded_tools`), nudge bertingkat `(3, 5, 8)`, dan `reset_on_user_turn()` -> `harness/stall_guard.py` (SSOT tunggal menggantikan 4 guard). |

#### C. **SAFE TOTAL DELETE (11 File — 2.245 LOC) — Berbahaya, Usang, atau Duplikat Murni**

| # | File Target Hapus | LOC | Alasan Forensik Baris-per-Baris |
|---:|---|---:|---|
| 13 | `src/monika/application/agent/bounded_response.py` | 71 | Keamanan memori palsu (`response.aread()` memuat seluruh body ke RAM sebelum slicing). |
| 14 | `src/monika/application/agent/deadline.py` | 95 | Membocorkan daemon thread tak dapat dihentikan saat timeout; redundan dengan `asyncio.timeout` Python 3.14. |
| 15 | `src/monika/application/agent/moa_loop.py` | 693 | `ThreadPoolExecutor` sinkron, model fiktif (`GPT-6-Astra`, `DeepSeek-V4-Pro`, `Claude-Sonnet-5.5`), fallback caller & token count palsu; tergantikan LangGraph + `TeamCompiler` + `DynamicSubagentPool`. |
| 16 | `src/monika/application/agent/moa_trace.py` | 139 | Hanya dipakai `moa_loop.py` yang mati; `get_data_dir()` saat import merusak hermeticity test. |
| 17 | `src/monika/application/agent/socket_lifecycle_guard.py` | 157 | Kontraproduktif (`drain_transports_after_abandonment` langsung memanggil `transport.close()` di `L106`); tidak relevan pada stack `asyncio`. |
| 18 | `src/monika/application/agent/three_part_context_compressor.py` | 331 | Wrapper duplikat usang yang hanya membungkus `harness/context_compressor.py`. |
| 19 | `src/monika/application/agent/harness/goal_driver.py` | 183 | Duplikat in-memory tanpa persistensi dari `SharedTaskBoard` (diperintahkan hapus oleh SOTA spec §3.3.2). |
| 20 | `src/monika/application/graph/grounding.py` | 53 | Facade kosong dari `application/analysis/grounding/market_grounding.py`. |
| 21 | `src/monika/application/analysis/tools/tool_plugin.py` | 69 | Sistem plugin mati yang memanggil `ToolRegistry.get_instance()` usang; tergantikan `application/plugins/engine/engine.py`. |
| 22 | `src/monika/application/analysis/tools/environments/tier1_inprocess.py` | 199 | **Bahaya Keamanan & GIL**: `exec()` kode LLM langsung di proses utama Monika dengan C-object numpy/pandas + daemon thread tak dapat dibunuh saat infinite loop. |
| 23 | `src/monika/application/analysis/tools/quant_sandbox/rpc_server.py` (+ `__init__.py`) | 256 | **Timing attack** (`token != expected`), bergantung pada `PersistentCodeKernel` yang dipensiunkan, menduplikasi `domain/` & Rust `monika_core_rs`. |
| **TOTAL** | **5 WIRE (633 LOC) \| 7 EXTRACT (1.191 LOC) \| 11 DELETE (2.245 LOC)** | **4.069 LOC** | **100% terklasifikasi baris-per-baris tanpa kehilangan fitur bernilai.** |

### 5.2 29 File Duplikat / Facade Shim yang Wajib Dikonsolidasikan Menjadi SSOT

- **Agent Runtime & Chat**: `agent/error_classifier.py` + `harness/error_classifier.py` -> gunakan `core/errors` / `error_taxonomy`; `agent/repetition_guard.py` + `harness/repetition_guard.py` -> satukan ke `harness/stall_guard.py`; `agent/turn_stop_gates.py` -> lebur ke `harness/trade_stop_gates.py`; `harness/turn_tool_pipeline.py` (1.223 LOC) -> potong >1.000 LOC tubuh mati, simpan hanya modul `tool_dispatch_pipeline.py` yang dipanggil `UnifiedAgentLoop`; `agent/chat_agent.py` + `interfaces/telegram/chat_{agent,compaction,tool_router}.py` -> hapus shim & `sys.modules` hack, sisakan 1 adapter tipis Telegram yang memanggil `ChatCoordinator` via DI; `agent/estop.py` -> hapus proxy `sys.modules`, arahkan caller langsung ke `core/security/estop.py`.
- **LangGraph Debate**: `graph/nodes/debate_node.py` + `graph/nodes/debate/risk_evaluator_node.py` -> hapus setelah `debate/subgraph.py` + `round_robin_risk_nodes.py` menjadi satu-satunya engine (beserta penghapusan `sync_facade_patches()` di `debate/helpers.py`).
- **Tooling Engine**: `tools/registry.py` + `tools/tool_registry.py` + `tools/tool_search_engine.py` -> konsolidasi 100% ke `UnifiedToolRegistry` (dengan *progressive category view* & *search index* internal); `tools/tool_executor.py` -> hapus (gunakan `executor.py` yang didekomposisi); `tools/tools_definitions.py` + skema manual duplikat -> turunkan otomatis dari Pydantic model di `UnifiedToolRegistry`; `tools/tool_spill.py` + `tools/tool_result_storage.py` + `tools/kernel/output_spiller.py` -> konsolidasi ke 1 `SpillStore`; `tools/kernel/persistent_kernel.py` + `tools/kernel/env_sanitizer.py` -> hapus; `tools/domain/{clarify_tool.py, kanban_tools.py, deliverables_tool.py, todo_tool.py}` -> konsolidasi ke `ask_question`, `SharedTaskBoard`, `TurnDeliverables`, `SessionTodoProjection`; `tools/handlers/sentiment_data.py` -> hapus stub `GetMarketCorrelationsHandler` duplikat.

---

## 6. Rekomendasi Kontrak `.importlinter` & Pengujian Baru untuk Mengunci Perbaikan Fase 7

### 6.1 Kontrak `.importlinter` Baru (Tambahan untuk `.importlinter`)

```ini
[importlinter:contract:11]
name = Application Fase 7 Must Never Import unittest
type = forbidden
source_modules =
    monika.application.agent
    monika.application.graph
    monika.application.analysis.tools
forbidden_modules =
    unittest

[importlinter:contract:12]
name = Application Agent & Graph Infrastructure Isolation (Post-Remediation)
type = forbidden
source_modules =
    monika.application.agent
    monika.application.graph
    monika.application.analysis.tools
forbidden_modules =
    monika.infrastructure
    sqlalchemy
    sqlite3
    MetaTrader5
    requests
```
*(Catatan rollout: Contract 11 dapat langsung diaktifkan pada Wave 1; Contract 12 diaktifkan bertahap per subpaket `agent/harness` -> `graph` -> `agent/chat` -> `tools` seiring migrasi ke Domain Ports pada Wave 3–4 agar tree selalu hijau/bisect-safe.)*

### 6.2 Pengujian Invarian & Simulasi Wajib (Mengunci Anti-Regresi)

1. **Test Invarian Paritas Tool Registry (`tests/architecture/test_tool_registry_parity.py`)**:
   - Memverifikasi **100% entri di `UnifiedToolRegistry`** memiliki `capability: ToolCapability` non-`None`.
   - Memverifikasi **0 tool dengan `capability not in {READ, PURE_COMPUTE}`** bernilai `parallel_safe=True`.
   - Memverifikasi **0 tool di `TRADING_TOOLSET` / `ROLE_CAPABILITY_PROFILES["stage2_per_asset"]`** memiliki kapabilitas `BROKER_WRITE`, `WORKSPACE_WRITE`, `CUA_INPUT`, atau `ADMIN_CONTROL`.
   - Memverifikasi **0 nama tool hantu** di `CATEGORY_MAP`, `definitions/*`, dan `graph/presets/*.yaml`.
   - Memverifikasi **0 tabrakan nama handler duplikat** saat startup.
2. **Test Keamanan Sandbox PTC (`tests/security/test_ptc_sandbox_escape.py`)**:
   - Membuktikan payload `_rpc_os.system("echo pwned")`, `_rpc_socket.socket()`, `globals()`, `getattr(...)`, dan `__subclasses__()` **100% ditolak** (baik secara AST maupun runtime namespace isolation) serta membuktikan proses anak mati dalam `<1s` pada timeout Windows via Win32 Job Object.
3. **Test Keselamatan Finansial LangGraph (`tests/graph/test_execution_node_fail_closed.py`)**:
   - Membuktikan ketika `risk_gate_node` mengembalikan `approved_trades = []` sementara `actionable_trades` berisi 2 sinyal, `execution_node` **mengeksekusi 0 order** (tidak pernah membangkitkan trade tertolak).
   - Membuktikan `reflection_node` tidak pernah menulis kunci `approved_trades`.
   - Membuktikan seluruh node LangGraph lolos verifikasi `StateFreezeGuard` (0 mutasi in-place pada dict/list `TradingState`).
   - Membuktikan single `risk_veto=True` dari `crypto_risk_manager` di `TeamCompiler` memblokir konsensus tanpa peduli kata kunci teks.
4. **Test Konkurensi & Isolasi Lintas-Sesi (`tests/agent/test_shared_task_board_isolation.py`)**:
   - Membuktikan dua sesi dengan `task_id` identik tidak pernah saling mengubah baris SQLite, serta memastikan seluruh operasi WAL berjalan off-loop tanpa memblokir ticker coroutine `asyncio` (`<10ms` jitter).
5. **Gate 11 Production-Parity Simulation (`scratch/verify_fase7_pipeline.py` saat implementasi)**:
   - Menjalankan siklus penuh *Market Feed -> LangGraph (`data -> fundamental -> per_asset -> desk_swarm -> debate_subgraph -> reflection -> risk_gate -> execution`) -> SimulatedBrokerAdapter* + sesi *UnifiedAgentLoop* trading & coding dengan verifikasi 0 trade tertolak tereksekusi, 0 KV-cache prefix mutation, 0 fake telemetry, dan 0 orphaned subprocesses.
