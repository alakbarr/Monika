# Laporan Audit Arsitektur Forensik — FASE 9: Interfaces Layer & Frontend (CLI/TUI Textual, FastAPI Dashboard, React 19 Web UI, Telegram Bot & Omnichannel Gateway)

> **Dokumen**: `docs/audits/FASE_9_AUDIT_REPORT.md`
> **Tanggal Audit**: 2026-11-22
> **Peran Pengaudit**: Hostile Principal Full-Stack, API Security & UX/UI Systems Architect
> **Cakupan Terverifikasi 100%**: **142 File Python** (**41.861 LOC** — 100% dipindai AST dan dibaca baris demi baris mencakup seluruh 12 God Files `>= 800 LOC`, 0% sampling) + **117 File Frontend** (**104 file `frontend/src/` [47.786 LOC]** + **13 file konfigurasi/public**, 100% dipindai statis dan dibaca) = **259 File (89.647 LOC)** + **Audit Silang** terhadap `PRD.md` (FR-5.3, FR-6.3, FR-7, FR-11), `AGENTS.md` (§1–§5), `docs/architecture/OVERVIEW.md`, `docs/adr/ADR-005-unified-api-v1-and-openapi-contract-sync.md`, `docs/designs/ui_ux_overhaul_v6.md`, `.importlinter`, `src/monika/application/services/*`, `src/monika/domain/indicators/classic.py`, `scripts/generate_openapi_types.py`, `tests/test_api_frontend_contract.py`, serta **135 file unit test terkait Fase 9 (1.121 fungsi test)**.
> **Catatan Delta Cakupan vs `.audit_10_fase.md`**:
> - **Python (`142` vs `141`, `+1` neto)**: `interfaces/cli/commands/eval_ctrl.py` (`+1`) dan `interfaces/runtime_wiring.py` (`+1`) ditambahkan pasca-inventaris awal, sementara `interfaces/dashboard/pty_bridge.py` (`-1`) telah dipindahkan ke `src/monika/infrastructure/sandboxes/pty_bridge.py` (endpoint WebSocket `/ws/terminal` berada di `dashboard/routes/websocket.py:941` dan terduplikasi secara palsu di `gateway/api_server.py:701`).
> - **Frontend (`117` vs `116`, `+1` neto)**: `104` file di `frontend/src/` (`33` di `panels/`, `15` di `charts/`, `6` di `layout/`, `27` di `ui/`, `5` di `lib/`, `3` di `hooks/`, `3` di `theme/`, `3` di `types/`, `3` di `assets/`, `1` `data/workspace_presets.json`, `1` `store/dashboardStore.ts`, `4` root `App.tsx`/`main.tsx`/`App.css`/`index.css`) + `13` file konfigurasi/public. Seluruh **259 file** tercakup 100,00% tanpa sisa.
> **Prinsip Audit**: Zero-Trust Forensic Mindset (Hukum Besi 1–8 `.prompt_audit_10_fase.md`). Tidak satu pun file kode produksi di `src/` atau `frontend/` diubah selama sesi audit ini.

---

## 1. Ringkasan Eksekutif & Skor Kesehatan Arsitektur Fase 9

### 1.1 Diagnosis Jujur untuk Pemilik (Bahasa Awam)

Fase 9 adalah **seluruh "kokpit kendali, tombol darurat, layar pantau, dan remote control" yang dipakai pemilik setiap hari** — Web Dashboard React 19, FastAPI Backend, Terminal UI (TUI), CLI, Telegram Bot, dan Omnichannel Gateway. Karena pemilik bukan software engineer, lapisan ini wajib 100% **jujur, anti-salah-pencet, cepat menghentikan kerugian saat panik (Kill-Switch), dan tidak pernah membohongi angka profit atau status bahaya**.

Berdasarkan pemeriksaan forensik 100% baris demi baris terhadap seluruh 259 file (89.647 baris kode), **antarmuka dan frontend Monika saat ini berada dalam kondisi KRITIS — TIDAK AMAN untuk operasional modal nyata (LIVE) dan penuh kontradiksi keselamatan, celah keamanan API/RBAC, kebohongan angka UI, serta kode mati/tambal sulam**:

1. **Tombol Darurat (*Kill-Switch*) Bisa Gagal Diam-Diam & Terkunci di Localhost Default (`api.py`, `rbac.py`, `Header.tsx`, `RiskPanel.tsx`, `tui_app/mixins/actions.py`, `daemon_ctrl.py`, `trading_commands.py`)**:
   - **Terkunci HTTP 403 di Localhost Default (`api.py:243-251` + `actions.py:203`)**: Jika pemilik menjalankan Monika secara lokal tanpa menyetel `DASHBOARD_API_KEY` (konfigurasi bawaan), middleware `verify_api_key` memberikan peran `Role.VIEWER`. Akibatnya, tombol merah `EMERGENCY HALT` (`POST /api/v1/kill`) yang mewajibkan `Role.ADMIN` **langsung ditolak dengan HTTP 403** — dan parahnya lagi `Header.tsx:82` menelan error dengan `catch {}` kosong sehingga pemilik tidak diberi tahu bahwa Kill-Switch gagal!
   - **TUI `F9` + `Enter` Malah Membatalkan Kill-Switch (`tui_app/mixins/actions.py:126-168`)**: TUI mengirim header kosong jika `DASHBOARD_API_KEY` tidak diset (kena HTTP 403), dan dialog konfirmasi F9 memfokuskan tombol `Cancel` secara default sehingga refleks darurat `F9` -> `Enter` justru membatalkan penghentian!
   - **CLI `monika resume --clear-kill-switch` Bohong (`daemon_ctrl.py:222-260`)**: Meski pemilik sudah memberi flag `--clear-kill-switch`, CLI **tidak pernah menghapus file `data/kill_switch.flag`** dan tidak memanggil `disarm_estop()` lokal, namun tetap mencetak `"all pause, kill-switch, and suspension flags cleared"`!
   - **Telegram `/emergency` Tanpa Persistensi DB/Disk (`trading_commands.py:612-625`)**: Hanya memanggil `execution_service.kill_switch()` tanpa mencatat `kill_switch.flag`, tanpa `arm_estop()`, dan diam-diam tidak melakukan apa-apa bila `execution_service` belum terpasang.
   - **RiskPanel Menyembunyikan Tombol Halt Saat Paused (`RiskPanel.tsx:156-170`)**: Melanggar ketetapan `ui_ux_overhaul_v6.md`, tombol `EMERGENCY HALT` berubah menjadi `RESUME TRADING` saat status `isPaused`, mencegah likuidasi darurat ketika sistem sedang dijeda.

2. **Celah Bypass Keselamatan Modal (*Mechanical Fortress* & *Paper Graduation*) di 5 Jalur Masuk**:
   - **Order Manual Preview Meleset 1.000x di Emas (`XAUUSD`) & Mengabaikan `RiskGate` (`orders.py:85-173`)**: `POST /api/v1/orders/preview` membypass `TradingService.preview_manual_order` yang sudah ada, memakai `pip_factor = 0.0001` dan `$10 * volume` untuk semua instrumen non-JPY (membuat SL $20 pada 0,1 lot XAUUSD dihitung berisiko **$200.000** alih-alih **$200**!), serta hanya mengecek `is_trading_paused()` sehingga menampilkan `"Order within risk thresholds"` meskipun melanggar drawdown/lot/geometri. Di frontend (`ManualOrderDrawer.tsx:79,609`), error preview ditelan diam-diam dan tombol Submit tetap aktif meski `passed_risk_gate === false`!
   - **Modifikasi SL/TP Membypass Guard Pelebaran SL (`positions.py:449-468`) & Batch-Close Palsu (`positions.py:385-392`)**: `POST /api/v1/positions/{ticket}/modify` memanggil `exec_svc.modify_position_sl_tp` dengan nama argumen salah (`new_sl`/`new_tp` alih-alih `sl`/`tp`), menelan `TypeError`, lalu langsung menimpa ke `TradingService.modify_position`. Sementara `POST /api/v1/actions/close-batch` memfilter `profit_only`/`loss_only` lewat atribut fiktif `floating_pnl`/`profit` (padahal kolom ORM adalah `.pnl`), sehingga selalu menutup **0 posisi** sambil melapor `"Successfully processed"`!
   - **Bypass Total Protokol Kelulusan Paper 50 Trade (`FR-5.3`)**: Pemilik/Admin bisa langsung menonaktifkan `paper_trading.enabled: false` lewat **5 pintu tanpa cek 50 trade/55% WR**: `PUT /api/v1/config/settings` (`config.py:306`), Raw YAML editor (`ConfigSection.tsx:785`), `POST /api/v1/setup/submit` (`api.py:419`), `SetupWizard` (`setup_wizard.py:922-948` bahkan mengizinkan `min_paper_trades=0`), CLI `/mode live confirm` (`cli/chat/commands.py:678`), dan `POST /api/v1/orders/submit` (`orders.py:218` dengan `is_paper=False`).
   - **Telegram Risiko Tanpa Batas (`trading_commands.py:186-271,669-705,863-958`)**: `/override` menerima angka `-10`, `999999`, `NaN`, atau `inf` tanpa validasi batas; `/trailing` tidak mengecek `_is_admin` sehingga non-admin bisa mematikan trailing stop posisi live; `/close 123 50%` mengubah kegagalan parse persentase (`except Exception: volume = None`) menjadi **penutupan 100% seluruh posisi**!

3. **Celah Keamanan Serius (Auth Bypass, IDOR, Webhook 202 Palsu, PTY Leak, Kebocoran Rahasia)**:
   - **Bypass Auth Ekstensi Statis (`api.py:201-213`)**: Setiap URL yang berakhiran `.js`, `.css`, `.png`, `.svg`, dll. (mis. `/api/v1/sessions/x.js`) melewati `verify_api_key` dan IP allowlist sepenuhnya!
   - **Webhook Ditolak Selalu Kembali HTTP 202 (`gateway/api_server.py:571-582`)**: `_webhook_http_status` membandingkan string huruf kecil terhadap enum `WebhookIngressStatus` huruf BESAR (`"INVALID_SIGNATURE"`), sehingga semua signature HMAC palsu dan replay attack tetap dibalas **HTTP 202 Accepted**! Selain itu dedup replay mempercayai header `X-Request-Id` yang tidak ditandatangani (`webhook_ingress.py:287`).
   - **Eskalasi Hak Akses & IDOR WebSocket (`websocket.py:496-640,948-1063`, `uploads.py:38`, `gateway/api_server.py:422`)**:
     - `Role.VIEWER` (termasuk localhost tanpa login) dapat menghapus riwayat chat admin/Telegram siapa saja via `/ws/agent-chat?session_id=<target>` + `{"type":"reset_session"}`, mengunggah file 10 MiB tanpa batas ke `POST /api/v1/uploads`, mengubah/menghapus konfigurasi chart DB (`PUT/DELETE /api/v1/market/chart-config`), dan menjalankan penuh LLM + tools via `POST /v1/chat/completions`!
     - `websocket.py` mengabaikan `X-Forwarded-For` saat menentukan `is_localhost` (klien remote lewat reverse proxy dianggap localhost!), dan `websocket_terminal_pty` (`:1059`) membocorkan subprocess shell host saat klien putus karena `asyncio.gather(_receiver(), _flusher())` tidak pernah membatalkan `_flusher()`.
     - **Kebocoran Rahasia**: `GET /api/v1/config/settings` (`Role.VIEWER`) gagal menyensor kunci jamak (`api_keys`, `gemini_api_keys`, `secrets`, `tokens`) (`config.py:118`); `AuthModal.tsx:17` menyimpan Admin API Key di `localStorage` secara default; `api.py:255` & `TerminalPanel.tsx:69` menerima/mengirim kunci lewat URL `?token=`; `pairing.py:191` mencetak OTP 8 karakter ke log `WARNING` dan mengizinkan reset brute-force tanpa batas; `api.py:356` salah menghitung `base_dir` sehingga `/api/v1/setup/submit` menulis `monika.db` ke dalam folder paket kode sumber `src/monika/data/`!

4. **Kebohongan Angka UI, Pemborosan Grafik & Teater Kontrak OpenAPI (`frontend/` & `tui_app/`)**:
   - **Inflasi Statistik Backtest 100x (`BacktestPanel.tsx:509,515`)**: Mengalikan `win_rate` dan `max_drawdown_pct` (yang sudah dalam skala `0..100` dari backend) dengan `100` — win rate `55%` tampil **`5500.0%`**, drawdown `4%` tampil **`400.0%`**!
   - **Fabrikasi Data Palsu Saat Offline/Kosong**: `SignalsTriggersPanel.tsx:317` memalsukan 100% sinyal tereksekusi (`val.executed_count || val.total`); `RiskPanel.tsx:481-497` menampilkan hijau `ACTIVE` & `NOMINAL` saat backend mati; `MarketDataPanel.tsx:621-651,969,1040` mengarang matriks bias 8 mata uang, suku bunga Fed `4.0%`, dan klaim COT; `market_data.py:722` memasukkan `pnl_pct` (persen) ke field `pnl` USD pada posisi paper di grafik; `tui_app/mixins/data_sync.py:239,683` meng-hardcode drawdown `0.00%` / `PASS`; `tui_app/constants.py:40` menampilkan tabel risiko `PASS` palsu sebelum data masuk!
   - **Split-Brain Grafik & Bug Destroy-On-Every-Tick (`CandlestickChart.tsx:135,191,465,1111` + `chartIndicatorsClientMath.ts` 1.249 LOC)**: Backend `/market/chart-workspace/{symbol}` menghitung seluruh indikator memakai Rust/Polars dengan 220 bar warm-up lalu mengirimkannya — **namun `CandlestickChart.tsx` membuang 100% hasil backend tersebut**, menghitung ulang sendiri di browser tanpa warm-up (menyebabkan drift `EMA_200`/RSI/ADX/Keltner `1.5` vs `2.0` vs apa yang dilihat AI Agent di backend!), menggambar Supertrend bearish tetap berwarna **HIJAU**, dan meletakkan `lastPrice` di dependency `useEffect` utama sehingga **menghancurkan dan membangun ulang seluruh kanvas chart pada setiap tick harga WebSocket**!
   - **Teater ADR-005 OpenAPI**: **143 dari 148 endpoint HTTP (96,6%) TIDAK memiliki `response_model`**, `schemas.py` sudah melenceng jauh dari payload nyata, dan file auto-generated **`frontend/src/types/openapi.ts` (814 LOC) memiliki ZERO importer** — seluruh React UI masih bergantung pada `frontend/src/types/api.ts` (1.394 LOC tulisan tangan) dengan `117` tipe `any` dan `tsconfig.app.json` tanpa `"strict": true`!

5. **Pembusukan Clean Architecture & Kuburan Kode Mati**:
   - **264 pelanggaran import `interfaces -> infrastructure`** (di 42 file; `229` menyentuh database langsung!) + **82 import `sqlalchemy`** + **14 import silang antar-interface** (`dashboard <-> gateway <-> telegram`) yang lolos karena `.importlinter` hanya mengisolasi `cli -> telegram`.
   - **22 modul Python mati total (True Orphans)** — termasuk seluruh **5/5 router `interfaces/telegram/routers/*`** (dekomposisi palsu yang tak pernah dipasang ke `bot.py` dan berisi stub `"status": "success"` bohongan!), **13/18 file (72%) di `interfaces/gateway/`**, `dashboard/log_streamer.py`, `cli/width_budget.py`, `cli/harness_audit.py` — plus **8 file Frontend orphan** (`types/openapi.ts`, `Sidebar.tsx`, `LedgerTable.tsx`, `MetricCard.tsx`, `TickerTape.tsx`, 3 aset starter Vite) dan kode produksi `cli/chat/session.py:571` yang memeriksa `type(handle_fn).__name__ in ("AsyncMock", "MagicMock", "Mock")`!

### 1.2 Metrik Kuantitatif Forensik & Skor Kesehatan Fase 9

| Metrik Forensik | Hasil Scan & Baca Aktual (2026-11-22) | Target Standar Industri Modern |
| :--- | ---: | ---: |
| Total File Python Fase 9 Terpindai AST & Terbaca 100% | **142 / 142 file (41.861 LOC)** (`0` artefak non-Py di `interfaces/`) | 100% |
| Total File Frontend Fase 9 Terpindai & Terbaca 100% | **117 / 117 file** (`104` `src/` [47.786 LOC] + `13` config/public) | 100% |
| Pelanggaran Layer Langsung `interfaces -> infrastructure` | **264 import** (di `42` file: `229` DB, `18` LLM/Prov, `17` lainnya) | **0** (hanya via `application/services/`) |
| Import Langsung `sqlalchemy` / `sqlite3` di `interfaces/` | **82 SQLAlchemy** (`27` file) + **2 `sqlite3`** (`2` file) | **0** |
| Pelanggaran Import Silang Antar-Interface (`dashboard`/`telegram`/`gateway`) | **14 import** (siklus `dashboard <-> gateway <-> telegram`) | **0** (shared utils di `core/`) |
| Penyelundupan `sys.modules` / `importlib` / Test-Mock Checks di Produksi | **9 `sys.modules`** (`4` file) + **3 `importlib`** + **1 `AsyncMock` check** (`session.py:571`) | **0** |
| God Files (`>= 800 LOC`) | **12 Python** (maks `1.201` LOC) + **13 Frontend kode/tipe** (maks `1.394` LOC) | **0** (`< 450–500 LOC`) |
| True Orphan Modules (`0` Live Runtime Callers) | **22 Python** (`13` gateway, `6` telegram/routers, `2` cli, `1` dashboard) + **8 Frontend** (termasuk `openapi.ts`) | **0** |
| Shims / Duplikat / Subsistem Paralel | **6 Python** (`chat_compaction`, `chat_tool_router`, `chat_agent` proxy, `command_router`, dll.) + **2 `/ws/terminal`** + **`chartIndicatorsClientMath.ts` vs Rust/Polars** | **0 duplikat (SSOT)** |
| Kepatuhan Kontrak ADR-005 (`response_model` & `openapi.ts`) | **143 / 148 HTTP routes (96,6%) TANPA `response_model`**; `openapi.ts` **0 importers** | **100% terikat & dikonsumsi** |
| Endpoint Mutasi Tanpa Guard Role Memadai | **7 `POST` tanpa `@require_role`** + **2 `PUT/DELETE` hanya `Role.VIEWER`** + **2 WS commands tanpa role check** | **0** |
| Blok `except Exception` / `BaseException` Tertelan | **480 blok** (termasuk `CancelledError` tertelan di `bot.py` & `log_streamer.py`) | Spesifik, terlog, fail-closed |
| Panggilan I/O Blocking di `async def` & Untracked Tasks | **11+ AST blocking** (`25+` total saat baca manual) & **6 AST + 7 manual untracked `create_task`** | **0** (`asyncio.to_thread` & `TaskGroup`) |
| Mutable Module-Level Globals & Unbounded Caches | **11 globals AST** + **5 dict/set unbounded** (`_active_mcp_sessions`, `_last_send_per_chat`, `_active_nonces`, `_seen_activity_ids`, `_history`) | **0** (DI-scoped & bounded TTL) |
| Frontend TypeScript Safety (`strict`, `any`, leaks) | `"strict"` **MATI** (`tsconfig.app.json`); **117 `any`**; **1** TS suppression; **3** leak/recreate bug | `strict: true`, **0 `any`**, **0 leaks** |
| Suite Test Terkait Fase 9 (Dimensi A12) | **135 file / 1.121 fungsi test** (`15` zero-assert, `20` mock-only, `0` skipped) | **0** zero-assert / mock-only |
| **Total Temuan Audit Terverifikasi** | **18 CRITICAL \| 28 HIGH \| 22 MEDIUM \| 10 LOW (78 Temuan)** | **0 CRITICAL, 0 HIGH** |
| **Skor Kesehatan Arsitektur Fase 9** | **29 / 100 (UNSAFE FOR LIVE OPERATION / CRITICAL REMEDIATION REQUIRED)** | **>= 90 / 100** |

### 1.3 Distribusi Forensik Per Sub-Paket Fase 9

#### A. Backend Interfaces Layer (16 Sub-Paket = 142 File Python, 41.861 LOC)

| Sub-Paket (`src/monika/...`) | File `.py` | Total LOC | Infra Imports | SA Imports | Cross-Iface | Swallowed Excepts | Blocking Async | God (`>=800`) | True Orphans | Status Dominan |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- |
| `interfaces/cli/` (root) | 19 | 5.714 | 9 | 2 | 0 | 47 | 0 | 1 | 2 | `PAPER_BYPASS \| GOD_FILE \| 2_ORPHANS` |
| `interfaces/cli/chat/` | 7 | 2.423 | 0 | 0 | 0 | 29 | 4 | 0 | 0 | `PAPER_BYPASS \| ASYNCMOCK_PROD \| PATH_WRITE` |
| `interfaces/cli/commands/` | 9 | 3.685 | 15 | 7 | 0 | 41 | 1 | 0 | 0 | `KILL_RESUME_BUG \| LAYER_VIOLATION \| EXIT_0` |
| `interfaces/cli/overlays/` | 5 | 770 | 0 | 0 | 0 | 4 | 0 | 0 | 0 | `HARDCODED_CSS \| KILL_MODAL_FOCUS` |
| `interfaces/cli/subcommands/` | 10 | 1.336 | 1 | 0 | 0 | 10 | 1 | 0 | 0 | `BLOCKING_SUBPROC \| EXIT_SWALLOW \| DUP_PARSER` |
| `interfaces/cli/tui_app/` (root+mixins) | 13 | 2.881 | 14 | 3 | 0 | 50 | 0 | 0 | 0 | `KILL_403 \| FAKE_DD_0 \| MIXIN_SOUP \| WS_DROP` |
| `interfaces/dashboard/` (root) | 6 | 1.184 | 4 | 0 | 1 | 11 | 0 | 0 | 1 | `KILL_403 \| STATIC_BYPASS \| BASE_DIR_BUG \| ORPHAN` |
| `interfaces/dashboard/routes/` (+`trading_endpoints/`) | 24 | 9.433 | 108 | 32 | 0 | 122 | 4 | 3 | 0 | `108_INFRA \| ADR005_96% \| ORDER_1000X \| WS_IDOR \| PTY_LEAK` |
| `interfaces/telegram/` (root) | 13 | 3.523 | 5 | 2 | 2 | 40 | 0 | 2 | 0 | `VOICE_GATE_GAP \| SYS_MOD_HACK \| 2_SHIMS \| 2_GOD` |
| `interfaces/telegram/formatters/` | 2 | 1.235 | 33 | 14 | 0 | 32 | 1 | 1 | 0 | `33_INFRA_IN_FORMATTER \| GOD_FILE` |
| `interfaces/telegram/handlers/` | 7 | 5.158 | 71 | 22 | 6 | 70 | 0 | 4 | 0 | `UNBOUND_OVERRIDE \| TRAILING_NO_ADMIN \| 4_GOD \| 71_INFRA` |
| `interfaces/telegram/routers/` | 6 | 369 | 0 | 0 | 0 | 0 | 0 | 0 | 6 | `100%_ORPHAN_PKG \| FAKE_SUCCESS_STUBS` |
| `interfaces/gateway/` (root) | 13 | 3.462 | 4 | 0 | 2 | 16 | 0 | 1 | 8 | `WEBHOOK_202_BUG \| VIEWER_LLM \| 8_ORPHANS \| FAKE_PTY` |
| `interfaces/gateway/platforms/` | 5 | 609 | 0 | 0 | 3 | 7 | 0 | 0 | 5 | `100%_ORPHAN_PKG \| SSRF_RISK \| CROSS_IFACE` |
| `interfaces/` (root: `__init__`, `runtime_wiring`) | 2 | 62 | 0 | 0 | 0 | 1 | 0 | 0 | 0 | `HEALTHY` |
| `monika/__init__.py` | 1 | 17 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | `HEALTHY` |

#### B. Frontend React 19 Layer (117 File: 104 `src/` [47.786 LOC] + 13 Config/Public)

| Kategori (`frontend/...`) | Jumlah File | Total LOC | `any` Count | God (`>=800`) | True Orphans | Status Dominan |
| :--- | ---: | ---: | ---: | ---: | ---: | :--- |
| `src/` root (`App.tsx`, `main.tsx`, `*.css`) | 4 | 1.894 | 4 | 2 | 0 | `GOD_FILE \| DUP_CHAT_MOUNT` |
| `src/store/` & `src/hooks/` & `src/data/` | 5 | 1.398 | 7 | 0 | 0 | `PRICE_FIELD_DRIFT \| INDO_STRINGS \| KEY_COLLISION` |
| `src/lib/` (`api.ts`, `chartIndicatorsClientMath.ts`, dll.) | 5 | 2.671 | 31 | 1 | 0 | `LOCALSTORAGE_KEY \| 1249_LOC_DUP_MATH \| 31_ANY` |
| `src/types/` & `src/theme/` | 6 | 10.671 | 3 | 3 | 1 | `ORPHAN_OPENAPI_TS \| HANDWRITTEN_DRIFT` |
| `src/components/charts/` (+subfolders) | 15 | 4.651 | 14 | 1 | 0 | `TICK_RECREATE_CHART \| DISCARD_SERVER_MATH \| SUPERTREND_COLOR` |
| `src/components/layout/` | 6 | 1.158 | 4 | 0 | 1 | `SILENT_KILL_CATCH \| MODE_DRIFT \| ORPHAN_SIDEBAR` |
| `src/components/panels/` (+subfolders) | 33 | 21.119 | 50 | 8 | 0 | `100X_BACKTEST \| FAKE_100%_SIGNALS \| OFFLINE_NOMINAL \| 8_GOD` |
| `src/components/ui/` | 27 | 4.224 | 4 | 0 | 3 | `LOCALSTORAGE_DEFAULT \| STALE_PREVIEW \| 3_ORPHANS` |
| `src/assets/` | 3 | — | 0 | 0 | 3 | `3_ORPHAN_STARTER_ASSETS` |
| Config & `public/` root (`package.json`, `tsconfig*`, `vite.config.ts`, dll.) | 13 | — | 0 | 0 | 0 | `TS_STRICT_DISABLED` |

---

## 2. Tabel Inventaris Forensik 100% File (Ledger Bukti Baca & Scan)

Seluruh **259 file** dalam cakupan Fase 9 (`142` file Python + `104` file `frontend/src/` + `13` file config/public Frontend) telah dipindai statis/AST dan dibaca secara langsung tanpa sampling:

### 2.1 Inventaris 100% Python `src/monika/interfaces/` & `src/monika/__init__.py` (142 File, 41.861 LOC)

| # | File | LOC | Prod | Init | Test | Infra | SA | X-Iface | Swallowed | Klasifikasi |
| ---: | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- |
| 1 | [__init__.py](file:///D:/monika/src/monika/__init__.py) | 17 | 0 | 0 | 1 | 0 | 0 | 0 | 0 | `HEALTHY` |
| 2 | [interfaces/__init__.py](file:///D:/monika/src/monika/interfaces/__init__.py) | 4 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | `HEALTHY` |
| 3 | [interfaces/cli/__init__.py](file:///D:/monika/src/monika/interfaces/cli/__init__.py) | 1 | 1 | 0 | 1 | 0 | 0 | 0 | 0 | `HEALTHY` |
| 4 | [interfaces/cli/analysis_tree.py](file:///D:/monika/src/monika/interfaces/cli/analysis_tree.py) | 313 | 3 | 0 | 2 | 0 | 0 | 0 | 0 | `HEALTHY` |
| 5 | [interfaces/cli/busy_input.py](file:///D:/monika/src/monika/interfaces/cli/busy_input.py) | 122 | 3 | 0 | 1 | 0 | 0 | 0 | 0 | `HEALTHY` |
| 6 | [interfaces/cli/chat/__init__.py](file:///D:/monika/src/monika/interfaces/cli/chat/__init__.py) | 63 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | `HEALTHY` |
| 7 | [interfaces/cli/chat/commands.py](file:///D:/monika/src/monika/interfaces/cli/chat/commands.py) | 780 | 1 | 1 | 3 | 0 | 0 | 0 | 9 | `SECURITY/FINANCIAL_RISK` |
| 8 | [interfaces/cli/chat/completer.py](file:///D:/monika/src/monika/interfaces/cli/chat/completer.py) | 99 | 1 | 1 | 1 | 0 | 0 | 0 | 0 | `HEALTHY` |
| 9 | [interfaces/cli/chat/prompt.py](file:///D:/monika/src/monika/interfaces/cli/chat/prompt.py) | 240 | 2 | 1 | 4 | 0 | 0 | 0 | 4 | `HEALTHY` |
| 10 | [interfaces/cli/chat/renderer.py](file:///D:/monika/src/monika/interfaces/cli/chat/renderer.py) | 398 | 2 | 1 | 4 | 0 | 0 | 0 | 1 | `HEALTHY` |
| 11 | [interfaces/cli/chat/session.py](file:///D:/monika/src/monika/interfaces/cli/chat/session.py) | 738 | 0 | 1 | 2 | 0 | 0 | 0 | 15 | `SMELL` |
| 12 | [interfaces/cli/chat/theme.py](file:///D:/monika/src/monika/interfaces/cli/chat/theme.py) | 105 | 4 | 1 | 1 | 0 | 0 | 0 | 0 | `HEALTHY` |
| 13 | [interfaces/cli/commands/__init__.py](file:///D:/monika/src/monika/interfaces/cli/commands/__init__.py) | 100 | 1 | 0 | 1 | 0 | 0 | 0 | 0 | `HEALTHY` |
| 14 | [interfaces/cli/commands/analysis_ctrl.py](file:///D:/monika/src/monika/interfaces/cli/commands/analysis_ctrl.py) | 247 | 1 | 1 | 0 | 1 | 0 | 0 | 2 | `LAYER_VIOLATION` |
| 15 | [interfaces/cli/commands/auth_ctrl.py](file:///D:/monika/src/monika/interfaces/cli/commands/auth_ctrl.py) | 652 | 0 | 1 | 2 | 2 | 0 | 0 | 5 | `LAYER_VIOLATION` |
| 16 | [interfaces/cli/commands/benchmark_ctrl.py](file:///D:/monika/src/monika/interfaces/cli/commands/benchmark_ctrl.py) | 466 | 0 | 1 | 0 | 3 | 4 | 0 | 1 | `LAYER_VIOLATION` |
| 17 | [interfaces/cli/commands/config_ctrl.py](file:///D:/monika/src/monika/interfaces/cli/commands/config_ctrl.py) | 470 | 1 | 1 | 0 | 1 | 0 | 0 | 11 | `SECURITY/FINANCIAL_RISK | LAYER_VIOLATION | SMELL` |
| 18 | [interfaces/cli/commands/daemon_ctrl.py](file:///D:/monika/src/monika/interfaces/cli/commands/daemon_ctrl.py) | 714 | 2 | 1 | 1 | 6 | 1 | 0 | 13 | `SECURITY/FINANCIAL_RISK | LAYER_VIOLATION` |
| 19 | [interfaces/cli/commands/eval_ctrl.py](file:///D:/monika/src/monika/interfaces/cli/commands/eval_ctrl.py) | 57 | 0 | 1 | 0 | 0 | 0 | 0 | 0 | `HEALTHY` |
| 20 | [interfaces/cli/commands/inspect_ctrl.py](file:///D:/monika/src/monika/interfaces/cli/commands/inspect_ctrl.py) | 392 | 0 | 1 | 1 | 2 | 2 | 0 | 6 | `LAYER_VIOLATION` |
| 21 | [interfaces/cli/commands/parser.py](file:///D:/monika/src/monika/interfaces/cli/commands/parser.py) | 587 | 1 | 1 | 3 | 0 | 0 | 0 | 3 | `HEALTHY` |
| 22 | [interfaces/cli/context.py](file:///D:/monika/src/monika/interfaces/cli/context.py) | 349 | 13 | 0 | 0 | 1 | 0 | 0 | 8 | `LAYER_VIOLATION` |
| 23 | [interfaces/cli/doctor.py](file:///D:/monika/src/monika/interfaces/cli/doctor.py) | 119 | 2 | 0 | 5 | 0 | 0 | 0 | 0 | `HEALTHY` |
| 24 | [interfaces/cli/formatters.py](file:///D:/monika/src/monika/interfaces/cli/formatters.py) | 226 | 6 | 0 | 1 | 0 | 0 | 0 | 0 | `HEALTHY` |
| 25 | [interfaces/cli/generated_tokens.py](file:///D:/monika/src/monika/interfaces/cli/generated_tokens.py) | 285 | 3 | 0 | 1 | 0 | 0 | 0 | 0 | `HEALTHY` |
| 26 | [interfaces/cli/harness_audit.py](file:///D:/monika/src/monika/interfaces/cli/harness_audit.py) | 60 | 0 | 0 | 1 | 0 | 0 | 0 | 0 | `UNWIRED/ORPHAN` |
| 27 | [interfaces/cli/main.py](file:///D:/monika/src/monika/interfaces/cli/main.py) | 544 | 0 | 0 | 5 | 7 | 0 | 0 | 3 | `LAYER_VIOLATION` |
| 28 | [interfaces/cli/onboarding_trader.py](file:///D:/monika/src/monika/interfaces/cli/onboarding_trader.py) | 158 | 1 | 0 | 1 | 0 | 0 | 0 | 1 | `HEALTHY` |
| 29 | [interfaces/cli/overlays/__init__.py](file:///D:/monika/src/monika/interfaces/cli/overlays/__init__.py) | 16 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | `HEALTHY` |
| 30 | [interfaces/cli/overlays/approval_modal.py](file:///D:/monika/src/monika/interfaces/cli/overlays/approval_modal.py) | 266 | 1 | 1 | 2 | 0 | 0 | 0 | 3 | `HEALTHY` |
| 31 | [interfaces/cli/overlays/command_palette.py](file:///D:/monika/src/monika/interfaces/cli/overlays/command_palette.py) | 107 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | `HEALTHY` |
| 32 | [interfaces/cli/overlays/help_modal.py](file:///D:/monika/src/monika/interfaces/cli/overlays/help_modal.py) | 153 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | `HEALTHY` |
| 33 | [interfaces/cli/overlays/plugin_install_modal.py](file:///D:/monika/src/monika/interfaces/cli/overlays/plugin_install_modal.py) | 228 | 1 | 1 | 0 | 0 | 0 | 0 | 1 | `HEALTHY` |
| 34 | [interfaces/cli/platform_compat.py](file:///D:/monika/src/monika/interfaces/cli/platform_compat.py) | 153 | 2 | 0 | 1 | 0 | 0 | 0 | 5 | `HEALTHY` |
| 35 | [interfaces/cli/plugins.py](file:///D:/monika/src/monika/interfaces/cli/plugins.py) | 322 | 1 | 0 | 1 | 0 | 0 | 0 | 0 | `HEALTHY` |
| 36 | [interfaces/cli/profile_manager.py](file:///D:/monika/src/monika/interfaces/cli/profile_manager.py) | 285 | 2 | 0 | 2 | 0 | 0 | 0 | 1 | `HEALTHY` |
| 37 | [interfaces/cli/setup_wizard.py](file:///D:/monika/src/monika/interfaces/cli/setup_wizard.py) | 1144 | 2 | 0 | 4 | 1 | 2 | 0 | 10 | `SECURITY/FINANCIAL_RISK | LAYER_VIOLATION | SMELL/GOD_FILE` |
| 38 | [interfaces/cli/sparklines.py](file:///D:/monika/src/monika/interfaces/cli/sparklines.py) | 159 | 3 | 0 | 3 | 0 | 0 | 0 | 0 | `HEALTHY` |
| 39 | [interfaces/cli/subcommands/__init__.py](file:///D:/monika/src/monika/interfaces/cli/subcommands/__init__.py) | 280 | 2 | 0 | 1 | 0 | 0 | 0 | 0 | `HEALTHY` |
| 40 | [interfaces/cli/subcommands/base.py](file:///D:/monika/src/monika/interfaces/cli/subcommands/base.py) | 29 | 8 | 1 | 0 | 0 | 0 | 0 | 0 | `HEALTHY` |
| 41 | [interfaces/cli/subcommands/daemon.py](file:///D:/monika/src/monika/interfaces/cli/subcommands/daemon.py) | 64 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | `HEALTHY` |
| 42 | [interfaces/cli/subcommands/desks.py](file:///D:/monika/src/monika/interfaces/cli/subcommands/desks.py) | 130 | 0 | 1 | 0 | 0 | 0 | 0 | 0 | `HEALTHY` |
| 43 | [interfaces/cli/subcommands/mcp.py](file:///D:/monika/src/monika/interfaces/cli/subcommands/mcp.py) | 45 | 0 | 1 | 1 | 1 | 0 | 0 | 0 | `LAYER_VIOLATION` |
| 44 | [interfaces/cli/subcommands/runcard.py](file:///D:/monika/src/monika/interfaces/cli/subcommands/runcard.py) | 87 | 0 | 1 | 1 | 0 | 0 | 0 | 2 | `HEALTHY` |
| 45 | [interfaces/cli/subcommands/simulation.py](file:///D:/monika/src/monika/interfaces/cli/subcommands/simulation.py) | 92 | 0 | 1 | 2 | 0 | 0 | 0 | 0 | `HEALTHY` |
| 46 | [interfaces/cli/subcommands/strategy.py](file:///D:/monika/src/monika/interfaces/cli/subcommands/strategy.py) | 221 | 0 | 1 | 1 | 0 | 0 | 0 | 2 | `HEALTHY` |
| 47 | [interfaces/cli/subcommands/trading.py](file:///D:/monika/src/monika/interfaces/cli/subcommands/trading.py) | 42 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | `HEALTHY` |
| 48 | [interfaces/cli/subcommands/upgrade.py](file:///D:/monika/src/monika/interfaces/cli/subcommands/upgrade.py) | 346 | 0 | 1 | 1 | 0 | 0 | 0 | 6 | `SECURITY/FINANCIAL_RISK | SMELL` |
| 49 | [interfaces/cli/theme.py](file:///D:/monika/src/monika/interfaces/cli/theme.py) | 788 | 33 | 0 | 4 | 0 | 0 | 0 | 2 | `HEALTHY` |
| 50 | [interfaces/cli/tui.py](file:///D:/monika/src/monika/interfaces/cli/tui.py) | 67 | 2 | 0 | 5 | 0 | 0 | 0 | 0 | `DUPLICATE/SHIM` |
| 51 | [interfaces/cli/tui_app/__init__.py](file:///D:/monika/src/monika/interfaces/cli/tui_app/__init__.py) | 29 | 1 | 0 | 1 | 0 | 0 | 0 | 0 | `HEALTHY` |
| 52 | [interfaces/cli/tui_app/base.py](file:///D:/monika/src/monika/interfaces/cli/tui_app/base.py) | 84 | 5 | 0 | 0 | 0 | 0 | 0 | 0 | `SMELL` |
| 53 | [interfaces/cli/tui_app/constants.py](file:///D:/monika/src/monika/interfaces/cli/tui_app/constants.py) | 63 | 4 | 1 | 0 | 0 | 0 | 0 | 0 | `HEALTHY` |
| 54 | [interfaces/cli/tui_app/dashboard.py](file:///D:/monika/src/monika/interfaces/cli/tui_app/dashboard.py) | 401 | 2 | 1 | 2 | 0 | 0 | 0 | 2 | `SMELL` |
| 55 | [interfaces/cli/tui_app/entrypoints.py](file:///D:/monika/src/monika/interfaces/cli/tui_app/entrypoints.py) | 27 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | `HEALTHY` |
| 56 | [interfaces/cli/tui_app/market_formatters.py](file:///D:/monika/src/monika/interfaces/cli/tui_app/market_formatters.py) | 83 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | `HEALTHY` |
| 57 | [interfaces/cli/tui_app/mixins/__init__.py](file:///D:/monika/src/monika/interfaces/cli/tui_app/mixins/__init__.py) | 18 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | `HEALTHY` |
| 58 | [interfaces/cli/tui_app/mixins/actions.py](file:///D:/monika/src/monika/interfaces/cli/tui_app/mixins/actions.py) | 488 | 0 | 1 | 1 | 8 | 1 | 0 | 12 | `SECURITY/FINANCIAL_RISK | LAYER_VIOLATION | SMELL` |
| 59 | [interfaces/cli/tui_app/mixins/data_sync.py](file:///D:/monika/src/monika/interfaces/cli/tui_app/mixins/data_sync.py) | 784 | 0 | 1 | 0 | 4 | 1 | 0 | 14 | `SECURITY/FINANCIAL_RISK | LAYER_VIOLATION | SMELL` |
| 60 | [interfaces/cli/tui_app/mixins/navigation.py](file:///D:/monika/src/monika/interfaces/cli/tui_app/mixins/navigation.py) | 209 | 0 | 1 | 0 | 0 | 0 | 0 | 9 | `SMELL` |
| 61 | [interfaces/cli/tui_app/mixins/plugins_benchmark.py](file:///D:/monika/src/monika/interfaces/cli/tui_app/mixins/plugins_benchmark.py) | 231 | 0 | 1 | 0 | 2 | 1 | 0 | 3 | `LAYER_VIOLATION | SMELL` |
| 62 | [interfaces/cli/tui_app/mixins/websocket.py](file:///D:/monika/src/monika/interfaces/cli/tui_app/mixins/websocket.py) | 190 | 0 | 1 | 0 | 0 | 0 | 0 | 7 | `SMELL` |
| 63 | [interfaces/cli/tui_app/widgets.py](file:///D:/monika/src/monika/interfaces/cli/tui_app/widgets.py) | 274 | 5 | 1 | 2 | 0 | 0 | 0 | 3 | `HEALTHY` |
| 64 | [interfaces/cli/tui_chat.py](file:///D:/monika/src/monika/interfaces/cli/tui_chat.py) | 525 | 2 | 0 | 1 | 0 | 0 | 0 | 17 | `HEALTHY` |
| 65 | [interfaces/cli/width_budget.py](file:///D:/monika/src/monika/interfaces/cli/width_budget.py) | 94 | 0 | 0 | 3 | 0 | 0 | 0 | 0 | `UNWIRED/ORPHAN` |
| 66 | [interfaces/dashboard/__init__.py](file:///D:/monika/src/monika/interfaces/dashboard/__init__.py) | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | `HEALTHY` |
| 67 | [interfaces/dashboard/api.py](file:///D:/monika/src/monika/interfaces/dashboard/api.py) | 568 | 1 | 0 | 24 | 4 | 0 | 1 | 6 | `SECURITY/FINANCIAL_RISK | LAYER_VIOLATION` |
| 68 | [interfaces/dashboard/log_streamer.py](file:///D:/monika/src/monika/interfaces/dashboard/log_streamer.py) | 126 | 0 | 0 | 1 | 0 | 0 | 0 | 4 | `UNWIRED/ORPHAN` |
| 69 | [interfaces/dashboard/rbac.py](file:///D:/monika/src/monika/interfaces/dashboard/rbac.py) | 176 | 19 | 0 | 13 | 0 | 0 | 0 | 0 | `SECURITY/FINANCIAL_RISK` |
| 70 | [interfaces/dashboard/routes/__init__.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/__init__.py) | 93 | 1 | 0 | 2 | 0 | 0 | 0 | 0 | `HEALTHY` |
| 71 | [interfaces/dashboard/routes/backtest.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/backtest.py) | 217 | 0 | 1 | 0 | 2 | 1 | 0 | 1 | `LAYER_VIOLATION` |
| 72 | [interfaces/dashboard/routes/benchmark.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/benchmark.py) | 528 | 0 | 1 | 1 | 3 | 1 | 0 | 4 | `LAYER_VIOLATION` |
| 73 | [interfaces/dashboard/routes/common.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/common.py) | 399 | 16 | 1 | 1 | 0 | 0 | 0 | 7 | `HEALTHY` |
| 74 | [interfaces/dashboard/routes/config.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/config.py) | 635 | 5 | 1 | 1 | 7 | 0 | 0 | 20 | `SECURITY/FINANCIAL_RISK | LAYER_VIOLATION` |
| 75 | [interfaces/dashboard/routes/intelligence.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/intelligence.py) | 847 | 0 | 1 | 1 | 2 | 1 | 0 | 7 | `SECURITY/FINANCIAL_RISK | LAYER_VIOLATION | SMELL/GOD_FILE` |
| 76 | [interfaces/dashboard/routes/mcp_server.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/mcp_server.py) | 127 | 0 | 1 | 0 | 1 | 0 | 0 | 1 | `SECURITY/FINANCIAL_RISK | LAYER_VIOLATION` |
| 77 | [interfaces/dashboard/routes/memory.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/memory.py) | 305 | 0 | 1 | 0 | 2 | 1 | 0 | 2 | `SECURITY/FINANCIAL_RISK | LAYER_VIOLATION` |
| 78 | [interfaces/dashboard/routes/observability.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/observability.py) | 792 | 1 | 1 | 0 | 6 | 3 | 0 | 3 | `LAYER_VIOLATION | SMELL` |
| 79 | [interfaces/dashboard/routes/plugins.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/plugins.py) | 164 | 0 | 1 | 0 | 0 | 0 | 0 | 3 | `SECURITY/FINANCIAL_RISK` |
| 80 | [interfaces/dashboard/routes/system.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/system.py) | 356 | 1 | 1 | 1 | 10 | 7 | 0 | 11 | `LAYER_VIOLATION | SMELL` |
| 81 | [interfaces/dashboard/routes/tokens.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/tokens.py) | 95 | 1 | 1 | 0 | 2 | 0 | 0 | 0 | `LAYER_VIOLATION` |
| 82 | [interfaces/dashboard/routes/trace_search.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/trace_search.py) | 72 | 0 | 1 | 0 | 0 | 0 | 0 | 0 | `HEALTHY` |
| 83 | [interfaces/dashboard/routes/trading.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/trading.py) | 23 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | `HEALTHY` |
| 84 | [interfaces/dashboard/routes/trading_endpoints/__init__.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/trading_endpoints/__init__.py) | 137 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | `HEALTHY` |
| 85 | [interfaces/dashboard/routes/trading_endpoints/actions.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/trading_endpoints/actions.py) | 513 | 1 | 1 | 1 | 12 | 1 | 0 | 6 | `SECURITY/FINANCIAL_RISK | LAYER_VIOLATION` |
| 86 | [interfaces/dashboard/routes/trading_endpoints/analysis.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/trading_endpoints/analysis.py) | 591 | 1 | 1 | 0 | 12 | 5 | 0 | 7 | `LAYER_VIOLATION` |
| 87 | [interfaces/dashboard/routes/trading_endpoints/market_data.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/trading_endpoints/market_data.py) | 817 | 1 | 1 | 2 | 9 | 4 | 0 | 7 | `SECURITY/FINANCIAL_RISK | LAYER_VIOLATION | SMELL/GOD_FILE` |
| 88 | [interfaces/dashboard/routes/trading_endpoints/orders.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/trading_endpoints/orders.py) | 347 | 1 | 1 | 0 | 4 | 0 | 0 | 4 | `SECURITY/FINANCIAL_RISK | LAYER_VIOLATION` |
| 89 | [interfaces/dashboard/routes/trading_endpoints/overview.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/trading_endpoints/overview.py) | 405 | 1 | 1 | 0 | 13 | 4 | 0 | 4 | `SECURITY/FINANCIAL_RISK | LAYER_VIOLATION` |
| 90 | [interfaces/dashboard/routes/trading_endpoints/positions.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/trading_endpoints/positions.py) | 487 | 1 | 1 | 0 | 11 | 1 | 0 | 3 | `SECURITY/FINANCIAL_RISK | LAYER_VIOLATION` |
| 91 | [interfaces/dashboard/routes/trading_endpoints/risk.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/trading_endpoints/risk.py) | 342 | 1 | 1 | 0 | 7 | 1 | 0 | 2 | `SECURITY/FINANCIAL_RISK | LAYER_VIOLATION` |
| 92 | [interfaces/dashboard/routes/uploads.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/uploads.py) | 74 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | `SECURITY/FINANCIAL_RISK` |
| 93 | [interfaces/dashboard/routes/websocket.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/websocket.py) | 1067 | 1 | 1 | 2 | 5 | 2 | 0 | 30 | `SECURITY/FINANCIAL_RISK | LAYER_VIOLATION | SMELL/GOD_FILE` |
| 94 | [interfaces/dashboard/schemas.py](file:///D:/monika/src/monika/interfaces/dashboard/schemas.py) | 207 | 2 | 0 | 1 | 0 | 0 | 0 | 0 | `SECURITY/FINANCIAL_RISK` |
| 95 | [interfaces/dashboard/ws_ticket.py](file:///D:/monika/src/monika/interfaces/dashboard/ws_ticket.py) | 107 | 2 | 0 | 2 | 0 | 0 | 0 | 1 | `HEALTHY` |
| 96 | [interfaces/gateway/__init__.py](file:///D:/monika/src/monika/interfaces/gateway/__init__.py) | 13 | 0 | 0 | 2 | 0 | 0 | 0 | 0 | `DUPLICATE/SHIM` |
| 97 | [interfaces/gateway/acp_server.py](file:///D:/monika/src/monika/interfaces/gateway/acp_server.py) | 541 | 0 | 0 | 9 | 1 | 0 | 0 | 2 | `UNWIRED/ORPHAN | SECURITY/FINANCIAL_RISK | LAYER_VIOLATION` |
| 98 | [interfaces/gateway/api_server.py](file:///D:/monika/src/monika/interfaces/gateway/api_server.py) | 816 | 1 | 1 | 8 | 2 | 0 | 2 | 2 | `SECURITY/FINANCIAL_RISK | LAYER_VIOLATION | SMELL/GOD_FILE` |
| 99 | [interfaces/gateway/bot_loop_guard.py](file:///D:/monika/src/monika/interfaces/gateway/bot_loop_guard.py) | 115 | 1 | 0 | 1 | 0 | 0 | 0 | 0 | `UNWIRED/ORPHAN` |
| 100 | [interfaces/gateway/channel_router.py](file:///D:/monika/src/monika/interfaces/gateway/channel_router.py) | 100 | 0 | 1 | 2 | 1 | 0 | 0 | 1 | `UNWIRED/ORPHAN | LAYER_VIOLATION` |
| 101 | [interfaces/gateway/delivery_ledger.py](file:///D:/monika/src/monika/interfaces/gateway/delivery_ledger.py) | 377 | 0 | 0 | 2 | 0 | 0 | 0 | 1 | `UNWIRED/ORPHAN` |
| 102 | [interfaces/gateway/omnichannel_router.py](file:///D:/monika/src/monika/interfaces/gateway/omnichannel_router.py) | 146 | 0 | 0 | 2 | 0 | 0 | 0 | 0 | `UNWIRED/ORPHAN` |
| 103 | [interfaces/gateway/omnichannel_streamer.py](file:///D:/monika/src/monika/interfaces/gateway/omnichannel_streamer.py) | 235 | 1 | 0 | 1 | 0 | 0 | 0 | 3 | `HEALTHY` |
| 104 | [interfaces/gateway/pairing.py](file:///D:/monika/src/monika/interfaces/gateway/pairing.py) | 285 | 2 | 0 | 2 | 0 | 0 | 0 | 2 | `SECURITY/FINANCIAL_RISK` |
| 105 | [interfaces/gateway/platform_base.py](file:///D:/monika/src/monika/interfaces/gateway/platform_base.py) | 56 | 5 | 1 | 1 | 0 | 0 | 0 | 0 | `UNWIRED/ORPHAN` |
| 106 | [interfaces/gateway/platforms/__init__.py](file:///D:/monika/src/monika/interfaces/gateway/platforms/__init__.py) | 15 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | `UNWIRED/ORPHAN` |
| 107 | [interfaces/gateway/platforms/discord_adapter.py](file:///D:/monika/src/monika/interfaces/gateway/platforms/discord_adapter.py) | 167 | 0 | 1 | 2 | 0 | 0 | 1 | 2 | `UNWIRED/ORPHAN | SECURITY/FINANCIAL_RISK | LAYER_VIOLATION` |
| 108 | [interfaces/gateway/platforms/slack_adapter.py](file:///D:/monika/src/monika/interfaces/gateway/platforms/slack_adapter.py) | 174 | 0 | 1 | 2 | 0 | 0 | 1 | 2 | `UNWIRED/ORPHAN | SECURITY/FINANCIAL_RISK | LAYER_VIOLATION` |
| 109 | [interfaces/gateway/platforms/telegram_adapter.py](file:///D:/monika/src/monika/interfaces/gateway/platforms/telegram_adapter.py) | 185 | 0 | 1 | 3 | 0 | 0 | 1 | 3 | `UNWIRED/ORPHAN | LAYER_VIOLATION` |
| 110 | [interfaces/gateway/platforms/webhook_adapter.py](file:///D:/monika/src/monika/interfaces/gateway/platforms/webhook_adapter.py) | 68 | 0 | 1 | 2 | 0 | 0 | 0 | 0 | `UNWIRED/ORPHAN` |
| 111 | [interfaces/gateway/stream_consumer.py](file:///D:/monika/src/monika/interfaces/gateway/stream_consumer.py) | 126 | 0 | 0 | 2 | 0 | 0 | 0 | 1 | `UNWIRED/ORPHAN` |
| 112 | [interfaces/gateway/turn_lease.py](file:///D:/monika/src/monika/interfaces/gateway/turn_lease.py) | 140 | 1 | 0 | 2 | 0 | 0 | 0 | 0 | `UNWIRED/ORPHAN` |
| 113 | [interfaces/gateway/webhook_ingress.py](file:///D:/monika/src/monika/interfaces/gateway/webhook_ingress.py) | 512 | 1 | 0 | 5 | 0 | 0 | 0 | 4 | `SECURITY/FINANCIAL_RISK` |
| 114 | [interfaces/runtime_wiring.py](file:///D:/monika/src/monika/interfaces/runtime_wiring.py) | 58 | 1 | 0 | 0 | 0 | 0 | 0 | 1 | `HEALTHY` |
| 115 | [interfaces/telegram/__init__.py](file:///D:/monika/src/monika/interfaces/telegram/__init__.py) | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | `HEALTHY` |
| 116 | [interfaces/telegram/base.py](file:///D:/monika/src/monika/interfaces/telegram/base.py) | 118 | 8 | 0 | 0 | 0 | 0 | 0 | 0 | `SMELL` |
| 117 | [interfaces/telegram/bot.py](file:///D:/monika/src/monika/interfaces/telegram/bot.py) | 924 | 1 | 0 | 17 | 0 | 0 | 0 | 20 | `SMELL/GOD_FILE` |
| 118 | [interfaces/telegram/chat_agent.py](file:///D:/monika/src/monika/interfaces/telegram/chat_agent.py) | 308 | 5 | 0 | 19 | 0 | 0 | 1 | 2 | `DUPLICATE/SHIM | LAYER_VIOLATION` |
| 119 | [interfaces/telegram/chat_compaction.py](file:///D:/monika/src/monika/interfaces/telegram/chat_compaction.py) | 9 | 0 | 0 | 1 | 0 | 0 | 0 | 0 | `DUPLICATE/SHIM` |
| 120 | [interfaces/telegram/chat_tool_router.py](file:///D:/monika/src/monika/interfaces/telegram/chat_tool_router.py) | 9 | 0 | 0 | 14 | 0 | 0 | 0 | 0 | `DUPLICATE/SHIM` |
| 121 | [interfaces/telegram/command_router.py](file:///D:/monika/src/monika/interfaces/telegram/command_router.py) | 397 | 6 | 0 | 11 | 0 | 0 | 1 | 1 | `DUPLICATE/SHIM | LAYER_VIOLATION` |
| 122 | [interfaces/telegram/formatters/__init__.py](file:///D:/monika/src/monika/interfaces/telegram/formatters/__init__.py) | 34 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | `HEALTHY` |
| 123 | [interfaces/telegram/formatters/text_builders.py](file:///D:/monika/src/monika/interfaces/telegram/formatters/text_builders.py) | 1201 | 1 | 1 | 2 | 33 | 14 | 0 | 32 | `LAYER_VIOLATION | SMELL/GOD_FILE` |
| 124 | [interfaces/telegram/fuzzy_router.py](file:///D:/monika/src/monika/interfaces/telegram/fuzzy_router.py) | 157 | 2 | 0 | 1 | 0 | 0 | 0 | 0 | `HEALTHY` |
| 125 | [interfaces/telegram/handlers/__init__.py](file:///D:/monika/src/monika/interfaces/telegram/handlers/__init__.py) | 44 | 0 | 0 | 1 | 0 | 0 | 0 | 0 | `HEALTHY` |
| 126 | [interfaces/telegram/handlers/admin_commands.py](file:///D:/monika/src/monika/interfaces/telegram/handlers/admin_commands.py) | 975 | 1 | 1 | 4 | 12 | 4 | 1 | 11 | `SECURITY/FINANCIAL_RISK | LAYER_VIOLATION | SMELL/GOD_FILE` |
| 127 | [interfaces/telegram/handlers/callback_handler.py](file:///D:/monika/src/monika/interfaces/telegram/handlers/callback_handler.py) | 882 | 1 | 1 | 4 | 15 | 2 | 2 | 9 | `SECURITY/FINANCIAL_RISK | LAYER_VIOLATION | SMELL/GOD_FILE` |
| 128 | [interfaces/telegram/handlers/market_commands.py](file:///D:/monika/src/monika/interfaces/telegram/handlers/market_commands.py) | 943 | 1 | 1 | 2 | 15 | 7 | 1 | 7 | `SECURITY/FINANCIAL_RISK | LAYER_VIOLATION | SMELL/GOD_FILE` |
| 129 | [interfaces/telegram/handlers/media_handlers.py](file:///D:/monika/src/monika/interfaces/telegram/handlers/media_handlers.py) | 482 | 1 | 1 | 1 | 0 | 0 | 0 | 20 | `SECURITY/FINANCIAL_RISK | SMELL` |
| 130 | [interfaces/telegram/handlers/system_commands.py](file:///D:/monika/src/monika/interfaces/telegram/handlers/system_commands.py) | 673 | 1 | 1 | 1 | 13 | 4 | 0 | 10 | `LAYER_VIOLATION | SMELL` |
| 131 | [interfaces/telegram/handlers/trading_commands.py](file:///D:/monika/src/monika/interfaces/telegram/handlers/trading_commands.py) | 1159 | 1 | 1 | 1 | 16 | 5 | 2 | 13 | `SECURITY/FINANCIAL_RISK | LAYER_VIOLATION | SMELL/GOD_FILE` |
| 132 | [interfaces/telegram/message_formatter.py](file:///D:/monika/src/monika/interfaces/telegram/message_formatter.py) | 806 | 4 | 1 | 3 | 0 | 0 | 0 | 3 | `SMELL/GOD_FILE` |
| 133 | [interfaces/telegram/routers/__init__.py](file:///D:/monika/src/monika/interfaces/telegram/routers/__init__.py) | 17 | 0 | 0 | 1 | 0 | 0 | 0 | 0 | `UNWIRED/ORPHAN` |
| 134 | [interfaces/telegram/routers/admin_router.py](file:///D:/monika/src/monika/interfaces/telegram/routers/admin_router.py) | 65 | 0 | 1 | 0 | 0 | 0 | 0 | 0 | `UNWIRED/ORPHAN` |
| 135 | [interfaces/telegram/routers/market_router.py](file:///D:/monika/src/monika/interfaces/telegram/routers/market_router.py) | 75 | 0 | 1 | 0 | 0 | 0 | 0 | 0 | `UNWIRED/ORPHAN` |
| 136 | [interfaces/telegram/routers/quant_router.py](file:///D:/monika/src/monika/interfaces/telegram/routers/quant_router.py) | 94 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | `UNWIRED/ORPHAN` |
| 137 | [interfaces/telegram/routers/risk_router.py](file:///D:/monika/src/monika/interfaces/telegram/routers/risk_router.py) | 62 | 0 | 1 | 0 | 0 | 0 | 0 | 0 | `UNWIRED/ORPHAN` |
| 138 | [interfaces/telegram/routers/trading_router.py](file:///D:/monika/src/monika/interfaces/telegram/routers/trading_router.py) | 56 | 0 | 1 | 0 | 0 | 0 | 0 | 0 | `UNWIRED/ORPHAN` |
| 139 | [interfaces/telegram/sanitizer.py](file:///D:/monika/src/monika/interfaces/telegram/sanitizer.py) | 27 | 9 | 1 | 2 | 0 | 0 | 0 | 0 | `HEALTHY` |
| 140 | [interfaces/telegram/topic_manager.py](file:///D:/monika/src/monika/interfaces/telegram/topic_manager.py) | 123 | 2 | 0 | 1 | 2 | 2 | 0 | 0 | `LAYER_VIOLATION` |
| 141 | [interfaces/telegram/voice_handler.py](file:///D:/monika/src/monika/interfaces/telegram/voice_handler.py) | 479 | 2 | 0 | 3 | 3 | 0 | 0 | 14 | `SECURITY/FINANCIAL_RISK | LAYER_VIOLATION` |
| 142 | [interfaces/telegram/voice_safety_gate.py](file:///D:/monika/src/monika/interfaces/telegram/voice_safety_gate.py) | 166 | 1 | 0 | 4 | 0 | 0 | 0 | 0 | `SECURITY/FINANCIAL_RISK` |

### 2.2 Inventaris 100% Frontend `frontend/src/` (104 File, 47.786 LOC)

| # | File | LOC | Importers | `any` | Klasifikasi |
| ---: | :--- | ---: | ---: | ---: | :--- |
| 1 | [src/App.css](file:///D:/monika/frontend/src/App.css) | 118 | 1 | 0 | `HEALTHY` |
| 2 | [src/App.tsx](file:///D:/monika/frontend/src/App.tsx) | 827 | 1 | 1 | `SMELL/GOD_FILE` |
| 3 | [src/assets/hero.png](file:///D:/monika/frontend/src/assets/hero.png) | 322 | 0 | 0 | `UNWIRED/ORPHAN` |
| 4 | [src/assets/react.svg](file:///D:/monika/frontend/src/assets/react.svg) | 1 | 0 | 0 | `UNWIRED/ORPHAN` |
| 5 | [src/assets/vite.svg](file:///D:/monika/frontend/src/assets/vite.svg) | 1 | 0 | 0 | `UNWIRED/ORPHAN` |
| 6 | [src/components/charts/CandlestickChart.tsx](file:///D:/monika/frontend/src/components/charts/CandlestickChart.tsx) | 1259 | 2 | 10 | `DUPLICATE/DRIFT | SMELL/GOD_FILE` |
| 7 | [src/components/charts/DecisionDistribution.tsx](file:///D:/monika/frontend/src/components/charts/DecisionDistribution.tsx) | 115 | 1 | 1 | `HEALTHY` |
| 8 | [src/components/charts/EquityChart.tsx](file:///D:/monika/frontend/src/components/charts/EquityChart.tsx) | 120 | 2 | 1 | `HEALTHY` |
| 9 | [src/components/charts/FactorHeatmap.tsx](file:///D:/monika/frontend/src/components/charts/FactorHeatmap.tsx) | 399 | 1 | 0 | `HEALTHY` |
| 10 | [src/components/charts/IndicatorStudioPopover.tsx](file:///D:/monika/frontend/src/components/charts/IndicatorStudioPopover.tsx) | 668 | 1 | 0 | `HEALTHY` |
| 11 | [src/components/charts/VixSparkline.tsx](file:///D:/monika/frontend/src/components/charts/VixSparkline.tsx) | 133 | 1 | 1 | `HEALTHY` |
| 12 | [src/components/charts/WinRateGauge.tsx](file:///D:/monika/frontend/src/components/charts/WinRateGauge.tsx) | 27 | 1 | 0 | `HEALTHY` |
| 13 | [src/components/charts/candlestick/ChartControlsToolbar.tsx](file:///D:/monika/frontend/src/components/charts/candlestick/ChartControlsToolbar.tsx) | 381 | 1 | 0 | `HEALTHY` |
| 14 | [src/components/charts/candlestick/ChartHud.tsx](file:///D:/monika/frontend/src/components/charts/candlestick/ChartHud.tsx) | 97 | 1 | 1 | `HEALTHY` |
| 15 | [src/components/charts/candlestick/ChartStatusBar.tsx](file:///D:/monika/frontend/src/components/charts/candlestick/ChartStatusBar.tsx) | 76 | 1 | 1 | `HEALTHY` |
| 16 | [src/components/charts/candlestick/chartUtils.ts](file:///D:/monika/frontend/src/components/charts/candlestick/chartUtils.ts) | 92 | 3 | 0 | `HEALTHY` |
| 17 | [src/components/charts/indicator_studio/tabs/ExecutionTab.tsx](file:///D:/monika/frontend/src/components/charts/indicator_studio/tabs/ExecutionTab.tsx) | 139 | 1 | 0 | `HEALTHY` |
| 18 | [src/components/charts/indicator_studio/tabs/OscillatorsTab.tsx](file:///D:/monika/frontend/src/components/charts/indicator_studio/tabs/OscillatorsTab.tsx) | 382 | 1 | 1 | `HEALTHY` |
| 19 | [src/components/charts/indicator_studio/tabs/OverlaysTab.tsx](file:///D:/monika/frontend/src/components/charts/indicator_studio/tabs/OverlaysTab.tsx) | 695 | 1 | 1 | `HEALTHY` |
| 20 | [src/components/charts/indicator_studio/tabs/SmcTab.tsx](file:///D:/monika/frontend/src/components/charts/indicator_studio/tabs/SmcTab.tsx) | 219 | 1 | 0 | `HEALTHY` |
| 21 | [src/components/layout/BreadcrumbBar.tsx](file:///D:/monika/frontend/src/components/layout/BreadcrumbBar.tsx) | 168 | 1 | 0 | `HEALTHY` |
| 22 | [src/components/layout/GlobalStatusBar.tsx](file:///D:/monika/frontend/src/components/layout/GlobalStatusBar.tsx) | 189 | 1 | 0 | `SMELL` |
| 23 | [src/components/layout/Header.tsx](file:///D:/monika/frontend/src/components/layout/Header.tsx) | 479 | 1 | 3 | `SECURITY/FINANCIAL_RISK` |
| 24 | [src/components/layout/MobileNavDrawer.tsx](file:///D:/monika/frontend/src/components/layout/MobileNavDrawer.tsx) | 135 | 1 | 0 | `HEALTHY` |
| 25 | [src/components/layout/Sidebar.tsx](file:///D:/monika/frontend/src/components/layout/Sidebar.tsx) | 11 | 0 | 0 | `UNWIRED/ORPHAN` |
| 26 | [src/components/layout/navigation.ts](file:///D:/monika/frontend/src/components/layout/navigation.ts) | 129 | 4 | 0 | `HEALTHY` |
| 27 | [src/components/panels/ActivityFeed.tsx](file:///D:/monika/frontend/src/components/panels/ActivityFeed.tsx) | 232 | 1 | 2 | `HEALTHY` |
| 28 | [src/components/panels/AgentChatPanel.tsx](file:///D:/monika/frontend/src/components/panels/AgentChatPanel.tsx) | 651 | 2 | 0 | `SECURITY/FINANCIAL_RISK` |
| 29 | [src/components/panels/AnalysisGrid.tsx](file:///D:/monika/frontend/src/components/panels/AnalysisGrid.tsx) | 315 | 1 | 3 | `HEALTHY` |
| 30 | [src/components/panels/BacktestPanel.tsx](file:///D:/monika/frontend/src/components/panels/BacktestPanel.tsx) | 694 | 1 | 3 | `SECURITY/FINANCIAL_RISK` |
| 31 | [src/components/panels/BenchmarkPanel.tsx](file:///D:/monika/frontend/src/components/panels/BenchmarkPanel.tsx) | 1051 | 1 | 1 | `SMELL/GOD_FILE` |
| 32 | [src/components/panels/CockpitBar.tsx](file:///D:/monika/frontend/src/components/panels/CockpitBar.tsx) | 779 | 1 | 0 | `SECURITY/FINANCIAL_RISK` |
| 33 | [src/components/panels/ConfigEditorPanel.tsx](file:///D:/monika/frontend/src/components/panels/ConfigEditorPanel.tsx) | 601 | 1 | 5 | `SECURITY/FINANCIAL_RISK | SMELL` |
| 34 | [src/components/panels/DebateOutcomesPanel.tsx](file:///D:/monika/frontend/src/components/panels/DebateOutcomesPanel.tsx) | 556 | 1 | 0 | `SMELL` |
| 35 | [src/components/panels/DecisionDossierModal.tsx](file:///D:/monika/frontend/src/components/panels/DecisionDossierModal.tsx) | 764 | 4 | 0 | `HEALTHY` |
| 36 | [src/components/panels/EdgeMetricsPanel.tsx](file:///D:/monika/frontend/src/components/panels/EdgeMetricsPanel.tsx) | 182 | 1 | 0 | `HEALTHY` |
| 37 | [src/components/panels/GraphVisualizerPanel.tsx](file:///D:/monika/frontend/src/components/panels/GraphVisualizerPanel.tsx) | 1008 | 1 | 2 | `SMELL/GOD_FILE` |
| 38 | [src/components/panels/MarketDataPanel.tsx](file:///D:/monika/frontend/src/components/panels/MarketDataPanel.tsx) | 1234 | 1 | 4 | `SECURITY/FINANCIAL_RISK | SMELL/GOD_FILE` |
| 39 | [src/components/panels/MemoryBrowserPanel.tsx](file:///D:/monika/frontend/src/components/panels/MemoryBrowserPanel.tsx) | 741 | 1 | 2 | `HEALTHY` |
| 40 | [src/components/panels/ObservabilityPanel.tsx](file:///D:/monika/frontend/src/components/panels/ObservabilityPanel.tsx) | 1238 | 1 | 5 | `SMELL/GOD_FILE` |
| 41 | [src/components/panels/PerformancePanel.tsx](file:///D:/monika/frontend/src/components/panels/PerformancePanel.tsx) | 553 | 1 | 0 | `SMELL` |
| 42 | [src/components/panels/PluginManagerPanel.tsx](file:///D:/monika/frontend/src/components/panels/PluginManagerPanel.tsx) | 938 | 1 | 2 | `SECURITY/FINANCIAL_RISK | SMELL/GOD_FILE` |
| 43 | [src/components/panels/PositionsTable.tsx](file:///D:/monika/frontend/src/components/panels/PositionsTable.tsx) | 1111 | 1 | 6 | `SECURITY/FINANCIAL_RISK | SMELL/GOD_FILE` |
| 44 | [src/components/panels/RiskPanel.tsx](file:///D:/monika/frontend/src/components/panels/RiskPanel.tsx) | 741 | 1 | 2 | `SECURITY/FINANCIAL_RISK` |
| 45 | [src/components/panels/SessionBrowserPanel.tsx](file:///D:/monika/frontend/src/components/panels/SessionBrowserPanel.tsx) | 512 | 1 | 0 | `HEALTHY` |
| 46 | [src/components/panels/SignalsTriggersPanel.tsx](file:///D:/monika/frontend/src/components/panels/SignalsTriggersPanel.tsx) | 1312 | 1 | 8 | `SECURITY/FINANCIAL_RISK | SMELL/GOD_FILE` |
| 47 | [src/components/panels/SkillManagerPanel.tsx](file:///D:/monika/frontend/src/components/panels/SkillManagerPanel.tsx) | 605 | 1 | 5 | `SMELL` |
| 48 | [src/components/panels/SystemPanel.tsx](file:///D:/monika/frontend/src/components/panels/SystemPanel.tsx) | 481 | 1 | 0 | `SECURITY/FINANCIAL_RISK` |
| 49 | [src/components/panels/TerminalPanel.tsx](file:///D:/monika/frontend/src/components/panels/TerminalPanel.tsx) | 215 | 1 | 0 | `SECURITY/FINANCIAL_RISK` |
| 50 | [src/components/panels/TokenAuditPanel.tsx](file:///D:/monika/frontend/src/components/panels/TokenAuditPanel.tsx) | 636 | 1 | 0 | `SECURITY/FINANCIAL_RISK` |
| 51 | [src/components/panels/config/ConfigDiffModal.tsx](file:///D:/monika/frontend/src/components/panels/config/ConfigDiffModal.tsx) | 268 | 1 | 0 | `HEALTHY` |
| 52 | [src/components/panels/config/ConfigSection.tsx](file:///D:/monika/frontend/src/components/panels/config/ConfigSection.tsx) | 830 | 1 | 0 | `SECURITY/FINANCIAL_RISK | SMELL/GOD_FILE` |
| 53 | [src/components/panels/graph/GraphControls.tsx](file:///D:/monika/frontend/src/components/panels/graph/GraphControls.tsx) | 169 | 1 | 0 | `HEALTHY` |
| 54 | [src/components/panels/graph/GraphEdge.tsx](file:///D:/monika/frontend/src/components/panels/graph/GraphEdge.tsx) | 154 | 1 | 0 | `HEALTHY` |
| 55 | [src/components/panels/graph/GraphInspector.tsx](file:///D:/monika/frontend/src/components/panels/graph/GraphInspector.tsx) | 358 | 1 | 2 | `HEALTHY` |
| 56 | [src/components/panels/graph/GraphNode.tsx](file:///D:/monika/frontend/src/components/panels/graph/GraphNode.tsx) | 236 | 1 | 0 | `HEALTHY` |
| 57 | [src/components/panels/graph/graphUtils.ts](file:///D:/monika/frontend/src/components/panels/graph/graphUtils.ts) | 235 | 3 | 0 | `HEALTHY` |
| 58 | [src/components/panels/tokens/TokenCharts.tsx](file:///D:/monika/frontend/src/components/panels/tokens/TokenCharts.tsx) | 216 | 1 | 0 | `HEALTHY` |
| 59 | [src/components/panels/tokens/TokenRoleTable.tsx](file:///D:/monika/frontend/src/components/panels/tokens/TokenRoleTable.tsx) | 236 | 1 | 0 | `HEALTHY` |
| 60 | [src/components/ui/AnalogDial.tsx](file:///D:/monika/frontend/src/components/ui/AnalogDial.tsx) | 186 | 1 | 0 | `SMELL` |
| 61 | [src/components/ui/ApprovalModal.tsx](file:///D:/monika/frontend/src/components/ui/ApprovalModal.tsx) | 359 | 1 | 0 | `HEALTHY` |
| 62 | [src/components/ui/AuthModal.tsx](file:///D:/monika/frontend/src/components/ui/AuthModal.tsx) | 250 | 1 | 0 | `SECURITY/FINANCIAL_RISK` |
| 63 | [src/components/ui/Badge.tsx](file:///D:/monika/frontend/src/components/ui/Badge.tsx) | 80 | 24 | 0 | `HEALTHY` |
| 64 | [src/components/ui/BootSequence.tsx](file:///D:/monika/frontend/src/components/ui/BootSequence.tsx) | 120 | 1 | 0 | `HEALTHY` |
| 65 | [src/components/ui/Card.tsx](file:///D:/monika/frontend/src/components/ui/Card.tsx) | 175 | 17 | 0 | `HEALTHY` |
| 66 | [src/components/ui/CommandPalette.tsx](file:///D:/monika/frontend/src/components/ui/CommandPalette.tsx) | 333 | 1 | 0 | `SECURITY/FINANCIAL_RISK` |
| 67 | [src/components/ui/ConfirmModal.tsx](file:///D:/monika/frontend/src/components/ui/ConfirmModal.tsx) | 167 | 10 | 0 | `HEALTHY` |
| 68 | [src/components/ui/EditorialViews.tsx](file:///D:/monika/frontend/src/components/ui/EditorialViews.tsx) | 629 | 3 | 0 | `HEALTHY` |
| 69 | [src/components/ui/EmptyState.tsx](file:///D:/monika/frontend/src/components/ui/EmptyState.tsx) | 124 | 3 | 0 | `HEALTHY` |
| 70 | [src/components/ui/ErrorBoundary.tsx](file:///D:/monika/frontend/src/components/ui/ErrorBoundary.tsx) | 158 | 2 | 0 | `HEALTHY` |
| 71 | [src/components/ui/Icons.tsx](file:///D:/monika/frontend/src/components/ui/Icons.tsx) | 235 | 5 | 0 | `HEALTHY` |
| 72 | [src/components/ui/KeyboardShortcutsPanel.tsx](file:///D:/monika/frontend/src/components/ui/KeyboardShortcutsPanel.tsx) | 129 | 1 | 0 | `HEALTHY` |
| 73 | [src/components/ui/LedgerTable.tsx](file:///D:/monika/frontend/src/components/ui/LedgerTable.tsx) | 108 | 0 | 1 | `UNWIRED/ORPHAN` |
| 74 | [src/components/ui/ManualOrderDrawer.tsx](file:///D:/monika/frontend/src/components/ui/ManualOrderDrawer.tsx) | 626 | 2 | 18 | `SECURITY/FINANCIAL_RISK | SMELL` |
| 75 | [src/components/ui/MarkdownRenderer.tsx](file:///D:/monika/frontend/src/components/ui/MarkdownRenderer.tsx) | 402 | 1 | 1 | `HEALTHY` |
| 76 | [src/components/ui/MetricCard.tsx](file:///D:/monika/frontend/src/components/ui/MetricCard.tsx) | 102 | 0 | 0 | `UNWIRED/ORPHAN` |
| 77 | [src/components/ui/MonikaInfiniteIcon.tsx](file:///D:/monika/frontend/src/components/ui/MonikaInfiniteIcon.tsx) | 55 | 2 | 0 | `HEALTHY` |
| 78 | [src/components/ui/SegmentedProgressBar.tsx](file:///D:/monika/frontend/src/components/ui/SegmentedProgressBar.tsx) | 81 | 1 | 0 | `HEALTHY` |
| 79 | [src/components/ui/Skeleton.tsx](file:///D:/monika/frontend/src/components/ui/Skeleton.tsx) | 69 | 14 | 0 | `HEALTHY` |
| 80 | [src/components/ui/StatusIndicator.tsx](file:///D:/monika/frontend/src/components/ui/StatusIndicator.tsx) | 65 | 2 | 0 | `HEALTHY` |
| 81 | [src/components/ui/ThemeToggle.tsx](file:///D:/monika/frontend/src/components/ui/ThemeToggle.tsx) | 55 | 1 | 0 | `HEALTHY` |
| 82 | [src/components/ui/TickerTape.tsx](file:///D:/monika/frontend/src/components/ui/TickerTape.tsx) | 113 | 0 | 0 | `UNWIRED/ORPHAN` |
| 83 | [src/components/ui/TypewriterButton.tsx](file:///D:/monika/frontend/src/components/ui/TypewriterButton.tsx) | 67 | 12 | 0 | `HEALTHY` |
| 84 | [src/components/ui/VuMeter.tsx](file:///D:/monika/frontend/src/components/ui/VuMeter.tsx) | 143 | 1 | 0 | `SMELL` |
| 85 | [src/components/ui/WeekendGapBanner.tsx](file:///D:/monika/frontend/src/components/ui/WeekendGapBanner.tsx) | 257 | 1 | 1 | `SMELL` |
| 86 | [src/components/ui/WindowFrame.tsx](file:///D:/monika/frontend/src/components/ui/WindowFrame.tsx) | 213 | 5 | 0 | `SMELL` |
| 87 | [src/data/workspace_presets.json](file:///D:/monika/frontend/src/data/workspace_presets.json) | 172 | 1 | 0 | `HEALTHY` |
| 88 | [src/hooks/useAgentChatWs.ts](file:///D:/monika/frontend/src/hooks/useAgentChatWs.ts) | 408 | 1 | 0 | `SECURITY/FINANCIAL_RISK` |
| 89 | [src/hooks/usePolling.ts](file:///D:/monika/frontend/src/hooks/usePolling.ts) | 82 | 1 | 0 | `HEALTHY` |
| 90 | [src/hooks/useWebSocket.ts](file:///D:/monika/frontend/src/hooks/useWebSocket.ts) | 205 | 1 | 1 | `HEALTHY` |
| 91 | [src/index.css](file:///D:/monika/frontend/src/index.css) | 976 | 1 | 0 | `SMELL/GOD_FILE` |
| 92 | [src/lib/api.ts](file:///D:/monika/frontend/src/lib/api.ts) | 564 | 29 | 13 | `SECURITY/FINANCIAL_RISK | SMELL` |
| 93 | [src/lib/chartIndicatorsClientMath.ts](file:///D:/monika/frontend/src/lib/chartIndicatorsClientMath.ts) | 1249 | 4 | 0 | `DUPLICATE/DRIFT | SMELL/GOD_FILE` |
| 94 | [src/lib/editorialFormatters.ts](file:///D:/monika/frontend/src/lib/editorialFormatters.ts) | 385 | 6 | 2 | `HEALTHY` |
| 95 | [src/lib/formatters.ts](file:///D:/monika/frontend/src/lib/formatters.ts) | 387 | 24 | 0 | `HEALTHY` |
| 96 | [src/lib/soundEffects.ts](file:///D:/monika/frontend/src/lib/soundEffects.ts) | 195 | 15 | 0 | `HEALTHY` |
| 97 | [src/main.tsx](file:///D:/monika/frontend/src/main.tsx) | 20 | 0 | 0 | `HEALTHY` |
| 98 | [src/store/dashboardStore.ts](file:///D:/monika/frontend/src/store/dashboardStore.ts) | 531 | 25 | 0 | `SMELL` |
| 99 | [src/theme/generated-tokens.css](file:///D:/monika/frontend/src/theme/generated-tokens.css) | 87 | 1 | 0 | `HEALTHY` |
| 100 | [src/theme/generated-tokens.ts](file:///D:/monika/frontend/src/theme/generated-tokens.ts) | 181 | 1 | 0 | `HEALTHY` |
| 101 | [src/theme/tokens.ts](file:///D:/monika/frontend/src/theme/tokens.ts) | 281 | 2 | 0 | `HEALTHY` |
| 102 | [src/types/api.ts](file:///D:/monika/frontend/src/types/api.ts) | 1394 | 37 | 7 | `DUPLICATE/DRIFT | SMELL/GOD_FILE` |
| 103 | [src/types/openapi.json](file:///D:/monika/frontend/src/types/openapi.json) | 7520 | 0 | 0 | `SMELL/GOD_FILE` |
| 104 | [src/types/openapi.ts](file:///D:/monika/frontend/src/types/openapi.ts) | 814 | 0 | 0 | `UNWIRED/ORPHAN | SMELL/GOD_FILE` |

### 2.3 Inventaris 100% Frontend Config & Public Assets (13 File)

| # | File | Klasifikasi |
| ---: | :--- | :--- |
| 1 | [.gitignore](file:///D:/monika/frontend/.gitignore) | `HEALTHY` |
| 2 | [.oxlintrc.json](file:///D:/monika/frontend/.oxlintrc.json) | `HEALTHY` |
| 3 | [index.html](file:///D:/monika/frontend/index.html) | `HEALTHY` |
| 4 | [package-lock.json](file:///D:/monika/frontend/package-lock.json) | `HEALTHY` |
| 5 | [package.json](file:///D:/monika/frontend/package.json) | `HEALTHY` |
| 6 | [public/favicon.svg](file:///D:/monika/frontend/public/favicon.svg) | `HEALTHY` |
| 7 | [public/icons.svg](file:///D:/monika/frontend/public/icons.svg) | `HEALTHY` |
| 8 | [public/mobius-master.svg](file:///D:/monika/frontend/public/mobius-master.svg) | `HEALTHY` |
| 9 | [README.md](file:///D:/monika/frontend/README.md) | `HEALTHY` |
| 10 | [tsconfig.app.json](file:///D:/monika/frontend/tsconfig.app.json) | `SMELL/TS_STRICT_OFF` |
| 11 | [tsconfig.json](file:///D:/monika/frontend/tsconfig.json) | `HEALTHY` |
| 12 | [tsconfig.node.json](file:///D:/monika/frontend/tsconfig.node.json) | `HEALTHY` |
| 13 | [vite.config.ts](file:///D:/monika/frontend/vite.config.ts) | `HEALTHY` |

---

## 3. Evaluasi Mendalam 12 Dimensi Audit (A1 s/d A12)

### A1 — Kemurnian Layer & Kepatuhan Clean Architecture (*Layer Boundary Integrity*) — **STATUS: GAGAL KRITIS**
- **Kontrak `docs/architecture/OVERVIEW.md:57-59`**: *"Interfaces Layer: Thin adapters translating protocol/UI events and CLI commands into application use-case calls. Zero financial calculation, zero SQL, zero direct broker communication."*
- **Fakta Forensik AST**:
  - **264 import langsung `interfaces -> infrastructure`** tersebar di **42 file**: `229` ke `infrastructure.database` (`AsyncSessionLocal`, `get_session`, `models.*`, `repositories.*`, `init_db`, `repair_ledger`, `session_db_wal`, `cost_tracker`), `9` ke `infrastructure.providers`, `9` ke `infrastructure.llm`, `4` ke `infrastructure.auth`, `3` ke `infrastructure.ml` (`TimesFMEngine`), `3` ke `infrastructure.mcp`, `3` ke `infrastructure.brokers` (`mt5_compat.get_mt5_module`, `mt5_client`), `2` ke `infrastructure.notifications`, `2` ke `infrastructure.sandboxes` (`pty_bridge`).
  - **82 import langsung `sqlalchemy`** di **27 file** (`select`, `desc`, `func`, `or_`, `text`) + **2 import `sqlite3`** langsung di `interfaces/gateway/{delivery_ledger,webhook_ingress}.py`.
  - **14 pelanggaran import silang antar-interface** yang membentuk siklus melingkar (`dashboard/api.py:306 -> gateway/api_server.py:29,709 -> dashboard/{rbac,ws_ticket}`; `gateway/platforms/* -> telegram/sanitizer.py`; `telegram/{chat_agent,command_router,market_commands} -> gateway/{omnichannel_streamer,pairing}`; `telegram/handlers/{admin,callback,trading}_commands -> dashboard/routes/{config,common}`). `.importlinter` Contract 5 hanya melarang `cli -> telegram`, membiarkan 3 permukaan lainnya saling menjerat.
  - **Mengapa `application/services/` dilewati (*bypassed*)?** Investigasi mendalam terhadap 10 layanan di `src/monika/application/services/` mengungkap **dua akar masalah struktural**:
    1. Layanan yang sudah ada (`TradingService`, `PortfolioService`, `MarketIntelService`, `MarketStructureService`) tetap mewajibkan pemanggilnya membuka dan mengirim `session: AsyncSession` secara manual (`AsyncSessionLocal()` / `get_session()`), sehingga setiap route/handler tetap dipaksa mengimpor `infrastructure.database.db`.
    2. Sebagian besar kebutuhan baca/tulis dashboard, Telegram, dan CLI (~85% use case: observabilitas, memory, benchmark, config hot-reload, risk override, session history, chart workspace, activity/dossier, backtest listing) belum memiliki facade di `application/services/`, sementara bahkan method yang *sudah ada* (`TradingService.preview_manual_order` lengkap dengan HMAC `preview_token`!) justru dilewati oleh `orders.py:85-173`.
  - **Penyelundupan `sys.modules` & `importlib`**: `9` manipulasi `sys.modules` (`cli/main.py:154,159,315,508`, `cli/tui.py:61,64`, `telegram/chat_agent.py:282,288,300,308`, `dashboard/routes/config.py:37`) dan `3` `importlib.import_module` (`cli/main.py:306`, `cli/subcommands/__init__.py:48,262`).

### A2 — Arsitektur Tambal Sulam (*Patchwork*), Duplikasi & Subsistem Paralel — **STATUS: GAGAL KRITIS**
- **Dekomposisi Palsu Telegram (`interfaces/telegram/routers/` vs `handlers/` vs `bot.py`)**: Seluruh 5 router (`admin_router.py`, `market_router.py`, `quant_router.py`, `risk_router.py`, `trading_router.py`) tidak pernah dihubungkan ke `bot.py` (`0` pemanggil produksi). `bot.py` masih memakai warisan 7 mixin monolitik dan mendaftarkan 85+ `CommandHandler` secara manual (`bot.py:229-317`). Lebih buruk lagi, `routers/trading_router.py:51-54` (`reconcile`) dan `routers/risk_router.py:39-41` (`resume`) hanyalah **stub palsu** yang mengembalikan `{"status": "success"}` tanpa menyentuh `RiskGate` atau broker!
- **Kembaran Chat Agent di Telegram**: `telegram/chat_compaction.py` (9 LOC) dan `telegram/chat_tool_router.py` (9 LOC) adalah facade shim mati (`0` pemanggil produksi, hanya test lama). `telegram/chat_agent.py` (308 LOC) mensubkelas `application.agent.chat_agent.ChatAgent` dengan metaclass `_TelegramChatAgentMeta` + proxy `sys.modules` semata-mata agar `unittest.mock.patch` lama tetap menyentuh 8 submodul internal `application.agent.chat.*`.
- **Dua Endpoint `/ws/terminal`**: `dashboard/routes/websocket.py:941` menjalankan PTY host asli, sementara `gateway/api_server.py:701` mendefinisikan endpoint `/ws/terminal` kembaran di `app` terpisah yang hanya membalas teks fiktif hardcoded (`"Fortress active, all engines operational"` / `"Executed: {clean_data}"`).
- **Duplikasi Kalkulasi Indikator Browser vs Backend (`chartIndicatorsClientMath.ts`, 1.249 LOC)**: Backend `/api/v1/market/chart-workspace/{symbol}` menghitung seluruh 17+ indikator memakai Rust/Polars (`evaluate_workspace_indicators`) dengan 220 bar warm-up, tetapi `CandlestickChart.tsx` **membuang total** `wsRes.indicator_series`, `wsRes.pivot_points`, dan `wsRes.indicator_summary`, lalu menghitung ulang semuanya di browser hanya pada 250 bar tampak! Akibatnya `EMA_200`/RSI/ADX/Supertrend/Keltner (`1.5` vs `2.0`) di grafik web **menyimpang dari angka yang dilihat AI Agent di backend**.
- **Duplikasi Lain**: `subcommands/__init__.py` menduplikasi seluruh 8 definisi subparser yang sudah ada di `subcommands/*.py`; `DEFAULT_API_URL` terduplikasi di 4 file CLI; fungsi secret-masking terduplikasi di `cli/plugins.py`, `cli/commands/config_ctrl.py`, dan `dashboard/routes/config.py`; `gateway/turn_lease.py`, `stream_consumer.py`, `omnichannel_router.py` menduplikasi `SymbolTurnLeaseManager` dan `OmnichannelStreamer`; `frontend/src/types/api.ts` (1.394 LOC tulisan tangan) berjalan paralel dengan `types/openapi.ts` (814 LOC orphan).

### A3 — Kebenaran *Wiring*, *Dependency Injection* & Integrasi *End-to-End* — **STATUS: GAGAL KRITIS**
- **Split-Brain Instantiation di Interfaces**:
  - `dashboard/routes/websocket.py:562` membuat `ChatAgent(...)` sendiri; `gateway/api_server.py:207` membuat singleton `ChatAgent(user_id="api_client")` global lintas semua penelepon HTTP; `telegram/handlers/admin_commands.py:253` mengimpor `CoreChatAgent` langsung (membypass `TelegramChatAgent`).
  - `dashboard/routes/trading_endpoints/risk.py:237` membuat `DynamicCorrelationMatrix()` lokal; `market_data.py:591` membuat `TimesFMEngine()` baru pada setiap request chart; `mcp_server.py:39` membuat singleton `MonikaMcpDispatcher` sendiri di luar `ServiceContainer`; `dashboard/routes/common.py:23` memakai dict global `_dependencies` terpisah dari `ServiceContainer`.
- **Ketidakcocokan Kontrak Pemanggil (*Broken Wiring*)**:
  - `positions.py:451` memanggil `exec_svc.modify_position_sl_tp(new_sl=..., new_tp=..., comment=...)` padahal signature-nya `(sl=..., tp=..., requested_by=...)` (`positions.py:244`) -> `TypeError` tertelan!
  - `positions.py:387-391` membaca `p.floating_pnl` / `p.profit` pada ORM `Position` (atribut nyata adalah `p.pnl`) -> `close-batch` `profit_only`/`loss_only` selalu 0!
  - `gateway/api_server.py:571-582` membandingkan lowercase `"invalid_signature"` melawan `WebhookIngressStatus.INVALID_SIGNATURE.value == "INVALID_SIGNATURE"` -> selalu HTTP 202!
  - `gateway/webhook_ingress.py:189` `register_handler` memiliki `0` caller di `src/` -> seluruh webhook TradingView/ingress selalu berakhir `UNHANDLED_EVENT`!
  - `cli/commands/auth_ctrl.py:552` memeriksa `health.get("healthy")` alih-alih `health.get("running")` (`:187`).
  - `tui_app/dashboard.py:379-388` mengisi `#cmd_input` dari Command Palette, sehingga pilihan tab (`overview`/`risk`/`plugins`) justru terkirim sebagai LLM `STEER` directive ke database!
  - `dashboardStore.ts:356` menuliskan field `current_price`, sedangkan REST `positions.py:89` mengembalikan `price_current`!

### A4 — Deteksi *Orphan Modules*, *Dead Code* & Artefak Nyasar — **STATUS: GAGAL TINGGI**
- **0 artefak non-Python nyasar** di dalam `src/monika/interfaces/` (bersih).
- **22 True Orphan Python Modules** (`0` live production callers dari entrypoint manapun): `13` di `interfaces/gateway/` (`acp_server.py`, `bot_loop_guard.py`, `channel_router.py`, `delivery_ledger.py`, `omnichannel_router.py`, `platform_base.py`, `stream_consumer.py`, `turn_lease.py`, `platforms/{__init__,discord_adapter,slack_adapter,telegram_adapter,webhook_adapter}.py`), `6` di `interfaces/telegram/routers/*`, `1` `dashboard/log_streamer.py`, `2` di `interfaces/cli/` (`width_budget.py`, `harness_audit.py`).
- **8 Orphan Frontend Files**: `frontend/src/types/openapi.ts` (814 LOC!), `layout/Sidebar.tsx`, `ui/LedgerTable.tsx`, `ui/MetricCard.tsx`, `ui/TickerTape.tsx`, `assets/{hero.png,react.svg,vite.svg}`.
- **Dead Code & Test-Specific Production Code**:
  - `cli/chat/session.py:570-571`: `is_mock = type(handle_fn).__name__ in ("AsyncMock", "MagicMock", "Mock")` — pelanggaran langsung §2 `AGENTS.md` (*special-casing test inputs in prod code*).
  - `rbac.py:111-117`: `MONIKA_ALLOW_LOCALHOST_VIEWER` mati total untuk HTTP karena `api.py:243-251` tidak memanggil `resolve_role()` saat key kosong.
  - `daemon_ctrl.py:693-701` (`_cmd_tui`), `tui_app/mixins/actions.py:462-483` (`help` branch), `tui_app/dashboard.py:232` (iklan tombol `[b]` tanpa binding), `cli/chat/completer.py:24-26` (slash command tak tertangani), `acp_server.py:468` (`_handle_permission_response`), `WindowFrame.tsx:46` (`isCollapsed` tanpa setter).

### A5 — *Anti-Patterns*, *God Objects*, *Mixin Soup* & *Code Smells* — **STATUS: GAGAL TINGGI**
- **25 God Files (`>= 800 LOC`)**: `12` file Python (`text_builders.py` 1.201, `trading_commands.py` 1.159, `setup_wizard.py` 1.144, `websocket.py` 1.067, `admin_commands.py` 975, `market_commands.py` 943, `bot.py` 924, `callback_handler.py` 882, `intelligence.py` 847, `market_data.py` 817, `api_server.py` 816, `message_formatter.py` 806) dan `13` file kode/tipe Frontend (`types/api.ts` 1.394, `SignalsTriggersPanel.tsx` 1.312, `CandlestickChart.tsx` 1.259, `chartIndicatorsClientMath.ts` 1.249, `ObservabilityPanel.tsx` 1.238, `MarketDataPanel.tsx` 1.234, `PositionsTable.tsx` 1.111, `BenchmarkPanel.tsx` 1.051, `GraphVisualizerPanel.tsx` 1.008, `index.css` 976, `PluginManagerPanel.tsx` 938, `ConfigSection.tsx` 830, `App.tsx` 827).
- **Mixin Soup Parah**: `TelegramBot` mewarisi **7 mixin** (`bot.py:102-110`) yang terikat rapuh lewat stub `TYPE_CHECKING` (`base.py`); `TradingDashboard` TUI mewarisi **5 mixin** (`base.py:20-77`, 37 atribut + 19 method implisit + atribut dinamis tak terdeklarasi).
- **Mutable Global State**: `11` mutable module globals terdeteksi AST (`routes/common.py:_dependencies/_active_websockets/_client_queues`, `mcp_server.py:_active_mcp_sessions`, `system.py:_background_tasks`, `actions.py:_background_tasks`, `cli/theme.py:_CONSOLE_CACHE/_ERR_CONSOLE_CACHE`, dll.) plus `TradingDashboard.CSS` dimutasi di level kelas (`dashboard.py:136`).
- **TypeScript Weak Typing**: `frontend/tsconfig.app.json` tidak mengaktifkan `"strict": true` / `strictNullChecks`; `117` kemunculan `any` / `as any` di `frontend/src/`; `ObservabilityPanel.tsx:80` memakai `Math.random()` sebagai key; `useAgentChatWs.ts` memakai `String(Date.now())` yang bertabrakan saat 2 frame tiba dalam 1 ms.

### A6 — Inkonsistensi, Kontradiksi & *Drift* (Kode vs `PRD.md` vs `ADR-005` vs `ui_ux_overhaul_v6.md`) — **STATUS: GAGAL KRITIS**
- **Kontradiksi ADR-005**: ADR-005 berstatus `Accepted` mengklaim seluruh 95+ endpoint memakai `response_model` di `schemas.py` dan zero-drift via `openapi.ts`. Faktanya **143/148 (96,6%) endpoint tidak mengikat `response_model`**, `schemas.py` berbeda field dengan output aktual (`OrderLogItem`, `PositionItem`, `WsTicketResponse`, `HealthStatusResponse`), dan `openapi.ts` memiliki **0 importer**.
- **Kontradiksi `ui_ux_overhaul_v6.md`**:
  - Batch 6 (`< 400ms` startup `monika --help`): Rusak karena `cli/main.py` mengimpor `context.py` (eager `db`) dan memanggil `close_db` di `finally:`.
  - Batch 5 (TUI): `q`/`f1` masih mendahului `f9`/`f8` di `BINDINGS`; urutan tab visual tidak cocok dengan tombol `1-9`; `#risk_table`/`#perf_table` masih `clear()` penuh; `LiveTickerBanner` kehilangan equity tiap tick WebSocket.
  - Batch 4 (Web): `RiskPanel.tsx:169` masih mengubah `EMERGENCY HALT` menjadi `RESUME TRADING` saat paused (melanggar Goldfish Resolution #1!); `ConfigSection.tsx:679,704,736` masih memakai CSS variable gelap `--color-text-white`; `useAgentChatWs.ts:189,205` masih menyisakan string bahasa Indonesia.
- **Kontradiksi `PRD.md` FR-5.3, FR-6.3, FR-7**: Paper trading graduation (50 trades / 55% WR) bisa dibypass di 5 permukaan; `discord_adapter`/`slack_adapter` membypass `HttpClientFactory`/SSRF proxy; `Header.tsx:279` melabeli database `PGSQL` bahkan pada SQLite WAL default; `orders.py:210` & `ConfigSection.tsx:693` hanya membaca `trading.paper_trading.enabled`, sedangkan `setup_wizard.py:944` menulis top-level `paper_trading.enabled` (split-brain config key!).

### A7 — Integritas *Mechanical Fortress*, Presisi Finansial & *Fail-Closed* — **STATUS: GAGAL KRITIS**
- **Emergency Kill-Switch Tidak Terjamin**: Localhost 403 lockout (`api.py:249` + `actions.py:203`), DB Step 2 tanpa `asyncio.timeout` sebelum likuidasi broker (`actions.py:237`), silent `catch {}` di `Header.tsx:82` & `CommandPalette.tsx:48`, TUI `F9`+`Enter` cancel (`tui_app/mixins/actions.py:126`), CLI `_cmd_resume --clear-kill-switch` lupa hapus disk flag (`daemon_ctrl.py:222`), Telegram `/emergency` tanpa disk/DB latch (`trading_commands.py:612`).
- **Risiko & Order Sizing Melanggar Presisi & Fail-Closed**:
  - `orders.py:114-158`: Preview manual order pakai float `0.0001` & `10.0 * volume` (meleset 1.000x di XAUUSD), default `0.1` lot diam-diam, tidak memanggil `RiskGate.evaluate_proposal`.
  - `orders.py:182,218-282`: Submit manual order default `0.1` lot, `confluence_score=15.0` hardcoded, tanpa pembulatan `volume_step`/`tick_size`, `is_paper=False` membypass mode paper.
  - `positions.py:137,150,449-468`: Partial close memakai `math.floor(raw_vol*100)/100` (bisa `0.0`), `modify_position` membypass SL-widening guard karena bug kwargs, `close-batch` pakai atribut mati `floating_pnl`/`profit`.
  - `risk.py:121,182-185,260-289`: Float exposure heuristic (`active_pos_count * max_risk_pct`), `0.0` margin palsu saat broker offline, `custom_overrides` & field risk tanpa validasi range/Pydantic.
  - `telegram/handlers/trading_commands.py:186-271,669-705,863-958`: `/override` tanpa batas (`-10`, `NaN`, `999999`), `/trailing` tanpa `_is_admin` & tanpa bounds, `/close` mengubah gagal parse `%` menjadi full close 100%, voice callback `confirm:` (`callback_handler.py:670-768`) mengizinkan `sl=None` & skip structural validation.
  - `market_data.py:722`: Mencampur `pnl_pct` (persen) ke field `pnl` USD pada paper positions.
  - `BacktestPanel.tsx:509,515`: Mengalikan `%` dengan `100` (inflasi 100x).

### A8 — Konkurensi `asyncio`, Siklus Hidup Task & Kebocoran Memori 24/7 — **STATUS: GAGAL TINGGI**
- **PTY Subprocess & Task Leak (`websocket.py:1059-1063`)**: `asyncio.gather(_receiver(), _flusher())` menggantung permanen saat klien WebSocket putus karena `_receiver()` keluar tanpa membatalkan `_flusher()`, membuat `close_session()` tidak pernah berjalan dan meninggalkan proses shell OS hidup selamanya!
- **Blocking Synchronous I/O di `async def`**: Terverifikasi di **25+ lokasi** across `cli/chat/session.py:474,488,615,649`, `cli/commands/config_ctrl.py:395`, `cli/subcommands/upgrade.py:239` (`subprocess.run` npm!), `cli/tui_app/mixins/{actions,data_sync,navigation,plugins_benchmark}.py`, `dashboard/routes/{config,common,intelligence,memory,observability,plugins,system,websocket,benchmark}.py`, `telegram/handlers/market_commands.py:278` (sync MT5 `copy_rates_from_pos`!), `media_handlers.py:347` (`PdfReader`), `text_builders.py:687`, `bot.py:650,675`.
- **Untracked `asyncio.create_task` & Swallowed `CancelledError`**: `13` panggilan `create_task` tanpa strong reference / exception handling (`tui_app/dashboard.py:325,331`, `tui_app/mixins/navigation.py:56,142,151,162,198`, `tui_app/mixins/actions.py:296,336`, `telegram/handlers/market_commands.py:798,800`, `cli/tui_chat.py:382`, `cli/chat/session.py:171`); `CancelledError` tertelan di `telegram/bot.py:503,525,913` dan `dashboard/log_streamer.py:119`; `gateway/api_server.py:509-516` menunggu `driver_task` tanpa cancel saat SSE disconnect.
- **Unbounded Memory & Frontend Leaks**:
  - Backend: `_active_mcp_sessions` (`mcp_server.py:25`), `_active_websockets`/`_client_queues` (`common.py:24-25`), `TelegramBot._last_send_per_chat`/`_active_nonces`/`_fallback_events` (`bot.py:163,790`), `tui_app._seen_activity_ids` (`websocket.py:105`), `BotLoopGuard._history` (`bot_loop_guard.py:50`), `TurnLeaseManager._leases/_events`, `TokenCoalescingBuffer._accumulated_thinking`, serta file backup `.bak` tanpa rotasi (`config.py:357`).
  - Frontend: `CandlestickChart.tsx:1111` membongkar-pasang `createChart()` setiap tick WS; `BenchmarkPanel.tsx:94,216` membocorkan `setInterval` tanpa cleanup unmount; `GlobalStatusBar.tsx:76` + `App.tsx:814` membuka 2 koneksi `/ws/agent-chat` ganda; `WeekendGapBanner.tsx:20` menjalankan timer 1 detik setiap hari kerja; `ManualOrderDrawer.tsx:153` meninggalkan `setTimeout` tanpa cleanup.

### A9 — Keamanan (*Security*), *Sandboxing*, Otentikasi & Kebersihan Rahasia — **STATUS: GAGAL KRITIS**
- **Auth Bypass & Privilege Escalation**:
  - `api.py:201-213`: Static extension suffix bypass (`.js`, `.css`, `.png`, `.svg`, dll.) melewati auth + IP allowlist.
  - `websocket.py:77,401,948`: `is_localhost` mengabaikan `X-Forwarded-For` (reverse proxy spoofing!).
  - `websocket.py:496-640`: `/ws/agent-chat` menerima `?session_id=` arbitrary tanpa ownership check; `reset_session` & `interrupt` tanpa role check -> `Role.VIEWER` bisa menghapus percakapan Admin/Telegram siapa saja!
  - `uploads.py:38` (`POST /api/v1/uploads`), `memory.py:183` (`POST /api/v1/memory/search`), `gateway/api_server.py:422` (`POST /v1/chat/completions`) tanpa `@require_role`; `market_data.py:362,383` (`PUT/DELETE /api/v1/market/chart-config`) hanya `Role.VIEWER`.
  - `gateway/api_server.py:571-582` + `webhook_ingress.py:287`: Webhook HMAC gagal dibalas HTTP 202; dedup replay dapat dibypass dengan mengganti header `X-Request-Id` yang tidak ditandatangani.
  - `telegram/voice_safety_gate.py:55-81`: Perintah suara `"kill"`, `"close all"`, `"pause"`, `"override"` lolos ke LLM `ChatAgent`. `media_handlers.py:64,361`: shared forum topic `is_admin` race + 12k char PDF prompt injection tanpa isolasi delimiter.
- **Host PTY Shell & Arbitrary Execution**:
  - `/ws/terminal` (`websocket.py:941`) membuka OS host shell langsung (`powershell.exe`/`bash`) tanpa `TerminalGuard` atau feature-flag default-off, menerima `?token=` di URL (`:968`), dan memiliki bug leak subprocess (`:1059`).
  - `cli/commands/config_ctrl.py:412`: `$EDITOR` dieksekusi tanpa allowlist; `cli/chat/commands.py:540` / `analysis_ctrl.py:67` / `benchmark_ctrl.py:181` / `runcard.py:44` menulis file ke path sembarang tanpa boundary check; `intelligence.py:660` (`deprecate_crystallized_skill`) meneruskan `name` tanpa proteksi path traversal Windows (`\`).
  - `gateway/platforms/{discord,slack}_adapter.py:87`: SSRF ke `metadata["webhook_url"]` tanpa `SSRFEnforcingProxy`.
- **Kebocoran & Penyimpanan Rahasia Tidak Aman**:
  - `config.py:118-166`: `GET /api/v1/config/settings` (`Role.VIEWER`) gagal menyensor kunci jamak (`api_keys`, `secrets`, `tokens`, `passwords`)!
  - `api.py:255`, `websocket.py:103,427,968`, `gateway/api_server.py:433,731`, `TerminalPanel.tsx:69`: API Key masih diterima/dikirim lewat URL query `?token=`.
  - `AuthModal.tsx:17,218` + `api.ts:34`: Default menyimpan Admin API Key permanen di `localStorage`.
  - `pairing.py:191-207`: Mencetak OTP cleartext ke log `WARNING` + reset brute-force tak terbatas.
  - `cli/commands/config_ctrl.py:300`: `config get --raw` mencetak secret mentah ke stdout; `setup_wizard.py:573` & `upgrade.py:165` hardcode `POSTGRES_PASSWORD=postgres`; `12+` route membocorkan raw `str(e)` ke HTTP/WS JSON.

### A10 — Skema Database, Paritas SQLite WAL vs PostgreSQL 16 & Konsistensi Transaksional — **STATUS: GAGAL SEDANG**
- `dashboard/api.py:356`: Salah menghitung `base_dir` (3x `dirname` dari `src/monika/interfaces/dashboard/api.py` = `src/monika/`), menulis `sqlite+aiosqlite:///.../src/monika/data/monika.db` di dalam source tree!
- `setup_wizard.py:537` vs `573` & `upgrade.py:165`: Inkonsistensi nama DB Docker PostgreSQL (`trading_agent` vs `monika_trading`).
- `orders.py:281-315` & `actions.py:423-496`: Membuka 2 `AsyncSessionLocal()` terpisah untuk cek dan eksekusi (TOCTOU race tanpa `UnitOfWork` / advisory lock).
- `websocket.py:883-892`: Query **N+1** di `GET /api/v1/sessions` (1 query agregasi + N query terpisah per session untuk preview pesan terakhir).
- `gateway/delivery_ledger.py:72,151`: Koneksi sinkron `sqlite3.connect` + `PRAGMA` per panggilan dengan race `SELECT`-then-`INSERT`.
- `cli/commands/daemon_ctrl.py:586` & `cli/chat/session.py:63`: Path relatif `data/` alih-alih `core.paths.get_data_dir()`.

### A11 — Ergonomi Pengguna (*User-Friendliness*), Observabilitas & Paritas Kontrak API/UI — **STATUS: GAGAL KRITIS**
- **Kebohongan Visual untuk Pemilik Awam**:
  - Backtest win rate/DD dikali 100x (`BacktestPanel.tsx:509,515`).
  - Sinyal MT5 selalu 100% executed (`SignalsTriggersPanel.tsx:317`).
  - Status `ACTIVE` / `VERIFIED` / `NOMINAL` hijau saat backend offline (`RiskPanel.tsx:481-497`).
  - 8-currency bias matrix, `4.0%` Fed rate, `'PAUSE / HOLD'` FOMC, dan COT bullish fiktif saat data kosong (`MarketDataPanel.tsx:621-651,969,1040,1221`).
  - `BUDGET NORMAL` & `100.0% / 200,000 tok` saat tracker `null`, serta status `'OK'` ber-badge merah `'loss'` (`TokenAuditPanel.tsx:52,400,614`).
  - `cycle-live-847` fiktif (`ObservabilityPanel.tsx:358`); `VALID / PREDICTIVE` saat `undefined` (`SystemPanel.tsx:443`); `LOCKED (50 TRADES REMAINING)` saat offline (`PerformancePanel.tsx:51`).
  - `AgentChatPanel.tsx:46,48,440` default `XAUUSD 0.01` dan timer `'EXPIRES 90S'` statis tak pernah kedaluwarsa.
  - `Header.tsx:42-47` vs `CockpitBar.tsx:35` memakai logika `PAPER` vs `LIVE` berbeda -> risiko kontradiksi mode!
  - `dashboardStore.ts:356` mengupdate posisi `SELL` dengan `bid` alih-alih `ask` dan salah nama field (`current_price` vs `price_current`).
  - `TUI`: `data_sync.py:239,683` hardcode `daily_pnl_pct=0.0` (`PASS`), `constants.py:40` isi tabel risiko palsu, `websocket.py:54` menjatuhkan semua event WS saat modal terbuka, `websocket.py:79` menghapus Equity dari banner tiap tick.
  - `CLI`: `parser.py` menimpa flag root `--no-daemon`/`--json`/`--config` di subparser; `main.py:441`, `subcommands/daemon.py:51`, `config_ctrl.py:460` mengembalikan exit code `0` saat gagal; Rich markup injection pada teks tidak di-escape.

### A12 — Kejujuran & Kualitas *Test Suite* Terkait — **STATUS: GAGAL SEDANG**
- Dipindai **135 file test (1.121 fungsi test)** terkait `interfaces/`:
  - **15 fungsi test Zero-Assert** (tanpa `assert`, `pytest.raises`, maupun assertion bermakna — mis. `tests/logging_observability/test_dashboard_observability.py:377,383`, `tests/telegram_bot/test_telegram_enhancements.py:34`, `tests/analysis/test_llm_memory_cache_enhancements.py:23,47,81`, `tests/benchmark/test_benchmark_engine_and_integration.py:296`).
  - **20 fungsi test Mock-Only** (hanya memeriksa `mock.assert_called*` tanpa verifikasi state/output nyata — mis. `tests/telegram_bot/test_bot.py:32,152,232`, `tests/test_cli.py:635,784,832`, `tests/test_cycle0a_security_safety_regressions.py:89,179`, `tests/test_phase19_remediation.py:66,86`).
  - **Kebutaan Kontrak Frontend-Backend (`tests/test_api_frontend_contract.py`)**: Test ini lulus hijau meski **96,6% endpoint tidak memiliki `response_model`**, `openapi.ts` tidak diimpor di mana pun, `BacktestPanel` mengalikan 100x, `SignalsTriggersPanel` memalsukan `executed_count`, dan `CandlestickChart` membuang seluruh output `indicator_series` backend!
  - **Test Mempertahankan Kode Mati**: 22 file orphan Python (`telegram/routers/*`, `gateway/*`, `log_streamer.py`, `width_budget.py`, `chat_compaction.py`, `chat_tool_router.py`) dibiarkan hidup hanya karena diimpor oleh test lama (termasuk 14 test untuk shim 9-baris `telegram/chat_tool_router.py` dan 9 test untuk orphan `gateway/acp_server.py`).

---

## 4. Daftar Temuan Lengkap (*Exhaustive Findings Ledger*)

Seluruh **78 temuan terverifikasi** (`18 CRITICAL`, `28 HIGH`, `22 MEDIUM`, `10 LOW`) diurutkan berdasarkan tingkat keparahan dan dampaknya terhadap keselamatan modal, keamanan, dan integritas arsitektur.

### 4.1 Temuan `CRITICAL` (18 Temuan — Wajib Perbaikan P0 Sebelum Operasional Live)

#### `[F9-CRIT-01]` Emergency Kill-Switch Terkunci HTTP 403 di Localhost Default & Error Ditelan Diam-Diam
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A7, A9 & A11`
- **Lokasi Eksak**: [api.py](file:///D:/monika/src/monika/interfaces/dashboard/api.py#L243-L251), [rbac.py](file:///D:/monika/src/monika/interfaces/dashboard/rbac.py#L83-L119), [actions.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/trading_endpoints/actions.py#L201-L249), [Header.tsx](file:///D:/monika/frontend/src/components/layout/Header.tsx#L75-L101), [tui_app/mixins/actions.py](file:///D:/monika/src/monika/interfaces/cli/tui_app/mixins/actions.py#L126-L168)
- **Bukti Kode & Akar Masalah**:
  - Ketika `DASHBOARD_API_KEY` dan `DASHBOARD_API_KEYS` belum diset (mode lokal default), `verify_api_key` (`api.py:249`) menetapkan `request.state.role = Role.VIEWER` (sekaligus membypass flag opt-in `MONIKA_ALLOW_LOCALHOST_VIEWER` di `rbac.py:115`).
  - Endpoint `POST /api/v1/kill` & `POST /api/v1/actions/emergency-kill` (`actions.py:203`) mensyaratkan `@require_role(Role.ADMIN)` -> mengembalikan **HTTP 403 Forbidden** kepada pemilik di mesin lokalnya sendiri!
  - Di Web UI, `Header.tsx:82` (`confirmEmergencyKill`) dan `CommandPalette.tsx:48` menangkap error dengan `catch {}` kosong; di TUI, `_execute_kill` (`tui_app/mixins/actions.py:159`) hanya membaca `DASHBOARD_API_KEY` tunggal dan dialog `F9` memfokuskan tombol `#btn_cancel` sehingga refleks `F9`+`Enter` membatalkan Kill-Switch! Selain itu Step 2 DB di `actions.py:237` tidak memiliki `asyncio.timeout`, berisiko memblokir Step 3 likuidasi broker saat DB macet.
- **Dampak (Awam & Finansial)**: Saat pasar crash dan pemilik panik menekan tombol merah `EMERGENCY HALT` di Web atau `F9` di TUI, sistem **gagal menghentikan trading dan tidak memberi tahu pemilik bahwa perintah ditolak**, melanggar aturan keselamatan mutlak §1 `AGENTS.md`.
- **Blueprint Perbaikan Konkret**:
  1. Generate per-boot ephemeral localhost admin nonce/token (`data/runtime_admin_token`, `chmod 600`) yang dibaca otomatis oleh CLI/TUI lokal ketika `DASHBOARD_API_KEY` belum diset, atau perbaiki alur autentikasi Web agar `verify_api_key` memanggil `resolve_role()` secara konsisten (fail-closed tanpa key untuk remote, eksplisit terautentikasi untuk mutasi).
  2. Bungkus Step 2 DB di `action_emergency_kill` dengan `asyncio.timeout(3.0)` agar likuidasi broker tidak pernah tertahan lock DB.
  3. Di `Header.tsx`, `CommandPalette.tsx`, dan `RiskPanel.tsx`, tampilkan banner alert merah tak-terabaikan bila Kill-Switch gagal (401/403/503/504/network), dan jangan pernah sembunyikan `#emergency-halt-btn` saat paused. Di TUI, hapus fokus default Cancel yang menipu saat F9.

#### `[F9-CRIT-02]` Auth & IP Allowlist Bypass Total via Akhiran Ekstensi Statis di `verify_api_key`
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A9`
- **Lokasi Eksak**: [api.py](file:///D:/monika/src/monika/interfaces/dashboard/api.py#L201-L214)
- **Bukti Kode & Akar Masalah**:
  `is_static_asset` mengecek `path.endswith((".js", ".css", ".png", ".jpg", ".svg", ".ico", ".woff", ".woff2"))` **tanpa memeriksa bahwa path bukan `/api/` atau `/ws/`** dan langsung `return await call_next(request)` sebelum verifikasi `DASHBOARD_ALLOWED_IPS` dan `DASHBOARD_API_KEY`.
- **Dampak**: Klien remote tak terautentikasi dari IP yang diblokir dapat memanggil endpoint GET tanpa `@require_role` yang menerima parameter path (mis. `/api/v1/traces/foo.js`, `/api/v1/market/candles/XAUUSD.png`, `/api/v1/analysis/decision-dossier/1.css`) dan melewati firewall IP + auth middleware sepenuhnya.
- **Blueprint Perbaikan Konkret**: Tambah syarat `not path.startswith(("/api/", "/ws/", "/v1/", "/webhooks/"))` pada `is_static_asset`, dan pasang `@require_role(Role.VIEWER)` sebagai default pada seluruh router API.

#### `[F9-CRIT-03]` Webhook Ditolak (HMAC Palsu / Replay / Expired) Selalu Membalas HTTP 202 Accepted
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A3 & A9`
- **Lokasi Eksak**: [api_server.py](file:///D:/monika/src/monika/interfaces/gateway/api_server.py#L571-L582), [webhook_ingress.py](file:///D:/monika/src/monika/interfaces/gateway/webhook_ingress.py#L38-L45)
- **Bukti Kode & Akar Masalah**:
  `WebhookIngressStatus` mendefinisikan nilai HURUF BESAR (`INVALID_SIGNATURE = "INVALID_SIGNATURE"`, `REPLAY_DETECTED = "REPLAY_DETECTED"`), tetapi `_webhook_http_status` membandingkannya dengan string huruf kecil (`"invalid_signature"`, `"expired_timestamp"`, `"replay_detected"`, `"invalid_payload"`, `"handler_error"`). Semua cabang `if` selalu `False` dan jatuh ke `return 202`!
- **Dampak**: Layanan pengirim webhook dan monitoring keamanan mengira permintaan dengan signature palsu atau replay attack berhasil diterima (HTTP 202), dan gagal memicu alert/circuit-breaker.
- **Blueprint Perbaikan Konkret**: Bandingkan langsung terhadap anggota enum `WebhookIngressStatus` (`if status in (WebhookIngressStatus.INVALID_SIGNATURE, ...):`) dan tambahkan unit test HTTP status code untuk setiap enum value.

#### `[F9-CRIT-04]` Bypass Total Protokol Kelulusan Paper 50 Trade (`FR-5.3`) di 5 Pintu Masuk
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A6 & A7`
- **Lokasi Eksak**: [config.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/config.py#L306-L379), [api.py](file:///D:/monika/src/monika/interfaces/dashboard/api.py#L418-L433), [setup_wizard.py](file:///D:/monika/src/monika/interfaces/cli/setup_wizard.py#L922-L948), [cli/chat/commands.py](file:///D:/monika/src/monika/interfaces/cli/chat/commands.py#L678-L693), [orders.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/trading_endpoints/orders.py#L209-L228), [ConfigSection.tsx](file:///D:/monika/frontend/src/components/panels/config/ConfigSection.tsx#L693-L827)
- **Bukti Kode & Akar Masalah**:
  - `PUT /api/v1/config/settings`, Raw YAML editor (`ConfigSection.tsx:785`), `POST /api/v1/setup/submit`, `SetupWizard` (bahkan bisa mengisi `min_paper_trades_before_live=0` & `min_paper_win_rate_pct=0`), dan CLI `/mode live confirm` semuanya mengubah `paper_trading.enabled = False` tanpa validasi server-side atas kontrak FR-5.3 (`>= 50` paper trades tervalidasi, WR `>= 55%`).
  - `orders.py:218` membiarkan `payload.is_paper=False` mengeksekusi order uang asli meskipun `paper_trading.enabled=True`, serta hanya mengecek `trading.paper_trading` (mengabaikan top-level `paper_trading`).
- **Dampak**: Pemilik awam bisa tidak sengaja memindah Monika ke modal nyata sebelum strategi terbukti aman, atau mengirim order uang asli saat dashboard masih berlabel `PAPER`.
- **Blueprint Perbaikan Konkret**: Sentralisasi transisi `paper -> live` di satu layanan `ConfigManagementService.set_trading_mode(...)` yang memverifikasi `PaperGraduationGate` dari DB (kecuali disertai explicit audited `--force-live-override` / dual-token confirmation dengan catatan risiko), blokir `is_paper=False` pada `submit_manual_order` ketika sistem dalam mode paper, dan satukan kunci kanonik tunggal `paper_trading.enabled`.

#### `[F9-CRIT-05]` Preview Order Manual Meleset 1.000x di Emas (`XAUUSD`) & Membypass `RiskGate`
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A2, A7 & A11`
- **Lokasi Eksak**: [orders.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/trading_endpoints/orders.py#L85-L173), [ManualOrderDrawer.tsx](file:///D:/monika/frontend/src/components/ui/ManualOrderDrawer.tsx#L79-L80)
- **Bukti Kode & Akar Masalah**:
  `preview_manual_order` di `orders.py` mengabaikan `TradingService.preview_manual_order` (yang memiliki perhitungan broker contract-size + HMAC `preview_token`), lalu memakai formula mentah `pip_factor = 0.01 if "JPY" in sym else 0.0001` dan `pip_value_approx = 10.0 * volume`. Pada `XAUUSD` (tick $0.01, contract 100 oz), SL $20 dihitung sebagai `200.000 pips * $1 = $200.000` (kesalahan 1.000x!). Selain itu `:135-151` hanya memeriksa `risk_gate.is_trading_paused()`, bukan `evaluate_proposal()`. Di frontend, `ManualOrderDrawer.tsx:79` menelan error preview (meninggalkan preview lama di layar) dan `:609` tidak menonaktifkan tombol Submit saat `passed_risk_gate === false`.
- **Dampak**: Pemilik diberi estimasi risiko dolar yang salah 1.000x dan lampu hijau `"Order within risk thresholds"` palsu sebelum menekan tombol order.
- **Blueprint Perbaikan Konkret**: Delegasikan `POST /api/v1/orders/preview` 100% ke `TradingService.preview_manual_order`, kembalikan `preview_token` HMAC, wajibkan `preview_token` pada `POST /api/v1/orders/submit`, dan di `ManualOrderDrawer.tsx` reset `preview=null` saat error serta nonaktifkan Submit jika `risk_gate_allowed !== true`.

#### `[F9-CRIT-06]` Modifikasi SL/TP Membypass Guard Pelebaran SL Karena Salah Kwargs + `close-batch` Selalu Menutup 0 Posisi
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A3 & A7`
- **Lokasi Eksak**: [positions.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/trading_endpoints/positions.py#L244-L246), [positions.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/trading_endpoints/positions.py#L385-L392), [positions.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/trading_endpoints/positions.py#L449-L468)
- **Bukti Kode & Akar Masalah**:
  1. `modify_position` (`:451`) memanggil `exec_svc.modify_position_sl_tp(ticket=ticket, new_sl=payload.sl, new_tp=payload.tp, comment=...)` (berbeda dengan `:244` yang memakai `sl=..., tp=..., requested_by=...`). Panggilan gagal dengan `TypeError`, ditelan oleh `except Exception`, lalu jatuh ke `TradingService.modify_position` tanpa guard `ExecutionService` (atau jika sukses, memodifikasi broker 2 kali!).
  2. `action_close_batch` (`:385-392`) memfilter `profit_only`/`loss_only` lewat `getattr(p, "floating_pnl", 0.0)` dan `getattr(p, "profit", 0.0)`, padahal model ORM `Position` hanya memiliki kolom `.pnl`! Akibatnya daftar `tickets` selalu kosong dan endpoint mengembalikan `"Successfully processed batch close: 0 closed"`.
- **Dampak**: Operasi proteksi posisi (tutup semua posisi rugi / ubah SL) diam-diam gagal atau membypass aturan larangan memperlebar Stop Loss.
- **Blueprint Perbaikan Konkret**: Samakan kontrak pemanggilan `ExecutionService` melalui `TradingService` tunggal; gunakan `p.pnl` (atau mark-to-market live dari broker via `PortfolioService`) pada `close-batch`, dan fail-closed dengan HTTP 400 jika 0 posisi cocok.

#### `[F9-CRIT-07]` Telegram `/override` Tanpa Validasi Batas & `/trailing` Tanpa Cek Admin
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A7 & A9`
- **Lokasi Eksak**: [trading_commands.py](file:///D:/monika/src/monika/interfaces/telegram/handlers/trading_commands.py#L186-L271), [trading_commands.py](file:///D:/monika/src/monika/interfaces/telegram/handlers/trading_commands.py#L863-L958)
- **Bukti Kode & Akar Masalah**:
  - `_cmd_override` menerima angka float/int mentah (`-10`, `0`, `999999`, `NaN`, `inf`) untuk `max_risk`, `max_daily_dd`, `max_positions`, menyimpannya ke `SystemConfig`, dan langsung melakukan hot-reload `RiskGate` tanpa validasi `TradingAgentConfig`.
  - `_cmd_trailing` hanya memeriksa `_is_authorized` (tidak memeriksa `_is_admin`) dan menerima `float(arg_action)` tanpa validasi `math.isfinite` maupun batas aman, sehingga pengguna non-admin dapat mematikan trailing stop atau menyuntikkan `NaN` ke posisi live!
- **Dampak**: Salah ketik satu angka atau pengguna non-admin di Telegram dapat merusak batas risiko `RiskGate` dan menyebabkan risiko kebangkrutan (*risk of ruin*) instan.
- **Blueprint Perbaikan Konkret**: Wajibkan `_is_admin` pada mutasi `/trailing` dan validasi seluruh parameter melalui satu Pydantic schema `RiskOverrideBounds` (`math.isfinite`, range ketat konsisten dengan `TradingAgentConfig`) di `RiskControlService`.

#### `[F9-CRIT-08]` CLI `monika resume --clear-kill-switch` Tidak Menghapus `kill_switch.flag` & Tidak Men-disarm ESTOP
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A7 & A11`
- **Lokasi Eksak**: [daemon_ctrl.py](file:///D:/monika/src/monika/interfaces/cli/commands/daemon_ctrl.py#L222-L261)
- **Bukti Kode & Akar Masalah**:
  `_cmd_resume` mengecek keberadaan `kill_switch.flag` dan `is_estop_active()` di baris 222, lalu bila `--clear-kill-switch` diberikan, hanya memanggil `TradingService.resume_trading(session)` (DB saja) dan melakukan POST HTTP ke localhost yang errornya ditelan `except Exception: pass` (`:256`). File disk `kill_switch.flag` tidak pernah di-unlink dan `disarm_estop()` tidak pernah dipanggil secara lokal, tetapi CLI mencetak `"all pause, kill-switch, and suspension flags cleared"`.
- **Dampak**: Pemilik menyangka sistem sudah aktif kembali setelah recovery, padahal daemon tetap terkunci mati oleh `kill_switch.flag` di disk.
- **Blueprint Perbaikan Konkret**: Hapus `kill_switch.flag` dan panggil `disarm_estop()` di dalam `TradingService.resume_trading(..., clear_kill_switch=True)` dan laporkan secara jujur bila daemon HTTP API tidak terjangkau / mengembalikan 4xx.

#### `[F9-CRIT-09]` WebSocket `/ws/agent-chat` Rentan IDOR & Penghapusan Riwayat Lintas Pengguna oleh `Role.VIEWER`
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A9`
- **Lokasi Eksak**: [websocket.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/websocket.py#L496-L498), [websocket.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/websocket.py#L615-L640)
- **Bukti Kode & Akar Masalah**:
  `session_id` diambil langsung dari query parameter klien `?session_id=<sembarang>` tanpa pemeriksaan kepemilikan. Selanjutnya frame `reset_session`/`clear_session`/`clear` (`:628`) dan `interrupt` (`:615`) **tidak memiliki pemeriksaan `ROLE_HIERARCHY`**. Akibatnya siapapun dengan `Role.VIEWER` (termasuk localhost tanpa login) dapat menghapus seluruh histori sesi Telegram atau Dashboard Admin dengan memanggil `await agent.reset(session_id=target)`.
- **Dampak**: Pengguna read-only dapat membajak, membaca replay event, menginterupsi, dan menghapus permanen memori percakapan Admin/Telegram dari database.
- **Blueprint Perbaikan Konkret**: Wajibkan `Role.OPERATOR` untuk `reset_session`/`interrupt`, ikat namespace `session_id` dengan prefix peran/identitas tiket (`dash:{ticket.user_id}:...`), dan tolak akses lintas-owner kecuali `Role.ADMIN`.

#### `[F9-CRIT-10]` `POST /api/v1/uploads` & `POST /v1/chat/completions` Tanpa `@require_role` (Disk DoS & Eksekusi LLM oleh `VIEWER`)
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A9`
- **Lokasi Eksak**: [uploads.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/uploads.py#L37-L41), [gateway/api_server.py](file:///D:/monika/src/monika/interfaces/gateway/api_server.py#L422-L440), [memory.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/memory.py#L183)
- **Bukti Kode & Akar Masalah**:
  `upload_image` tidak memiliki `@require_role`, sehingga `Role.VIEWER` dapat mengunggah file hingga 10 MiB berulang kali (DoS disk). `chat_completions` (`/v1/chat/completions`) hanya memanggil `resolve_role()` tanpa memblokir `Role.VIEWER`, sehingga pengguna read-only (atau localhost viewer) dapat menjalankan penuh agent LLM + tools dan menguras kuota/budget API! Terlebih lagi `GatewayAgentRuntime` (`api_server.py:207`) berbagi satu objek `ChatAgent(user_id="api_client")` antar semua penelepon HTTP.
- **Dampak**: Kuras biaya token LLM, kebocoran konteks percakapan antar-pengguna, dan kepenuhan disk server 24/7.
- **Blueprint Perbaikan Konkret**: Tambahkan `@require_role(Role.OPERATOR)` pada `/api/v1/uploads` (plus rate limit & validasi `session_id`), `/v1/chat/completions`, serta `@require_role(Role.VIEWER)` pada `/api/v1/memory/search`; pisahkan instance/state sesi `ChatAgent` per authenticated caller.

#### `[F9-CRIT-11]` Inflasi 100x Statistik Win Rate & Max Drawdown pada `BacktestPanel.tsx`
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A7 & A11`
- **Lokasi Eksak**: [BacktestPanel.tsx](file:///D:/monika/frontend/src/components/panels/BacktestPanel.tsx#L117-L119), [BacktestPanel.tsx](file:///D:/monika/frontend/src/components/panels/BacktestPanel.tsx#L509-L516)
- **Bukti Kode & Akar Masalah**:
  Backend `report_generator.py:64,176` sudah menyimpan `win_rate` dan `max_drawdown_pct` dalam skala `0..100` (persen). Namun `BacktestPanel.tsx:509,515` mengalikannya lagi dengan `100` (`(r.win_rate * 100).toFixed(1)%`, `(r.max_drawdown_pct * 100).toFixed(1)%`), dan `:117-119` mencampur return desimal dengan DD persen saat menghitung Calmar Ratio.
- **Dampak**: Pemilik melihat angka absurd seperti Win Rate `5850.0%` atau Drawdown `420.0%`, menghancurkan kepercayaan terhadap metrik validasi strategi sebelum live trading.
- **Blueprint Perbaikan Konkret**: Normalisasi kontrak OpenAPI eksplisit (`win_rate_pct: float` [0..100], `max_drawdown_pct: float` [0..100]) di backend `BacktestRunSummary` dan tampilkan langsung via `fmt.pct(r.win_rate_pct)` tanpa perkalian 100.

#### `[F9-CRIT-12]` Fabrikasi 100% Sinyal Tereksekusi di `SignalsTriggersPanel.tsx`
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A11`
- **Lokasi Eksak**: [SignalsTriggersPanel.tsx](file:///D:/monika/frontend/src/components/panels/SignalsTriggersPanel.tsx#L315-L318)
- **Bukti Kode & Akar Masalah**:
  Kode menulis `executed: val.executed_count || val.total || ...`. Karena backend `/api/v1/signals/mt5` tidak mengembalikan field `executed_count`, ekspresi `||` selalu jatuh ke `val.total` setiap kali `total > 0` — memalsukan bahwa 100% sinyal berhasil dieksekusi meskipun semuanya ditolak atau kedaluwarsa!
- **Dampak**: Pemilik mengira seluruh sinyal MT5 berhasil dieksekusi padahal sebenarnya gagal/tertolak.
- **Blueprint Perbaikan Konkret**: Kembalikan `executed_count` secara eksplisit dari backend response schema, dan di frontend hitung dari array `items` jika field tidak ada (dilarang keras fallback ke `val.total`).

#### `[F9-CRIT-13]` Split-Brain Indikator Grafik Web vs AI Backend & Bug Destroy-On-Every-Tick (`CandlestickChart.tsx` + `chartIndicatorsClientMath.ts`)
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A2, A8 & A11`
- **Lokasi Eksak**: [CandlestickChart.tsx](file:///D:/monika/frontend/src/components/charts/CandlestickChart.tsx#L135-L137), [CandlestickChart.tsx](file:///D:/monika/frontend/src/components/charts/CandlestickChart.tsx#L191-L198), [CandlestickChart.tsx](file:///D:/monika/frontend/src/components/charts/CandlestickChart.tsx#L464-L467), [CandlestickChart.tsx](file:///D:/monika/frontend/src/components/charts/CandlestickChart.tsx#L1103-L1118), [chartIndicatorsClientMath.ts](file:///D:/monika/frontend/src/lib/chartIndicatorsClientMath.ts#L83)
- **Bukti Kode & Akar Masalah**:
  1. Backend `GET /api/v1/market/chart-workspace/{symbol}` (`market_data.py:430,526,805`) telah mengambil `count + 220` bar warm-up dan menghitung indikator kanonik via Rust/Polars (`evaluate_workspace_indicators`). Namun `CandlestickChart.tsx` **mengabaikan total `wsRes.indicator_series` dan `wsRes.pivot_points`**, membaca key salah `wsRes.summary` (backend mengirim `indicator_summary`), lalu memanggil `chartIndicatorsClientMath.ts` (1.249 LOC) hanya pada 250 bar tanpa warm-up (menyebabkan `EMA_200` hilang di 80% grafik & mengalami drift vs AI backend, Keltner default `1.5` vs `2.0` di `classic.py:743`, dan Pivot Points memakai bar timeframe aktif alih-alih backend).
  2. Supertrend (`:465`) di-render dengan 1 warna hijau konstan (`palette.supertrendBull`) sehingga rezim BEARISH tetap tampil HIJAU!
  3. `lastPrice` dimasukkan ke dependency array `useEffect` pembangun `createChart()` (`:1111`), menyebabkan seluruh instance Lightweight-Charts dihancurkan (`chart.remove()`) dan dibangun ulang dari nol pada **setiap tick harga WebSocket**!
- **Dampak**: Grafik yang dilihat pemilik menampilkan garis EMA/RSI/Keltner/Supertrend yang **berbeda dari keputusan AI Agent**, membuang CPU server 100%, dan membekukan browser saat volatilitas tinggi.
- **Blueprint Perbaikan Konkret**: Render langsung `wsRes.indicator_series`, `wsRes.pivot_points`, dan `wsRes.indicator_summary` dari backend SSOT Rust/Polars; hapus `lastPrice` dari dependency `createChart()` (update live bar secara inkremental lewat `candleSeriesRef.current.update()`); pangkas `chartIndicatorsClientMath.ts` menjadi helper merge live-tick murni (~120 LOC); pisahkan seri Supertrend bull/bear agar warna jujur.

#### `[F9-CRIT-14]` Kebocoran Subprocess Shell Host & Task Permanen di WebSocket PTY (`websocket.py:1059`)
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A8 & A9`
- **Lokasi Eksak**: [websocket.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/websocket.py#L941-L1067)
- **Bukti Kode & Akar Masalah**:
  `websocket_terminal_pty` menjalankan `await asyncio.gather(_receiver(), _flusher(), return_exceptions=True)` (`:1059`). Saat klien disconnect, `_receiver()` keluar dengan `break`, **tetapi tidak membatalkan `_flusher()` dan tidak menyetel `pty_session.is_closed = True`**. `_flusher()` tetap menunggu `stdout.read(1024)` / loop `asyncio.sleep(0.05)` selamanya sehingga blok `finally: await manager.close_session(sid)` tidak pernah tercapai — membocorkan proses shell OS (`powershell.exe`/`bash`) dan task asyncio setiap kali tab terminal ditutup! Selain itu input PTY dikirim langsung ke host shell tanpa inspeksi `TerminalGuard` dan tanpa feature flag default-off.
- **Dampak**: Kebocoran proses shell OS hingga kehabisan handle/RAM pada operasi 24/7, serta permukaan RCE host langsung dari web jika token admin bocor.
- **Blueprint Perbaikan Konkret**: Jadikan Web PTY **disabled by default** (`MONIKA_ENABLE_WEB_PTY=false`), gunakan `asyncio.wait(..., return_when=FIRST_COMPLETED)` lalu batalkan task lainnya + tutup `pty_session` di `finally:`, dan batasi `cols`/`rows` resize (`10..300`, `5..120`).

#### `[F9-CRIT-15]` Bypass Layer Masif: 264 Import `interfaces -> infrastructure` & 82 SQLAlchemy Langsung
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A1`
- **Lokasi Eksak**: [text_builders.py](file:///D:/monika/src/monika/interfaces/telegram/formatters/text_builders.py#L1-L1201) (`33` infra, `14` SA), [trading_commands.py](file:///D:/monika/src/monika/interfaces/telegram/handlers/trading_commands.py#L1-L1159) (`16` infra, `5` SA), [market_commands.py](file:///D:/monika/src/monika/interfaces/telegram/handlers/market_commands.py#L1-L943) (`15` infra, `7` SA), [callback_handler.py](file:///D:/monika/src/monika/interfaces/telegram/handlers/callback_handler.py#L1-L882) (`15` infra), [overview.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/trading_endpoints/overview.py#L1-L405) (`13` infra), [analysis.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/trading_endpoints/analysis.py#L1-L591) (`12` infra), [actions.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/trading_endpoints/actions.py#L1-L513) (`12` infra), [positions.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/trading_endpoints/positions.py#L1-L487) (`11` infra), [system.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/system.py#L1-L356) (`10` infra) + 33 file lainnya.
- **Bukti Kode & Akar Masalah**:
  42 file di `interfaces/` membuka `AsyncSessionLocal()`/`get_session()`, menulis query ORM SQLAlchemy, dan memanggil `mt5_client`/`TimesFMEngine` secara langsung — melanggar aturan Clean Architecture (`OVERVIEW.md`) dan membuat perubahan skema DB/broker meledak ke seluruh CLI, TUI, Telegram, dan FastAPI.
- **Dampak**: Logika bisnis dan perhitungan finansial terpecah di 4 permukaan antarmuka dengan bug inkonsisten (seperti `pnl_pct` vs `pnl` di `market_data.py:722` dan `daily_pnl_pct=0.0` di `tui_app/mixins/data_sync.py:239`).
- **Blueprint Perbaikan Konkret**: Bangun Application Service Facades dengan `AsyncUnitOfWork` terinjeksi di `application/services/` (`DashboardQueryService`, `RiskControlService`, `ConfigManagementService`, `MarketWorkspaceService`, `SessionHistoryService`, `ObservabilityQueryService`, `MemoryQueryService`, `BenchmarkQueryService`), migrasikan seluruh 42 file, dan kunci dengan `.importlinter` Contract 16 (`monika.interfaces` dilarang mengimpor `monika.infrastructure`, `sqlalchemy`, `sqlite3`, `MetaTrader5`).

#### `[F9-CRIT-16]` `/api/v1/setup/submit` Menulis `monika.db` ke Dalam Paket Source Tree `src/monika/data/`
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A4 & A10`
- **Lokasi Eksak**: [api.py](file:///D:/monika/src/monika/interfaces/dashboard/api.py#L355-L365)
- **Bukti Kode & Akar Masalah**:
  `base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))` adalah sisa jalur 3-level legacy `logging_observability/dashboard/api.py`. Di struktur modern `src/monika/interfaces/dashboard/api.py`, 3x `dirname` menghasilkan `D:/monika/src/monika/`, sehingga wizard web menulis `DATABASE_URL=sqlite+aiosqlite:///D:/monika/src/monika/data/monika.db` di dalam source tree Python!
- **Dampak**: Database produksi tersimpan di dalam folder kode sumber (terpisah dari `D:/monika/data/monika.db` yang dibaca CLI/daemon), menyebabkan split-brain data total saat pemilik memakai Web Setup Wizard.
- **Blueprint Perbaikan Konkret**: Ganti seluruh kalkulasi path manual dengan `monika.core.paths.get_data_dir() / "monika.db"`, validasi skema `db_url`, dan pindahkan proses setup ke `OnboardingService` di `application/services/`.

#### `[F9-CRIT-17]` `SetupWizard` Menimpa & Menghapus Konfigurasi `nine_router.enabled` Secara Diam-Diam
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A8 & A11`
- **Lokasi Eksak**: [setup_wizard.py](file:///D:/monika/src/monika/interfaces/cli/setup_wizard.py#L782-L786), [setup_wizard.py](file:///D:/monika/src/monika/interfaces/cli/setup_wizard.py#L840-L843)
- **Bukti Kode & Akar Masalah**:
  Baris 782/786 menyetel `settings_updates["llm"]["nine_router"]["enabled"] = True`, tetapi 55 baris kemudian (`:840-843`) melakukan assignment penuh `settings_updates["llm"] = {"active_profile": ..., "task_roles": ...}`, menghapus kunci `nine_router` yang baru dikonfigurasi pemilik!
- **Dampak**: Pengguna yang memilih 9Router saat onboarding diam-diam kehilangan konfigurasinya dan mengalami kegagalan routing LLM saat startup.
- **Blueprint Perbaikan Konkret**: Gunakan `settings_updates.setdefault("llm", {}).update(...)` (merge, bukan overwrite) dan tambahkan unit test regresi untuk `SetupWizard`.

#### `[F9-CRIT-18]` Teater Kontrak ADR-005: 96,6% Endpoint Tanpa `response_model` & `openapi.ts` 0 Importer
- **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A6, A11 & A12`
- **Lokasi Eksak**: [ADR-005](file:///D:/monika/docs/adr/ADR-005-unified-api-v1-and-openapi-contract-sync.md#L9-L17), [schemas.py](file:///D:/monika/src/monika/interfaces/dashboard/schemas.py#L45-L200), [openapi.ts](file:///D:/monika/frontend/src/types/openapi.ts#L1-L814), [types/api.ts](file:///D:/monika/frontend/src/types/api.ts#L1-L1394), [lib/api.ts](file:///D:/monika/frontend/src/lib/api.ts#L132-L564)
- **Bukti Kode & Akar Masalah**:
  **143 dari 148 route HTTP (96,6%)** tidak mendeklarasikan `response_model=...`. `schemas.py` berisi model yang sudah melenceng (`OrderLogItem`, `PositionItem.current_price` vs `price_current`, `WsTicketResponse.expires_in_seconds=60` vs `30`, `HealthStatusResponse` default `True` fail-open). Akibatnya `frontend/src/types/openapi.ts` (814 LOC) hanya berisi request DTO dan **tidak diimpor oleh satu file pun di `frontend/src/`**; seluruh UI masih memakai `types/api.ts` tulisan tangan (1.394 LOC) + `117` `any` + `tsconfig.app.json` tanpa `"strict": true`.
- **Dampak**: Ketidakcocokan field backend-frontend (`executed_count`, `indicator_summary` vs `summary`, `price_current` vs `current_price`, `win_rate` 100x) lolos dari kompilasi TypeScript dan CI test.
- **Blueprint Perbaikan Konkret**: Ikat Pydantic `response_model` di 100% route HTTP, perbarui `generate_openapi_types.py` untuk mengenerasi tipe respons lengkap, migrasikan `frontend/src/lib/api.ts` & komponen ke `types/openapi.ts`, hapus `types/api.ts` tulisan tangan, aktifkan `"strict": true` di `tsconfig.app.json`, dan tegakkan test CI untuk 0 missing `response_model` + 0 orphan `openapi.ts`.

---

### 4.2 Temuan `HIGH` (28 Temuan — Perbaikan Prioritas P0/P1)

| ID | Dimensi | Lokasi Eksak | Ringkasan Akar Masalah & Dampak | Blueprint Perbaikan |
| :--- | :---: | :--- | :--- | :--- |
| **F9-HIGH-01** | `A9` | [config.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/config.py#L118-L166) | `SENSITIVE_KEY_PATTERN` tidak menangkap kunci jamak (`api_keys`, `gemini_api_keys`, `secrets`, `tokens`, `passwords`) & nilai dalam list -> **bocor plaintext ke `Role.VIEWER`** via `GET /api/v1/config/settings`; `PUT` dapat menulis string literal `"********"` jika baseline hilang. | Perluas regex menangkap bentuk jamak & teruskan `parent_key` saat rekursi `list`; delegasikan redaksi ke `CredentialVault`/`log_redactor`. |
| **F9-HIGH-02** | `A9` | [websocket.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/websocket.py#L77-L78), [:401](file:///D:/monika/src/monika/interfaces/dashboard/routes/websocket.py#L401-L402), [:948](file:///D:/monika/src/monika/interfaces/dashboard/routes/websocket.py#L948-L949) | `is_localhost` di 3 endpoint WebSocket tidak memeriksa header `X-Forwarded-For` -> klien remote lewat Nginx/reverse proxy dianggap localhost! Juga `_is_origin_allowed` mengizinkan `"*"`. | Gunakan helper `resolve_client_locality(headers, client_host)` terpusat yang menolak status localhost jika `X-Forwarded-For` ada; larang `"*"` untuk origin WS. |
| **F9-HIGH-03** | `A9` | [webhook_ingress.py](file:///D:/monika/src/monika/interfaces/gateway/webhook_ingress.py#L287-L292) | Deduplikasi replay attack mempercayai header tak-bertanda-tangan `X-Request-Id`/`X-Nonce` -> penyerang cukup mengganti `X-Request-Id` untuk mengulang payload bertanda-tangan berkali-kali! | Hitung replay key dari `sha256(raw_body + "|" + timestamp_header)` (bagian yang ditandatangani HMAC), bukan header luar. |
| **F9-HIGH-04** | `A9` | [pairing.py](file:///D:/monika/src/monika/interfaces/gateway/pairing.py#L187-L207) | `/pair` tak terautentikasi menimpa request lama & mereset `attempts=0` tanpa cooldown (brute-force tak terbatas) serta mencetak OTP 8-karakter cleartext di level log `WARNING`. | Tambahkan per-user rate limit & lockout eksponensial; jangan log OTP di logger produksi (hanya tampilkan lewat secure CLI out-of-band / hash di store). |
| **F9-HIGH-05** | `A9` | [AuthModal.tsx](file:///D:/monika/frontend/src/components/ui/AuthModal.tsx#L17), [api.ts](file:///D:/monika/frontend/src/lib/api.ts#L33-L34), [TerminalPanel.tsx](file:///D:/monika/frontend/src/components/panels/TerminalPanel.tsx#L67-L76), [api.py](file:///D:/monika/src/monika/interfaces/dashboard/api.py#L255) | `AuthModal` default menyimpan Admin API Key di `localStorage` permanen; `api.py` & `TerminalPanel` masih menerima/mengirim API key via query string `?token=` (bocor ke log/history). | Default ke `memory`/`sessionStorage` (hapus opsi `localStorage` untuk admin key); tolak `?token=` di `verify_api_key` & semua WS (wajib header `X-API-Key` atau single-use WS ticket). |
| **F9-HIGH-06** | `A9` | [market_data.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/trading_endpoints/market_data.py#L362-L395) | Endpoint mutasi `PUT /api/v1/market/chart-config` dan `DELETE /api/v1/market/chart-config/{symbol}` hanya memakai `@require_role(Role.VIEWER)` -> pengguna read-only bisa menimpa/menghapus konfigurasi DB. | Naikkan ke `@require_role(Role.OPERATOR)` pada kedua endpoint mutasi. |
| **F9-HIGH-07** | `A7` | [risk.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/trading_endpoints/risk.py#L251-L319) | `action_override_risk` tidak memvalidasi range `max_weekly_drawdown_percent`, `max_concurrent_positions`, `max_lot_per_symbol`, serta menggabungkan dict arbitrer `custom_overrides` langsung ke `settings["trading"]["risk"]` tanpa validasi `TradingAgentConfig`. | Hapus `custom_overrides` bebas; validasi semua field lewat `RiskOverrideRequest` ketat + `TradingAgentConfig.model_validate()` di `RiskControlService`. |
| **F9-HIGH-08** | `A7` | [orders.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/trading_endpoints/orders.py#L182), [positions.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/trading_endpoints/positions.py#L137-L173) | `submit_manual_order` default volume ke `0.1` lot (fail-open) tanpa pembulatan `volume_step`/`tick_size` & evaluasi `RiskGate` 2x; `action_close_position` memakai `math.floor(raw_vol*100)/100` (bisa `0.0`) & memanggil `mt5_client.close_position` langsung saat `exec_svc` None (skip audit DB). | Wajibkan `volume > 0` eksplisit (fail-closed); bulatkan volume ke bawah (`Decimal` `ROUND_DOWN`) sesuai `volume_step`/`volume_min` broker di `TradingService`; hapus fallback langsung ke `mt5_client`. |
| **F9-HIGH-09** | `A7` | [trading_commands.py](file:///D:/monika/src/monika/interfaces/telegram/handlers/trading_commands.py#L612-L705), [callback_handler.py](file:///D:/monika/src/monika/interfaces/telegram/handlers/callback_handler.py#L456-L476), [:670](file:///D:/monika/src/monika/interfaces/telegram/handlers/callback_handler.py#L670-L768) | Telegram `/close 123 50%` mengonversi exception parse `%` menjadi `volume = None` (full close 100%!); `/emergency` tanpa disk/DB latch & no-op bila `exec_svc` None; callback `confirm:` voice order mengizinkan `sl=None` & skip structural validation; callback `close:` terima `<=0`/`NaN`. | Fail-closed pada parse error `/close` (tolak perintah, jangan close 100%); satukan `/emergency` dengan `TradingService.emergency_kill` + disk flag + ESTOP; wajibkan SL & structural check di voice approval. |
| **F9-HIGH-10** | `A9` | [voice_safety_gate.py](file:///D:/monika/src/monika/interfaces/telegram/voice_safety_gate.py#L55-L81), [media_handlers.py](file:///D:/monika/src/monika/interfaces/telegram/handlers/media_handlers.py#L64-L92), [:361](file:///D:/monika/src/monika/interfaces/telegram/handlers/media_handlers.py#L361-L366) | `VoiceSafetyGate` tidak menjebak perintah suara `"kill"`, `"close all"`, `"pause"`, `"override"` (lolos ke LLM); forum topic berbagi instance `ChatAgent` dan memutasi `agent.is_admin` lintas user; PDF 12k char disuntikkan mentah ke prompt tanpa delimiter isolation (indirect prompt injection). | Perluas `VoiceSafetyGate` menjebak seluruh kata kunci kendali darurat/risiko; kunci `ChatAgent` per `(session_id, user_id)` immutable; bungkus ekstraksi PDF dalam `<untrusted_document>` + `PromptInjectionScanner`. |
| **F9-HIGH-11** | `A2/A4` | [telegram/routers/__init__.py](file:///D:/monika/src/monika/interfaces/telegram/routers/__init__.py#L1-L17) | Seluruh 5 file di `interfaces/telegram/routers/*` adalah dekomposisi palsu tak terpasang (`0` caller produksi) dengan stub palsu (`reconcile`/`resume` return `success` tanpa aksi). | Hapus total direktori `interfaces/telegram/routers/` dan migrasikan test terkait ke controller nyata. |
| **F9-HIGH-12** | `A9` | [discord_adapter.py](file:///D:/monika/src/monika/interfaces/gateway/platforms/discord_adapter.py#L87-L92), [slack_adapter.py](file:///D:/monika/src/monika/interfaces/gateway/platforms/slack_adapter.py#L87-L92), [acp_server.py](file:///D:/monika/src/monika/interfaces/gateway/acp_server.py#L56-L309) | Modul orphan `discord_adapter` & `slack_adapter` mengirim `httpx.post` mentah ke `metadata["webhook_url"]` tanpa SSRF guard (`FR-6.3`); `acp_server` menerima `cwd` bebas & `enable_permission_prompts=False` default + spawn thread tak terbatas tanpa lock `stdout`. | Hapus seluruh 13 file orphan `interfaces/gateway/*` yang tidak dipakai produksi (atau isolasi/perkeras jika ada yang diaktifkan ulang sesuai keputusan pemilik). |
| **F9-HIGH-13** | `A11` | [RiskPanel.tsx](file:///D:/monika/frontend/src/components/panels/RiskPanel.tsx#L156-L170), [:305](file:///D:/monika/frontend/src/components/panels/RiskPanel.tsx#L305-L316), [:481](file:///D:/monika/frontend/src/components/panels/RiskPanel.tsx#L481-L499) | `RiskPanel` menyembunyikan tombol `EMERGENCY HALT` saat `isPaused`; merender hijau `'ACTIVE (2m interval)'`, `'VERIFIED / NOMINAL'`, `'ARMED'` meski `isTelemetryOffline` (`!riskState`); meneruskan `?? 0` ke `VuMeter` & default `'normal'` correlation badge. | Pasang `EMERGENCY HALT` permanen berdampingan dengan `RESUME TRADING`; fail-closed seluruh baris status ke `OFFLINE / UNVERIFIED` saat `!riskState || !overview`. |
| **F9-HIGH-14** | `A11` | [MarketDataPanel.tsx](file:///D:/monika/frontend/src/components/panels/MarketDataPanel.tsx#L621-L651), [:969](file:///D:/monika/frontend/src/components/panels/MarketDataPanel.tsx#L969-L1045), [:1221](file:///D:/monika/frontend/src/components/panels/MarketDataPanel.tsx#L1221) | Memfabrikasi matriks bias 8 mata uang, suku bunga Fed `4.0%`, outcome `'PAUSE / HOLD'`, dan narasi COT bullish ketika data makro live/brief kosong. | Hapus seluruh fallback data makro hardcoded; tampilkan `<EmptyState label="UNVERIFIED — NO MACRO DATA" />`. |
| **F9-HIGH-15** | `A11` | [TokenAuditPanel.tsx](file:///D:/monika/frontend/src/components/panels/TokenAuditPanel.tsx#L52-L57), [:400](file:///D:/monika/frontend/src/components/panels/TokenAuditPanel.tsx#L400-L420), [SystemPanel.tsx](file:///D:/monika/frontend/src/components/panels/SystemPanel.tsx#L443-L451) | `TokenAuditPanel` menampilkan `NORMAL` (hijau) & `100.0% / 200,000 tok` saat `contextTracker` null dan merender `'OK'` di badge merah `'loss'`; `SystemPanel` menilai `is_cds_predictive !== false` -> `'VALID / PREDICTIVE'` saat `undefined`. | Ubah ke pengecekan strict `=== true` / `!= null` dengan fallback `UNVERIFIED / —`; perbaiki varian badge status log token. |
| **F9-HIGH-16** | `A11` | [Header.tsx](file:///D:/monika/frontend/src/components/layout/Header.tsx#L42-L47), [CockpitBar.tsx](file:///D:/monika/frontend/src/components/panels/CockpitBar.tsx#L35-L135) | `Header` mengecek 4 properti untuk mode LIVE sementara `CockpitBar` hanya mengecek `overview?.is_live === true` (kontradiksi PAPER/LIVE!); `CockpitBar` juga memproyeksikan kurva ekuitas memakai `pnl_pct` notional dari `paperStats.recent_20`. | Satukan helper `deriveExecutionMode(overview, riskState)` di `dashboardStore.ts` (fail-closed `PAPER` jika ambigu); gunakan equity snapshot nyata untuk kurva ekuitas. |
| **F9-HIGH-17** | `A7/A11` | [SignalsTriggersPanel.tsx](file:///D:/monika/frontend/src/components/panels/SignalsTriggersPanel.tsx#L995), [PluginManagerPanel.tsx](file:///D:/monika/frontend/src/components/panels/PluginManagerPanel.tsx#L698-L777) | Tombol `APPROVE` pada trade trigger langsung mengeksekusi order dalam 1 klik tanpa `ConfirmModal`; tombol `INSTALL` menjalankan `pip install` tanpa `ConfirmModal` maupun cek role `admin`. | Bungkus `APPROVE` & `INSTALL` dalam `ConfirmModal` eksplisit dan nonaktifkan kontrol mutasi jika role tidak memenuhi syarat. |
| **F9-HIGH-18** | `A7/A11` | [market_data.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/trading_endpoints/market_data.py#L722), [PositionsTable.tsx](file:///D:/monika/frontend/src/components/panels/PositionsTable.tsx#L166-L167), [dashboardStore.ts](file:///D:/monika/frontend/src/store/dashboardStore.ts#L356) | `market_data.py:722` mengisi `pnl` USD posisi paper dengan `pnl_pct` (persen!); `PositionsTable` mengirim `percentage` + `volume` bersamaan saat partial close & pip multiplier salah untuk crypto/indeks; `dashboardStore` menulis `current_price` (REST pakai `price_current`) dan memakai `bid` untuk posisi `SELL`. | Hitung USD unrealized PnL konsisten di `PortfolioService`; buat `percentage` & `volume` mutually exclusive; seragamkan field `price_current` & gunakan `ask` untuk `SELL`. |
| **F9-HIGH-19** | `A8` | [BenchmarkPanel.tsx](file:///D:/monika/frontend/src/components/panels/BenchmarkPanel.tsx#L94), [:216](file:///D:/monika/frontend/src/components/panels/BenchmarkPanel.tsx#L216-L226) | `pollIntervalRef` memulai `setInterval` saat benchmark dijalankan tanpa `useEffect` cleanup pada unmount, membocorkan request polling ke backend selamanya. | Tambahkan cleanup `useEffect(() => () => clearInterval(pollIntervalRef.current), [])`. |
| **F9-HIGH-20** | `A11` | [tui_app/dashboard.py](file:///D:/monika/src/monika/interfaces/cli/tui_app/dashboard.py#L379-L388), [tui_app/mixins/websocket.py](file:///D:/monika/src/monika/interfaces/cli/tui_app/mixins/websocket.py#L54-L70) | TUI Command Palette menaruh nama tab (`overview`/`risk`) ke `#cmd_input` sehingga terkirim sebagai LLM `STEER` directive ke DB! Sementara `_handle_ws_event` melempar `NoMatches` saat modal aktif dan menjatuhkan semua event WS. | Eksekusi langsung `action_switch_tab` dari callback Command Palette; gunakan `query("#activity_log")` aman atau buffer event saat modal terbuka. |
| **F9-HIGH-21** | `A7/A11` | [tui_app/mixins/data_sync.py](file:///D:/monika/src/monika/interfaces/cli/tui_app/mixins/data_sync.py#L239), [:683](file:///D:/monika/src/monika/interfaces/cli/tui_app/mixins/data_sync.py#L683), [tui_app/mixins/actions.py](file:///D:/monika/src/monika/interfaces/cli/tui_app/mixins/actions.py#L123) | TUI fallback DB menghardcode `daily_pnl_pct: 0.0` dan `dd_pass = pnl_pct < 3.0` (tampil `0.00% PASS` palsu saat offline!); `action_pause` memakai `asyncio.gather(..., return_exceptions=True)` dan membuang hasil error sehingga kegagalan pause tak pernah dilaporkan. | Fail-closed `UNVERIFIED` di TUI saat equity/risk tak terverifikasi; periksa hasil setiap coroutine di `action_pause` dan tampilkan error merah bila gagal. |
| **F9-HIGH-22** | `A8` | [cli/main.py](file:///D:/monika/src/monika/interfaces/cli/main.py#L441-L452), [cli/commands/parser.py](file:///D:/monika/src/monika/interfaces/cli/commands/parser.py#L83-L304), [cli/subcommands/daemon.py](file:///D:/monika/src/monika/interfaces/cli/subcommands/daemon.py#L51-L64), [cli/commands/config_ctrl.py](file:///D:/monika/src/monika/interfaces/cli/commands/config_ctrl.py#L460) | `main.py` mengembalikan exit code `0` pada error unconfigured; `subcommands/daemon.py` & `config_ctrl.py` membuang exit code non-zero; subparser `parser.py` mendeklarasi ulang `--no-daemon`/`--json`/`--config` tanpa `argparse.SUPPRESS`, menimpa flag root! | Propagasikan exit code nyata di seluruh subcommand; gunakan `default=argparse.SUPPRESS` di subparser untuk flag global. |
| **F9-HIGH-23** | `A1/A11` | [cli/context.py](file:///D:/monika/src/monika/interfaces/cli/context.py#L24), [cli/main.py](file:///D:/monika/src/monika/interfaces/cli/main.py#L463-L503) | `cli/main.py` mengimpor `context.py` secara eager dan memanggil `close_db()` di `finally:` pada **setiap** invocation termasuk `--help`, menarik SQLAlchemy/Alembic dan merusak anggaran startup `<400ms` (`ui_ux_overhaul_v6.md`). | Lazy-import `db` di `context.py` dan panggil `close_db()` hanya jika modul database benar-benar pernah diinisialisasi (`"monika.infrastructure.database.db" in sys.modules`). |
| **F9-HIGH-24** | `A8/A9` | [cli/subcommands/upgrade.py](file:///D:/monika/src/monika/interfaces/cli/subcommands/upgrade.py#L165-L304), [cli/setup_wizard.py](file:///D:/monika/src/monika/interfaces/cli/setup_wizard.py#L573-L575), [:1099](file:///D:/monika/src/monika/interfaces/cli/setup_wizard.py#L1099) | `upgrade.py` menjalankan `subprocess.run(npm)` sinkron di `async def` & mengabaikan `--yes`; kedua file menghardcode `POSTGRES_PASSWORD=postgres`, DB `trading_agent` (vs `monika_trading`), dan menulis ke `.env` root mengabaikan profil aktif `ProfileManager`. | Gunakan `asyncio.create_subprocess_exec`, hormati `auto_yes`, generate password acak `secrets.token_urlsafe(24)` + nama DB kanonik `monika_trading`, dan hormati env path per-profil. |
| **F9-HIGH-25** | `A9` | [cli/commands/config_ctrl.py](file:///D:/monika/src/monika/interfaces/cli/commands/config_ctrl.py#L300-L412), [cli/chat/commands.py](file:///D:/monika/src/monika/interfaces/cli/chat/commands.py#L540), [analysis_ctrl.py](file:///D:/monika/src/monika/interfaces/cli/commands/analysis_ctrl.py#L67), [benchmark_ctrl.py](file:///D:/monika/src/monika/interfaces/cli/commands/benchmark_ctrl.py#L181) | `config get --raw` mencetak secret mentah ke stdout; `config edit` menjalankan `$EDITOR` tanpa validasi executable; 4 perintah export/output menulis ke path filesystem sembarang tanpa boundary check. | Masking default pada `config get --raw` (butuh flag eksplisit + warning); validasi `$EDITOR` terhadap executable terverifikasi; batasi output path di dalam direktori kerja / `get_data_dir()`. |
| **F9-HIGH-26** | `A8` | [market_commands.py](file:///D:/monika/src/monika/interfaces/telegram/handlers/market_commands.py#L278), [media_handlers.py](file:///D:/monika/src/monika/interfaces/telegram/handlers/media_handlers.py#L347), [text_builders.py](file:///D:/monika/src/monika/interfaces/telegram/formatters/text_builders.py#L687), [config.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/config.py#L221-L596) | Panggilan I/O dan MT5 sinkron (`copy_rates_from_pos`, `PdfReader`, `yaml.safe_load`, `open()`, `shutil.copy2`, `AtomicConfigWriter.write`, `read_text`) dijalankan langsung di dalam `async def` event loop pada 25+ lokasi. | Bungkus seluruh I/O file/PDF/YAML/MT5 sinkron dengan `await asyncio.to_thread(...)` dan lindungi read-modify-write `settings.yaml` dengan `asyncio.Lock`. |
| **F9-HIGH-27** | `A1` | [dashboard/api.py](file:///D:/monika/src/monika/interfaces/dashboard/api.py#L306), [gateway/api_server.py](file:///D:/monika/src/monika/interfaces/gateway/api_server.py#L29), [telegram/handlers/trading_commands.py](file:///D:/monika/src/monika/interfaces/telegram/handlers/trading_commands.py#L956-L961) | 14 import silang antar-interface menciptakan siklus ketergantungan `dashboard <-> gateway <-> telegram`. | Ekstrak `rbac`, `ws_ticket`, `sanitizer`, `omnichannel_streamer`, `reload_runtime_components`, dan `EventBroadcaster` ke `core/` atau `application/services/`, lalu kunci dengan `.importlinter`. |
| **F9-HIGH-28** | `A9` | [intelligence.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/intelligence.py#L660-L711), [plugins.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/plugins.py#L113-L145), [memory.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/memory.py#L302) | `deprecate_crystallized_skill` tidak memvalidasi `name` terhadap path traversal Windows (`\`/`..`); `uninstall_plugin` melewati `validate_package_spec`; 12+ endpoint FastAPI/WS membocorkan raw `str(e)` internal ke respons klien. | Validasi strict regex `^[a-zA-Z0-9_-]{1,80}$` + `is_relative_to`; terapkan `validate_package_spec` pada uninstall; kembalikan pesan error tersanitasi + `error_id` via handler global. |


### 4.3 Temuan `MEDIUM` (22 Temuan — Perbaikan Struktural, Konkurensi & Ergonomi)

| ID | Dimensi | Lokasi Eksak | Ringkasan Masalah & Dampak | Blueprint Perbaikan |
| :--- | :---: | :--- | :--- | :--- |
| **F9-MED-01** | `A5` | [bot.py](file:///D:/monika/src/monika/interfaces/telegram/bot.py#L102-L110), [tui_app/base.py](file:///D:/monika/src/monika/interfaces/cli/tui_app/base.py#L20-L77) | **Mixin Soup & 25 God Files (`>=800 LOC`)**: `TelegramBot` mewarisi 7 mixin + 7 God files (`text_builders.py` 1.201 LOC, `trading_commands.py` 1.159 LOC, dll.); `TradingDashboard` TUI mewarisi 5 mixin dengan 37 atribut implisit; Frontend memiliki 13 God files (`SignalsTriggersPanel` 1.312, `CandlestickChart` 1.259, dll.). | Pecah seluruh God files menjadi controller/komponen kohesif `<450 LOC` dengan komposisi eksplisit menggantikan inheritance mixin. |
| **F9-MED-02** | `A8` | [mcp_server.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/mcp_server.py#L25), [routes/common.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/common.py#L24-L25), [bot.py](file:///D:/monika/src/monika/interfaces/telegram/bot.py#L163), [tui_app/mixins/websocket.py](file:///D:/monika/src/monika/interfaces/cli/tui_app/mixins/websocket.py#L105) | **Unbounded In-Memory State & `.bak` Bloat**: `_active_mcp_sessions`, `_active_websockets`, `_client_queues`, `_last_send_per_chat`, `_active_nonces`, `_fallback_events`, `_seen_activity_ids`, `TokenCoalescingBuffer._accumulated_thinking` tumbuh tanpa batas; `config.py:357` menumpuk file `.bak` permanen. | Terapkan `BoundedLRUCache` / max connection limits + TTL cleanup + rotasi maksimal 10 file `.bak` di `ConfigManagementService`. |
| **F9-MED-03** | `A8` | [tui_app/dashboard.py](file:///D:/monika/src/monika/interfaces/cli/tui_app/dashboard.py#L325-L331), [tui_app/mixins/actions.py](file:///D:/monika/src/monika/interfaces/cli/tui_app/mixins/actions.py#L296-L336), [market_commands.py](file:///D:/monika/src/monika/interfaces/telegram/handlers/market_commands.py#L798-L800), [bot.py](file:///D:/monika/src/monika/interfaces/telegram/bot.py#L503-L913) | **13 Untracked `asyncio.create_task` & Swallowed `CancelledError`**: Task background dapat di-GC sebelum selesai dan exception lenyap; `bot.py` & `log_streamer.py` menelan `CancelledError` tanpa re-raise; `websocket.py:845` membatalkan `turn_task` tanpa `await`. | Simpan strong reference pada `self._background_tasks` dengan done-callback pelapor error; selalu re-raise `asyncio.CancelledError` setelah cleanup. |
| **F9-MED-04** | `A9` | [callback_handler.py](file:///D:/monika/src/monika/interfaces/telegram/handlers/callback_handler.py#L306), [:399](file:///D:/monika/src/monika/interfaces/telegram/handlers/callback_handler.py#L399), [:781](file:///D:/monika/src/monika/interfaces/telegram/handlers/callback_handler.py#L781), [trading_commands.py](file:///D:/monika/src/monika/interfaces/telegram/handlers/trading_commands.py#L155-L615) | Raw error & stdout pip diinterpolasi ke Telegram `HTML`/`MARKDOWN` tanpa `html.escape`; 7 command admin mengecek `_is_admin` sebelum `_is_authorized` (membocorkan respons penolakan ke stranger alih-alih silent drop); nonce konfirmasi tidak diikat ke `user_id` penginisiasi. | Escape seluruh teks dinamis dengan `html.escape`; terapkan dekorator terpusat `@authorized_admin_only`; ikat nonce konfirmasi ke `(user_id, nonce)`. |
| **F9-MED-05** | `A2/A4` | [telegram/chat_agent.py](file:///D:/monika/src/monika/interfaces/telegram/chat_agent.py#L57-L77), [:282](file:///D:/monika/src/monika/interfaces/telegram/chat_agent.py#L282-L308), [chat_compaction.py](file:///D:/monika/src/monika/interfaces/telegram/chat_compaction.py#L1-L9), [chat_tool_router.py](file:///D:/monika/src/monika/interfaces/telegram/chat_tool_router.py#L1-L9) | Metaclass `_TelegramChatAgentMeta` & `sys.modules[__name__].__class__` proxy hack hanya untuk kompatibilitas `unittest.mock.patch` lama; 2 shim 9-LOC tanpa caller produksi. | Hapus 2 shim + metaclass/proxy hack; migrasikan 15 test lama ke target kanonik `monika.application.agent.*`. |
| **F9-MED-06** | `A4/A12` | [cli/chat/session.py](file:///D:/monika/src/monika/interfaces/cli/chat/session.py#L570-L577) | Kode produksi memeriksa `type(handle_fn).__name__ in ("AsyncMock", "MagicMock", "Mock")` — pelanggaran eksplisit §2 `AGENTS.md`. | Hapus cabang `is_mock`; gunakan `inspect.signature` standar atau perbaiki kontrak fake di unit test. |
| **F9-MED-07** | `A9` | [memory.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/memory.py#L32-L283), [observability.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/observability.py#L1-L792), [tokens.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/tokens.py#L1-L95), [system.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/system.py#L1-L356) | 40+ endpoint `GET` (dan `POST /api/v1/memory/search`) tidak memiliki deklarasi eksplisit `@require_role(Role.VIEWER)` (bergantung sepenuhnya pada middleware implisit). | Pasang FastAPI router-level `dependencies=[Depends(require_role_dep(Role.VIEWER))]` pada seluruh router kecuali `/ping` & `/health`. |
| **F9-MED-08** | `A9` | [websocket.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/websocket.py#L605-L613), [gateway/api_server.py](file:///D:/monika/src/monika/interfaces/gateway/api_server.py#L701-L802) | In-band `authenticate` di `/ws/agent-chat` tidak mendukung ticket, tidak menutup socket saat token salah; `gateway/api_server.py:701` menyimpan endpoint `/ws/terminal` duplikat dengan output status fiktif hardcoded. | Dukung ticket & tutup `1008` pada auth gagal; hapus total endpoint `/ws/terminal` palsu di `gateway/api_server.py`. |
| **F9-MED-09** | `A10` | [websocket.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/websocket.py#L883-L892), [actions.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/trading_endpoints/actions.py#L314-L351), [:423](file:///D:/monika/src/monika/interfaces/dashboard/routes/trading_endpoints/actions.py#L423-L496) | Query N+1 pada `GET /api/v1/sessions`; `action_resume_trading` mengabaikan nilai return `res` dan selalu mengembalikan `"status": "success"`; `action_approve_trade` menyetel `TradeTrigger.status = "approved"` tanpa eksekusi/RiskGate. | Gunakan window function SQL (`ROW_NUMBER()`) di `SessionHistoryService`; periksa `res.get("success")` fail-closed; routing persetujuan trigger melalui `TradingService`. |
| **F9-MED-10** | `A6/A9` | [webhook_ingress.py](file:///D:/monika/src/monika/interfaces/gateway/webhook_ingress.py#L113-L141), [:189](file:///D:/monika/src/monika/interfaces/gateway/webhook_ingress.py#L189), [:506](file:///D:/monika/src/monika/interfaces/gateway/webhook_ingress.py#L506-L512) | `verify_timestamp` mengizinkan `+300s` masa depan & naive timezone lokal; singleton `_instance` tidak menyegarkan rotasi `WEBHOOK_SECRET`; `register_handler` tak pernah dipanggil sehingga semua webhook selalu `UNHANDLED_EVENT`. | Batasi future skew `<= 30s`, paksa UTC, baca secret secara dinamis, dan hubungkan handler TradingView ke `SignalIngressService` (atau nonaktifkan route jika belum dipakai). |
| **F9-MED-11** | `A11` | [ObservabilityPanel.tsx](file:///D:/monika/frontend/src/components/panels/ObservabilityPanel.tsx#L80), [:358](file:///D:/monika/frontend/src/components/panels/ObservabilityPanel.tsx#L358), [PerformancePanel.tsx](file:///D:/monika/frontend/src/components/panels/PerformancePanel.tsx#L51-L53), [CockpitBar.tsx](file:///D:/monika/frontend/src/components/panels/CockpitBar.tsx#L632-L665), [DebateOutcomesPanel.tsx](file:///D:/monika/frontend/src/components/panels/DebateOutcomesPanel.tsx#L62-L309) | Default palsu saat data kosong/offline (`'cycle-live-847'`, `'LOCKED (50 TRADES REMAINING)'`, `'0.00%'`, `$0.00` drawdown, badge merah `'sell'` untuk `WAIT`/`HOLD`); `Math.random()` sebagai React key di `TraceWaterfallTimeline`. | Tampilkan `—` / `UNVERIFIED` saat null/offline; gunakan warna neutral untuk `WAIT`/`HOLD`; gunakan path-index deterministik untuk React key. |
| **F9-MED-12** | `A11` | [AgentChatPanel.tsx](file:///D:/monika/frontend/src/components/panels/AgentChatPanel.tsx#L46-L48), [:440](file:///D:/monika/frontend/src/components/panels/AgentChatPanel.tsx#L440), [useAgentChatWs.ts](file:///D:/monika/frontend/src/hooks/useAgentChatWs.ts#L189-L205) | Default proposal `XAUUSD 0.01` saat field kosong; badge `'EXPIRES 90S'` statis tanpa countdown nyata; `useAgentChatWs` masih berisi teks bahasa Indonesia (`Visualisasi Grafik Pasar`, `Berkas siap diunduh`), ID `Date.now()` rawan tabrakan, dan URL file tanpa sanitasi protokol `javascript:`. | Tolak render kartu approval jika `symbol`/`volume` tidak valid; tambahkan countdown timer nyata; konversi ke bahasa Inggris, `crypto.randomUUID()`, dan whitelist protokol `https:` / `data:application/octet-stream;base64,`. |
| **F9-MED-13** | `A8` | [GlobalStatusBar.tsx](file:///D:/monika/frontend/src/components/layout/GlobalStatusBar.tsx#L76), [App.tsx](file:///D:/monika/frontend/src/App.tsx#L814), [WeekendGapBanner.tsx](file:///D:/monika/frontend/src/components/ui/WeekendGapBanner.tsx#L20-L23), [ManualOrderDrawer.tsx](file:///D:/monika/frontend/src/components/ui/ManualOrderDrawer.tsx#L153) | `AgentChatPanel` ter-mount 2 kali bersamaan (membuka 2 koneksi `/ws/agent-chat` paralel); `WeekendGapBanner` menjalankan `setInterval(1000)` sepanjang pekan; `ManualOrderDrawer` membocorkan `setTimeout`. | Mount `AgentChatPanel` tunggal atau share koneksi via store; jadwalkan ulang timer weekend hanya mendekati Jumat malam/akhir pekan; bersihkan `setTimeout` di `useEffect`. |
| **F9-MED-14** | `A11` | [MarketDataPanel.tsx](file:///D:/monika/frontend/src/components/panels/MarketDataPanel.tsx#L145), [:287](file:///D:/monika/frontend/src/components/panels/MarketDataPanel.tsx#L287), [BenchmarkPanel.tsx](file:///D:/monika/frontend/src/components/panels/BenchmarkPanel.tsx#L10-L49), [:237](file:///D:/monika/frontend/src/components/panels/BenchmarkPanel.tsx#L237), [AnalogDial.tsx](file:///D:/monika/frontend/src/components/ui/AnalogDial.tsx#L26), [VuMeter.tsx](file:///D:/monika/frontend/src/components/ui/VuMeter.tsx#L29) | `MarketDataPanel` melabeli selisih harga mentah `ask - bid` sebagai `'p'` (pips); `BenchmarkPanel` meng-hardcode daftar model fiktif (`gpt-6.1-sol`, `claude-sonnet-5`) & sort `(x || 999)` rusak untuk nilai `0`; `AnalogDial`/`VuMeter` loloskan `NaN` ke SVG. | Konversi spread ke pips memakai `pipSize(symbol)`; muat model benchmark dinamis dari `/benchmark/models` & gunakan `?? 999`; cek `Number.isFinite(value)` di dial/meter. |
| **F9-MED-15** | `A5/A6` | [tsconfig.app.json](file:///D:/monika/frontend/tsconfig.app.json#L1-L26), [ConfigSection.tsx](file:///D:/monika/frontend/src/components/panels/config/ConfigSection.tsx#L475-L752), [Header.tsx](file:///D:/monika/frontend/src/components/layout/Header.tsx#L61-L65), [:279](file:///D:/monika/frontend/src/components/layout/Header.tsx#L279) | TypeScript `"strict": true` dimatikan (`117` `any`); `ConfigSection` memakai CSS var tak terdefinisi `--color-text-white`/`--color-primary` (kontras rusak di Light mode); `Header` melabeli DB `PGSQL` secara hardcoded meski berjalan di SQLite WAL & fallback `openPositionsCount` mati karena `[] ?? x`. | Aktifkan `"strict": true`; ganti CSS var ke token kanonik `--color-ink`/`--color-ink-muted`; tampilkan tipe DB nyata dari `/health/diagnostics`. |
| **F9-MED-16** | `A6/A11` | [tui_app/dashboard.py](file:///D:/monika/src/monika/interfaces/cli/tui_app/dashboard.py#L74-L87), [:232](file:///D:/monika/src/monika/interfaces/cli/tui_app/dashboard.py#L232), [tui_app/mixins/websocket.py](file:///D:/monika/src/monika/interfaces/cli/tui_app/mixins/websocket.py#L35-L91), [tui_app/mixins/actions.py](file:///D:/monika/src/monika/interfaces/cli/tui_app/mixins/actions.py#L112-L168) | TUI melenceng dari `ui_ux_overhaul_v6.md` Batch 5: `q`/`f1` sebelum `f9`/`f8`, tab visual tak sesuai angka `1-9`, tombol `[b]` mati, tick WS menghapus Equity dari `LiveTickerBanner`, `aiohttp.ClientSession` bocor tiap reconnect tanpa backoff, mode standalone tetap call `127.0.0.1:8000`. | Urutkan `f9`/`f8` pertama di `BINDINGS`, sinkronkan urutan tab dengan `1-9`, teruskan `equity=self.equity` di tick, gunakan 1 session + exponential backoff, lewati HTTP API saat `standalone=True`. |
| **F9-MED-17** | `A8/A9` | [cli/setup_wizard.py](file:///D:/monika/src/monika/interfaces/cli/setup_wizard.py#L282-L606), [:436](file:///D:/monika/src/monika/interfaces/cli/setup_wizard.py#L436-L477), [cli/commands/daemon_ctrl.py](file:///D:/monika/src/monika/interfaces/cli/commands/daemon_ctrl.py#L190-L198), [cli/theme.py](file:///D:/monika/src/monika/interfaces/cli/theme.py#L773-L788) | `SetupWizard` fail-open `True` untuk provider tak dikenal, memanggil `"alembic"` mentah (gagal di venv), punya loop trap pada input `'b'`, dan memaksa Telegram pada Trial mode; `_cmd_pause` mengirim POST tanpa `X-API-Key`; `persist_theme_to_settings` menulis non-atomik `open("w")`. | Fail-closed pada provider tak dikenal, pakai `[sys.executable, "-m", "alembic"]`, kirim `resolve_api_headers()` di `_cmd_pause`, dan gunakan `AtomicConfigWriter`. |
| **F9-MED-18** | `A9/A11` | [cli/tui_chat.py](file:///D:/monika/src/monika/interfaces/cli/tui_chat.py#L236-L394), [cli/chat/renderer.py](file:///D:/monika/src/monika/interfaces/cli/chat/renderer.py#L223-L294), [cli/commands/inspect_ctrl.py](file:///D:/monika/src/monika/interfaces/cli/commands/inspect_ctrl.py#L210) | Output LLM, teks user, ringkasan tool, dan log aktivitas dicetak langsung ke Rich console tanpa `rich.markup.escape`, rawan `MarkupError` crash atau manipulasi tampilan terminal. | Escape semua input dinamis sebelum dicetak ke Rich console. |
| **F9-MED-19** | `A8` | [cli/chat/session.py](file:///D:/monika/src/monika/interfaces/cli/chat/session.py#L696-L715), [cli/chat/commands.py](file:///D:/monika/src/monika/interfaces/cli/chat/commands.py#L504), [cli/commands/analysis_ctrl.py](file:///D:/monika/src/monika/interfaces/cli/commands/analysis_ctrl.py#L185), [cli/commands/auth_ctrl.py](file:///D:/monika/src/monika/interfaces/cli/commands/auth_ctrl.py#L552) | `_submit_decision` mengasumsikan frame WS berikutnya adalah reply approval (race dengan heartbeat); `/positions` crash `ValueError` jika `pnl` non-numerik; `_cmd_stress_test` memanggil `sys.exit()` di `async def`; `_login_antigravity` mengecek key salah `"healthy"` vs `"running"`. | Filter frame WS berdasarkan `type`/`action_id`; konversi numerik aman; return exit code di async; samakan key `"running"`. |
| **F9-MED-20** | `A2/A6` | [cli/commands/parser.py](file:///D:/monika/src/monika/interfaces/cli/commands/parser.py#L151-L583), [cli/chat/completer.py](file:///D:/monika/src/monika/interfaces/cli/chat/completer.py#L24-L41), [cli/commands/daemon_ctrl.py](file:///D:/monika/src/monika/interfaces/cli/commands/daemon_ctrl.py#L106-L551) | Flag mati `positions --paper`, `logs --url/--token`, slash command autocomplete tak tertangani (`/fast`, `/research`, `/history`), nama tema lama (`retro_vintage`, `cyberpunk_neon`), dan `daemon_ctrl` mengabaikan `formatters.py` (`fmt_side`, `fmt_usd`). | Hubungkan atau hapus flag/command mati; migrasikan tabel CLI ke `formatters.py` dan token tema Swiss Precision v5. |
| **F9-MED-21** | `A7` | [dashboard/routes/trading_endpoints/risk.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/trading_endpoints/risk.py#L121-L188), [overview.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/trading_endpoints/overview.py#L69-L105), [positions.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/trading_endpoints/positions.py#L139) | Estimasi `total_open_risk_pct` memakai heuristik `count * max_risk_pct`; `get_risk` mengembalikan margin `0.0` saat broker offline (bukan `None`) dan hardcode `max_consecutive_losses=3`; `positions.py:139` memanggil method privat `exec_svc._close_paper_position` tanpa broadcast WS. | Hitung risiko aktual via `Decimal` di `PortfolioService`; kembalikan `None` jika `account_info` None; baca batas dari settings; ekspos method publik `close_paper_position`. |
| **F9-MED-22** | `A12` | [tests/test_api_frontend_contract.py](file:///D:/monika/tests/test_api_frontend_contract.py#L1-L173), [tests/telegram_bot/test_bot.py](file:///D:/monika/tests/telegram_bot/test_bot.py#L32-L232), [tests/test_cli.py](file:///D:/monika/tests/test_cli.py#L635-L832) | 15 fungsi test zero-assert dan 20 fungsi test mock-only di test suite Fase 9; test kontrak API hanya memeriksa regex path URL tanpa memeriksa `response_model`, impor `openapi.ts`, maupun tipe field JSON. | Ganti seluruh 35 test lemah dengan assertion outcome nyata & perluas `test_api_frontend_contract.py` memverifikasi 100% `response_model` + 100% konsumsi `openapi.ts`. |

---

### 4.4 Temuan `LOW` (10 Temuan — Hygiene, Duplikasi Ringan & Konsistensi UI)

| ID | Dimensi | Lokasi Eksak | Ringkasan Masalah & Perbaikan |
| :--- | :---: | :--- | :--- |
| **F9-LOW-01** | `A4` | [log_streamer.py](file:///D:/monika/src/monika/interfaces/dashboard/log_streamer.py#L1-L126), [width_budget.py](file:///D:/monika/src/monika/interfaces/cli/width_budget.py#L1-L94), [harness_audit.py](file:///D:/monika/src/monika/interfaces/cli/harness_audit.py#L1-L60) | 3 modul orphan non-gateway (`0` prod callers): hapus `log_streamer.py` (juga punya warning-only path check & swallowed `CancelledError`) & `width_budget.py`; daftarkan `harness_audit.py` sebagai subcommand CLI atau hapus. |
| **F9-LOW-02** | `A4` | [Sidebar.tsx](file:///D:/monika/frontend/src/components/layout/Sidebar.tsx#L1-L10), [LedgerTable.tsx](file:///D:/monika/frontend/src/components/ui/LedgerTable.tsx), [MetricCard.tsx](file:///D:/monika/frontend/src/components/ui/MetricCard.tsx), [TickerTape.tsx](file:///D:/monika/frontend/src/components/ui/TickerTape.tsx), `frontend/src/assets/*` | 4 komponen React dan 3 aset starter Vite tidak pernah diimpor di mana pun -> hapus total untuk mengurangi beban pemeliharaan. |
| **F9-LOW-03** | `A11` | [tui_app/constants.py](file:///D:/monika/src/monika/interfaces/cli/tui_app/constants.py#L40-L63), [overlays/command_palette.py](file:///D:/monika/src/monika/interfaces/cli/overlays/command_palette.py#L37), [overlays/help_modal.py](file:///D:/monika/src/monika/interfaces/cli/overlays/help_modal.py#L82-L147) | `DETERMINISTIC_RISK_CHECKS` mengisi tabel risiko TUI dengan status `"PASS"`/`"16.5"` palsu sebelum sync awal; overlay memakai warna CSS gelap hardcoded `#141820`; `HelpModal` melupakan shortcut `Ctrl+P`/`F2-F7`. |
| **F9-LOW-04** | `A2` | [subcommands/__init__.py](file:///D:/monika/src/monika/interfaces/cli/subcommands/__init__.py#L64-L186), [cli/plugins.py](file:///D:/monika/src/monika/interfaces/cli/plugins.py#L58), [cli/context.py](file:///D:/monika/src/monika/interfaces/cli/context.py#L99) | Duplikasi 8 builder subparser, 4 `DEFAULT_API_URL`, 3 fungsi secret-masking, serta caching `console = get_console()` pada import time sebelum `--no-color`. |
| **F9-LOW-05** | `A11` | [WindowFrame.tsx](file:///D:/monika/frontend/src/components/ui/WindowFrame.tsx#L46), [OverlaysTab.tsx](file:///D:/monika/frontend/src/components/charts/indicator_studio/tabs/OverlaysTab.tsx#L16), [IndicatorStudioPopover.tsx](file:///D:/monika/frontend/src/components/charts/IndicatorStudioPopover.tsx#L86-L90), [CommandPalette.tsx](file:///D:/monika/frontend/src/components/ui/CommandPalette.tsx#L79-L91) | `WindowFrame` kehilangan setter `isCollapsed`; `OverlaysTab` tidak punya toggle WMA meski didukung; `IndicatorStudioPopover` tidak mereset `scope` ke `'global'` untuk simbol non-override; `CommandPalette` menduplikasi `nav-terminal`. |
| **F9-LOW-06** | `A4` | [dashboard/api.py](file:///D:/monika/src/monika/interfaces/dashboard/api.py#L114), [:465](file:///D:/monika/src/monika/interfaces/dashboard/api.py#L465), [routes/__init__.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/__init__.py#L66-L75), [system.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/system.py#L128) | `load_dotenv()` di import-time `api.py`; fallback legacy path `trading-agent/logging_observability/...`; duplikasi 3 nama router di `__all__`; unused imports di 6 file `trading_endpoints/`; `%APPDATA%` hardcoded mengabaikan `MT5_COMMON_FILES_PATH`. |
| **F9-LOW-07** | `A8` | [websocket.py](file:///D:/monika/src/monika/interfaces/dashboard/routes/websocket.py#L358-L391), [useWebSocket.ts](file:///D:/monika/frontend/src/hooks/useWebSocket.ts#L157-L170) | `TokenCoalescingBuffer` memanggil `asyncio.get_event_loop().time()` yang deprecated (gunakan `asyncio.get_running_loop().time()`); `useWebSocket` terus mengulang reconnect selamanya pada close code `1008` (unauthorized) tanpa batas percobaan. |
| **F9-LOW-08** | `A8` | [voice_handler.py](file:///D:/monika/src/monika/interfaces/telegram/voice_handler.py#L235), [bot.py](file:///D:/monika/src/monika/interfaces/telegram/bot.py#L77) | `VoiceHandler` memutasi `update.message.text = transcript` (gagal pada objek PTB immutable); `_BoundedChatAgentsDict` memakai FIFO insertion-order, bukan LRU (`OrderedDict.move_to_end`). |
| **F9-LOW-09** | `A6` | [cli/theme.py](file:///D:/monika/src/monika/interfaces/cli/theme.py#L82), [cli/chat/theme.py](file:///D:/monika/src/monika/interfaces/cli/chat/theme.py#L33-L44), [cli/analysis_tree.py](file:///D:/monika/src/monika/interfaces/cli/analysis_tree.py#L1-L50) | `LEDGER_BOX` dan `ICONS` membekukan `MONIKA_ASCII_ONLY` saat import time; `chat/theme.py` menghardcode Unicode glyph alih-alih `formatters.glyph()`. |
| **F9-LOW-10** | `A5` | [tui_app/dashboard.py](file:///D:/monika/src/monika/interfaces/cli/tui_app/dashboard.py#L136), [cli/commands/__init__.py](file:///D:/monika/src/monika/interfaces/cli/commands/__init__.py#L55-L100), [cli/commands/eval_ctrl.py](file:///D:/monika/src/monika/interfaces/cli/commands/eval_ctrl.py#L1-L57) | `TradingDashboard.__init__` memutasi atribut kelas `TradingDashboard.CSS`; `_cmd_eval` tidak tercantum di `__all__` dan shell completion `main.py:377`; `eval_ctrl.py` menghardcode fallback model `"gemini-3-flash"`. |

---

## 5. Daftar Modul *Orphan*, *Dead Code*, dan Duplikat — Matriks Disposisi Forensik (`WIRE` / `EXTRACT` / `DELETE`)

> **Pembaruan Pasca-Investigasi Baris-per-Baris (37 Target)**: Seluruh modul orphan, shim, dan unwired di Fase 9 telah dibaca 100% baris-per-baris dan divalidasi silang terhadap seluruh pemanggil aktif (`src/`, `scripts/`, `tests/`, `frontend/`). Setiap modul yang terbukti memberikan nilai tambah nyata dipertahankan melalui **`WIRE`** (5 target) atau **`EXTRACT / CONSOLIDATE`** (8 target), sedangkan stub palsu, duplikat, dan boilerplate mati ditetapkan **`DELETE`** (24 target) beserta checklist migrasi blast-radius lengkap di `implementation_plan.md`.

### 5.1 Modul Python *Orphan / Unwired* (22 File + 1 Unwired Handler — 2.866 LOC)
| # | File | LOC | Disposisi & Justifikasi Forensik |
| ---: | :--- | ---: | :--- |
| 1–6 | `src/monika/interfaces/telegram/routers/{__init__,admin_router,market_router,quant_router,risk_router,trading_router}.py` | 369 | **`DELETE`** — 100% dekomposisi palsu dengan stub `"status": "success"` bohongan; diganti controller komposisi nyata di Wave 6 (`test_architecture_parity.py:364` diperbarui). |
| 7 | `src/monika/interfaces/gateway/acp_server.py` | 541 | **`WIRE & HARDEN`** — Implementasi nyata Agent Client Protocol (JSON-RPC 2.0 stdio ke `UnifiedAgentLoop` + `ChatToolRouter`); perkeras 6 bug (`_stdout_lock`, `ThreadPoolExecutor`, `enable_permission_prompts=True`, `cwd` confinement, auth lockout, `AgentRuntimeFacade`) lalu sambungkan sebagai `monika acp`. |
| 8 | `src/monika/interfaces/gateway/delivery_ledger.py` | 377 | **`EXTRACT & MIGRATE → DELETE ORPHAN`** — Tabel ORM kanonik `delivery_records` sudah ada di DB (`0006`/`0007`); ekstrak `extract_flood_wait`, idempotency SHA-256, & dead-letter ke `DeliveryLedgerPort` + `SqlAlchemyDeliveryLedgerRepository`, sambungkan ke `AgentNotifier` & `TelegramBot`, lalu hapus file SQLite liar ini. |
| 9 | `src/monika/interfaces/gateway/omnichannel_router.py` | 146 | **`EXTRACT → DELETE ORPHAN`** — Ekstrak `SessionSource` + `build_session_key()` ke `core/streaming/session_keys.py` (menyelesaikan `F9-HIGH-10` & `F9-CRIT-09`/`10`), lalu hapus class stub `OmnichannelRouter` & duplikat fence balancer. |
| 10 | `src/monika/interfaces/gateway/turn_lease.py` | 140 | **`CONSOLIDATE ONTO CORE → DELETE ORPHAN`** — Gunakan `core/streaming/streaming_lease.py` (`StreamWriterLeaseCoordinator`) yang jauh lebih aman untuk serialisasi turn per-sesi di `TelegramBot`, `/ws/agent-chat`, `/v1/chat/completions`, & `AcpServer`; hapus duplikat inferior ini. |
| 11 | `src/monika/interfaces/gateway/stream_consumer.py` | 126 | **`DELETE`** — Duplikat inferior dari `omnichannel_streamer.py` & `core/streaming/stream_scrubber.py`. |
| 12 | `src/monika/interfaces/gateway/bot_loop_guard.py` | 115 | **`EXTRACT & HARDEN`** — Pindahkan ke `core/streaming/bot_loop_guard.py` (`time.monotonic`, `blake2b`, LRU 1024, kill-switch bypass) lalu sambungkan ke `TelegramBot` & `/v1/chat/completions`. |
| 13 | `src/monika/interfaces/gateway/channel_router.py` | 100 | **`DELETE`** — Toy `"[Echo]"` router tanpa caller produksi. |
| 14 | `src/monika/interfaces/gateway/platform_base.py` | 56 | **`DELETE`** — ABC kosong hanya untuk 4 adapter orphan. |
| 15–19 | `src/monika/interfaces/gateway/platforms/{__init__,discord_adapter,slack_adapter,telegram_adapter,webhook_adapter}.py` | 609 | **`EXTRACT → DELETE FOLDER`** — Ekstrak `MessageDebouncer` (dari `telegram_adapter.py`) → `core/streaming/message_debouncer.py` untuk `TelegramBot` & ekstrak `_forward_slack` SSRF-safe (~15 LOC) ke `AgentNotifier` (`telegram_notifier.py`), lalu hapus seluruh folder `platforms/` (menutup SSRF `F9-HIGH-12`). |
| 20 | `src/monika/interfaces/dashboard/log_streamer.py` | 126 | **`EXTRACT & WIRE`** — Pindahkan ke `application/services/log_stream_service.py` (kurung ke `get_logs_dir()`, re-raise `CancelledError`, redaksi wajib), sambungkan ke `GET /api/v1/system/logs`, `WS /ws/logs`, `SystemPanel.tsx`, & `monika logs --source file` (pengganti aman Web PTY untuk pemantauan log!). |
| 21 | `src/monika/interfaces/cli/width_budget.py` | 94 | **`WIRE`** — Pure stdlib responsive column allocator; sambungkan ke 4 tabel Rich CLI terpadat & TUI `DataTable` `on_resize`. |
| 22 | `src/monika/interfaces/cli/harness_audit.py` | 60 | **`WIRE`** — **Bukan orphan sejati!** Dipanggil aktif oleh `scripts/weekly_evaluation.py:24` (`-m monika.interfaces.cli.harness_audit --json`); daftarkan sebagai subcommand `monika harness-audit` sambil mempertahankan `-m`. |
| *(+1)* | `src/monika/interfaces/gateway/webhook_ingress.py` *(unwired `register_handler`)* | *(aktif)* | **`WIRE & HARDEN`** — Sambungkan `"trade_signal"`, `"close_signal"`, & `"*"` ke `WebhookSignalService` baru (proposal `TradeTrigger` + notifikasi Telegram + `LiveEventHub`, tidak pernah bypass `RiskGate`); ubah default `volume=0.01` menjadi fail-closed `None`. |

### 5.2 Shims, Duplikat & File Frontend *Orphan* (14 Target)
1. **Python Shims & Duplikat (6)**:
   - `src/monika/interfaces/telegram/chat_compaction.py` (9 LOC) -> **`DELETE`** (migrasikan 1 test ke `application.agent.chat_compaction`).
   - `src/monika/interfaces/telegram/chat_tool_router.py` (9 LOC) -> **`DELETE`** (migrasikan 14 test exact ke `application.agent.chat_tool_router`).
   - `src/monika/interfaces/telegram/chat_agent.py` (metaclass `_TelegramChatAgentMeta` & `sys.modules` proxy) -> **`CLEAN`** (hapus proxy hack; update `tests/test_god_object_decomposition_audit.py:57-72`).
   - `src/monika/interfaces/telegram/command_router.py` (`parse()` mati) -> **`REFACTOR`** menjadi SSOT `CommandRegistry` (auto-wrap `@authorized_admin_only`/`@authorized_only` + PTB registration + `/help` + keyboard builders).
   - `src/monika/interfaces/gateway/api_server.py:701-805` (fake `/ws/terminal`) -> **`DELETE`** (pertahankan `create_gateway_app()` ramping mounting `gateway_router` saja).
   - `src/monika/interfaces/cli/subcommands/__init__.py:64-186` (duplikat 8 subparser) + `cli/chat/session.py:570-577` (`is_mock`) + dead `_cmd_tui` & TUI `help` -> **`DELETE / CONSOLIDATE`**.
2. **Frontend Orphans & Duplikat (7 `DELETE` + 2 `PROMOTE/TRIM`)**:
   - **`DELETE`** (0 referensi terverifikasi di seluruh `frontend/`): `frontend/src/components/layout/Sidebar.tsx`, `ui/LedgerTable.tsx`, `ui/MetricCard.tsx`, `ui/TickerTape.tsx`, `assets/{hero.png,react.svg,vite.svg}`.
   - **`PROMOTE & TRIM`**: Promosikan `frontend/src/types/openapi.ts` menjadi SSOT penuh & **`DELETE`** `frontend/src/types/api.ts` (1.394 LOC) di Wave 4; pangkas `frontend/src/lib/chartIndicatorsClientMath.ts` (1.249 LOC -> ~120 LOC `chartWorkspaceHelpers.ts`) di Wave 5.

---

## 6. Rekomendasi Kontrak `.importlinter` & Pengujian Baru untuk Mengunci Perbaikan Fase 9

### 6.1 Kontrak `.importlinter` Baru (Contracts 16–20)
Tambahkan 5 kontrak wajib berikut ke `.importlinter` setelah remediasi Wave 3 selesai:

```ini
[importlinter:contract:16]
name = Interfaces Layer Must Never Import Infrastructure or DB/Broker Drivers
type = forbidden
source_modules =
    monika.interfaces
forbidden_modules =
    monika.infrastructure
    sqlalchemy
    sqlite3
    aiosqlite
    alembic
    MetaTrader5
    requests
    unittest

[importlinter:contract:17]
name = Dashboard Interface Isolation
type = forbidden
source_modules =
    monika.interfaces.dashboard
forbidden_modules =
    monika.interfaces.cli
    monika.interfaces.telegram
    monika.interfaces.gateway

[importlinter:contract:18]
name = Telegram Interface Isolation
type = forbidden
source_modules =
    monika.interfaces.telegram
forbidden_modules =
    monika.interfaces.cli
    monika.interfaces.dashboard
    monika.interfaces.gateway

[importlinter:contract:19]
name = Gateway Interface Isolation
type = forbidden
source_modules =
    monika.interfaces.gateway
forbidden_modules =
    monika.interfaces.cli
    monika.interfaces.dashboard
    monika.interfaces.telegram

[importlinter:contract:20]
name = CLI Interface Full Isolation
type = forbidden
source_modules =
    monika.interfaces.cli
forbidden_modules =
    monika.interfaces.dashboard
    monika.interfaces.telegram
    monika.interfaces.gateway
```
*(Catatan: `monika.interfaces.runtime_wiring` atau `monika.application.bootstrap` menjadi satu-satunya Composition Root yang merakit router/adapter.)*

### 6.2 Pengujian & Gerbang CI Wajib Baru
1. **Security & Kill-Switch Contract Suite (`tests/interfaces/test_dashboard_security_invariants.py`)**:
   - Uji `POST /api/v1/kill` berhasil `<100ms` dengan per-boot local admin auth bahkan saat DB terkunci (`asyncio.timeout(3.0)`), dan memblokir remote/VIEWER (`403`).
   - Uji static-extension bypass (`/api/v1/sessions/foo.js`, `/api/v1/traces/x.png`) **WAJIB** ditolak `401`/`403` tanpa API key!
   - Uji `POST /api/v1/uploads`, `POST /v1/chat/completions`, `PUT/DELETE /api/v1/market/chart-config`, `/ws/agent-chat` `reset_session`/`interrupt` menolak `Role.VIEWER` (`403`) dan menolak `?session_id=` milik user lain (IDOR test).
   - Uji `GET /api/v1/config/settings` menyensor `api_keys`, `gemini_api_keys`, `secrets`, `tokens` termasuk di dalam array/list!
   - Uji `POST /api/v1/webhooks/tradingview` & `/webhooks/ingress` mengembalikan **HTTP 401** pada bad HMAC / expired timestamp, **HTTP 409** pada replay meski `X-Request-Id` diganti!
   - Uji `/ws/terminal` menolak saat `MONIKA_ENABLE_WEB_PTY=false`, menolak `X-Forwarded-For` remote, dan membuktikan 0 subprocess PTY bocor setelah disconnect!
2. **Financial Safety & Paper Graduation Suite (`tests/interfaces/test_financial_safety_interfaces.py`)**:
   - Uji `POST /api/v1/orders/preview` pada `XAUUSD`, `USDJPY`, `EURUSD`, `BTCUSD` memiliki paritas 100% dengan `TradingService.preview_manual_order` (zero 1.000x drift!) + `preview_token` HMAC wajib di `/orders/submit`.
   - Uji `PUT /api/v1/config/settings`, `POST /api/v1/setup/submit`, `SetupWizard`, dan CLI `/mode live confirm` menolak mematikan `paper_trading.enabled` saat paper trades `< 50` atau WR `< 55%`!
   - Uji `POST /api/v1/positions/{ticket}/modify` memblokir pelebaran SL (monotonic guard); `POST /api/v1/actions/close-batch` dengan `profit_only`/`loss_only` menutup posisi berdasarkan `p.pnl` nyata!
   - Uji Telegram `/override`, `/trailing`, `/close`, `/emergency`, dan `VoiceSafetyGate` (termasuk `"kill"`, `"pause"`, `"close all"`) dengan Hypothesis property tests untuk menolak `NaN`/`inf`/negatif/out-of-bounds.
3. **True ADR-005 & Frontend Strictness Gate (`tests/test_api_frontend_contract.py` + `frontend`)**:
   - Assertion bahwa **100% FastAPI HTTP endpoints** mendeklarasikan `response_model` eksplisit (kecuali SPA/static/SSE stream).
   - Assertion bahwa `frontend/src/types/openapi.ts` diimpor oleh `frontend/src/lib/api.ts` dan `frontend/src/types/api.ts` sudah dipensiunkan, serta `tsc -b` lulus dengan `"strict": true` dan `oxlint` 0 error.
   - Uji paritas Playwright/Vitest untuk `BacktestPanel` (tidak dikali 100x), `SignalsTriggersPanel` (tidak fabrikasi 100% executed), `RiskPanel` (offline = `UNVERIFIED`, Halt button permanen), dan `CandlestickChart` (render `indicator_series` backend tanpa destroy-on-tick).
4. **Gate 11 Production-Parity Simulation**:
   - Jalankan skrip simulasi end-to-end (`FastAPI TestClient`/`httpx.AsyncClient` + `SimulatedBrokerAdapter` + SQLite WAL temp DB) memverifikasi alur penuh: Preview -> Submit Order -> RiskGate -> Modify SL -> Partial Close -> Batch Close -> Emergency Kill -> Resume (`--clear-kill-switch`) di semua permukaan (API, CLI, TUI, Telegram) dengan **0 orphaned orders, 0 leaked PTY/tasks, 0 unhandled exceptions**.
