# LAPORAN AUDIT ARSITEKTUR FORENSIK — FASE 5: INFRASTRUCTURE LAYER II
# (LLM Providers, Multi-Tier Auth/Credentials, Rate Limiters, Data Ingestion/Scrapers, MCP, Sandboxes, Browser, LSP & ML `TimesFM`)

> **Tanggal Audit**: 2026-11-20 | **Commit Baseline**: `db195f1d` (`main`, post-remediasi Fase 1–4)
> **Peran Auditor**: Hostile Principal AI Infrastructure, Security & Data Engineering Auditor (Zero-Trust Forensic Mode)
> **Cakupan Verifikasi**: **100% Direct File Inspection** — **189 file Python (51.847 LOC)** + **1 file Non-Python** (`src/monika/infrastructure/data_ingestion/data/sessions/twitter_quarantined.json`, 29 bytes) = **190 file** across 11 subpaket (`providers/`, `llm/`, `api/`, `auth/`, `credentials/`, `data_ingestion/`, `mcp/`, `sandboxes/`, `browser/`, `lsp/`, `ml/`) + **12 file lintas-layer terkait** (`application/` kompresor/shims, `interfaces/dashboard/pty_bridge.py`, `core/analytics/pricing.py`, `application/benchmark/model_registry.py`, `scripts/antigravity_bridge_server.py`, `scripts/timesfm_sidecar.py`). **Zero sampling.**

---

## 1. Executive Summary & Vonis Bahasa Awam untuk Pemilik (Owner Verdict)

### 1.1 Vonis Jujur & Langsung untuk Pemilik

> [!CAUTION]
> **BELUM LAYAK UNTUK PRODUKSI LIVE / UNATTENDED TRADING (NO-GO FOR UNATTENDED LIVE OPERATION)**
> Meskipun seluruh pemeriksaan CI standar (`ruff check`, `pyright`, `lint-imports`, `generate_ast_docs.py --check`, dan **463 unit test Fase 5**) seluruhnya berstatus **HIJAU**, investigasi forensik baris-per-baris terhadap 100% dari 189 file Python Fase 5 membuktikan bahwa **lapisan AI Infrastructure, Keamanan Sandbox/Browser/MCP, dan Data Ingestion Monika mengandung celah keamanan serius (*Local File Read*, *SSRF*, *Secret Exfiltration Oracle*, *Command/Tool Escape*), cacat keselamatan finansial *fail-open* (budget governor bocor, data makro/VIX/TimesFM palsu), *runtime split-brain*, serta 30 modul *orphan/shim* mati dan 24 pelanggaran layer Clean Architecture yang tersembunyi dari linter.**

Dalam bahasa sehari-hari untuk pemilik (non-engineer), inilah 7 risiko paling berbahaya yang bisa terjadi jika Monika dibiarkan berjalan otonom hari ini:

1. **Browser Headless Bisa Membaca File Rahasia Lokal & Menembus Proxy Ke `localhost` (Celah Keamanan Kritis)**:
   - [playwright_controller.py#L103-L123](file:///D:/monika/src/monika/infrastructure/browser/playwright_controller.py#L103-L123) tidak membatasi skema URL (`file://`, `javascript:`, `data:`, `chrome://` diterima mentah oleh `page.goto()`), bahkan ada unit test yang *melindungi* akses `file://` tersebut! Lebih parah lagi, Chromium tidak diberi flag `--proxy-bypass-list=<-loopback>`, sehingga request ke `127.0.0.1` / `localhost` (Dashboard API `:8000` atau TimesFM sidecar `:8002`) **melewati `SSRFEnforcingProxy` sepenuhnya**.
2. **Server MCP Bawaan & PTY Interaktif Memiliki Celah Kebocoran Rahasia & Pelarian Sandbox (*Tool/Shell Escape*)**:
   - [filesystem_server.py#L148-L210](file:///D:/monika/src/monika/infrastructure/mcp/servers/filesystem_server.py#L148-L210) dan [excel_server.py#L130-L152](file:///D:/monika/src/monika/infrastructure/mcp/servers/excel_server.py#L130-L152) memanggil `os.path.expandvars()` pada path input — penyerang/prompt injection cukup mengirim `%OPENAI_API_KEY%` dan pesan `FileNotFoundError` akan **memuntahkan isi rahasia tersebut secara plaintext**. `fs_search_files` bahkan memindai `.env`/`settings.yaml`/`vault.enc` tanpa filter, dan `local_market_fs` (yang didokumentasikan *read-only*) ternyata mengekspos `fs_write_file`!
   - [dispatcher.py#L56-L70](file:///D:/monika/src/monika/infrastructure/mcp/dispatcher.py#L56-L70) hanya memblokir 7 nama tool, sehingga klien MCP eksternal tetap dapat memanggil `terminal_interactive_open/send`, `computer_use`, `process_manage`, `place_order`, dan `execute_order`! Sementara [pty_bridge.py#L152-L201](file:///D:/monika/src/monika/infrastructure/sandboxes/pty_bridge.py#L152-L201) meneruskan input berawalan `\x1b` langsung ke stdin tanpa dicek `TerminalGuard`, dan [sqlite_server.py#L122-L131](file:///D:/monika/src/monika/infrastructure/mcp/servers/sqlite_server.py#L122-L131) memakai `.split()` yang mudah ditembus `;ATTACH` atau komentar SQL.
3. **Rem Anggaran AI (*Budget Governor*) Bocor di Tiga Tempat & Terbalik pada Langganan Flat-Rate**:
   - [fallback_wrapper.py#L235-L245](file:///D:/monika/src/monika/infrastructure/providers/fallback_wrapper.py#L235-L245) gagal terbuka (*fail-open*) saat *cold boot* (`_cached_pause_state = None`), mengabaikan bucket `"general"`, dan mengembalikan `False` jika ada error. `max_cost_per_call` ([L360-L374](file:///D:/monika/src/monika/infrastructure/providers/fallback_wrapper.py#L360-L374)) hanya mencetak peringatan dan **tidak pernah memblokir panggilan mahal**. [gemini_provider.py#L248-L250](file:///D:/monika/src/monika/infrastructure/providers/gemini_provider.py#L248-L250) diam-diam jatuh ke `paid_api_key` tanpa cek budget pause. Sebaliknya, langganan flat-rate `codex` dan `claude_agent` justru **diblokir saat budget pause** karena lupa dimasukkan ke daftar gratis `pricing.py`!
   - Lebih berbahaya lagi: saat semua model fallback gagal di `run_tool_agent`, [fallback_wrapper.py#L1134-L1140](file:///D:/monika/src/monika/infrastructure/providers/fallback_wrapper.py#L1134-L1140) mengembalikan `MockResponse` palsu bertuliskan `"All fallback models failed"`, dan pada panggilan Decision Model fallback ([L1239-L1243](file:///D:/monika/src/monika/infrastructure/providers/fallback_wrapper.py#L1239-L1243)) sistem **mengarang angka kepercayaan `_confidence = 0.85` & `_is_high_confidence = True`!**
4. **Sinyal Prediksi `TimesFM` & Data Pasar (`VIX`, `FedWatch`, `FearGreed`, `News/Calendar`) Diam-Diam Memalsukan Data atau Membisu Saat Mati**:
   - [timesfm_engine.py#L412-L496,L614-L730](file:///D:/monika/src/monika/infrastructure/ml/timesfm_engine.py#L412-L496) mengimpor `unittest.mock.MagicMock` di kode produksi (`L615`), tidak menyaring `NaN`/`Inf` sehingga bisa menulis JSON `NaN` korup ke database, tidak memeriksa monotonisitas kuantil (`q10 <= q50 <= q90`), dan **menyimpan ramalan GARCH palsu (`is_fallback=True`) ke DB yang kemudian dipakai `RiskGate`, `PositionSizing`, `SignalArbitrator`, dan `TrailingStopManager` tanpa pernah memeriksa `is_fallback`!**
   - [cme_fedwatch.py#L291](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/macro/cme_fedwatch.py#L291) memakai fallback hardcode suku bunga Fed `5.25%` (`0.0525`); [fear_greed.py#L48](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/fear_greed.py#L48) mengarang nilai `50` saat simulasi; [vix_mt5.py#L48-L68](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/vix_mt5.py#L48-L68) memanggil 5 fungsi MT5 sinkron di dalam `async def` tanpa cek `> 0`/`isfinite` dan melabeli waktu server broker sebagai UTC; [rss_base.py#L74-L148](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/news/rss_base.py#L74-L148) & [calendar_finnhub.py#L139-L166](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/calendar/calendar_finnhub.py#L139-L166) mengembalikan `[]` diam-diam saat HTTP error 4xx/5xx sehingga `ScraperRunner` tidak pernah tahu feed berita/kalender mati dan **jendela blackout berita `RiskGate` menjadi buta**.
5. **Bug Failover Kritis di `error_taxonomy.py`, `credential_pool.py`, `openai_provider.py`, `opencode_provider.py` & `gemini_rate_limiter.py`**:
   - **7 dari 17 error domain trading** (`OFF_QUOTES`, `MARGIN_CALL_RISK`, `INSUFFICIENT_MARGIN`, `BROKER_DISCONNECTED`, `MARKET_DATA_STALE`, `MARKET_CLOSED`, `PRICE_SLIPPAGE_EXCEEDED`) di [error_taxonomy.py#L127-L202](file:///D:/monika/src/monika/infrastructure/credentials/error_taxonomy.py#L127-L202) lupa dimasukkan ke `is_trading_domain` dan `NO_FAILOVER`, sehingga error broker/margin dianggap error LLM!
   - [openai_provider.py#L396-L410](file:///D:/monika/src/monika/infrastructure/providers/openai_provider.py#L396-L410) mereset `extra_fields = {}` di **setiap chunk stream**, menghapus `thought_signature` Gemini/Antigravity/OpenRouter sebelum turn selesai.
   - [gemini_rate_limiter.py#L233-L312](file:///D:/monika/src/monika/infrastructure/llm/rate_limiting/gemini_rate_limiter.py#L233-L312) menghitung konsumsi kuota harian Flash **tepat 2x lipat** dan menimpa counter antar-API key di DB.
   - 5 driver LLM utama (`anthropic`, `openai`, `gemini`, `groq`, `typesafe`) menelan error `401/402/403/429/5xx` dan mengembalikan `None`, membutakan `FallbackClientWrapper` & `ProviderCircuitBreaker`.
6. **Split-Brain `sys.modules` & Arsitektur Tambal Sulam (4 `credential_pool.py`, 13+1 Kompresor, 30 Modul Orphan, 24 Pelanggaran Layer)**:
   - [api/__init__.py#L6-L9](file:///D:/monika/src/monika/infrastructure/api/__init__.py#L6-L9) memanipulasi `sys.modules[__name__]` sehingga seluruh 8 file shim di `api/` tidak pernah dieksekusi, melainkan **mengeksekusi ulang modul `llm/rate_limiting/*` dua kali** — memecah `_CIRCUIT_BREAKER` dan seluruh rate limiter menjadi 2 singleton terpisah di RAM!
   - Terdapat **13+1 modul kompresor konteks/prompt** yang saling tumpang tindih dan **24 pelanggaran Clean Architecture** (`19` import langsung `infrastructure -> application` + `5` penyelundupan `importlib.import_module`) yang lolos karena `.importlinter` Contract 8–9 hanya mengunci subpaket Fase 4.
7. **Kualitas Test Suite Tidak Merata (25 File Tanpa Test & Test Theater)**:
   - **25 dari 171 file non-`__init__` Fase 5 tidak memiliki satu pun unit test** — termasuk 4 dari 5 server MCP (`sqlite_server`, `fetch_server`, `excel_server`, `google_sheets_server` = 1.225 LOC), `sandboxes/docker_backend.py`, `vix_mt5.py`, `fear_greed.py`, `bps_stats.py`, `eia_oil_inventory.py`, dan `credit_balance_tracker.py`. Sementara beberapa test lama justru mem-mock seluruh metode internal unit yang diuji atau menjaga file shim mati (`infrastructure/api/*`, `bond_yields_yfinance.py`) tetap hidup.

---

### 1.2 Baseline Quality Gates (Diobservasi Langsung pada Sesi Audit)

| # | Gate / Pemeriksaan | Perintah Verifikasi | Hasil Verbatim | Status |
|---|---|---|---|---|
| 1 | Ruff Lint (Fase 5 scope) | `venv\Scripts\python.exe -m ruff check src/monika/infrastructure/{providers,llm,api,auth,credentials,data_ingestion,mcp,sandboxes,browser,lsp,ml}` | `All checks passed!` (Exit 0) | PASS |
| 2 | Pyright Type Check (Fase 5 scope) | `npx pyright src/monika/infrastructure/{providers,llm,api,auth,credentials,data_ingestion,mcp,sandboxes,browser,lsp,ml}` | `0 errors, 0 warnings, 0 informations` (Exit 0) | PASS |
| 3 | Import Linter (10 kontrak) | `venv\Scripts\lint-imports.exe` | `Analyzed 1756 files, 12832 dependencies. Contracts: 10 kept, 0 broken.` (Exit 0) | PASS *(kontrak bocor untuk Fase 5!)* |
| 4 | AST Docs Sync | `venv\Scripts\python.exe scripts/generate_ast_docs.py --check` | `[OK] AST documentation (INDEX.md & STRUCTURE.md) is 100% in sync.` (Exit 0) | PASS |
| 5 | Pytest Fase 5 Targeted | `venv\Scripts\python.exe -m pytest tests/provider tests/providers tests/llm tests/auth tests/mcp tests/scrapers tests/data_sources tests/unit/infrastructure/providers -q -m "not live and not network"` | `463 passed in 67.17s (0:01:07)` (Exit 0) | PASS *(25 file 0 test + Test Theater!)* |
| 6 | **Forensic AST & Runtime Split-Brain Probe** *(Audit Probe)* | `venv\Scripts\python.exe scratch/forensic_scan_fase_5.py` + probe `sys.modules` | **189 file Python (51.847 LOC) + 1 JSON**; **19 direct `infra->app` + 5 `importlib` smuggling**; **30 zero-prod-caller files**; **`m_api is m_rl == False`** pada 8/8 submodul `api/` | **FAIL (CRITICAL)** |

---

### 1.3 Rekonsiliasi Sensus 100% Cakupan Fase 5

Kontrak `.audit_10_fase.md` mencatat target **189 file Python (~51.743 LOC) + 1 file JSON (`twitter_quarantined.json`)**. Sensus disk aktual pada commit `db195f1d` menemukan **tepat 189 file Python (51.847 LOC) + 1 file JSON (29 bytes) = 190 file** (catatan minor struktur `data_ingestion/`: di disk terdapat `1` `__init__.py` + `40` file di `scrapers/` + `26` file di `sources/` = `67` file Python, sama persis totalnya dengan `67` di kontrak):

| Subpaket (`src/monika/infrastructure/...`) | Files (`.py`) | Non-Py | LOC | CRLF | God ($\ge 800$) | 0-Prod (Non-Init) | Direct `infra->app` | `importlib` Calls | `sys.modules` | Broad `except` | Silent `except` | Raw HTTP Files | Block in `async` (AST) | Suppressions |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `providers/` | 36 | 0 | 19.150 | 5 | 10 | 3 | 2 | 5 *(semua ke `app`!)* | 0 | 109 | 55 | 2 | 0* | 1 |
| `llm/` (root 30 + `rate_limiting/` 9) | 39 | 0 | 9.418 | 4 | 1 | 7 | 6 | 0 | 0 | 50 | 28 | 3 | 0* | 0 |
| `api/` | 9 | 0 | 191 | 0 | 0 | 8 | 0 | 0 | 7 | 0 | 0 | 0 | 0 | 0 |
| `auth/` | 5 | 0 | 1.996 | 0 | 0 | 1 | 0 | 0 | 0 | 21 | 11 | 3 | 1 | 0 |
| `credentials/` | 3 | 0 | 1.549 | 0 | 1 | 0 | 0 | 0 | 0 | 1 | 1 | 0 | 0 | 0 |
| `data_ingestion/` (root 1 + `scrapers/` 40 + `sources/` 26) | 67 | 1 | 12.482 | 8 | 0 | 1 | 0 | 0 | 0 | 204 | 122 | 16 | 3* | 0 |
| `mcp/` (root 10 + `servers/` 6) | 16 | 0 | 3.751 | 2 | 1 | 8 *(5 via `-m`)* | 11 | 0 | 0 | 47 | 16 | 2 | 0* | 0 |
| `sandboxes/` | 7 | 0 | 1.129 | 2 | 0 | 2 | 0 | 0 | 0 | 27 | 19 | 0 | 0* | 0 |
| `browser/` | 3 | 0 | 572 | 0 | 0 | 0 | 0 | 1 (`playwright`) | 0 | 11 | 10 | 0 | 0 | 0 |
| `lsp/` | 2 | 0 | 763 | 0 | 0 | 0 | 0 | 0 | 0 | 12 | 7 | 0 | 0* | 0 |
| `ml/` | 2 | 0 | 846 | 0 | 1 | 0 | 0 | 2 (`torch`,`timesfm`) | 0 | 13 | 7 | 1 | 0* | 0 |
| **TOTAL FASE 5** | **189** | **1** | **51.847** | **21** | **14** | **30** | **19** | **8 (5 smuggling)** | **7** | **495** | **276** | **27** | **4* (+12 manual)** | **1** |

*\*Catatan: Pemindai AST statis menangkap 4 panggilan blocking langsung (`time.sleep`/`urlopen`), sedangkan pembacaan manual langsung menemukan **12+ panggilan blocking tersembunyi lainnya** di dalam `async def` (5 panggilan sync `mt5.*` di `vix_mt5.py`, `os.walk` & `read_text` di `lsp_service.py`, `sqlite3`/`rglob`/`openpyxl`/`urllib` sinkron di 4 `mcp/servers/*`, `SessionDbWal`/`fts.search` di `mcp/server.py`, `tempfile.mkdtemp`/`shutil.rmtree` di `claude_agent_provider.py`, `stat()`/`open()` di `pricing_catalog.py`, dan `stat()` di `event_bridge.py`).*

---

## 2. Scorecard 12 Dimensi Audit Wajib (A1–A12)

*(Selaras dengan Matriks 12 Dimensi Audit di `.audit_10_fase.md` Bagian 3)*

| Dimensi | Skor | Grade | Ringkasan Temuan Empiris Utama |
|---|---:|---|---|
| **A1. Kemurnian Layer & Clean Architecture** | **3.0 / 10** | **D-** | **19 pelanggaran langsung `infrastructure -> application`** (`mcp/` 11x, `llm/` 6x, `providers/` 2x) + **5 penyelundupan `importlib.import_module`** ke `monika.application.*` (`anthropic_provider`, `base_provider` 2x, `fallback_wrapper` 2x) + **5 file produksi menginspeksi/mengimpor `unittest.mock`** (`timesfm_engine.py`, `anthropic_provider.py`, `structured_fallback.py`, `cftc_cot.py`, `fred_treasury_yield.py`) + coupling privat lintas paket (`pty_bridge -> mcp.client._PopenStdioProcess`). Semua lolos karena `.importlinter` Contract 8–9 hanya mencakup Fase 4. |
| **A2. Deteksi Patchwork, Duplikasi & Subsistem Paralel** | **3.0 / 10** | **D-** | **4 file `credential_pool.py`** (dengan kolisi alias `CredentialPool` di `llm/` vs `credentials/`), paket duplikat **`infrastructure/api/` (9 file)** yang justru memecah singleton via `sys.modules[__name__]`, **13+1 modul kompresor konteks/prompt** yang saling tumpang tindih dengan 4 skema OHLCV berbeda, 3 registry model, 3 error classifier (`error_taxonomy`, `provider_failover_classifier`, `error_classifier`), 2 `CircuitBreaker` (`providers/` vs `sources/`), 2 `pty_bridge`/`pty_query_responder`, 8 loop `run_stdio()` copy-paste di `mcp/`, serta duplikasi `timesfm_engine.py` vs `timesfm_sidecar.py`. |
| **A3. Kebenaran Wiring, DI & Integrasi End-to-End** | **4.0 / 10** | **D** | Singleton global tak terkunci di `ProviderCircuitBreaker`, `FallbackClientWrapper`, `GeminiProvider`, `ContextTracker` (import-time `load_settings()`), `LspService` (import-time `os.getcwd()`), `TimesFMEngine.__init__()` (spawning autospawn thread di 13 read-only caller!). Split-brain CLI `monika mcp-serve` melewati `MonikaMcpDispatcher`; `llm_factory._split_provider_prefix` gagal memisahkan `antigravity/`; `provider_registry._create_ollama` membuang `base_url`/`temperature`/`api_key`; `FallbackClientWrapper` memutasi `self.fallbacks` in-place sehingga `clear_overrides()` rusak; `BaseScraper` vs `ProfileReaper` beda root direktori (`os.getcwd()` vs `DATA_DIR`). |
| **A4. Orphan Modules, Dead Code & Artefak Runtime Nyasar** | **3.5 / 10** | **D** | **30 file non-`__init__` memiliki 0 production caller Python** (`25` benar-benar dead/orphan/shim + `5` `mcp/servers/*` yang di-spawn via `-m`), total ~2.750+ LOC dead weight (`api/*`, `backend_identity`, `error_classifier`, `provider_profile`, `llm/credential_pool`, `llm/rate_limiting/credential_pool`, `llm/context_compressor`, `llm/prompt_assembler`, `llm/prompt_caching`, `llm/deferred_dispatcher`, `llm/prompt_ab_test`, `llm/semantic_cache`, `auth/claude_oauth`, `bond_yields_yfinance`, `mcp/{event_bridge,mcp_serve,oauth_handler}`, `sandboxes/{docker_backend,worktree_manager}`, ditambah dead methods seperti `fetch_openrouter_pricing_async`, `_get_benchmark_document_text`). Artefak runtime **`twitter_quarantined.json`** terkomit di dalam `src/monika/infrastructure/data_ingestion/data/sessions/`. |
| **A5. Anti-Patterns, God Objects & Code Smells** | **4.0 / 10** | **D** | **14 God files ($\ge 800$ LOC)** mencapai **16.404 LOC (31,6% dari seluruh Fase 5)**, termasuk 10 file di `providers/` (65% subpaket) dipimpin `capabilities_catalog.py` (1.590), `gemini_provider.py` (1.497), `openai_provider.py` (1.497), `opencode_provider.py` (1.456), `context_compaction.py` (1.452), `base_provider.py` (1.423), `fallback_wrapper.py` (1.423). **495 broad `except Exception` (276 silent)**, **21 file CRLF**, 1 `# type: ignore[arg-type]` (`claude_agent_provider.py:387`), `load_dotenv()` saat import (`gemini_provider.py:35`), dan `os.environ["SSL_CERT_FILE"]` mutation saat import (`http_retry.py:21`). |
| **A6. Inkonsistensi, Kontradiksi & Drift (PRD / Designs / Config)** | **4.0 / 10** | **D** | `opencode_provider.py:437` default `plan="go"` (gratis) melanggar kontrak fail-closed paid di `subscription_providers_overhaul.md`; `antigravity_bridge_server.py:111` mengubah `BUSY_WAIT_SEC` menjadi `120.0s` (vs `2.0s` di spec & PRD FR-6.3); `playwright_controller.py` & `browser_session_tools.py` masih mengizinkan `file://` (melanggar larangan SOTA spec); `McpServerConfig` (`extra="forbid"`) menolak 4 field yang dibaca `mcp/client.py`; `local_market_fs` diklaim *read-only* di `settings.example.yaml` namun mengekspos `fs_write_file`; `claude_oauth.py` masih menyimpan spoofing `axios/1.7.9`. |
| **A7. Mechanical Fortress, Presisi Finansial & Fail-Closed** | **3.0 / 10** | **D-** | **Kegagalan Fail-Closed Sistemik**: 7 trading error di `error_taxonomy.py` fail-open (`should_failover=True`); budget governor fail-open 3 lapis (`fallback_wrapper`, `gemini_provider` paid fallback, `max_cost_per_call` hanya warn) + `codex`/`claude_agent` salah diblokir; `TimesFMEngine` menulis `NaN`/non-monotonic quantiles & GARCH `is_fallback=True` yang tak pernah dicek `RiskGate`/`SignalArbitrator`; `cme_fedwatch.py` hardcode `0.0525`; `fear_greed.py` mengarang `50`; `fallback_wrapper` mengarang `_confidence=0.85` & `MockResponse` palsu; `rss_base`/`calendar_finnhub` menyembunyikan outage dari blackout `RiskGate`; `coinglass_funding` menyamakan `open_interest_usd == open_interest_coins`; `mcp/server.py` melaporkan `risk_pct` sebagai `volume`; `base_provider` double-subtract token cache & flip `is_paid=False`; `gemini_rate_limiter` double-count RPD 2x. |
| **A8. Konkurensi `asyncio`, Lifecycle Task & Memori 24/7** | **3.5 / 10** | **D** | **27+ modul bypass `HttpClientFactory`** (`0/25` di `sources/`, `1/40` di `scrapers/`); `oauth_store.py` `while True: msvcrt.locking` tak bisa di-cancel dalam `to_thread`; `lsp_service.py` tidak pernah menguras `stderr` (deadlock >4KB) + `os.walk` sinkron; `vix_mt5.py` 5 panggilan MT5 sinkron di `async def`; `streaming.py` menelan `CancelledError` & memotong frame EOF terakhir; `fxssi`/`myfxbook` meninggalkan thread Chromium zombie saat timeout; `mcp/client.py` membocorkan subprocess saat handshake gagal; `ProviderCircuitBreaker` *thundering herd* di `HALF_OPEN`; `DataFeedCircuitBreaker` lock hanya di 1 method; dict tak berbatas di `_CIRCUIT_BREAKER`, `_daily_counts`, `_states`, `_last_warmed_at`, `PlaywrightBrowserController._pages`, `LspService._opened_files`. |
| **A9. Keamanan, Sandboxing, Otentikasi & Rahasia** | **2.5 / 10** | **F** | **Dimensi Terburuk Fase 5**: Browser `file://` LFI + bypass proxy Chromium loopback (`127.0.0.1`); `os.path.expandvars()` secret oracle di `filesystem_server.py` & `excel_server.py`; `fs_search_files` bypass blocklist + write-RCE; `MonikaMcpDispatcher` 7-tool denylist mengekspos PTY/CUA/order tools; `PtySession` `\x1b` bypass `TerminalGuard`; `LocalTerminalBackend` `shell=True` + Win32 Job breakaway race; `sqlite_server.py` `.split()` bypass (`;ATTACH`/PRAGMA); `fetch_server.py` & `web_reader.py` browser DNS-rebinding SSRF + OOM; `google_sheets_server.py` Drive `q` injection + path traversal + 8 `requests` tanpa timeout; `ssrf_proxy.py` request smuggling (`Transfer-Encoding` stripped); `LspService` workspace escape + warisan secret env; `rss_marketwatch.py` cleartext `http://`; `0/41` scrapers pakai `ssrf_guard`; `nine_router_provider` `Popen(..., shell=True)`; `oauth_handler.py` CSRF + XSS + plaintext token; `worktree_manager.py` git `-` flag injection + `%TEMP%` `rmtree`; `timesfm_sidecar` tanpa auth/bounds. |
| **A10. Persistensi, Skema & Paritas Wire Protocol** | **4.0 / 10** | **D** | `openai_provider` menghapus `thought_signature` setiap chunk stream; `opencode_provider` merusak replay tool OpenAI di 2 dari 4 dialek & melewati `StreamConfig`/`max_tokens`; `anthropic_provider` crash pada tuple system prompt saat repair & memaksa ceiling `64000`; `gemini_protocol` merusak enum integer & `anyOf` menjadi `"STRING"`; `schema_normalizer` `RecursionError` tanpa deteksi siklus `$ref`; `spill_subsystem` mengabaikan `session` pemanggil & mutasi `_owner_task`; `gemini_rate_limiter` menimpa key DB antar API key; `groq`/`openrouter` menulis `_STATE_FILE` tanpa lock & pakai timezone lokal; `calendar_forexfactory`/`calendar_investing` meloloskan timestamp non-ISO/lokal. |
| **A11. Ergonomi Pemilik, Observabilitas & Hygiene** | **4.5 / 10** | **D+** | Pemilik awam disuguhi ilusi kesehatan: "TimesFM saved" padahal GARCH fallback; "0 new articles" padahal RSS/Finnhub mati total; "2x RPD usage" di dashboard; error kriptik `"401 Unauthorized"` akibat `"antigravity_local_token"` fallback; `bps_stats.py` melabeli regex web acak sebagai `"is_verified": True`; log campuran EN/ID; raw `str(exc)` tak ter-redaksi di `error_taxonomy.py` & `credit_balance_tracker.py`; 7x byte overcount di `profile_reaper.py`. |
| **A12. Kejujuran & Kualitas Test Suite Terkait** | **3.5 / 10** | **D** | **25/171 file non-init memiliki 0 test** (4 server MCP, `docker_backend`, `vix_mt5`, `fear_greed`, `eia_oil_inventory`, `bps_stats`, `credit_balance_tracker`, `openai_protocol`, `gemini_protocol`, dll.); `test_session_browser.py` secara aktif memvalidasi bug `file://`!; `test_vix_yfinance.py` (47 mock), `test_fred_treasury_yield.py` (27 mock), `test_web_reader.py` (21 mock) mem-mock metode internal & SSRF guard; 15+ file test menjaga shim/orphan mati (`infrastructure/api/*`, `bond_yields_yfinance`, `mcp_serve`, `oauth_handler`, `event_bridge`); test provider terpecah di 5 direktori (`tests/provider/` vs `tests/providers/`). |
| **SKOR KESELURUHAN FASE 5** | **3.5 / 10** | **D** | **Memerlukan remediasi keamanan P0 dan konsolidasi arsitektur komprehensif sebelum operasional unattended/live.** |

---

## 3. Investigasi Mendalam 5 Target Kritis Wajib Fase 5

### 3.1 Empat `credential_pool.py` & Paket Duplikat `infrastructure/api/` vs `infrastructure/llm/rate_limiting/`

#### A. Perbandingan 4 File `credential_pool.py`

| # | File | LOC | Peran / Kelas yang Diekspor | Non-Shim Prod Callers | Test Callers | Analisis Forensik & Vonis |
|---|---|---:|---|---:|---:|---|
| 1 | [credentials/credential_pool.py](file:///D:/monika/src/monika/infrastructure/credentials/credential_pool.py) | 659 | **KANONIK**: `CredentialPool`, `APICredentialPool = CredentialPool`, `LLMCredentialPool`, `KeyHealth`, `CredentialState`, `CredentialStatus`, `get_credential_pool()` | **4** (`bootstrap`, `embedding`, `fallback_wrapper`, `llm_factory`) | 6 | **PERTAHANKAN & PERBAIKI**: Satu-satunya SSOT, namun memiliki bug *fail-open* di `is_model_available()` (`L329-337`), `validate_entitlement()` (`L486-503`), dan `sole_credential_clamp` (`L106-111`) yang gagal bekerja saat `cooldown_seconds == 60.0` (nilai default!). |
| 2 | [llm/credential_pool.py](file:///D:/monika/src/monika/infrastructure/llm/credential_pool.py) | 18 | **SHIM BERKOLISI**: `CredentialPool = LLMCredentialPool` (`__init__(provider, keys)`) | **0** | 2 | **HAPUS**: Berbahaya — mengikat nama `CredentialPool` ke kelas `LLMCredentialPool` yang konstruktornya **tidak kompatibel** dengan `credentials.CredentialPool` (`llm_cp.CredentialPool is cred_cp.CredentialPool == False`). |
| 3 | [llm/rate_limiting/credential_pool.py](file:///D:/monika/src/monika/infrastructure/llm/rate_limiting/credential_pool.py) | 22 | **SHIM PERANTARA**: Re-export dari `credentials.credential_pool` | **0** *(hanya diimpor `api/credential_pool.py`)* | **0** | **HAPUS**: Pass-through mati tanpa caller produksi maupun test. |
| 4 | [api/credential_pool.py](file:///D:/monika/src/monika/infrastructure/api/credential_pool.py) | 23 | **SHIM TERTUTUP (*SHADOWED*)**: `sys.modules[__name__] = _canonical` | **0** | 5 | **HAPUS**: Tidak pernah dieksekusi di disk karena dibajak oleh `api/__init__.py`! |

#### B. Bukti Empiris *Split-Brain* `sys.modules[__name__]` pada `infrastructure/api/` (9 File) vs `infrastructure/llm/rate_limiting/` (9 File)

Saat kode mana pun mengimpor `monika.infrastructure.api.<mod>`, Python mengeksekusi [api/__init__.py#L6-L9](file:///D:/monika/src/monika/infrastructure/api/__init__.py#L6-L9):
```python
import sys
import monika.infrastructure.llm.rate_limiting as _canonical
sys.modules[__name__] = _canonical
```
Manipulasi ini mengubah `sys.modules["monika.infrastructure.api"].__path__` menjadi direktori `llm/rate_limiting/`. Akibatnya **seluruh 8 file `.py` di dalam `infrastructure/api/` tidak pernah dijalankan**, dan Python justru **mengeksekusi ulang setiap file `llm/rate_limiting/<mod>.py` untuk kedua kalinya** di bawah nama modul `monika.infrastructure.api.<mod>`! Probe runtime aktual pada `venv\Scripts\python.exe` membuktikan perpecahan total singleton di RAM:

| Submodul | `api/` LOC | `m_api is m_rl` | Objek yang Terpecah (`X_api is X_rl`) | Dampak Split-Brain Nyata |
|---|---:|:---:|:---:|---|
| `__init__.py` | 9 | `True` | `__path__` dibajak ke `llm/rate_limiting/` | Menonaktifkan 8 file shim di disk & memicu eksekusi ganda seluruh submodul di bawah ini. |
| `claude_rate_limiter.py` | 13 | **`False`** | `ClaudeRateLimiter`: **`False`** | Dua `_call_times` / `_token_history` / `_locks` terpisah; `pkg_rl.claude_rate_limiter` ikut tertimpa. |
| `credential_pool.py` | 23 | **`False`** | `CredentialPool`: `True` *(kebetulan karena re-export dari `credentials`)* | File `api/credential_pool.py` tetap mati di disk; 5 file test masih mengimpor jalur mati. |
| `credit_balance_tracker.py` | 13 | **`False`** | `CreditBalanceTracker`: **`False`** | Identitas kelas berbeda (`isinstance`/`issubclass` gagal). |
| `gemini_rate_limiter.py` | 21 | **`False`** | `GeminiRateLimiter`: **`False`** | `_daily_counts`, `_rpm_windows`, `_CUSTOM_QUOTAS` terbelah dua; `configure_from_settings()` terisolasi. |
| `groq_rate_limiter.py` | 27 | **`False`** | `GroqRateLimiter`: **`False`** | Dua singleton menulis file `_STATE_FILE` yang sama secara bersaing. |
| `http_retry.py` | 32 | **`False`** | `_CIRCUIT_BREAKER`: **`False`** | Dua `_CIRCUIT_BREAKER` terpisah; `test_http_retry.py` mencampur `@patch` di `api.http_retry` dan `llm.rate_limiting.http_retry`! |
| `openrouter_rate_limiter.py` | 27 | **`False`** | `OpenRouterRateLimiter`: **`False`** | 2 skrip benchmark (`scripts/benchmark_*_openrouter.py`) memakai singleton berbeda dari `openrouter_provider.py`. |
| `streaming.py` | 26 | **`False`** | `StreamResult`: **`False`** | `isinstance(StreamResult_api(), StreamResult_rl)` bernilai **`False`**. |

---

### 3.2 Sebelas+ (13+1) Modul Kompresor Konteks/Prompt & Spill yang Tumpang Tindih

Investigasi lintas-layer menemukan **13 modul kompresor/condenser (+ 1 `data_compactor.py` + 1 `spill_subsystem.py` = 15 modul)** yang berebut tugas kompresi konteks, pruning OHLCV/SMC/berita, dan *tool spilling* dengan **4 skema JSON OHLCV yang saling bertentangan**:

| # | Modul | LOC | Non-Shim Prod Callers | Test Callers | Tumpang Tindih / Cacat Utama | Vonis Arsitektur |
|---|---|---:|---:|---:|---|---|
| 1 | [application/agent/harness/context_compressor.py](file:///D:/monika/src/monika/application/agent/harness/context_compressor.py) | 1.357 | 3 app (+2 infra) | 8 | Kompresor multi-fase kanonik (`TRADING_SUMMARY_SECTIONS`, `GENERAL_CODING_RESEARCH_SECTIONS`, chart offload, boundary snap). | **PERTAHANKAN (Kanonik Orkestrator `application/`)** |
| 2 | [infrastructure/llm/context_compaction.py](file:///D:/monika/src/monika/infrastructure/llm/context_compaction.py) | 1.452 | 2 (`unified_agent_loop`, `spill_subsystem`) | 14 | God file yang bersaing langsung dengan #1; **3 pelanggaran layer `infra -> app`** (`L429,439,1334`); duplikasi OHLCV/indicator/news LFSP; `spill_tool_output` memakai path relatif CWD `"data/tool_spill"`; crash `round(raw_open, 5)` tanpa cast `float()` (`L587`); 11 silent except. | **PECAH & KONSOLIDASIKAN**: Pindahkan orkestrasi LLM summary ke #1 (`application/`), satukan pure-data LFSP ke #3, hapus disk spill CWD. |
| 3 | [infrastructure/llm/prompt_compressor.py](file:///D:/monika/src/monika/infrastructure/llm/prompt_compressor.py) | 644 | 14 | 13 | Slicer token `truncate_to_budget` + `PromptBundleCompressor`; duplikasi LFSP OHLCV/SMC/calendar; `PROTECTED_KEYS` didefinisikan **2x** di file yang sama (`L17` & `L95`); alias `ContextCompressor` berkolisi dengan #1; crash `float(x.get("high", 0.0))` bila nilai `None` (`L204`); CRLF. | **PERTAHANKAN & RAPIKAN** sebagai satu-satunya *pure-data* LFSP & budget slicer di `infrastructure/llm/`. |
| 4 | [infrastructure/llm/tool_condenser.py](file:///D:/monika/src/monika/infrastructure/llm/tool_condenser.py) | 294 | 1 (`tools/executor.py`) | 1 | Salinan ke-3 LFSP OHLCV/SMC/indicators/news dengan nama field berbeda (`period_high`/`period_open` vs `high`/`open` di #2). | **GABUNGKAN** LFSP ke #3; sisakan facade tipis `ToolObservationCondenser`. |
| 5 | [infrastructure/llm/caveman_compressor.py](file:///D:/monika/src/monika/infrastructure/llm/caveman_compressor.py) | 121 | 2 (`stage1_prefetcher`, `tools/executor`) | 7 | Minifier JSON rekursif (buang `None`/kosong & pembulatan float adaptif). Bersih dan ortogonal. | **PERTAHANKAN** (pure minifier). |
| 6 | [infrastructure/llm/llmlingua_compressor.py](file:///D:/monika/src/monika/infrastructure/llm/llmlingua_compressor.py) | 183 | 1 (`prompt_compressor.py`) | 1 | Dependensi `llmlingua` tidak ada di `pyproject.toml`/`requirements.txt`; fallback hanya filter baris berbasis keyword/digit; singleton global `_instance`/`_device`. | **SEDERHANAKAN / GABUNGKAN** heuristik fallback ke #3. |
| 7 | [infrastructure/llm/context_compressor.py](file:///D:/monika/src/monika/infrastructure/llm/context_compressor.py) | 108 | **0** | 2 | Wrapper singleton mati atas #1 yang memicu **pelanggaran layer `L16`**. | **HAPUS** |
| 8 | [infrastructure/llm/memory_compressor.py](file:///D:/monika/src/monika/infrastructure/llm/memory_compressor.py) | 103 | 1 (`cycle_scheduler.py`) | **0** | Use-case bisnis merangkum `ActivityLog` >7 hari namun tinggal di `infrastructure/llm/`; **0 unit test**; menggabungkan seluruh log tanpa batas/chunking ke 1 prompt LLM & tetap mengarsipkan kategori yang gagal diringkas. | **PINDAHKAN ke `application/analysis/memory/` + PERBAIKI & TEST** |
| 9 | [infrastructure/providers/trajectory_compressor.py](file:///D:/monika/src/monika/infrastructure/providers/trajectory_compressor.py) | 160 | 1 (`context_engine.py`) | 2 | Duplikasi head/tail preservation; **menyuntikkan `role: "system"` di tengah riwayat** (`L137-144`) dan memutasi kunci non-standar `_tail_watermark` (`L153`) ke dict wire message! | **GABUNGKAN ke #1 / HAPUS** |
| 10 | [application/agent/three_part_context_compressor.py](file:///D:/monika/src/monika/application/agent/three_part_context_compressor.py) | 331 | 1 *(hanya dari #11 yang mati!)* | 4 | Duplikasi partisi head/middle/tail di atas #1 (`_canonical_compressor`). | **HAPUS** (serap repair unik ke #1) |
| 11 | [application/agent/trajectory_compressor.py](file:///D:/monika/src/monika/application/agent/trajectory_compressor.py) | 183 | **0** | 3 | Wrapper mati yang menginstansiasi #1 dan #10 sekaligus; 0 caller produksi. | **HAPUS** |
| 12 | [application/analysis/memory/trajectory_compressor.py](file:///D:/monika/src/monika/application/analysis/memory/trajectory_compressor.py) | 213 | **0** | 3 | Pemotong dataset offline SFT JSONL (`DatasetTrajectoryCompressor`); 0 caller produksi. | **ARSIPKAN ke `scripts/` atau HAPUS** |
| 13 | [application/analysis/context/data_compactor.py](file:///D:/monika/src/monika/application/analysis/context/data_compactor.py) | 64 | **0** | 1 | Formatter tabel OHLCV kolumnar; 0 caller produksi. | **HAPUS** |
| + | [infrastructure/llm/spill_subsystem.py](file:///D:/monika/src/monika/infrastructure/llm/spill_subsystem.py) | 144 | 1 (`tool_condenser.py`) | 2 | Backend spill Postgres; mengabaikan parameter `session` pemanggil (`L62,81`) dan memutasi atribut privat `_session_lock`/`_owner_task` (`L120-128`). | **PERTAHANKAN & PERBAIKI** (satukan spill disk ke sini atau `SpillStorePort`). |

**Duplikasi Tambahan di `infrastructure/llm/`**: `prompt_tiering.py` (22 LOC, shim dari `prompt_tiers.py`), `model_capabilities.py` (24 LOC, shim dari `providers/capabilities.py`), `llm/prompt_assembler.py` (35 LOC, shim mati ke `application/`), `prompt_caching.py` (284 LOC, 0 prod caller, duplikat `CacheBreakpointManager`), `model_discipline.py` (90 LOC, kedua tuple berisi 15 family model identik), serta 3 eksperimen tak tersambung (`deferred_dispatcher.py` [hardcode `0, 0` token], `prompt_ab_test.py` [race RMW DB], `semantic_cache.py` [unbounded exact-match SHA-256]).

---

### 3.3 Pelanggaran Layer `infrastructure -> application` (19 Direct Imports + 5 `importlib` Smuggling = 24 Kasus)

Kontrak 4 `.importlinter` hanya melarang `infrastructure -> interfaces`, sedangkan Kontrak 8–9 yang baru ditambahkan pasca-Fase 4 **hanya mencakup 7 subpaket Fase 4** dan mengabaikan 11 subpaket Fase 5. Akibatnya **24 pelanggaran Clean Architecture** aktif di Fase 5 saat `lint-imports.exe` melaporkan `0 broken`:

| # | Lokasi File Infrastruktur & Baris | Mekanisme | Target Terlarang (`monika.application.*`) | Solusi Inversi Dependensi (DIP / Port) |
|---|---|---|---|---|
| 1 | [providers/openai_chat.py#L346](file:///D:/monika/src/monika/infrastructure/providers/openai_chat.py#L346) | Inline `from` | `application.agent.harness.pseudo_tool_parser.extract_pseudo_tool_calls` | Pindahkan pure parser `pseudo_tool_parser` ke `core/primitives/` atau `infrastructure/providers/`. |
| 2 | [providers/provider_registry.py#L15](file:///D:/monika/src/monika/infrastructure/providers/provider_registry.py#L15) | Top-level `from` | `application.plugins.engine.contract.{PluginCategory,PluginMetadata,TradingPlugin}` | Gunakan kontrak plugin kanonik di `core/contracts/plugin.py` (sudah ada di Fase 1!). |
| 3 | [providers/anthropic_provider.py#L44](file:///D:/monika/src/monika/infrastructure/providers/anthropic_provider.py#L44) | **`importlib`** | `application.analysis.tools.tool_executor.ToolExecutor` | Terima `tool_executor` via parameter/Port `ToolExecutorProtocol` dari `domain/ports/`. |
| 4 | [providers/base_provider.py#L958](file:///D:/monika/src/monika/infrastructure/providers/base_provider.py#L958) | **`importlib`** | `application.agent.harness.unified_agent_loop.UnifiedAgentLoop` | Inject `agent_loop_factory: AgentLoopFactoryPort` via DI / registration hook di `bootstrap.py`. |
| 5 | [providers/base_provider.py#L996](file:///D:/monika/src/monika/infrastructure/providers/base_provider.py#L996) | **`importlib`** | `application.agent.harness.unified_agent_loop.UnifiedAgentLoop` | Sama seperti #4 (`AgentLoopFactoryPort`). |
| 6 | [providers/fallback_wrapper.py#L489](file:///D:/monika/src/monika/infrastructure/providers/fallback_wrapper.py#L489) | **`importlib`** | `application.plugins.engine.engine.get_plugin_engine` | Inject optional `plugin_hook_emitter: LLMPluginHookPort` di konstruktor/registry. |
| 7 | [providers/fallback_wrapper.py#L499](file:///D:/monika/src/monika/infrastructure/providers/fallback_wrapper.py#L499) | **`importlib`** | `application.analysis.prompt.prompt_section_registry.get_prompt_section_registry` | Inject optional `prompt_registry: PromptRegistryPort` atau evaluasi di pemanggil `application/`. |
| 8 | [llm/adaptive_thinking.py#L348](file:///D:/monika/src/monika/infrastructure/llm/adaptive_thinking.py#L348) | Inline `from` | `application.analysis.tools.composite_tools.COMPOSITE_BUNDLE_TOOLS` | Terima `gathering_tools: AbstractSet[str] | None` via parameter (atau pindahkan daftar nama konstanta ke `core/primitives/constants.py`). |
| 9–11 | [llm/context_compaction.py#L429,L439,L1334](file:///D:/monika/src/monika/infrastructure/llm/context_compaction.py#L429-L439) | Inline `from` (3x) | `application.agent.harness.context_compressor` (2x), `application.analysis.prompt.prompt_compiler.PromptCompiler` | Pindahkan orkestrasi `ContextCompactionEngine` ke `application/agent/harness/` atau inject Port `ContextAnchorPort` + `PromptCompilerPort`. |
| 12 | [llm/context_compressor.py#L16](file:///D:/monika/src/monika/infrastructure/llm/context_compressor.py#L16) | Top-level `from` | `application.agent.harness.context_compressor` | **Hapus shim mati** (0 prod caller; perbarui 2 test). |
| 13 | [llm/prompt_assembler.py#L7](file:///D:/monika/src/monika/infrastructure/llm/prompt_assembler.py#L7) | Top-level `from` | `application.analysis.prompt.prompt_assembler` | **Hapus shim mati** (0 prod caller; perbarui 5 test). |
| 14–16 | [mcp/client.py#L26-L28](file:///D:/monika/src/monika/infrastructure/mcp/client.py#L26-L28) | Top-level `from` (3x) | `application.analysis.tools.{base_handler,registry,unified_registry}` | Definisikan `ToolBridgeRegistrarPort` di `domain/ports/mcp.py`; pindahkan `McpBridgeHandler` ke `application/analysis/tools/mcp_bridge.py`. |
| 17–18 | [mcp/dispatcher.py#L30-L31](file:///D:/monika/src/monika/infrastructure/mcp/dispatcher.py#L30-L31) | Top-level `from` (2x) | `application.analysis.tools.{tool_guardrails,unified_registry}` | Definisikan `ToolDispatchPort` & `ToolGuardrailPort` di `domain/ports/mcp.py`; inject dari composition root (`interfaces/`). |
| 19 | [mcp/mcp_serve.py#L24](file:///D:/monika/src/monika/infrastructure/mcp/mcp_serve.py#L24) | Top-level `from` | `application.analysis.tools.unified_registry` | **Hapus modul duplikat tak aman** (0 prod caller). |
| 20–24 | [mcp/server.py#L231,L241,L248,L253,L273](file:///D:/monika/src/monika/infrastructure/mcp/server.py#L231-L273) | Inline `from` (5x) | `application.analysis.memory.layered_memory`, `handlers.{macro_tools,skills_tools}`, `environments.tier1_inprocess` | Definisikan `QuantIntelPort` di `domain/ports/mcp.py`; inject adapter dari `application/` saat startup CLI/server. |

*(Plus 5 pelanggaran kebersihan produksi: **`unittest.mock` diimpor/diinspeksi di kode produksi** pada [timesfm_engine.py#L615](file:///D:/monika/src/monika/infrastructure/ml/timesfm_engine.py#L615), [anthropic_provider.py#L145](file:///D:/monika/src/monika/infrastructure/providers/anthropic_provider.py#L145), [structured_fallback.py#L290](file:///D:/monika/src/monika/infrastructure/providers/structured_fallback.py#L290), [cftc_cot.py#L79](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/cftc_cot.py#L79), dan [fred_treasury_yield.py#L143](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/fred_treasury_yield.py#L143)!)*

---

### 3.4 Audit 15+ LLM Providers & Fallback Chain (`infrastructure/providers/`)

| Provider / Wrapper | Token / Cost & `is_paid` | Prompt Caching | Thinking / Reasoning Budget | 429 / 5xx / 401 / 403 Failover | Timeout / Streaming / SDK Retries | Tool-Calling & Security |
|---|---|---|---|---|---|---|
| **anthropic** | `CanonicalUsage` di `generate`/`classify_json`, **hilang di repair & `run_tool_agent`**; duplikasi `_log_tool_call`. | Native `cache_control: ephemeral`. | `thinking` + `output_config.effort` di `generate`, **hilang `effort` di `run_tool_agent`**. | **MENELAN ERROR** (`return None` setelah sleep 3–8s), membutakan failover & circuit breaker. | `StreamConfig`, **`max_retries=3`** menghambat failover; memaksa **`64000` ceiling** di `run_tool_agent`. | Crash saat `tuple` system prompt di repair (`L601`); `importlib` (`L44`); `unittest.mock` (`L145`). |
| **antigravity** | `is_paid=False` (ACP free tier); tracking cached via OpenAI usage. | Disabled (`_prompt_cache_key_supported=False`, stateless ACP). | `reasoning_effort="low"` dipaksa walau `thinking_level="none"` (`openai_provider:283`). | Propagasi error OK (`is_subclass_provider=True`); `llm_factory` lupa split prefix `antigravity/`. | `max_retries=0` OK; **bridge `BUSY_WAIT_SEC=120s` drift vs spec `2.0s`**. | Warisi wipe `thought_signature`; fallback `"antigravity_local_token"` bikin `401` kriptik. |
| **claude_agent** | `is_paid=False, cost=0.0`; **pass uncached `in_tok` -> bug double-subtract**; **diblokir saat budget pause** (absen dari allowlist `pricing.py`). | Lapor `cache_read`/`cache_create` dari `ResultMessage`. | `effort` (`# type: ignore[arg-type]` `L387`); **membuang `ThinkingBlock` & `thinking_tokens`**. | Raise `APIStatusError(429/502)` bersih. | Subprocess SDK; **sync `mkdtemp`/`rmtree` + `finally:` tak ter-shield**; asumsi POSIX `killpg`. | Env allowlist bagus, namun **mengabaikan `tool_choice`, `max_tokens`, `temperature`, & meratakan multi-turn**. |
| **codex** | `is_paid=False`; **absen dari allowlist gratis `pricing.py` (diblokir saat budget pause!)**. | `prompt_cache_key=session_id`. | `reasoning.effort` dikirim, tapi **`stream_result_to_mock_response` membuang `reasoning_items`**. | Auto-refresh 401; **`_raise_for_sse_error` mengubah SSE `401/402/400/404` -> `500`**. | `streaming_request` + `StreamConfig`. | **`set_api_key` mempertahankan `_explicit_account_id` lama**; sync cred read di `__init__`; unchecked `CODEX_BASE_URL`. |
| **deepseek** | Rate card via `OpenAIProvider`; lupa `provider_name="deepseek"` di `super().__init__`. | Cache hit via `prompt_tokens_details`; **`CacheBreakpointManager` asimetri DeepSeek**. | `extra_body={"thinking": {"type": "enabled"}}`. | Propagasi error OK. | **`max_retries=2`** menghambat failover. | Membocorkan client `AsyncOpenAI` buangan; **bypass `credential_vault` (`os.getenv`)**. |
| **gemini** | Dual free/paid; **jatuh ke `paid_api_key` tanpa cek budget pause**; fail-open on budget exception; **`run_tool_agent` & recovery skip `_save_token_usage`**. | `cachedContentTokenCount` + `CacheBreakpointManager`. | `thinkingLevel`/`thinkingBudget` + auto-recovery `MAX_TOKENS`. | **Mengembalikan `None`** pada quota/`400/404/422` di `generate`/`classify_json` (beda dengan `run_tool_agent`). | `streaming_request` + `StreamConfig`. | **`load_dotenv()` saat import (`L35`)**; **mengabaikan `tool_choice="none"`**; `gemini_protocol` merusak enum integer/`anyOf` ke `"STRING"`; alias 1.5/2.5 -> 3.1. |
| **groq** | Free tier; warisi `_save_token_usage`. | Tidak ada. | Override `max_completion_tokens = max_limit` (abaikan cap pemanggil lebih kecil). | **Mengembalikan `None`** di `generate`/`classify_json` vs `RuntimeError` di `run_tool_agent`. | Rotasi key via `_groq_limiter`; mutasi `self.client` per-call (race!). | Membocorkan client buangan; `_client_pool` lintas-loop tanpa lock. |
| **nine_router** | Duplikat `FREE_TIER_MODELS_9ROUTER` (tak sinkron dengan `pricing.py`). | Bergantung gateway. | Warisi `OpenAIProvider`. | Propagasi error OK. | **`max_retries=3`**; sync `time.sleep(0.3)` saat autospawn. | **`Popen(cmd, shell=True)` dgn list `cmd` (`L405`)**; **plaintext `api_key` di dict key `_client_pool` (`L295`)**; log campuran ID/EN. |
| **ollama** | Lokal gratis (`is_paid=False`). | `keep_alive="1h"`. | Warisi `OpenAIProvider`. | Propagasi OK; `provider_registry._create_ollama` buang `base_url`/`temp`/`api_key`. | `max_retries=1`, `timeout=180s`. | Membocorkan client buangan; hardcode `api_key="ollama"` tanpa validasi SSRF remote `base_url`. |
| **openai** | Rate card + exact cost; **repair skip `_save_token_usage` (`L1395`)**. | `prompt_cache_key` + `CacheBreakpointManager`; **mutasi `<context_snapshot>` ke `last_user_idx` memecah KV-cache**. | `REASONING_SUBSTRINGS` membuang `temperature` & memaksa headroom `"medium"` meski `thinking_level="none"`. | **Direct `OpenAIProvider` menelan `401/402/429/5xx` & return `None`/`""`** (hanya subclass yg raise!). | `StreamConfig`, `max_retries=3`; **reset `extra_fields={}` tiap chunk menghapus `thought_signature`!** | `infra -> app` (`openai_chat:346`); skip Gemini JSON-wrap di `role=="tool"`; mutasi `self.thinking_budget` in-place. |
| **opencode** | **Default non-`/zen` ke `plan="go"` (gratis) — melanggar fail-closed paid!**; buang `thinking_tokens` & `cache_creation_tokens`; double-subtract Anthropic. | `cache_control` hanya di `messages`. | Clamping per spec; **membuang `reasoning_parts` di 2 dialek & `thinking_level` di `run_tool_agent`**. | Raise `APIStatusError(401)` bersih. | **Melewati `StreamConfig` di `chat-completions` & `messages`**; membuang `max_tokens`; `max_retries=2`. | **Merusak replay tool OpenAI di dialek `messages` (`L945`) & `generate-content` (`L1090`)**; unchecked `OPENCODE_BASE_URL`. |
| **openrouter** | Exact cost + isolasi free vs paid keys. | `CacheBreakpointManager` untuk Claude/Qwen. | Warisi `OpenAIProvider`. | Raise `APIStatusError` bersih (baik!). | Warisi `StreamConfig`; kirim `"dummy_key"` saat 0 key (`L286`). | Warisi wipe `thought_signature`; `_client_pool` lintas-loop tanpa lock; client buangan di `super().__init__`. |
| **zai** | Rate card `zai`. | Upstream default. | `extra_body["thinking"]` + mapped effort. | Propagasi error OK. | **`max_retries=3`** (`L86`). | Client buangan di `super().__init__`; unchecked `ZAI_BASE_URL` SSRF. |
| **typesafe** | Log usage, **tapi error return `None`**; `temperature=0.0` tertimpa oleh `or`. | Via OpenRouter jika dipakai. | Tidak ada. | **Menelan exception return `None` (`L294`)**. | **Raw `aiohttp.ClientSession()` (`L158`)**; no `StreamConfig`. | **Kirim `"Bearer None"` saat key kosong (`L154`)**; hardcode `"openai/gpt-6-luna-decisions"`; bypass vault; `NotImplementedError` pada `generate`/`run_tool_agent`. |
| **fallback_wrapper** | **Budget pause fail-open 3 lapis**; **`max_cost_per_call` warn only**; salah blokir `codex`/`claude_agent`. | Preserves `prefix_hash`. | Clamps effort; `headroom_already_resolved`. | **Dibutakan provider `return None`**; timeout retry skip `record_provider_success`. | Timeout retry pakai raw kwargs (`L851`) + hardcoded 25s. | **Return `MockResponse` palsu saat gagal (`L1134`)**; **mengarang `_confidence=0.85` (`L1239`)**; 2 `importlib` smuggling; mutasi `self.fallbacks` in-place; unawaited `_background_tasks`. |

---

### 3.5 Audit Keamanan Sandboxes, Browser, MCP, LSP, ML (`TimesFM`) & 67 Modul Data Ingestion

#### A. Matriks Ancaman Keamanan Hostile Red-Team (STRIDE — Dimensi A9)

| Subsistem | Vektor Serangan | Rentan? | Lokasi Eksak | Mekanisme Celah |
|---|---|:---:|---|---|
| **Browser** | Local File Read (`file://`, `data:`, `javascript:`) | **YA (CRIT)** | [playwright_controller.py#L114-L123](file:///D:/monika/src/monika/infrastructure/browser/playwright_controller.py#L114-L123) | `page.goto(url)` tanpa filter skema (dilindungi tes `test_session_browser.py`!); `inner_text("body")` mengekstrak file lokal. |
| **Browser** | Chromium Loopback Proxy Bypass (`127.0.0.1`) | **YA (CRIT)** | [playwright_controller.py#L103-L111](file:///D:/monika/src/monika/infrastructure/browser/playwright_controller.py#L103-L111) | Tanpa `--proxy-bypass-list=<-loopback>`, Chromium langsung menghubungi `127.0.0.1:8000` (API) & `:8002` (TimesFM) melewati `SSRFEnforcingProxy`. |
| **Browser Proxy** | HTTP Request Smuggling & Plaintext `:443` | **YA (HIGH)** | [ssrf_proxy.py#L175-L265](file:///D:/monika/src/monika/infrastructure/browser/ssrf_proxy.py#L175-L265) | Header `Transfer-Encoding` dihapus sebagai hop-by-hop namun body chunked mentah tetap dikirim; `Host` tidak divalidasi; `GET https://` kirim plaintext ke port 443. |
| **MCP Filesystem & Excel** | Env-Var Secret Exfiltration Oracle | **YA (CRIT)** | [filesystem_server.py#L148-L210](file:///D:/monika/src/monika/infrastructure/mcp/servers/filesystem_server.py#L148-L210), [excel_server.py#L130-L152](file:///D:/monika/src/monika/infrastructure/mcp/servers/excel_server.py#L130-L152) | `os.path.expandvars()` mengekspansi `%VAR%`/`$VAR` lalu mencetak path hasil ekspansi di `FileNotFoundError`. |
| **MCP Filesystem** | Blocklist Bypass (`fs_search_files`) & Write-RCE | **YA (CRIT)** | [filesystem_server.py#L159-L293](file:///D:/monika/src/monika/infrastructure/mcp/servers/filesystem_server.py#L159-L293) | `fs_search_files` memakai `rglob` tanpa `_resolve_path`; lupa blokir `settings.yaml`/`vault.enc`/`id_rsa`/NT devices; `local_market_fs` mengekspos `fs_write_file`. |
| **MCP Dispatcher & `mcp_serve`** | Tool Escape ke Interactive Shell / CUA / Order | **YA (CRIT)** | [dispatcher.py#L56-L70](file:///D:/monika/src/monika/infrastructure/mcp/dispatcher.py#L56-L70), [mcp_serve.py#L105-L123](file:///D:/monika/src/monika/infrastructure/mcp/mcp_serve.py#L105-L123) | Denylist 7 tool membiarkan `terminal_interactive_*`, `computer_use`, `save_script`, `process_manage`, `place_order`, `execute_order` terbuka; `mcp_serve.py` tanpa guardrail sama sekali. |
| **MCP SQLite** | SQL Keyword Filter Bypass (`;ATTACH`, `PRAGMA`) | **YA (CRIT)** | [sqlite_server.py#L93-L144](file:///D:/monika/src/monika/infrastructure/mcp/servers/sqlite_server.py#L93-L144) | `normalized_q.split()` tembus oleh `;ATTACH`/komentar; `PRAGMA` membocorkan path; akses ke `approvals.db`/`webhook_nonces.db`; tanpa `set_authorizer()`/`set_progress_handler()`. |
| **MCP Fetch & Excel** | DNS Rebinding SSRF, OOM & Formula Injection | **YA (CRIT)** | [fetch_server.py#L84-L95](file:///D:/monika/src/monika/infrastructure/mcp/servers/fetch_server.py#L84-L95), [excel_server.py#L168-L247](file:///D:/monika/src/monika/infrastructure/mcp/servers/excel_server.py#L168-L247) | `fetch_server` pakai `urllib` (TOCTOU DNS rebinding) + `.read()` tak berbatas; `excel_server` tanpa batas `start_row`/ukuran zip-bomb + formula `=CMD|...` tak di-escape. |
| **MCP Google Sheets** | Drive Query `q` Injection, Path Traversal, 0 Timeout | **YA (HIGH)** | [google_sheets_server.py#L234-L450](file:///D:/monika/src/monika/infrastructure/mcp/servers/google_sheets_server.py#L234-L450) | `folder_id` disisipkan mentah ke `q`; `document_id`/`presentation_id` mentah di URL path; 8 panggilan `requests` tanpa `timeout=`. |
| **MCP OAuth** | OAuth CSRF (`state` absen) & Reflected XSS | **YA (HIGH)** | [oauth_handler.py#L62-L131](file:///D:/monika/src/monika/infrastructure/mcp/oauth_handler.py#L62-L131) | Callback menerima `?code=` tanpa cek `state`; `?error=` dirender mentah ke HTML; token disimpan plaintext (orphan). |
| **Sandbox PTY & Local** | `\x1b` Guard Bypass, `shell=True`, Win32 Job Race | **YA (CRIT)** | [pty_bridge.py#L145-L201](file:///D:/monika/src/monika/infrastructure/sandboxes/pty_bridge.py#L145-L201), [local_backend.py#L143-L225](file:///D:/monika/src/monika/infrastructure/sandboxes/local_backend.py#L143-L225) | `\x1b` langsung ditulis ke stdin melewati `TerminalGuard`; `local_backend` pakai `shell=True`, assign Win32 Job pasca-spawn (breakaway race, 0 memory cap), & `env.update` tak disanitasi. |
| **Sandbox Worktree & Docker** | Git `-` Flag Injection, `%TEMP%` `rmtree`, Container Orphan | **YA (HIGH)** | [worktree_manager.py#L115-L165](file:///D:/monika/src/monika/infrastructure/sandboxes/worktree_manager.py#L115-L165), [docker_backend.py#L71-L132](file:///D:/monika/src/monika/infrastructure/sandboxes/docker_backend.py#L71-L132) | Tanpa `--` & `core.hooksPath=/dev/null`; `OR` pada `remove_worktree` bisa menghapus dir `%TEMP%` non-worktree; `docker exec` tanpa hardening & proses container tetap hidup saat timeout. |
| **LSP Service** | Workspace Escape, `stderr` Deadlock & Secret Leak | **YA (CRIT)** | [lsp_service.py#L114-L121,L452-L498](file:///D:/monika/src/monika/infrastructure/lsp/lsp_service.py#L114-L121) | Tanpa cek `is_relative_to(workspace_root)`/secret/NT; `stderr=PIPE` tidak pernah dibaca (deadlock >4KB); mewarisi seluruh `os.environ` secret host; `cmd.exe /c` meninggalkan zombie `node.exe`. |
| **Data Ingestion (`WebReader`/`WebSearch`/Scrapers)** | Browser Redirect SSRF, Wayback OOM, Cleartext `http://`, Prompt Injection | **YA (CRIT)** | [web_reader.py#L187-L263](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/web_reader.py#L187-L263), [rss_marketwatch.py#L11](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/news/rss_marketwatch.py#L11), [web_search.py#L400-L461](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/web_search.py#L400-L461) | `WebReader` browser fallback tidak memakai `SSRFEnforcingProxy`; Wayback fallback tanpa batas ukuran (`await resp.text()`); `0/41` scrapers memakai `ssrf_guard`; `rss_marketwatch` memakai `http://` cleartext; HTML/tweet/DDG snippets tidak melalui `PromptInjectionScanner`. |
| **TimesFM Sidecar** | SSRF `sidecar_url`, Unauthenticated Sidecar, Unbounded Context OOM | **YA (HIGH)** | [timesfm_engine.py#L47-L165](file:///D:/monika/src/monika/infrastructure/ml/timesfm_engine.py#L47-L165), [timesfm_sidecar.py#L108-L181](file:///D:/monika/scripts/timesfm_sidecar.py#L108-L181) | `sidecar_url` tanpa `ssrf_guard`; sidecar tanpa bearer auth & tanpa batas panjang `context`/`horizon`; tidak memakai `torch.no_grad()`. |

#### B. Perbandingan Duplikat `pty_bridge.py` & `pty_query_responder.py`
- [infrastructure/sandboxes/pty_bridge.py](file:///D:/monika/src/monika/infrastructure/sandboxes/pty_bridge.py) (364 LOC, **kanonik**) vs [interfaces/dashboard/pty_bridge.py](file:///D:/monika/src/monika/interfaces/dashboard/pty_bridge.py) (24 LOC, pure backward-compatibility re-export shim untuk `websocket.py` & 4 test).
- [infrastructure/sandboxes/pty_query_responder.py](file:///D:/monika/src/monika/infrastructure/sandboxes/pty_query_responder.py) (115 LOC, **kanonik**) vs [application/analysis/tools/environments/pty_query_responder.py](file:///D:/monika/src/monika/application/analysis/tools/environments/pty_query_responder.py) (12 LOC, pure backward-compatibility re-export shim, **0 prod caller**, 1 test).
- **Cacat Kritis di Kanonik**: `sandboxes/pty_bridge.py` sendiri masih berupa *fake pipe shell* (`_h_pc = None`, `ResizePseudoConsole` dead code, `create_subprocess_shell`), mengimpor simbol privat `mcp.client._PopenStdioProcess`, memegang `self._lock` melintasi `await close_process()`, dan memiliki celah bypass `\x1b` pada `TerminalGuard`.

#### C. Akar Masalah Polusi `twitter_quarantined.json` & Path CWD di `src/monika/infrastructure/data_ingestion/`
- File [src/monika/infrastructure/data_ingestion/data/sessions/twitter_quarantined.json](file:///D:/monika/src/monika/infrastructure/data_ingestion/data/sessions/twitter_quarantined.json) (29 bytes, berisi `["fake_session.json"]` — artefak test non-secret) terkomit pada `2026-10-12` di commit migrasi massal `8c2b8fbdc` ketika pohon lama `trading-agent/data_ingestion/` disalin ke `src/monika/`.
- Walaupun `twitter_watch.py` sudah diperbaiki memakai `DATA_DIR`, **4 scraper lain masih aktif menulis/membaca path relatif CWD atau `src/`**:
  - [tradingview_news.py#L55-L64](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/news/tradingview_news.py#L55-L64) masih mencari `src/monika/infrastructure/data_ingestion/data/sessions/tv_session.json` dan menulis ke CWD `Path("data") / "news" / "tradingview.jsonl"` (`L96-L98`)!
  - [base_scraper.py#L405-L406](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/base_scraper.py#L405-L406), [calendar_investing.py#L33,L74-L75](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/calendar/calendar_investing.py#L33), dan [calendar_forexfactory.py#L41-L42,L337](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/calendar/calendar_forexfactory.py#L41-L42) seluruhnya memakai `Path(os.getcwd()) / "data" / ...`, **memutus integrasi dengan [profile_reaper.py#L41-L44](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/profile_reaper.py#L41-L44)** yang memakai kanonik `DATA_DIR` (sehingga profil Chromium membengkak tak pernah dibersihkan bila `MONIKA_HOME` aktif atau CWD $\neq$ root!).

---

## 4. Tabel Inventaris Forensik 100% File (Ledger Bukti Baca & Scan — 190 File Eksak)

Seluruh **189 file Python (51.847 LOC)** dan **1 file JSON (`twitter_quarantined.json`)** telah dipindai AST via `forensic_scan_fase_5.py` **DAN dibaca 100% secara langsung dengan `read_file` (zero sampling)**. Jumlah pemanggil (`Prod` / `Test`) dicocokkan dengan AST global call-graph (`Prod` tidak menghitung dirinya sendiri maupun `__init__.py` re-export; file `mcp/servers/*` ditandai `0*` karena di-spawn via `python -m` dari `settings.example.yaml`).

### 4.1 `infrastructure/providers/` (36 File Python, 19.150 LOC)

| # | File | LOC | Prod | Test | Status | Ringkasan Temuan Forensik |
|---|---|---:|---:|---:|---|---|
| 1 | [providers/\_\_init\_\_.py](file:///D:/monika/src/monika/infrastructure/providers/__init__.py) | 13 | 0 | 0 | `HEALTHY` | Re-export 6 simbol inti (`BaseLLMClient`, `MockBlock`, `MockResponse`, `ModelCapabilities`, dll.). |
| 2 | [providers/anthropic_provider.py](file:///D:/monika/src/monika/infrastructure/providers/anthropic_provider.py) | 873 | 1 | 14 | `SECURITY/FINANCIAL_RISK` | God file; `importlib` layer smuggling (`L44`); `unittest.mock` check (`L145`); menelan 401/429/529 return `None`; crash `tuple` system prompt saat repair (`L601`); memaksa `64000` max_tokens & skip `_save_token_usage` di `run_tool_agent`; duplikat `_log_tool_call`. |
| 3 | [providers/antigravity_provider.py](file:///D:/monika/src/monika/infrastructure/providers/antigravity_provider.py) | 135 | 1 | 2 | `SMELL` | Thin ACP subclass `OpenAIProvider`; mewarisi wipe `extra_fields` (`thought_signature`); opaque `"antigravity_local_token"` fallback di registry; prefix `antigravity/` tak di-split di `llm_factory`. |
| 4 | [providers/backend_identity.py](file:///D:/monika/src/monika/infrastructure/providers/backend_identity.py) | 126 | **0** | 1 | `UNWIRED/ORPHAN` | `FailureScope`/`FailoverCandidateSkipper` tak pernah dipakai di produksi; hidup hanya oleh 1 test. |
| 5 | [providers/base_provider.py](file:///D:/monika/src/monika/infrastructure/providers/base_provider.py) | 1.423 | 27 | 44 | `LAYER_VIOLATION / GOD_FILE` | God file; 2 `importlib` smuggling (`L958,L996`); 22 broad / 20 silent except; flip `is_paid=False` saat `cost<=0` (`L1306`); bug normalisasi cache token (`L1147`); `TokenFlushWorkerRuntime` single-loop lock-in & drop data di `reset()`. |
| 6 | [providers/capabilities.py](file:///D:/monika/src/monika/infrastructure/providers/capabilities.py) | 931 | 22 | 17 | `SMELL/GOD_FILE` | God file; duplikasi dengan `llm/model_capabilities.py` (shim) & tabel hardcoded di `openai`/`anthropic`/`opencode`. |
| 7 | [providers/capabilities_catalog.py](file:///D:/monika/src/monika/infrastructure/providers/capabilities_catalog.py) | 1.590 | 1 | 1 | `SMELL/GOD_FILE` | God file terbesar di Fase 5; 100+ dict katalog manual terpisah dari `_OPENCODE_MODEL_SPECS` & `benchmark/model_registry.py`. |
| 8 | [providers/circuit_breaker.py](file:///D:/monika/src/monika/infrastructure/providers/circuit_breaker.py) | 205 | 4 | 1 | `FINANCIAL_RISK` | CRLF; duplikat `logger` (`L16,L19`); dict class-level tanpa lock; thundering herd saat `HALF_OPEN`; duplikat konsep dengan `sources/circuit_breaker.py`. |
| 9 | [providers/claude_agent_provider.py](file:///D:/monika/src/monika/infrastructure/providers/claude_agent_provider.py) | 614 | 1 | 3 | `SECURITY/FINANCIAL_RISK` | `# type: ignore[arg-type]` (`L387`); sync `mkdtemp`/`rmtree` di `async def`; unshielded `finally:` kill; asumsi POSIX `killpg`; buang `ThinkingBlock`/`tool_choice`/`max_tokens`/multi-turn; uncached `in_tok` double-subtract; absen dari allowlist gratis `pricing.py`. |
| 10 | [providers/codex_provider.py](file:///D:/monika/src/monika/infrastructure/providers/codex_provider.py) | 300 | 1 | 4 | `FINANCIAL_RISK` | `set_api_key` simpan `_explicit_account_id` usang (`L105-111`); sync cred read di `__init__`; abaikan `temperature`/`max_tokens`; unchecked `CODEX_BASE_URL`; absen dari allowlist gratis `pricing.py`. |
| 11 | [providers/deepseek_provider.py](file:///D:/monika/src/monika/infrastructure/providers/deepseek_provider.py) | 70 | 1 | 3 | `SMELL` | Lupa `provider_name="deepseek"` di `super().__init__` -> bocorkan client buangan; bypass `credential_vault` (`os.getenv`); baked `max_retries=2`. |
| 12 | [providers/error_classifier.py](file:///D:/monika/src/monika/infrastructure/providers/error_classifier.py) | 9 | **0** | 1 | `DUPLICATE/SHIM` | Shim 9 baris mati ke `provider_failover_classifier.py`; 0 prod caller. |
| 13 | [providers/fallback_wrapper.py](file:///D:/monika/src/monika/infrastructure/providers/fallback_wrapper.py) | 1.423 | 1 | 6 | `SECURITY/FINANCIAL_RISK` | God file; 2 `importlib` smuggling (`L489,L499`); triple fail-open budget pause; `max_cost_per_call` warn only; fake `MockResponse` on failure (`L1134`); fabrikasi `_confidence=0.85` (`L1239`); timeout retry raw kwargs (`L851`); mutasi `self.fallbacks` in-place; unawaited `_background_tasks`. |
| 14 | [providers/gemini_protocol.py](file:///D:/monika/src/monika/infrastructure/providers/gemini_protocol.py) | 190 | 2 | **0** | `FINANCIAL_RISK` | CRLF; **0 unit test**; merusak `anyOf`/`oneOf` & enum integer menjadi `"STRING"` (`L91-114`); alias 1.5/2.5-pro -> `3.1-pro-preview`. |
| 15 | [providers/gemini_provider.py](file:///D:/monika/src/monika/infrastructure/providers/gemini_provider.py) | 1.497 | 2 | 21 | `SECURITY/FINANCIAL_RISK` | God file; `load_dotenv()` saat import (`L35`); free fallback ke `paid_api_key` tanpa cek budget pause (`L248`); menelan error return `None` di `generate`/`classify_json`; abaikan `tool_choice="none"`; skip `_save_token_usage` di `run_tool_agent`/recovery; class cooldowns tanpa lock. |
| 16 | [providers/groq_provider.py](file:///D:/monika/src/monika/infrastructure/providers/groq_provider.py) | 312 | 2 | 6 | `FINANCIAL_RISK` | Return `None` pada rate-limit di `generate`/`classify_json` vs raise di `run_tool_agent`; mutasi `self.client` per call; `_client_pool` cross-loop tanpa lock; override `max_completion_tokens = max_limit`. |
| 17 | [providers/llm_factory.py](file:///D:/monika/src/monika/infrastructure/providers/llm_factory.py) | 812 | 56 | 23 | `SMELL/GOD_FILE` | God file; `_split_provider_prefix` lupa `antigravity/` & `agy/`; cabang mati `flash and gemini` (`L460`); sync `read_text()` cached selamanya (`L206`); `is_model_paid` memblokir `codex`/`claude_agent` saat pause. |
| 18 | [providers/nine_router_provider.py](file:///D:/monika/src/monika/infrastructure/providers/nine_router_provider.py) | 431 | 2 | 2 | `SECURITY/FINANCIAL_RISK` | `subprocess.Popen(cmd, shell=True)` dgn list `cmd` + `time.sleep(0.3)` (`L405-425`); plaintext `api_key` di dict key `_client_pool` (`L295`); duplikat `FREE_TIER_MODELS_9ROUTER`; baked `max_retries=3`; log ID/EN campur. |
| 19 | [providers/ollama_provider.py](file:///D:/monika/src/monika/infrastructure/providers/ollama_provider.py) | 65 | 1 | 7 | `SMELL` | Bocor client buangan di `super().__init__`; hardcode `api_key="ollama"` tanpa validasi remote `base_url` SSRF. |
| 20 | [providers/openai_chat.py](file:///D:/monika/src/monika/infrastructure/providers/openai_chat.py) | 586 | 1 | 1 | `LAYER_VIOLATION` | Direct `infra -> app` (`L346`); mutasi `<context_snapshot>` ke `last_user_idx` merusak KV-cache (`L484-498`); skip Gemini JSON wrap pada `role=="tool"`; mutasi `self.thinking_budget` in-place. |
| 21 | [providers/openai_protocol.py](file:///D:/monika/src/monika/infrastructure/providers/openai_protocol.py) | 210 | 2 | **0** | `SMELL` | CRLF; **0 unit test**; silent except `L65`. |
| 22 | [providers/openai_provider.py](file:///D:/monika/src/monika/infrastructure/providers/openai_provider.py) | 1.497 | 9 | 28 | `SECURITY/FINANCIAL_RISK` | God file; **`extra_fields = {}` di dalam loop chunk menghapus `thought_signature` (`L396-410`)**; direct `OpenAIProvider` menelan 401/402/429/5xx return `None`; `REASONING_SUBSTRINGS` override `thinking_level="none"` & buang `temperature`; bocor client subclass; unretained `create_task`; repair skip usage log. |
| 23 | [providers/opencode_provider.py](file:///D:/monika/src/monika/infrastructure/providers/opencode_provider.py) | 1.456 | 1 | 6 | `SECURITY/FINANCIAL_RISK` | God file; **default non-`/zen` ke `plan="go"` (gratis) — melanggar fail-closed paid (`L437`)**; bypass `StreamConfig` & buang `reasoning_parts` di 2 dialek; rusak replay tool OpenAI di `messages` & `generate-content`; double-subtract token Anthropic; drop `max_tokens`/`thinking_level`; baked `max_retries=2`. |
| 24 | [providers/openrouter_provider.py](file:///D:/monika/src/monika/infrastructure/providers/openrouter_provider.py) | 951 | 2 | 16 | `SMELL/GOD_FILE` | God file; CRLF; kirim `"dummy_key"` saat 0 key (`L286`); bocor client buangan di `super().__init__`; `_client_pool` cross-loop tanpa lock; warisi chunk wipe `extra_fields`. |
| 25 | [providers/pricing_catalog.py](file:///D:/monika/src/monika/infrastructure/providers/pricing_catalog.py) | 147 | 1 | 3 | `DUPLICATE/SHIM` | Facade duplikat `core/analytics/pricing.py`; dead 0-caller `fetch_openrouter_pricing_async` pakai raw `aiohttp.ClientSession` + sync file I/O di `async def`. |
| 26 | [providers/provider_failover_classifier.py](file:///D:/monika/src/monika/infrastructure/providers/provider_failover_classifier.py) | 253 | 2 | 7 | `DUPLICATE/SHIM` | Duplikat `credentials/error_taxonomy.py`; regex angka polos `400..503` rawan false-positive; `token.?limit` mengecoh TPM 429 jadi `CONTEXT_OVERFLOW`; absen `403` polos. |
| 27 | [providers/provider_profile.py](file:///D:/monika/src/monika/infrastructure/providers/provider_profile.py) | 321 | **0** | 1 | `UNWIRED/ORPHAN` | `NormalizedResponse`/`ProviderProfile` tak pernah dipakai di produksi (0 prod caller). |
| 28 | [providers/provider_registry.py](file:///D:/monika/src/monika/infrastructure/providers/provider_registry.py) | 465 | 2 | 8 | `LAYER_VIOLATION` | Direct `infra -> app` (`L15`); `_create_ollama` buang `base_url`/`temp`/`api_key`; `_create_typesafe` bypass vault; `_create_antigravity` fallback `"antigravity_local_token"`. |
| 29 | [providers/responses_protocol.py](file:///D:/monika/src/monika/infrastructure/providers/responses_protocol.py) | 577 | 2 | 1 | `FINANCIAL_RISK` | `stream_result_to_mock_response` buang `reasoning_items` (`L508-547`); `_raise_for_sse_error` mengubah SSE `401/402/400/404` menjadi `500` (`L388-409`). |
| 30 | [providers/runtime_model_registry.py](file:///D:/monika/src/monika/infrastructure/providers/runtime_model_registry.py) | 57 | 3 | **0** | `SMELL` | **0 unit test**; terpisah dari `provider_registry.py`; `clear_overrides()` tak bisa pulihkan `FallbackClientWrapper.fallbacks` yang sudah dimutasi in-place. |
| 31 | [providers/schema_normalizer.py](file:///D:/monika/src/monika/infrastructure/providers/schema_normalizer.py) | 187 | 6 | 2 | `SMELL` | `inline_json_refs` tanpa deteksi siklus (`RecursionError` pada skema rekursif); circular lazy import ke `openai_provider`/`gemini_provider`. |
| 32 | [providers/streaming_think_scrubber.py](file:///D:/monika/src/monika/infrastructure/providers/streaming_think_scrubber.py) | 173 | 1 | 2 | `HEALTHY` | State machine pembersih `<think>` bersih; baru terpakai di `openai_protocol.py`. |
| 33 | [providers/structured_fallback.py](file:///D:/monika/src/monika/infrastructure/providers/structured_fallback.py) | 511 | 4 | 3 | `SMELL` | CRLF; inspeksi `unittest.mock` di prod (`L290-305`); diam-diam return `defaults` tak tervalidasi saat repair gagal (`L472-500`). |
| 34 | [providers/trajectory_compressor.py](file:///D:/monika/src/monika/infrastructure/providers/trajectory_compressor.py) | 160 | 1 | 2 | `DUPLICATE/SHIM` | 1 dari 13 kompresor; menyuntik `role: "system"` di tengah history & memutasi kunci `_tail_watermark` ke wire dict (`L137-154`). |
| 35 | [providers/typesafe_provider.py](file:///D:/monika/src/monika/infrastructure/providers/typesafe_provider.py) | 463 | 1 | 4 | `SECURITY/FINANCIAL_RISK` | Raw `aiohttp.ClientSession` (`L158`); kirim `"Bearer None"` saat key kosong (`L154`); menelan error return `None`; `temperature=0.0` tertimpa `or`; hardcode `"openai/gpt-6-luna-decisions"`; bypass vault. |
| 36 | [providers/zai_provider.py](file:///D:/monika/src/monika/infrastructure/providers/zai_provider.py) | 117 | 1 | 2 | `SMELL` | Hardcode `max_retries=3` (`L86`); unchecked `ZAI_BASE_URL` SSRF; bocor client buangan di `super().__init__`. |

### 4.2 `infrastructure/llm/` (39 File Python: 30 Root + 9 `rate_limiting/`, 9.418 LOC)

| # | File | LOC | Prod | Test | Status | Ringkasan Temuan Forensik |
|---|---|---:|---:|---:|---|---|
| 37 | [llm/\_\_init\_\_.py](file:///D:/monika/src/monika/infrastructure/llm/__init__.py) | 19 | 0 | 0 | `HEALTHY` | Re-export simbol `credentials.error_taxonomy`. |
| 38 | [llm/adaptive_thinking.py](file:///D:/monika/src/monika/infrastructure/llm/adaptive_thinking.py) | 398 | 13 | 12 | `LAYER_VIOLATION` | Direct `infra -> app` (`L348 -> composite_tools.COMPOSITE_BUNDLE_TOOLS`). |
| 39 | [llm/cache_breakpoint_manager.py](file:///D:/monika/src/monika/infrastructure/llm/cache_breakpoint_manager.py) | 590 | 18 | 24 | `SMELL` | Asimetri DeepSeek antara `should_inject_anchor()` vs `pad_system_prompt_to_threshold()`; mutasi cache class-level tanpa lock. |
| 40 | [llm/cache_miss_detector.py](file:///D:/monika/src/monika/infrastructure/llm/cache_miss_detector.py) | 228 | 1 | 1 | `SMELL` | `_states` & `_compacted_callers` unbounded (OOM 24/7); `note_compaction()` memiliki 0 prod caller. |
| 41 | [llm/cache_warmer.py](file:///D:/monika/src/monika/infrastructure/llm/cache_warmer.py) | 270 | 1 | 2 | `SMELL` | `_last_warmed_at` unbounded; `cancel_all()` tidak await; allowlist `is_replayable` usang (`gpt-4`/`o1`/`o3`). |
| 42 | [llm/caveman_compressor.py](file:///D:/monika/src/monika/infrastructure/llm/caveman_compressor.py) | 121 | 2 | 7 | `HEALTHY` | Minifier JSON rekursif bersih; bagian dari ekosistem 13 kompresor. |
| 43 | [llm/constrained_sampling.py](file:///D:/monika/src/monika/infrastructure/llm/constrained_sampling.py) | 182 | 2 | 2 | `SMELL` | Gagal pada array `items` berbentuk tuple/list; tidak strip unsupported keys saat `strict=True`; bypass normalisasi untuk Gemini. |
| 44 | [llm/context_compaction.py](file:///D:/monika/src/monika/infrastructure/llm/context_compaction.py) | 1.452 | 2 | 14 | `LAYER_VIOLATION / GOD_FILE` | God file; **3 direct `infra -> app` (`L429,439,1334`)**; path relatif CWD `"data/tool_spill"`; crash `round(raw_open, 5)` tanpa `float()`; 11 silent except; duplikat `harness/context_compressor.py`. |
| 45 | [llm/context_compressor.py](file:///D:/monika/src/monika/infrastructure/llm/context_compressor.py) | 108 | **0** | 2 | `UNWIRED/ORPHAN / LAYER_VIOLATION` | Wrapper mati (0 prod caller) dengan direct `infra -> app` (`L16`). |
| 46 | [llm/context_tracker.py](file:///D:/monika/src/monika/infrastructure/llm/context_tracker.py) | 165 | 5 | 2 | `SMELL` | `load_settings()` saat import (`L46,160`); unbounded `spans`; impor shim `llm/model_capabilities.py`. |
| 47 | [llm/credential_pool.py](file:///D:/monika/src/monika/infrastructure/llm/credential_pool.py) | 18 | **0** | 2 | `DUPLICATE/SHIM` | CRLF; 0 prod caller; **mengikat `CredentialPool = LLMCredentialPool` (kolisi dengan `credentials.CredentialPool`)**. |
| 48 | [llm/cycle_budget_guard.py](file:///D:/monika/src/monika/infrastructure/llm/cycle_budget_guard.py) | 134 | 1 | 1 | `SMELL` | Singleton global tunggal tanpa isolasi per-cycle/per-asset saat paralel. |
| 49 | [llm/data_dedup.py](file:///D:/monika/src/monika/infrastructure/llm/data_dedup.py) | 92 | 1 | 1 | `HEALTHY` | Bounded `OrderedDict(500)`; memakai `hashlib.md5` tanpa `usedforsecurity=False`. |
| 50 | [llm/deferred_dispatcher.py](file:///D:/monika/src/monika/infrastructure/llm/deferred_dispatcher.py) | 178 | **0** | 2 | `UNWIRED/ORPHAN` | 0 prod caller; hardcode `in_tok, out_tok = 0, 0` (`L128`) -> estimasi penghematan $0 palsu; loop serial non-batch. |
| 51 | [llm/embedding.py](file:///D:/monika/src/monika/infrastructure/llm/embedding.py) | 117 | 2 | 1 | `SMELL` | Retry otomatis pada `POST` (`fetch_with_retry`); fallback raw env bypass cooldown `CredentialPool`; 1 silent except. |
| 52 | [llm/instruction_budgeter.py](file:///D:/monika/src/monika/infrastructure/llm/instruction_budgeter.py) | 162 | 1 | 1 | `SMELL` | `truncate_to_byte_budget_utf8()` menempelkan `notice` ~70 byte SETELAH slice `max_bytes` -> melebihi budget (bug `max_bytes <= 0`). |
| 53 | [llm/llmlingua_compressor.py](file:///D:/monika/src/monika/infrastructure/llm/llmlingua_compressor.py) | 183 | 1 | 1 | `SMELL` | Dependensi `llmlingua` tak terpasang di `pyproject.toml`; 2 silent except; duplikasi heuristik pruning. |
| 54 | [llm/memory_compressor.py](file:///D:/monika/src/monika/infrastructure/llm/memory_compressor.py) | 103 | 1 | **0** | `SMELL` | Use-case bisnis `ActivityLog` tinggal di `infrastructure/llm/`; **0 unit test**; unchunked prompt overflow; tetap arsip saat gagal. |
| 55 | [llm/model_capabilities.py](file:///D:/monika/src/monika/infrastructure/llm/model_capabilities.py) | 24 | 1 | 2 | `DUPLICATE/SHIM` | Shim redundan ke `providers/capabilities.py` (hanya dipakai `context_tracker.py`). |
| 56 | [llm/model_discipline.py](file:///D:/monika/src/monika/infrastructure/llm/model_discipline.py) | 90 | 2 | 2 | `DUPLICATE/SHIM` | Kedua tuple berisi 15 family model identik (branching no-op). |
| 57 | [llm/prompt_ab_test.py](file:///D:/monika/src/monika/infrastructure/llm/prompt_ab_test.py) | 285 | **0** | 3 | `UNWIRED/ORPHAN` | 0 prod caller; race RMW tak terkunci pada DB `SystemConfig` (`L94-156`). |
| 58 | [llm/prompt_assembler.py](file:///D:/monika/src/monika/infrastructure/llm/prompt_assembler.py) | 35 | **0** | 5 | `DUPLICATE/SHIM / LAYER_VIOLATION` | Shim mati (0 prod caller, 5 test) dengan direct `infra -> app` (`L7`). |
| 59 | [llm/prompt_caching.py](file:///D:/monika/src/monika/infrastructure/llm/prompt_caching.py) | 284 | **0** | 3 | `UNWIRED/ORPHAN / DUPLICATE` | 0 prod caller; duplikat `CacheBreakpointManager`, `TieredSystemPrompt`, `CanonicalUsage`. |
| 60 | [llm/prompt_compressor.py](file:///D:/monika/src/monika/infrastructure/llm/prompt_compressor.py) | 644 | 14 | 13 | `DUPLICATE/SHIM` | CRLF; crash `float(x.get("high", 0.0))` bila `None` (`L204`); duplikat `PROTECTED_KEYS` 2x (`L17` & `L95`); alias `ContextCompressor` kolisi. |
| 61 | [llm/prompt_disciplines.py](file:///D:/monika/src/monika/infrastructure/llm/prompt_disciplines.py) | 190 | 7 | 1 | `SMELL` | Menduplikasi `UNIVERSAL_ANTI_SLOP_AND_EFFORT_RUBRIC` verbatim di dalam `UNIVERSAL_EXECUTION_DISCIPLINE`. |
| 62 | [llm/prompt_tiering.py](file:///D:/monika/src/monika/infrastructure/llm/prompt_tiering.py) | 22 | 1 | 1 | `DUPLICATE/SHIM` | CRLF; shim redundan ke `prompt_tiers.py` (1 caller: `context_builder.py`). |
| 63 | [llm/prompt_tiers.py](file:///D:/monika/src/monika/infrastructure/llm/prompt_tiers.py) | 783 | 14 | 14 | `SMELL` | Near-god file (783 LOC) mencampur dataclass tiering, capacity tiering & filter skema. |
| 64 | [llm/semantic_cache.py](file:///D:/monika/src/monika/infrastructure/llm/semantic_cache.py) | 105 | **0** | 1 | `UNWIRED/ORPHAN` | 0 prod caller; cache exact-match SHA-256 unbounded (bukan semantic). |
| 65 | [llm/spill_subsystem.py](file:///D:/monika/src/monika/infrastructure/llm/spill_subsystem.py) | 144 | 1 | 2 | `SMELL` | `maybe_spill()` mengabaikan param `session` pemanggil (`L62,81`); `retrieve_spill()` memutasi `_session_lock`/`_owner_task` (`L120-128`). |
| 66 | [llm/tool_condenser.py](file:///D:/monika/src/monika/infrastructure/llm/tool_condenser.py) | 294 | 1 | 1 | `DUPLICATE/SHIM` | Duplikat ke-3 LFSP OHLCV/SMC/news dengan skema divergen (`period_high` vs `high`). |
| 67 | [llm/rate_limiting/\_\_init\_\_.py](file:///D:/monika/src/monika/infrastructure/llm/rate_limiting/__init__.py) | 35 | 0 | 0 | `HEALTHY` | Package kanonik target alias rusak `api/__init__.py`. |
| 68 | [llm/rate_limiting/claude_rate_limiter.py](file:///D:/monika/src/monika/infrastructure/llm/rate_limiting/claude_rate_limiter.py) | 96 | 3 | 1 | `SMELL` | Wall-clock `time.time()`; tanpa isolasi `key_id`; race `ClassVar` lintas-loop; terpecah oleh `api/` split-brain. |
| 69 | [llm/rate_limiting/credential_pool.py](file:///D:/monika/src/monika/infrastructure/llm/rate_limiting/credential_pool.py) | 22 | 1* | **0** | `DUPLICATE/SHIM` | 0 non-shim prod caller (hanya `api/credential_pool.py`), 0 test caller. |
| 70 | [llm/rate_limiting/credit_balance_tracker.py](file:///D:/monika/src/monika/infrastructure/llm/rate_limiting/credit_balance_tracker.py) | 358 | 2 | **0** | `SECURITY/FINANCIAL_RISK` | **0 direct tests**; raw `aiohttp.ClientSession`; `LIMITS` hardcoded usang vs `gemini_rate_limiter`; mismatch UTC vs PT/lokal; bocor `str(e)` tanpa redaksi. |
| 71 | [llm/rate_limiting/gemini_rate_limiter.py](file:///D:/monika/src/monika/infrastructure/llm/rate_limiting/gemini_rate_limiter.py) | 329 | 6 | 1 | `FINANCIAL_RISK` | **2x RPD double-counting** di `get_usage("flash"/"flash_lite")`; DB key lupa `key_id` (saling timpa); `_daily_counts` unbounded. |
| 72 | [llm/rate_limiting/groq_rate_limiter.py](file:///D:/monika/src/monika/infrastructure/llm/rate_limiting/groq_rate_limiter.py) | 225 | 3 | **0** | `FINANCIAL_RISK` | **0 direct tests**; `_num_keys` beku saat import; timezone lokal `strftime`; `mark_cooldown()` tulis file tanpa lock; unbounded `_daily_counts`. |
| 73 | [llm/rate_limiting/http_retry.py](file:///D:/monika/src/monika/infrastructure/llm/rate_limiting/http_retry.py) | 312 | 28 | 8 | `SECURITY/FINANCIAL_RISK` | Raw `aiohttp.ClientSession`; mutasi `os.environ["SSL_CERT_FILE"]` saat import; `_CIRCUIT_BREAKER` unbounded; retry `POST` non-idempoten; dead sleep setelah percobaan terakhir; regex redaksi tidak lengkap. |
| 74 | [llm/rate_limiting/openrouter_rate_limiter.py](file:///D:/monika/src/monika/infrastructure/llm/rate_limiting/openrouter_rate_limiter.py) | 256 | 4 | **0** | `FINANCIAL_RISK` | **0 direct tests**; `_num_keys` beku saat import; timezone lokal; unlocked `_STATE_FILE` write; unbounded `_daily_counts`. |
| 75 | [llm/rate_limiting/streaming.py](file:///D:/monika/src/monika/infrastructure/llm/rate_limiting/streaming.py) | 365 | 10 | 4 | `FINANCIAL_RISK` | CRLF; raw `ClientSession`; **menelan `asyncio.CancelledError` (`L126`)**; `stop()` tak await task; memotong frame SSE terakhir pada EOF; bug split `\r\n\r\n` vs `\n\n`. |

### 4.3 `infrastructure/api/` (9 File Python, 191 LOC — 100% Broken/Shadowed Legacy Shims)

| # | File | LOC | Prod | Test | Status | Ringkasan Temuan Forensik |
|---|---|---:|---:|---:|---|---|
| 76 | [api/\_\_init\_\_.py](file:///D:/monika/src/monika/infrastructure/api/__init__.py) | 9 | 0 | 0 | `DUPLICATE/SHIM` | **`sys.modules[__name__] = _canonical` memicu split-brain singleton di 8 submodul!** |
| 77 | [api/claude_rate_limiter.py](file:///D:/monika/src/monika/infrastructure/api/claude_rate_limiter.py) | 13 | **0** | 1 | `DUPLICATE/SHIM` | Shadowed di disk; double-exec `llm/rate_limiting/claude_rate_limiter.py`. |
| 78 | [api/credential_pool.py](file:///D:/monika/src/monika/infrastructure/api/credential_pool.py) | 23 | **0** | 5 | `DUPLICATE/SHIM` | Shadowed di disk; hidup hanya oleh 5 test lama. |
| 79 | [api/credit_balance_tracker.py](file:///D:/monika/src/monika/infrastructure/api/credit_balance_tracker.py) | 13 | **0** | 1 | `DUPLICATE/SHIM` | Shadowed di disk; memecah kelas `CreditBalanceTracker`. |
| 80 | [api/gemini_rate_limiter.py](file:///D:/monika/src/monika/infrastructure/api/gemini_rate_limiter.py) | 21 | **0** | 1 | `DUPLICATE/SHIM` | Shadowed di disk; memecah singleton `GeminiRateLimiter._daily_counts`. |
| 81 | [api/groq_rate_limiter.py](file:///D:/monika/src/monika/infrastructure/api/groq_rate_limiter.py) | 27 | **0** | 2 | `DUPLICATE/SHIM` | Shadowed di disk; memecah singleton `GroqRateLimiter`. |
| 82 | [api/http_retry.py](file:///D:/monika/src/monika/infrastructure/api/http_retry.py) | 32 | **0** | 3 | `DUPLICATE/SHIM` | Shadowed di disk; memecah `_CIRCUIT_BREAKER` global. |
| 83 | [api/openrouter_rate_limiter.py](file:///D:/monika/src/monika/infrastructure/api/openrouter_rate_limiter.py) | 27 | **0** | 2 | `DUPLICATE/SHIM` | Shadowed di disk (+ 2 skrip benchmark); memecah cooldown state. |
| 84 | [api/streaming.py](file:///D:/monika/src/monika/infrastructure/api/streaming.py) | 26 | **0** | 2 | `DUPLICATE/SHIM` | Shadowed di disk; `isinstance(StreamResult_api(), StreamResult_rl) == False`. |

### 4.4 `infrastructure/auth/` (5 File Python, 1.996 LOC) & `infrastructure/credentials/` (3 File Python, 1.549 LOC)

| # | File | LOC | Prod | Test | Status | Ringkasan Temuan Forensik |
|---|---|---:|---:|---:|---|---|
| 85 | [auth/\_\_init\_\_.py](file:///D:/monika/src/monika/infrastructure/auth/__init__.py) | 141 | 4 | 1 | `SMELL` | Re-export `claude_oauth` mati; 3 silent `except Exception: pass` (`L76,80,89`). |
| 86 | [auth/antigravity_bridge.py](file:///D:/monika/src/monika/infrastructure/auth/antigravity_bridge.py) | 673 | 4 | 2 | `SECURITY/FINANCIAL_RISK` | Raw `urllib.request.urlopen`; predictable `/tmp/monika_antigravity_*` & write-before-chmod `.bridge_token`; kill PID tanpa verifikasi cmdline; env freeze saat import; `BUSY_WAIT_SEC=120s` drift di `antigravity_bridge_server.py`. |
| 87 | [auth/claude_oauth.py](file:///D:/monika/src/monika/infrastructure/auth/claude_oauth.py) | 309 | **0** | 1 | `UNWIRED/ORPHAN / SECURITY_RISK` | 0 non-init prod caller; masih menyimpan hardcoded `CLAUDE_OAUTH_CLIENT_ID` & spoofed `User-Agent: axios/1.7.9`; duplikat lock tanpa retry; `is_token_expiring` fail-open. |
| 88 | [auth/codex_device_flow.py](file:///D:/monika/src/monika/infrastructure/auth/codex_device_flow.py) | 445 | 1 | 3 | `SECURITY/FINANCIAL_RISK` | 4 raw `urlopen` + raw `ClientSession`; blocking `time.sleep` poll (`L177`); terus polling 600s meski HTTP 400/401 fatal; unguarded `Path.home()`. |
| 89 | [auth/oauth_store.py](file:///D:/monika/src/monika/infrastructure/auth/oauth_store.py) | 428 | 3 | 2 | `SECURITY/FINANCIAL_RISK` | **`while True: msvcrt.locking` tak bisa di-cancel dalam `to_thread` (zombie thread + `fh.close()` race)**; `is_token_expiring()` default `fail_closed=False`; RMW vault tak terkunci; `bool`/`NaN` expiry gap. |
| 90 | [credentials/\_\_init\_\_.py](file:///D:/monika/src/monika/infrastructure/credentials/__init__.py) | 34 | 0 | 0 | `HEALTHY` | Facade bersih untuk `credential_pool` & `error_taxonomy`. |
| 91 | [credentials/credential_pool.py](file:///D:/monika/src/monika/infrastructure/credentials/credential_pool.py) | 659 | 6 | 6 | `FINANCIAL_RISK` | **Fail-open `is_model_available()` (`True` saat 0 key) & `validate_entitlement()` (abaikan `max_age_days`, `True` untuk key asing)**; default `cooldown_seconds=60.0` menembus `sole_credential_clamp` -> 4 jam lockout; hapus dict `model_cooldowns` tanpa lock; silent vault catch. |
| 92 | [credentials/error_taxonomy.py](file:///D:/monika/src/monika/infrastructure/credentials/error_taxonomy.py) | 856 | 4 | 4 | `FINANCIAL_RISK / GOD_FILE` | God file; **7 dari 17 trading `FailoverReason` absen dari `is_trading_domain` & `NO_FAILOVER` (`should_failover=True`)**; kolisi nilai Enum `"billing"`/`"overloaded"`/`"timeout"`; regex `"413"` polos; param `response`/`context` diabaikan; `str(exc)[:200]` tanpa redaksi. |

### 4.5 `infrastructure/data_ingestion/` — Root, `scrapers/` & Artefak JSON (41 File Python + 1 JSON, 6.308 LOC)

| # | File | LOC | Prod | Test | Status | Ringkasan Temuan Forensik |
|---|---|---:|---:|---:|---|---|
| 93 | [data_ingestion/\_\_init\_\_.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/__init__.py) | 1 | 0 | 1 | `HEALTHY` | Docstring paket saja. |
| 94 | [scrapers/\_\_init\_\_.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/__init__.py) | 0 | 0 | 1 | `HEALTHY` | Package marker kosong. |
| 95 | [scrapers/base_scraper.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/base_scraper.py) | 701 | 11 | 5 | `SECURITY/FINANCIAL_RISK` | `Path(os.getcwd()) / "data/sessions/browser_profile"` (beda dgn `profile_reaper` `DATA_DIR`); 0 SSRF guard; 16 silent except; `ProfileLock` diam-diam fallback ke ephemeral; CRLF. |
| 96 | [scrapers/models.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/models.py) | 61 | 10 | 4 | `SMELL` | `CalendarEvent.time` bertipe `str` bebas tanpa validasi UTC ISO-8601. |
| 97 | [scrapers/profile_reaper.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/profile_reaper.py) | 129 | 1 | 1 | `SMELL` | Memakai `DATA_DIR` (putus dgn `BaseScraper` CWD); bug `total_freed_bytes` overcount hingga 7x di dalam inner loop (`L87-90`). |
| 98 | [scrapers/calendar/\_\_init\_\_.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/calendar/__init__.py) | 0 | 0 | 0 | `HEALTHY` | Package marker kosong. |
| 99 | [scrapers/calendar/calendar_finnhub.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/calendar/calendar_finnhub.py) | 342 | 2 | 2 | `FINANCIAL_RISK` | `afetch_earnings_calendar` buat raw `aiohttp.ClientSession` (`L335`); sync `requests.get` + `time.sleep`; **silent `[]` pada 403/outage membutakan blackout `RiskGate`**; 0 SSRF. |
| 100 | [scrapers/calendar/calendar_forexfactory.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/calendar/calendar_forexfactory.py) | 417 | 3 | 2 | `SECURITY/FINANCIAL_RISK` | Raw `urllib.request.urlopen` tanpa SSRF; CWD cache path; fallback timestamp raw non-ISO & naive `T00:00:00Z` tanpa konversi ET->UTC; duplikasi logic & non-atomic cache write. |
| 101 | [scrapers/calendar/calendar_investing.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/calendar/calendar_investing.py) | 690 | 3 | 3 | `SECURITY/FINANCIAL_RISK` | CWD cache & profile; **fallback timezone mesin lokal (`L565`) & timestamp non-ISO (`L662`)**; 16 silent except; duplikat bug overcount 7x cache cleaner; `print()` di `__main__`. |
| 102 | [scrapers/macro/\_\_init\_\_.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/macro/__init__.py) | 0 | 0 | 0 | `HEALTHY` | Package marker kosong. |
| 103 | [scrapers/macro/bank_indonesia.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/macro/bank_indonesia.py) | 210 | 1 | 1 | `SMELL` | `fetch_with_retry` tanpa `session`; `yf.Ticker` `run_in_executor` tanpa `asyncio.timeout` (`L190`); unused `import aiohttp`; 0 SSRF. |
| 104 | [scrapers/macro/central_bank_doc_scraper.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/macro/central_bank_doc_scraper.py) | 635 | 1 | 2 | `SECURITY/FINANCIAL_RISK` | Mengambil `target_link` dinamis dari HTML eksternal lalu fetch **tanpa `ssrf_guard`**; raw `ClientSession` via `fetch_with_retry`; dead `_get_benchmark_document_text()`; unused params. |
| 105 | [scrapers/macro/cme_fedwatch.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/macro/cme_fedwatch.py) | 485 | 1 | 3 | `FINANCIAL_RISK` | **Hardcode `0.0525` (5.25%) Fed rate fallback (`L291`) merusak perhitungan HIKE/CUT bps**; `asyncio.run()` di sync; `time.sleep` polling; 8 silent except. |
| 106 | [scrapers/macro/generic_gov_stats_fetcher.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/macro/generic_gov_stats_fetcher.py) | 385 | 1 | 2 | `SMELL` | Raw `aiohttp.ClientSession` per call (`L302`); silent `except Exception: pass` pada FRED API (`L324`); 0 SSRF; CRLF. |
| 107 | [scrapers/macro/macro_trigger_router.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/macro/macro_trigger_router.py) | 150 | 2 | **0** | `SMELL` | Router async bersih, namun **0 unit test**. |
| 108 | [scrapers/news/\_\_init\_\_.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/news/__init__.py) | 0 | 0 | 0 | `HEALTHY` | Package marker kosong. |
| 109 | [scrapers/news/kitco_news.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/news/kitco_news.py) | 105 | 1 | 2 | `SMELL` | Silent `[]` on error; fallback waktu relatif ke `now_utc`; unsanitized HTML; 0 SSRF. |
| 110 | [scrapers/news/rss_base.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/news/rss_base.py) | 154 | 16 | 4 | `SECURITY/FINANCIAL_RISK` | **Bypass `HttpClientFactory` & `ssrf_guard`** (`feedparser` `urllib`); **return `[]` pada HTTP >=400/error (menyembunyikan total outage dari `ScraperRunner` & alert Telegram)**; skip UTC norm jika tidak ada `":"`; HTML tanpa `PromptInjectionScanner`. |
| 111 | [scrapers/news/rss_bloomberg.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/news/rss_bloomberg.py) | 10 | 1 | 1 | `SMELL` | Subclass tipis; mewarisi seluruh cacat `rss_base.py`. |
| 112 | [scrapers/news/rss_boe.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/news/rss_boe.py) | 19 | 1 | **0** | `SMELL` | Mewarisi cacat `rss_base.py`; **0 unit test**; CRLF. |
| 113 | [scrapers/news/rss_boj.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/news/rss_boj.py) | 15 | 1 | **0** | `SMELL` | Mewarisi cacat `rss_base.py`; **0 unit test**; CRLF. |
| 114 | [scrapers/news/rss_cnbc.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/news/rss_cnbc.py) | 13 | 1 | 1 | `SMELL` | Mewarisi cacat `rss_base.py`. |
| 115 | [scrapers/news/rss_coindesk.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/news/rss_coindesk.py) | 10 | 1 | 1 | `SMELL` | Mewarisi cacat `rss_base.py`. |
| 116 | [scrapers/news/rss_dow_jones.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/news/rss_dow_jones.py) | 10 | 1 | 1 | `SMELL` | Mewarisi cacat `rss_base.py`. |
| 117 | [scrapers/news/rss_ecb.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/news/rss_ecb.py) | 19 | 1 | **0** | `SMELL` | Mewarisi cacat `rss_base.py`; **0 unit test**; CRLF. |
| 118 | [scrapers/news/rss_fed.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/news/rss_fed.py) | 20 | 1 | **0** | `SMELL` | Mewarisi cacat `rss_base.py`; **0 unit test**; CRLF. |
| 119 | [scrapers/news/rss_forexlive.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/news/rss_forexlive.py) | 10 | 1 | 1 | `SMELL` | Mewarisi cacat `rss_base.py`. |
| 120 | [scrapers/news/rss_ft.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/news/rss_ft.py) | 10 | 1 | 1 | `SMELL` | Mewarisi cacat `rss_base.py`. |
| 121 | [scrapers/news/rss_fxstreet.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/news/rss_fxstreet.py) | 10 | 1 | 1 | `SMELL` | Mewarisi cacat `rss_base.py`. |
| 122 | [scrapers/news/rss_investing.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/news/rss_investing.py) | 10 | 1 | 1 | `SMELL` | Mewarisi cacat `rss_base.py`. |
| 123 | [scrapers/news/rss_marketwatch.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/news/rss_marketwatch.py) | 12 | 1 | 1 | `SECURITY_RISK` | **Cleartext `http://feeds.marketwatch.com/marketwatch/marketpulse/` (`L11`) — rentan MITM & injeksi berita palsu!** |
| 124 | [scrapers/news/rss_rba.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/news/rss_rba.py) | 35 | 1 | **0** | `SMELL` | Mutasi `self.feed_url` dalam loop; **0 unit test**; CRLF. |
| 125 | [scrapers/news/rss_reuters.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/news/rss_reuters.py) | 13 | 1 | 1 | `SMELL` | Proxy Google News RSS; mewarisi cacat `rss_base.py`. |
| 126 | [scrapers/news/rss_wsj.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/news/rss_wsj.py) | 10 | 1 | 1 | `SMELL` | Mewarisi cacat `rss_base.py`. |
| 127 | [scrapers/news/tradingview_news.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/news/tradingview_news.py) | 326 | 1 | 2 | `SECURITY_RISK` | Raw `urllib.request.urlopen`; fallback path ke dalam `src/.../data/sessions/tv_session.json` (`L58-63`); tulis CWD `Path("data") / "news"` (`L96`); 0 SSRF; unsanitized HTML. |
| 128 | [scrapers/sentiment/\_\_init\_\_.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/sentiment/__init__.py) | 0 | 0 | 0 | `HEALTHY` | Package marker kosong. |
| 129 | [scrapers/sentiment/binance_sentiment.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/sentiment/binance_sentiment.py) | 134 | 2 | **0** | `SMELL` | Raw `ClientSession` via `fetch_with_retry`; **0 unit test**; 0 SSRF. |
| 130 | [scrapers/sentiment/fxssi_sentiment.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/sentiment/fxssi_sentiment.py) | 304 | 2 | 3 | `FINANCIAL_RISK` | Raw `urllib.request.urlopen`; **thread Chromium zombie saat `asyncio.timeout(30)`**; **stale DB sentiment cache disajikan tanpa batas TTL**; raw `session.commit()`. |
| 131 | [scrapers/sentiment/myfxbook_sentiment.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/sentiment/myfxbook_sentiment.py) | 190 | 2 | 1 | `FINANCIAL_RISK` | **Thread Chromium zombie saat `asyncio.timeout(30)`**; **stale DB sentiment cache disajikan tanpa batas TTL**. |
| 132 | [scrapers/social/\_\_init\_\_.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/social/__init__.py) | 0 | 0 | 0 | `HEALTHY` | Package marker kosong. |
| 133 | [scrapers/social/twitter_watch.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/social/twitter_watch.py) | 352 | 2 | 2 | `SECURITY_RISK` | `self.seen_urls` diisi (`L333`) tapi **tak pernah dicek** (duplikasi tweet & unbounded set); filter prompt injection lemah (`[`->`(`); `md5`; `time.sleep` dalam loop. |
| 134 | [data_ingestion/data/sessions/twitter_quarantined.json](file:///D:/monika/src/monika/infrastructure/data_ingestion/data/sessions/twitter_quarantined.json) | 3 *(29B)* | 0 | 0 | `RUNTIME_ARTIFACT_POLLUTION` | **Artefak test/runtime `["fake_session.json"]` terkomit di dalam `src/`** dari migrasi `8c2b8fbdc`. Wajib dihapus (`git rm`). |

### 4.6 `infrastructure/data_ingestion/sources/` (26 File Python, 6.174 LOC)

| # | File | LOC | Prod | Test | Status | Ringkasan Temuan Forensik |
|---|---|---:|---:|---:|---|---|
| 135 | [sources/\_\_init\_\_.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/__init__.py) | 6 | 0 | 0 | `HEALTHY` | Docstring paket saja. |
| 136 | [sources/academic_search.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/academic_search.py) | 131 | 1 | 1 | `SECURITY_RISK` | Raw `aiohttp.ClientSession`; `response.text()` tanpa batas ukuran; `ET.fromstring` tanpa `defusedxml`. |
| 137 | [sources/bond_yields_fetcher.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/bond_yields_fetcher.py) | 299 | 4 | 3 | `SMELL` | Bypass `HttpClientFactory`; global mutable `_last_ecb_fetch_ts`; silent `continue` (`L235`); campur kwargs `timeout`/`timeout_seconds`. |
| 138 | [sources/bond_yields_yfinance.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/bond_yields_yfinance.py) | 23 | **0** | 1 | `DUPLICATE/SHIM` | Dead shim (0 prod caller; hidup hanya oleh `test_system_polish_invariants.py:118`). |
| 139 | [sources/bps_stats.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/bps_stats.py) | 128 | 1 | **0** | `FINANCIAL_RISK` | **0 unit test**; regex angka dari snippet web acak tanpa domain allowlist/cek tanggal lalu dilabeli **`"is_verified": True`**. |
| 140 | [sources/brent_yfinance.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/brent_yfinance.py) | 52 | 1 | 1 | `SMELL` | Silent DB fallback (`L32-33`); tanpa cek staleness close. |
| 141 | [sources/central_bank_watch.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/central_bank_watch.py) | 333 | 2 | 1 | `SMELL` | Global cache `_sovereign_yields_cache`; default `cur_rate = 0.0` saat gagal parse (`L102`); bypass `HttpClientFactory`. |
| 142 | [sources/cftc_cot.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/cftc_cot.py) | 349 | 2 | 2 | `SMELL` | **Inspeksi `sys.modules["unittest.mock"]` di produksi (`L79-83`)**; raw `aiohttp.ClientSession` (`L75`); silent rollback except. |
| 143 | [sources/circuit_breaker.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/circuit_breaker.py) | 276 | 4 | 2 | `FINANCIAL_RISK` | `self._lock` hanya dipakai di `record_feed_heartbeat()`, **6 method lain tanpa lock**; `time.time()` bukan `clock.now()`; duplikat `providers/circuit_breaker.py`. |
| 144 | [sources/coinglass_funding.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/coinglass_funding.py) | 264 | 2 | 4 | `FINANCIAL_RISK` | **`open_interest_usd` disamakan mentah dengan `open_interest_coins` (`L65-66,77-78` -> salah satuan 100.000x!)**; 8 broad except; bypass `HttpClientFactory`. |
| 145 | [sources/crypto_orderbook_depth.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/crypto_orderbook_depth.py) | 193 | 1 | 1 | `SMELL` | Raw `urllib.request.urlopen` tanpa cap ukuran; penalti hardcoded `50.0` bps saat depth habis (`L110`). |
| 146 | [sources/dxy_yfinance.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/dxy_yfinance.py) | 257 | 3 | 2 | `SMELL` | Broad `except Exception: existing_dates = set()` (`L225`) rawan duplicate DB insert. |
| 147 | [sources/eia_oil_inventory.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/eia_oil_inventory.py) | 122 | 2 | **0** | `SMELL` | **0 unit test**; bypass `HttpClientFactory`; truthiness check `if wow_change` di `0.0`. |
| 148 | [sources/fear_greed.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/fear_greed.py) | 137 | 3 | **0** | `FINANCIAL_RISK` | **0 unit test**; **fabrikasi `val = 50` saat simulasi (`L48`) & sintesis crypto F&G dari equity VIX tanpa `is_synthetic=True` (`L46`)**. |
| 149 | [sources/fed_liquidity_h41_fetcher.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/fed_liquidity_h41_fetcher.py) | 210 | 2 | 2 | `SMELL` | Raw `aiohttp.ClientSession` (`L64`); CRLF; loop serial 3 seri FRED. |
| 150 | [sources/fred_treasury_yield.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/fred_treasury_yield.py) | 493 | 1 | 4 | `FINANCIAL_RISK` | **Inspeksi `sys.modules["unittest.mock"]` di produksi (`L143-147`)**; `fetch_all()` membuang `macro_saved` dari dict return (`L239`); raw `aiohttp.ClientSession`. |
| 151 | [sources/gold_physical_radar.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/gold_physical_radar.py) | 121 | 1 | 2 | `SMELL` | Raw `urllib.request.urlopen`; return sintetik `conviction=0.5` / `NEUTRAL` pada kegagalan (`L87-88`). |
| 152 | [sources/leading_survey_fetcher.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/leading_survey_fetcher.py) | 251 | 2 | 1 | `SMELL` | Raw `aiohttp.ClientSession` (`L80`); silent except pada FRED `"."`/`"ND"` (`L119`). |
| 153 | [sources/market_stress_auction_fetcher.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/market_stress_auction_fetcher.py) | 326 | 2 | 2 | `SMELL` | Raw `aiohttp.ClientSession` (`L76,211`); asumsi hardcoded `15.0%` direct bidder untuk `dealer_pct` (`L145`). |
| 154 | [sources/prediction_market.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/prediction_market.py) | 299 | 1 | 1 | `SMELL` | Fabrikasi `volume=250000`/`liquidity=100000` saat simulasi (`L104-105`); 4 silent `except Exception: pass`. |
| 155 | [sources/sovereign_yield_spreads.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/sovereign_yield_spreads.py) | 462 | 1 | 3 | `FINANCIAL_RISK` | `YIELD_TICKERS` hilang ticker asing (`L52-54`); `get_spreads_sync()` selalu return `{}` di dalam event loop; 6 silent except; raw `urllib`. |
| 156 | [sources/validators.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/validators.py) | 141 | 2 | 2 | `SMELL` | Silent `continue` untuk bar tanpa timestamp (`L90-91`); 2 silent except parse tanggal. |
| 157 | [sources/vix_mt5.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/vix_mt5.py) | 76 | 1 | **0** | `FINANCIAL_RISK` | **0 unit test**; **5 panggilan sync `mt5.*` langsung di `async def` (`L48-66`)**; waktu broker dilabeli UTC (`L61`); `rates[0]["close"]` tanpa cek `> 0`/`isfinite` (`L68`). |
| 158 | [sources/vix_yfinance.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/vix_yfinance.py) | 510 | 3 | 1 | `FINANCIAL_RISK` | Tier 0 menulis timestamp broker-UTC korup ke `VIXData`; `isawaitable` mock scaffolding (`L360-365`); tanpa cek staleness; test mem-mock seluruh metode internal. |
| 159 | [sources/web_reader.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/web_reader.py) | 545 | 2 | 3 | `SECURITY_RISK` | **Wayback fallback tanpa batas `max_body_bytes` (OOM DoS)**; **browser fallback tanpa `SSRFEnforcingProxy` (SSRF 302 redirect/DNS rebinding)**; raw `aiohttp.ClientSession`; `callable(raw_ct)` mock hack (`L348`). |
| 160 | [sources/web_search.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/web_search.py) | 481 | 7 | 3 | `SECURITY_RISK` | 3 raw `aiohttp.ClientSession`; **DDG fallback tanpa `PromptInjectionScanner` & tanpa batas ukuran body (`L400-461`)**; MD5 cache key. |

### 4.7 `infrastructure/mcp/` (16 File Python: 10 Root + 6 `servers/`, 3.751 LOC)

| # | File | LOC | Prod | Test | Status | Ringkasan Temuan Forensik |
|---|---|---:|---:|---:|---|---|
| 161 | [mcp/\_\_init\_\_.py](file:///D:/monika/src/monika/infrastructure/mcp/__init__.py) | 9 | 0 | 0 | `HEALTHY` | Lupa ekspor `MonikaMcpDispatcher` di `__all__`. |
| 162 | [mcp/client.py](file:///D:/monika/src/monika/infrastructure/mcp/client.py) | 803 | 3 | 7 | `LAYER_VIOLATION / GOD_FILE / SECURITY_RISK` | God file; **3 direct `infra -> app` (`L26-28`)**; bocor subprocess/HTTP session saat handshake gagal (`L407`); raw `ClientSession`; unbounded SSE/stdio frame; schema poisoning; config drift vs `McpServerConfig`; 9 silent except. |
| 163 | [mcp/dispatcher.py](file:///D:/monika/src/monika/infrastructure/mcp/dispatcher.py) | 245 | 2 | 2 | `LAYER_VIOLATION / SECURITY_RISK` | **2 direct `infra -> app` (`L30-31`)**; **denylist 7 tool mengekspos `terminal_interactive_*`, `computer_use`, `place_order`, `execute_order`**; shared stateful `ToolGuardrailController`; crash JSON non-dict; lupa `parameters_schema`. |
| 164 | [mcp/event_bridge.py](file:///D:/monika/src/monika/infrastructure/mcp/event_bridge.py) | 89 | **0** | 1 | `UNWIRED/ORPHAN` | 0 prod caller; masuk daftar hapus SOTA spec; sync `stat()` di async loop. |
| 165 | [mcp/mcp_death_supervisor.py](file:///D:/monika/src/monika/infrastructure/mcp/mcp_death_supervisor.py) | 103 | 1 | 1 | `SMELL` | CRLF; blocking `subprocess.run` dalam signal handler; `SIG_IGN` -> `sys.exit`; `_tracked_pids` tanpa lock; risiko PID reuse. |
| 166 | [mcp/mcp_schema_cache.py](file:///D:/monika/src/monika/infrastructure/mcp/mcp_schema_cache.py) | 95 | 1 | 1 | `SECURITY_RISK` | Path relatif CWD `"data/cache/mcp_schemas"`; path traversal `server_name` (`../`); non-atomic write; hash abaikan env values. |
| 167 | [mcp/mcp_serve.py](file:///D:/monika/src/monika/infrastructure/mcp/mcp_serve.py) | 200 | **0** | 1 | `UNWIRED/ORPHAN / SECURITY_RISK / LAYER_VIOLATION` | 0 prod caller; 1 direct `infra -> app` (`L24`); **duplikat `dispatcher.py` tanpa guardrail/filter sama sekali (RCE + eksekusi order penuh!)**. |
| 168 | [mcp/oauth_handler.py](file:///D:/monika/src/monika/infrastructure/mcp/oauth_handler.py) | 138 | **0** | 1 | `UNWIRED/ORPHAN / SECURITY_RISK` | 0 prod caller; **OAuth CSRF (absen `state`) + Reflected XSS (`L80`) + token plaintext** + dead `lock_path`. |
| 169 | [mcp/protocol.py](file:///D:/monika/src/monika/infrastructure/mcp/protocol.py) | 64 | 8 | 3 | `SMELL` | `JsonRpcRequest`/`JsonRpcResponse` mati; tanpa helper `run_stdio` sehingga di-copy-paste 8 kali. |
| 170 | [mcp/server.py](file:///D:/monika/src/monika/infrastructure/mcp/server.py) | 396 | 2 | 2 | `LAYER_VIOLATION / FINANCIAL_RISK` | CRLF; **5 direct `infra -> app` (`L231-273`)**; **lapor paper `risk_pct` sebagai `"volume"` (`L221`)**; sync SQLite FTS5 di `async def`; split-brain CLI `monika mcp-serve` melewati dispatcher. |
| 171 | [mcp/servers/\_\_init\_\_.py](file:///D:/monika/src/monika/infrastructure/mcp/servers/__init__.py) | 3 | 0 | 0 | `HEALTHY` | Package marker. |
| 172 | [mcp/servers/excel_server.py](file:///D:/monika/src/monika/infrastructure/mcp/servers/excel_server.py) | 342 | 0* | **0** | `SECURITY_RISK` | Spawned `-m`; **0 tests**; **`expandvars` secret oracle (`L130`)**; formula injection (`=CMD`); zip-bomb & `range(1, start_row)` OOM; no NT guard; blocking I/O di async; leak `wb.close()`. |
| 173 | [mcp/servers/fetch_server.py](file:///D:/monika/src/monika/infrastructure/mcp/servers/fetch_server.py) | 159 | 0* | **0** | `SECURITY_RISK` | Spawned `-m`; **0 tests**; **DNS rebinding TOCTOU (`urllib`) + unbounded `.read()` OOM**; no `PromptInjectionScanner`; blocking I/O di async. |
| 174 | [mcp/servers/filesystem_server.py](file:///D:/monika/src/monika/infrastructure/mcp/servers/filesystem_server.py) | 381 | 0* | 1 | `SECURITY_RISK` | Spawned `-m`; **`expandvars` secret oracle (`L150`)**; **`fs_search_files` bypass blocklist (`L280`)**; lupa `settings.yaml`/`vault.enc`/`id_rsa`/NT guard; `local_market_fs` buka `fs_write_file`; blocking `rglob` di async. |
| 175 | [mcp/servers/google_sheets_server.py](file:///D:/monika/src/monika/infrastructure/mcp/servers/google_sheets_server.py) | 516 | 0* | **0** | `SECURITY_RISK` | Spawned `-m`; **0 tests**; **Drive query `q` injection (`L238`) + URL path traversal (`L311+`) + 8 `requests` tanpa timeout** + formula injection. |
| 176 | [mcp/servers/sqlite_server.py](file:///D:/monika/src/monika/infrastructure/mcp/servers/sqlite_server.py) | 208 | 0* | **0** | `SECURITY_RISK` | Spawned `-m`; **0 tests**; **`.split()` SQL bypass (`;ATTACH`/komentar) + `PRAGMA` abuse + akses ke `approvals.db`**; tanpa `set_authorizer()`/`set_progress_handler()`; blocking `sqlite3` di async. |

### 4.8 `infrastructure/sandboxes/` (7), `browser/` (3), `lsp/` (2) & `ml/` (2) (14 File Python, 3.310 LOC)

| # | File | LOC | Prod | Test | Status | Ringkasan Temuan Forensik |
|---|---|---:|---:|---:|---|---|
| 177 | [sandboxes/\_\_init\_\_.py](file:///D:/monika/src/monika/infrastructure/sandboxes/__init__.py) | 15 | 0 | 0 | `HEALTHY` | Lupa ekspor `PtyBridgeManager`/`PtyQueryResponder` di `__all__`. |
| 178 | [sandboxes/base.py](file:///D:/monika/src/monika/infrastructure/sandboxes/base.py) | 54 | 2 | **0** | `SMELL` | CRLF; **0 tests**; ABC sinkron sementara runtime async. |
| 179 | [sandboxes/docker_backend.py](file:///D:/monika/src/monika/infrastructure/sandboxes/docker_backend.py) | 134 | **0** | **0** | `UNWIRED/ORPHAN / SECURITY_RISK` | CRLF; **0 prod & 0 test**; unhardened `docker exec`, tanpa `TerminalGuard`/`env_sanitizer`, proses container zombie saat timeout; dead `auto_start`. |
| 180 | [sandboxes/local_backend.py](file:///D:/monika/src/monika/infrastructure/sandboxes/local_backend.py) | 278 | 1* | 3 | `SECURITY_RISK` | Kelas `LocalTerminalBackend` 0 prod caller (hanya Win32 helper privat dipakai `persistent_session_kernel.py`); **`shell=True` (`L191`) + Win32 Job breakaway race + 0 memory limit + `env.update` tak disanitasi**. |
| 181 | [sandboxes/pty_bridge.py](file:///D:/monika/src/monika/infrastructure/sandboxes/pty_bridge.py) | 364 | 2 | 1 | `SECURITY_RISK` | **Bypass `\x1b` & multi-line pada `TerminalGuard` (`L152-201`)**; fake pipe PTY (`_h_pc=None`); `create_subprocess_shell`; cross-import privat `mcp.client._PopenStdioProcess`; lock ditahan saat `await close_process()`; untracked `create_task`. |
| 182 | [sandboxes/pty_query_responder.py](file:///D:/monika/src/monika/infrastructure/sandboxes/pty_query_responder.py) | 115 | 3 | 1 | `SMELL` | Stdout ESC tak terpercaya memicu tulis ke stdin; duplikat shim 12 baris di `application/.../environments/`. |
| 183 | [sandboxes/worktree_manager.py](file:///D:/monika/src/monika/infrastructure/sandboxes/worktree_manager.py) | 169 | **0** | 2 | `UNWIRED/ORPHAN / SECURITY_RISK` | 0 prod caller; **git option injection (`-` tanpa `--`) + hooks/fsmonitor aktif + `remove_worktree` `OR` bisa `rmtree` sembarang dir di `%TEMP%`**. |
| 184 | [browser/\_\_init\_\_.py](file:///D:/monika/src/monika/infrastructure/browser/__init__.py) | 22 | 0 | 0 | `HEALTHY` | Ekspor `PlaywrightBrowserController` bersih. |
| 185 | [browser/playwright_controller.py](file:///D:/monika/src/monika/infrastructure/browser/playwright_controller.py) | 262 | 1 | 3 | `SECURITY_RISK` | **Izinkan `file://`/`data:`/`javascript:`/`chrome://` + absen `--proxy-bypass-list=<-loopback>` (bypass proxy untuk `127.0.0.1`!)**; tanpa `PromptInjectionScanner`; tanpa crash recovery (`is_connected()`) & batas halaman. |
| 186 | [browser/ssrf_proxy.py](file:///D:/monika/src/monika/infrastructure/browser/ssrf_proxy.py) | 288 | 1 | 2 | `SECURITY_RISK` | **Strip `Transfer-Encoding: chunked` namun kirim chunk mentah (smuggling)**; `Host` spoofing & leak userinfo; `GET https://` kirim plaintext ke `:443`; port `0` -> `80`; tanpa cap koneksi & idle timeout; duplikat DNS resolver `ssrf_guard`. |
| 187 | [lsp/\_\_init\_\_.py](file:///D:/monika/src/monika/infrastructure/lsp/__init__.py) | 27 | 0 | 0 | `HEALTHY` | Ekspor `LspService` bersih. |
| 188 | [lsp/lsp_service.py](file:///D:/monika/src/monika/infrastructure/lsp/lsp_service.py) | 736 | 1 | 2 | `SECURITY_RISK` | **Workspace escape (0 cek `is_relative_to`/secret/NT) + `stderr=PIPE` tidak pernah dikuras (deadlock >4KB) + warisi seluruh host secrets**; `cmd.exe /c` zombie `node.exe`; unsync stdin; blocking `os.walk`; UTF-16 offset salah; dead `close_file`; import-time CWD singleton. |
| 189 | [ml/\_\_init\_\_.py](file:///D:/monika/src/monika/infrastructure/ml/__init__.py) | 7 | 0 | 1 | `HEALTHY` | Ekspor `TimesFMEngine`. |
| 190 | [ml/timesfm_engine.py](file:///D:/monika/src/monika/infrastructure/ml/timesfm_engine.py) | 839 | 14 | 9 | `FINANCIAL_RISK / GOD_FILE` | God file; **`from unittest.mock import MagicMock` di produksi (`L615`)**; **OHLCV `NaN`/non-positif merusak JSON DB (`allow_nan=True`) + 0 cek monotonisitas kuantil + GARCH `is_fallback=True` tak pernah dicek `RiskGate`/`Arbitrator`**; autospawn thread di `__init__` untuk 13 read caller; unauth SSRF sidecar; bar-open look-ahead risk; `round(...,5)` & `set_num_threads(8)`. |

**Verifikasi Sensus**: `36 (providers) + 39 (llm) + 9 (api) + 5 (auth) + 3 (credentials) + 41 (data_ingestion root+scrapers) + 1 (twitter_quarantined.json) + 26 (sources) + 16 (mcp) + 7 (sandboxes) + 3 (browser) + 2 (lsp) + 2 (ml) = 190 file eksak (189 Python + 1 JSON, 100,00% coverage).`

---

## 5. Daftar Temuan Lengkap (*Exhaustive Deduplicated Findings Ledger*)

Seluruh temuan dari audit 5 sub-domain telah dideduplikasi dan dinormalisasi menjadi: **27 CRITICAL**, **32 HIGH**, **24 MEDIUM**, dan **12 LOW** (**Total 95 Temuan Unik**).

---

### 5.1 CRITICAL FINDINGS (`F5-CRIT-01` s/d `F5-CRIT-27`)

#### [F5-CRIT-01] Headless Browser Mengizinkan `file://`/`data:`/`javascript:` & Chromium Melewati Proxy pada `localhost`/`127.0.0.1`
- **Keparahan & Dimensi**: `CRITICAL | Dimensi A6, A9 & A12`
- **Lokasi**: [playwright_controller.py#L103-L123](file:///D:/monika/src/monika/infrastructure/browser/playwright_controller.py#L103-L123), [browser_session_tools.py#L30-L33](file:///D:/monika/src/monika/application/analysis/tools/domain/browser_session_tools.py#L30-L33), [test_session_browser.py#L38-L53](file:///D:/monika/tests/unit/infrastructure/browser/test_session_browser.py#L38-L53)
- **Bukti Kode**:
  ```python
  self._browser = await self._playwright.chromium.launch(
      headless=True,
      args=["--disable-webrtc", "--force-webrtc-ip-handling-policy=disable_non_proxied_udp"],
      proxy={"server": self._proxy.proxy_url, ...},
  )
  ...
  if url:
      await page.goto(url, wait_until="domcontentloaded", timeout=15000)
  ```
- **Akar Masalah**: `get_or_open_page()`/`navigate()` tidak memvalidasi skema URL (bahkan `browser_session_tools.py:32` mendokumentasikan `file://` dan `test_session_browser.py` melindunginya — bertentangan dengan larangan di `monika_sota_unified_harness_architecture.md:47`). Selain itu Chromium secara default mengecualikan `localhost`/`127.0.0.1`/`[::1]` dari HTTP proxy kecuali flag `--proxy-bypass-list=<-loopback>` dipasang.
- **Dampak Pemilik & Teknis**: Prompt injection dapat membaca `.env`, `vault.enc`, `settings.yaml`, atau mengakses Dashboard API `127.0.0.1:8000` / TimesFM sidecar `:8002` melewati `SSRFEnforcingProxy`.
- **Blueprint Perbaikan**: Wajibkan `async_validate_request_url(url)` dengan allowlist ketat `{"http", "https"}` sebelum `goto` dan di dalam `context.route("**/*", ...)`; tambahkan `"--proxy-bypass-list=<-loopback>"`, `service_workers="block"`, `accept_downloads=False`; ubah `test_session_browser.py` agar menguji penolakan `file://` secara *fail-closed*.

#### [F5-CRIT-02] Env-Var Secret Exfiltration Oracle (`os.path.expandvars`) di `filesystem_server.py` & `excel_server.py`
- **Keparahan & Dimensi**: `CRITICAL | Dimensi A9`
- **Lokasi**: [filesystem_server.py#L148-L158,L208-L210](file:///D:/monika/src/monika/infrastructure/mcp/servers/filesystem_server.py#L148-L158), [excel_server.py#L130-L141](file:///D:/monika/src/monika/infrastructure/mcp/servers/excel_server.py#L130-L141)
- **Bukti Kode**:
  ```python
  p = Path(os.path.expandvars(os.path.expanduser(raw_path)))
  if not p.is_absolute():
      p = (self.root_dir / p).resolve()
  ...
  if not p.exists():
      raise FileNotFoundError(f"File not found: {p}")
  ```
- **Akar Masalah**: `os.path.expandvars()` mengekspansi `%SECRET%` / `$SECRET` dari env host menjadi bagian dari path relatif di dalam `root_dir`, lolos pemeriksaan `is_relative_to(root_dir)`, lalu dipantulkan balik dalam pesan `FileNotFoundError`.
- **Dampak Pemilik & Teknis**: Kebocoran kredensial plaintext (`OPENAI_API_KEY`, `MT5_PASSWORD`, `DATABASE_URL`) lewat satu panggilan tool `fs_read_file` / `excel_read`.
- **Blueprint Perbaikan**: Hapus total `os.path.expandvars()` dan `os.path.expanduser()` di kedua server; sanitasi pesan error agar tidak mencetak path sistem yang telah di-resolve.

#### [F5-CRIT-03] `filesystem_server.py`: Blocklist Tidak Lengkap, `fs_search_files` Tanpa Filter, Tanpa NT-Guard & `local_market_fs` Bisa Menulis
- **Keparahan & Dimensi**: `CRITICAL | Dimensi A6 & A9`
- **Lokasi**: [filesystem_server.py#L159-L173,L252-L293](file:///D:/monika/src/monika/infrastructure/mcp/servers/filesystem_server.py#L159-L173), [settings.example.yaml#L3278-L3283](file:///D:/monika/config/settings.example.yaml#L3278-L3283)
- **Bukti Kode**: `fs_search_files` melakukan `for child in p.rglob(pattern): text = child.read_text(...)` (`L280-290`) tanpa pernah memanggil `_resolve_path(str(child))`; `_resolve_path` lupa memblokir `settings.yaml`, `vault.enc`, `id_rsa`, `.pgpass`, dan `is_dangerous_nt_namespace()`; `settings.example.yaml` melabeli `local_market_fs` sebagai *read-only* namun menjalankan `filesystem_server.py` dengan `fs_write_file` aktif.
- **Dampak Pemilik & Teknis**: Rahasia di `.env`/`settings.yaml` dapat dicari via `fs_search_files(containing_text="sk-")`, dan modul keamanan (`terminal_guard.py`) dapat ditimpa via `fs_write_file` (-> RCE).
- **Blueprint Perbaikan**: Gunakan `assert_safe_read_path`/`assert_safe_write_path` + `PROTECTED_TARGETS` + `nt_guard`; filter tiap anak di `fs_list_directory` & `fs_search_files` lewat `_resolve_path` dengan batas ukuran `<= 5 MiB`; tambahkan flag `--read-only` untuk `local_market_fs` yang meniadakan `fs_write_file`.

#### [F5-CRIT-04] `MonikaMcpDispatcher` Denylist 7 Tool Mengekspos Interactive Shell, CUA & Order Tools; `mcp_serve.py` Unguarded RCE
- **Keparahan & Dimensi**: `CRITICAL | Dimensi A2 & A9`
- **Lokasi**: [dispatcher.py#L56-L70](file:///D:/monika/src/monika/infrastructure/mcp/dispatcher.py#L56-L70), [mcp_serve.py#L105-L123](file:///D:/monika/src/monika/infrastructure/mcp/mcp_serve.py#L105-L123)
- **Bukti Kode**: `_is_tool_exposed()` hanya memblokir `{"terminal", "write_file", "execute_code", "run_saved_script", "propose_action", "patch", "apply_file_patch"}`, membiarkan `terminal_interactive_open/send/read/signal/close`, `process_manage`, `save_script`, `computer_use`, `browser_session_navigate`, `place_order`, `execute_order`, dan `close_positions_batch` terbuka untuk klien MCP eksternal! Duplikatnya `mcp_serve.py` bahkan tidak memiliki filter atau `ToolGuardrailController` sama sekali.
- **Dampak Pemilik & Teknis**: Klien MCP eksternal dapat mengeksekusi perintah shell interaktif, mengontrol mouse/keyboard desktop, atau memanggil tool order tanpa izin.
- **Blueprint Perbaikan**: Ganti denylist dengan **fail-closed capability allowlist** (`ToolCapability.READ` dan `ToolCapability.PURE_COMPUTE` saja, kecuali mode developer eksplisit); hapus `mcp/mcp_serve.py`.

#### [F5-CRIT-05] `PtySession.write_input`: Bypass `TerminalGuard` via Prefix `\x1b` & Variabel Shell Multi-Baris
- **Keparahan & Dimensi**: `CRITICAL | Dimensi A8 & A9`
- **Lokasi**: [pty_bridge.py#L145-L201](file:///D:/monika/src/monika/infrastructure/sandboxes/pty_bridge.py#L145-L201)
- **Bukti Kode**:
  ```python
  if data in ("\x03", "\x04") or data.startswith("\x1b"):
      self.process.stdin.write(data.encode("utf-8"))
      await self.process.stdin.drain()
      return
  ```
- **Akar Masalah**: Setiap input berawalan `\x1b` langsung ditulis ke `stdin` tanpa masuk `_input_line_buffer` dan tanpa dicek `is_hardline_blocked_command()`. Selain itu, shell interaktif menyimpan state variabel antar-baris (`a=".e"; b="nv"; cat "$a$b"`), dan `PtySession` sebenarnya memakai *fake pipe shell* (`create_subprocess_shell`, `_h_pc=None`).
- **Dampak Pemilik & Teknis**: Kontrol keamanan `TerminalGuard` pada terminal web/PTY dapat dilewati dengan satu byte `\x1b`.
- **Blueprint Perbaikan**: Batasi passthrough `\x1b` ketat ke regex urutan tombol navigasi (`^\x1b\[[0-9;]*[A-D~]$`); wajibkan RBAC `Role.ADMIN` + isolasi OS (`pywinpty`/ConPTY atau `pty.openpty()`) dan jangan ekspos `terminal_interactive_*` ke MCP; ganti `create_subprocess_shell` dengan `create_subprocess_exec`.

#### [F5-CRIT-06] `LocalTerminalBackend`: `shell=True`, Unsanitized Env Override & Win32 Job Breakaway Race
- **Keparahan & Dimensi**: `CRITICAL | Dimensi A8 & A9`
- **Lokasi**: [local_backend.py#L71-L103,L143-L225](file:///D:/monika/src/monika/infrastructure/sandboxes/local_backend.py#L143-L225)
- **Bukti Kode**: `sanitized_env.update(env)` (`L151`) mengizinkan injeksi `LD_PRELOAD`/`PYTHONPATH`/`HTTP_PROXY`; `subprocess.Popen(cmd, shell=True)` (`L191`) dipanggil pada metakarakter; `_assign_process_to_job(h_job, proc)` dipanggil **setelah** proses berjalan (`L205` — race breakaway anak proses) dan tanpa limit RAM/CPU.
- **Dampak Pemilik & Teknis**: Anak proses bisa lolos dari pembatasan Job Object dan menghabiskan memori host atau mengeksekusi subshell tersembunyi.
- **Blueprint Perbaikan**: Hapus `shell=True`; gunakan pola `CREATE_SUSPENDED` -> `AssignProcessToJobObject` (dengan `JobMemoryLimit`) -> `ResumeThread` di utilitas terpusat `win32_job.py`; bersihkan `env` pemanggil terhadap `DANGEROUS_INJECTION_KEYS`.

#### [F5-CRIT-07] `sqlite_server.py`: Filter Keyword `.split()` Mudah Ditembus, `PRAGMA` Abuse & Akses DB Sensitif
- **Keparahan & Dimensi**: `CRITICAL | Dimensi A8 & A9`
- **Lokasi**: [sqlite_server.py#L93-L144,L173](file:///D:/monika/src/monika/infrastructure/mcp/servers/sqlite_server.py#L93-L144)
- **Bukti Kode**: `if forbid in normalized_q.split():` (`L130`) gagal memblokir `;ATTACH` tanpa spasi atau komentar `SELECT/*...*/`; `PRAGMA` diizinkan bebas (bocor path via `PRAGMA database_list`); mengizinkan pembacaan `approvals.db`/`webhook_nonces.db`; tidak memakai `set_authorizer()`/`set_progress_handler()`; blocking `sqlite3` di dalam `async def`.
- **Dampak Pemilik & Teknis**: Query berbahaya dapat menembus filter read-only, membekukan server lewat *Cartesian join* DoS, atau membaca DB keamanan operasional.
- **Blueprint Perbaikan**: Pasang `conn.set_authorizer()` yang hanya mengizinkan `SQLITE_SELECT` & `SQLITE_READ` pada tabel allowlist, aktifkan `PRAGMA query_only = ON`, tambahkan `set_progress_handler` timeout, batasi `db_path` ke allowlist eksplisit, dan jalankan di `asyncio.to_thread()`.

#### [F5-CRIT-08] `LspService`: Workspace Escape, Deadlock Pipa `stderr` & Pewarisan Seluruh Rahasia Host
- **Keparahan & Dimensi**: `CRITICAL | Dimensi A8 & A9`
- **Lokasi**: [lsp_service.py#L114-L121,L397-L417,L452-L498](file:///D:/monika/src/monika/infrastructure/lsp/lsp_service.py#L114-L121)
- **Bukti Kode**: `create_subprocess_exec(..., stderr=PIPE)` (`L114-121`) tanpa `env=` (mewarisi seluruh `os.environ` secret host) dan **tidak pernah membaca `stderr`** (deadlock permanen saat output >4KB di Windows!); `query()` (`L463-467`) tidak pernah mengecek `p.is_relative_to(self.workspace_root)`, `nt_guard`, atau `is_secret_credential_file()`.
- **Dampak Pemilik & Teknis**: Tool `lsp_query` bisa membaca file rahasia di luar workspace; server bahasa (`pyright`/`rust-analyzer`) akan deadlock membekukan agen trading; plugin/proc-macro pihak ketiga menerima semua API key & password MT5; `cmd.exe /c` meninggalkan zombie `node.exe`.
- **Blueprint Perbaikan**: Terapkan `assert_safe_read_path` dalam `workspace_root`; spawn task `_drain_stderr()` berbatas; wajibkan `env=get_sanitized_environment()`; ikat child process ke Win32 Job Object / process group.

#### [F5-CRIT-09] `fetch_server.py` DNS Rebinding SSRF + OOM & `excel_server.py` Formula Injection / `start_row` OOM
- **Keparahan & Dimensi**: `CRITICAL | Dimensi A8 & A9`
- **Lokasi**: [fetch_server.py#L84-L95](file:///D:/monika/src/monika/infrastructure/mcp/servers/fetch_server.py#L84-L95), [excel_server.py#L168-L247](file:///D:/monika/src/monika/infrastructure/mcp/servers/excel_server.py#L168-L247)
- **Akar Masalah**: `fetch_server.py` memvalidasi URL lalu membuka `urllib.request` (DNS lookup kedua -> TOCTOU DNS rebinding), memanggil `response.read()` tanpa batas byte (OOM DoS), melewati `PromptInjectionScanner`, dan blocking event loop. `excel_server.py` mengalokasikan `list(range(1, start_row))` tanpa batas atas (OOM instan), membuka `.xlsx` tanpa batas ukuran (zip-bomb), dan menulis nilai formula `=CMD|...` mentah ke `.csv`/`.xlsx`.
- **Dampak Pemilik & Teknis**: Crash OOM host atau SSRF jaringan internal via fetch; eksekusi formula Excel/CSV saat pemilik membuka file laporan.
- **Blueprint Perbaikan**: Migrasi `fetch_server.py` ke `aiohttp` + `SSRFPinningResolver` + `trust_env=False` + stream cap `<= 2 MiB` + `PromptInjectionScanner`; di `excel_server.py`, batasi ukuran file `<= 25 MiB`, clamp `start_row`, dan escape prefix `=+-@\t\r` saat menulis sel.

#### [F5-CRIT-10] `WebReader` Browser SSRF + Wayback OOM & `0/41` Scrapers Pakai `ssrf_guard` + Cleartext `http://` RSS
- **Keparahan & Dimensi**: `CRITICAL | Dimensi A8 & A9`
- **Lokasi**: [web_reader.py#L187-L263](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/web_reader.py#L187-L263), [rss_marketwatch.py#L11](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/news/rss_marketwatch.py#L11), [central_bank_doc_scraper.py#L283-L314](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/macro/central_bank_doc_scraper.py#L283-L314), [rss_base.py#L56-L70](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/news/rss_base.py#L56-L70)
- **Bukti Kode**: `web_reader.py#L250-255` memanggil `await resp.text(errors="replace")` tanpa `max_body_bytes` di `_read_archive_fallback()`, dan `_read_url_with_browser()` (`L187-198`) membuka Chromium **tanpa `SSRFEnforcingProxy`** (rentan redirect 302 ke `169.254.169.254`/`127.0.0.1`). Di sisi `scrapers/`, **0 dari 41 file** memakai `ssrf_guard`, `CentralBankDocScraper` mengikuti `href` HTML dinamis tanpa validasi, dan `rss_marketwatch.py:11` menggunakan `http://feeds.marketwatch.com/...` cleartext!
- **Dampak Pemilik & Teknis**: Serangan MITM dapat menyuntik berita palsu lewat feed `http://`; redirect berbahaya dari URL eksternal dapat memicu SSRF atau menghabiskan RAM daemon via Wayback fallback.
- **Blueprint Perbaikan**: Ubah `rss_marketwatch.py` ke `https://`; terapkan `max_body_bytes` di `_read_archive_fallback()`; wajibkan `SSRFEnforcingProxy` di browser fallback `WebReader`; terapkan `async_validate_request_url` + `HttpClientFactory` pada seluruh RSS & scraper dinamis.

#### [F5-CRIT-11] Deadlock/Zombie Thread Lock File OAuth Windows (`while True: msvcrt.locking`) & Fail-Open Token Expiry
- **Keparahan & Dimensi**: `CRITICAL | Dimensi A8 & A9`
- **Lokasi**: [oauth_store.py#L48-L149,L185-L221,L290-L356,L406-L428](file:///D:/monika/src/monika/infrastructure/auth/oauth_store.py#L118-L124), [claude_oauth.py#L43-L72,L166-L240](file:///D:/monika/src/monika/infrastructure/auth/claude_oauth.py#L43-L72)
- **Bukti Kode**:
  ```python
  while True:
      try:
          msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
          break
      except OSError:
          time.sleep(0.05)
  ```
- **Akar Masalah**: `async_auth_refresh_lock()` menjalankan `while True: msvcrt.locking(..., LK_LOCK)` tanpa timeout atau cancel flag di `asyncio.to_thread()` (pada `CancelledError`, thread terus berputar & beradu dengan `fh.close()` di `finally:`). Selain itu `is_token_expiring()` default ke `fail_closed=False` (dilupakan di `claude_oauth.py`), dan `save_oauth_tokens`/`save_oauth_account`/`delete_oauth_account` melakukan read-modify-write vault tanpa lock lintas-proses.
- **Dampak Pemilik & Teknis**: Kontensi refresh OAuth pada Windows dapat membekukan thread-pool daemon selamanya dan merusak pembaruan kredensial konkuren; token kedaluwarsa yang gagal parse lolos sebagai valid.
- **Blueprint Perbaikan**: Ganti `LK_LOCK` + `while True` dengan `msvcrt.LK_NBLCK` ber-timeout (`15s`) + `threading.Event` cancel flag; ubah default `is_token_expiring(..., fail_closed: bool = True)`; bungkus RMW vault akun dalam `cross_process_auth_lock`.

#### [F5-CRIT-12] Rem Anggaran AI (*Budget Governor*) Bocor 3 Lapis (*Fail-Open*) & Pembalikan Allowlist Langganan Flat-Rate
- **Keparahan & Dimensi**: `CRITICAL | Dimensi A6 & A7 (§1 Safety)`
- **Lokasi**: [fallback_wrapper.py#L235-L245,L360-L374](file:///D:/monika/src/monika/infrastructure/providers/fallback_wrapper.py#L235-L245), [cost_tracker.py#L533-L539](file:///D:/monika/src/monika/infrastructure/database/cost_tracker.py#L533-L539), [gemini_provider.py#L167-L185,L248-L250](file:///D:/monika/src/monika/infrastructure/providers/gemini_provider.py#L248-L250), [pricing.py#L508-L542](file:///D:/monika/src/monika/core/analytics/pricing.py#L508-L542)
- **Akar Masalah**: (1) `_is_budget_paused_now()` gagal terbuka (`return False`) saat cold boot (`_cached_pause_state = None`), mengabaikan bucket `"general"`, dan menelan error -> `False`. (2) `max_cost_per_call` hanya mencatat `logger.warning` tanpa memblokir slot. (3) `GeminiProvider._get_api_key` diam-diam jatuh ke `self.paid_api_key` (`L248-250`) tanpa cek `is_budget_paused_cached()` atau mode `"free"`. (4) `pricing.is_paid_model()` lupa memasukkan `"codex"` & `"claude_agent"` ke allowlist langganan gratis (sehingga keduanya diblokir saat budget pause!), sementara direct `"gemini"` justru default `False` (gratis).
- **Dampak Pemilik & Teknis**: Tagihan API berbayar tetap mengalir melewati batas harian/bulanan NFR-4, sedangkan langganan flat-rate ChatGPT/Claude malah dihentikan secara keliru.
- **Blueprint Perbaikan**: Hidrasi cache `CostTracker` saat startup & buat `_is_budget_paused_now` *fail-closed* (`True`) jika cache belum siap; teruskan bucket (`trading`/`general`); enforce `est_cost > max_cost_per_call` sebagai skip; blokir `paid_api_key` fallback di `GeminiProvider` bila `gemini_tier == "free"` atau budget paused; tambahkan `"codex"`/`"claude_agent"` ke allowlist `pricing.py` dan fail-closed `True` untuk Gemini bila ada paid key tanpa flag free eksplisit.

#### [F5-CRIT-13] Penelanan Error Senyap di 5 Driver LLM Utama Membutakan `FallbackClientWrapper` & `ProviderCircuitBreaker`
- **Keparahan & Dimensi**: `CRITICAL | Dimensi A8, A10 & A11`
- **Lokasi**: [anthropic_provider.py#L371-L407,L514-L539](file:///D:/monika/src/monika/infrastructure/providers/anthropic_provider.py#L371-L407), [openai_provider.py#L865-L940,L1312-L1320,L1489-L1497](file:///D:/monika/src/monika/infrastructure/providers/openai_provider.py#L935-L940), [gemini_provider.py#L598-L611,L849-L856](file:///D:/monika/src/monika/infrastructure/providers/gemini_provider.py#L849-L856), [groq_provider.py#L223-L282](file:///D:/monika/src/monika/infrastructure/providers/groq_provider.py#L223-L282), [typesafe_provider.py#L294-L296](file:///D:/monika/src/monika/infrastructure/providers/typesafe_provider.py#L294-L296)
- **Akar Masalah**: Kelima driver menangkap error HTTP `401`/`402`/`403`/`429`/`529`, tidur inline `3–8` detik, lalu mengembalikan `None` (khusus `OpenAIProvider` saat bukan subclass). Akibatnya `FallbackClientWrapper` masuk jalur `is_empty_res` bukan exception handler — tidak pernah menjalankan `classify_error()`, `ProviderCircuitBreaker`, `EndpointBlackhole`, atau pembekuan API key mati!
- **Dampak Pemilik & Teknis**: Kunci API kedaluwarsa (`401`) atau kehabisan saldo (`402`) terus dicoba berulang kali di setiap siklus aset sambil membakar latensi tanpa alarm failover akurat.
- **Blueprint Perbaikan**: Wajibkan semua driver melempar exception bertipe (`APIStatusError`/`RateLimitError`/SDK error) secara konsisten di `generate`, `generate_content`, `classify_json`, dan `run_tool_agent`; pusatkan retry, circuit breaker, dan klasifikasi cooldown di `FallbackClientWrapper`.

#### [F5-CRIT-14] `FallbackClientWrapper` Mengembalikan `MockResponse` Palsu Saat Gagal Total & Mengarang `_confidence = 0.85`
- **Keparahan & Dimensi**: `CRITICAL | Dimensi A7 & A11 (§1 Fail-Closed)`
- **Lokasi**: [fallback_wrapper.py#L1134-L1140,L1217-L1247](file:///D:/monika/src/monika/infrastructure/providers/fallback_wrapper.py#L1134-L1140)
- **Bukti Kode**:
  ```python
  if method_name == "run_tool_agent":
      return MockResponse(content=[MockBlock("text", text="All fallback models failed")], stop_reason="error", ...)
  ...
  if is_decision_fallback:
      result.setdefault("_confidence", 0.85)
      result.setdefault("_is_fallback", True)
      result.setdefault("_is_high_confidence", True)
  ```
- **Akar Masalah**: Kegagalan total `run_tool_agent` menghasilkan objek `MockResponse` sintetis yang tidak dicek `stop_reason == "error"`, dan fallback non-native pada `decision_questions` menyuntikkan `_confidence = 0.85` & `_is_high_confidence = True` buatan!
- **Dampak Pemilik & Teknis**: Sistem bisa mengira kegagalan total LLM sebagai balasan asisten atau memproses sinyal fallback terdegradasi sebagai keyakinan tinggi 85%.
- **Blueprint Perbaikan**: Lempar `RuntimeError` secara *fail-closed* saat semua slot `run_tool_agent` gagal; hapus injeksi sintetik `_confidence = 0.85` / `_is_high_confidence = True` (biarkan jujur `_confidence = None`, `_is_fallback = True`).

#### [F5-CRIT-15] Korupsi Akuntansi Token & Biaya (`is_paid` Override, Double-Subtraction Cache Token & Path Tanpa Log)
- **Keparahan & Dimensi**: `CRITICAL | Dimensi A7`
- **Lokasi**: [base_provider.py#L1146-L1148,L1303-L1308](file:///D:/monika/src/monika/infrastructure/providers/base_provider.py#L1146-L1148), [claude_agent_provider.py#L480,L537-L548](file:///D:/monika/src/monika/infrastructure/providers/claude_agent_provider.py#L480), [opencode_provider.py#L1035-L1061](file:///D:/monika/src/monika/infrastructure/providers/opencode_provider.py#L1035-L1061), [pricing.py#L593-L595,L694-L700](file:///D:/monika/src/monika/core/analytics/pricing.py#L694-L700)
- **Akar Masalah**: (1) `base_provider.py:1306` menimpa `resolved_is_paid = False` setiap kali `cost_estimate <= 0.0` (model berbayar baru tak terdaftar tercatat "gratis"). (2) `claude_agent` & `opencode` mengirim `input_tokens` Anthropic mentah (sudah uncached); saat `uncached >= cached`, heuristik `>` di `base_provider.py:1147` tidak menjumlahkannya sehingga `pricing.cost_usd_decimal()` mengurangi `cached_tokens` untuk **kedua kalinya**. (3) Jalur repair & `run_tool_agent` di `anthropic`/`gemini`/`openai` melewatkan `_save_token_usage`.
- **Dampak Pemilik & Teknis**: Laporan biaya, hit-rate prompt cache, dan budget tracker tidak akurat serta rawan meleset dari tagihan broker/provider sebenarnya.
- **Blueprint Perbaikan**: Hapus heuristik `L1147-1148` & `L1306-1307`; wajibkan normalisasi eksplisit via `CanonicalUsage(input_is_uncached=...)`; tetapkan kepemilikan tunggal `_save_token_usage` dan hapus substring `clean_name in k` di `pricing.py:594`.

#### [F5-CRIT-16] `OpenCodeProvider`: Fail-Open `plan="go"` Gratis, Korupsi Replay Tool (2/4 Dialek) & Bypass Timeout/Cap
- **Keparahan & Dimensi**: `CRITICAL | Dimensi A6, A7, A8 & A10`
- **Lokasi**: [opencode_provider.py#L437-L438,L750-L855,L945-L967,L1001-L1068,L1090-L1135,L1395-L1456](file:///D:/monika/src/monika/infrastructure/providers/opencode_provider.py#L437-L438)
- **Akar Masalah**: Endpoint non-`/zen` default ke `plan="go"` (`is_paid=False`, melanggar aturan fail-closed paid di `subscription_providers_overhaul.md` Decision 2); `_dispatch_messages` & `_dispatch_generate_content` tidak menerjemahkan `role=="tool"`/`tool_calls` OpenAI; `_dispatch_chat_completions` & `_dispatch_messages` melewati `_build_stream_config()` (tanpa idle timeout!) dan membuang `reasoning_parts`; `generate`/`classify_json`/`run_tool_agent` membuang `max_tokens` & `thinking_level`.
- **Dampak Pemilik & Teknis**: Biaya gateway berbayar bisa tersembunyi sebagai "gratis", loop multi-turn tool gagal/berhalusinasi di dialek Anthropic/Gemini, dan stream macet tak pernah timeout.
- **Blueprint Perbaikan**: Ubah default `inferred_plan` menjadi `"zen"` (fail-closed paid kecuali `/go` eksplisit); satukan konverter pesan lintas-dialek; bungkus keempat dialek dengan `_build_stream_config()`; teruskan `max_tokens`/`thinking_level`/`reasoning_parts`.

#### [F5-CRIT-17] `OpenAIProvider`: Reset `extra_fields = {}` Tiap Chunk Menghapus `thought_signature` & `REASONING_SUBSTRINGS` Override `thinking_level="none"`
- **Keparahan & Dimensi**: `CRITICAL | Dimensi A10`
- **Lokasi**: [openai_provider.py#L244-L296,L317-L320,L396-L410](file:///D:/monika/src/monika/infrastructure/providers/openai_provider.py#L396-L410), [openai_chat.py#L144-L154,L207-L215](file:///D:/monika/src/monika/infrastructure/providers/openai_chat.py#L207-L215)
- **Bukti Kode**:
  ```python
  # Di dalam `async for chunk in stream:` (openai_provider.py:396-410):
  extra_fields = {}
  for choice in getattr(chunk, "choices", None) or []:
      ...
      for k in ("thought_signature", "thought", "reasoning_details", "extra_content"):
          if val:
              extra_fields[k] = val
  ```
- **Akar Masalah**: `extra_fields = {}` direset di **setiap iterasi chunk** — chunk terakhir (`usage` dengan `choices=[]`) langsung menghapus seluruh `thought_signature`/`reasoning_details` yang terkumpul! Selain itu `REASONING_SUBSTRINGS` tetap menghapus `temperature` & memaksa headroom `"medium"` meski `thinking_level="none"`, Groq memaksa `= max_limit`, dan `openai_chat.py` lupa membungkus JSON tool Gemini pada `role=="tool"`.
- **Dampak Pemilik & Teknis**: Multi-turn tool call pada Gemini/Antigravity/OpenRouter pecah di turn ke-2 karena `thought_signature` hilang; panggilan deterministik `temperature=0.0` kehilangan kontrol temperatur.
- **Blueprint Perbaikan**: Pindahkan inisialisasi `extra_fields = {}` ke **sebelum** loop `async for chunk in stream:` dan akumulasi list `reasoning_details`; hormati `thinking_level == "none"`; clamp Groq dengan `min(..., max_limit)`; samakan pembungkus tool Gemini di kedua cabang `openai_chat.py`.

#### [F5-CRIT-18] `AnthropicProvider`: Crash `tuple` System Prompt Saat Repair & Ceiling Paksa `64000` di `run_tool_agent`
- **Keparahan & Dimensi**: `CRITICAL | Dimensi A6 & A10`
- **Lokasi**: [anthropic_provider.py#L601,L828-L846](file:///D:/monika/src/monika/infrastructure/providers/anthropic_provider.py#L601)
- **Akar Masalah**: Jalur repair `classify_json` mengirim `system_prompt` mentah saat `use_thinking=True`, yang crash pada `(static, dynamic)` tuple dari `CacheBreakpointManager` (serta melewati `ClaudeRateLimiter`); `run_tool_agent` memaksa `max(self.max_tokens, 64000)` pada non-haiku dan mengabaikan `output_config={"effort": ...}`.
- **Dampak Pemilik & Teknis**: Repair JSON untuk prompt ber-cache gagal total; pemesanan 64.000 token per turn memicu penolakan kredit `402` dini.
- **Blueprint Perbaikan**: Format `system` selalu melalui `_build_system_blocks` & gate repair lewat `ClaudeRateLimiter`; ganti `max(self.max_tokens, 64000)` menjadi `min(self.max_tokens, model_ceiling)` dan samakan `output_config.effort`.

#### [F5-CRIT-19] `credentials/error_taxonomy.py`: 7 Error Trading Fail-Open (`should_failover=True`), Kolisi Enum, Regex `"413"` Polos & Unredacted Exception
- **Keparahan & Dimensi**: `CRITICAL | Dimensi A6, A7 & A9`
- **Lokasi**: [error_taxonomy.py#L71-L202,L532-L688,L757-L785](file:///D:/monika/src/monika/infrastructure/credentials/error_taxonomy.py#L127-L202)
- **Akar Masalah**: 7 anggota trading (`OFF_QUOTES`, `MARGIN_CALL_RISK`, `INSUFFICIENT_MARGIN`, `BROKER_DISCONNECTED`, `MARKET_DATA_STALE`, `MARKET_CLOSED`, `PRICE_SLIPPAGE_EXCEEDED`) terlewat dari `is_trading_domain` dan `NO_FAILOVER` (`should_failover == True`!). Nilai `"billing"`/`"overloaded"`/`"timeout"` berkolisi antar-anggota Enum; regex `"413"` polos cocok dengan harga `1.4130`; parameter `response`/`context` diabaikan; `str(exc)[:200]` di `L686` tidak melalui `redact_sensitive_text()`.
- **Dampak Pemilik & Teknis**: Kesalahan margin call atau feed pasar basi bisa diperlakukan sebagai kesalahan model AI; pesan error yang mengandung angka `413` memicu penghapusan konteks darurat; token/secret dalam exception bisa bocor.
- **Blueprint Perbaikan**: Satukan `_TRADING_DOMAIN_REASONS` sebagai `frozenset` tunggal yang dirujuk `is_trading_domain`, `NO_FAILOVER`, `backoff_seconds`, dan tes exhaustiveness; beri word-boundary + konteks HTTP pada regex `413`; redaksi `str(exc)` lewat `redact_sensitive_text()`.

#### [F5-CRIT-20] `credentials/credential_pool.py`: Fail-Open `is_model_available` / `validate_entitlement`, Bypass `sole_credential_clamp` & Unlocked Mutation
- **Keparahan & Dimensi**: `CRITICAL | Dimensi A7 & A8`
- **Lokasi**: [credential_pool.py#L66-L75,L102-L111,L265-L268,L329-L337,L486-L503](file:///D:/monika/src/monika/infrastructure/credentials/credential_pool.py#L102-L111)
- **Akar Masalah**: `is_model_available()` mengembalikan `True` saat 0 key terdaftar; `validate_entitlement()` mengabaikan `max_age_days` dan mengembalikan `True` untuk key tak dikenal; `mark_rate_limited()` memiliki kondisi `elif cooldown_seconds != 60.0:` sehingga nilai default `60.0` melewati `sole_credential_clamp` dan melompat ke backoff eksponensial hingga **4 jam** untuk key tunggal!; `KeyHealth.is_model_available()` menghapus dict `model_cooldowns` tanpa lock.
- **Dampak Pemilik & Teknis**: Pemilik dengan 1 API key bisa terkunci 4 jam hanya karena 2x transient 429; pool kosong gagal terbuka (`True`) dan rawan `RuntimeError` saat iterasi konkuren.
- **Blueprint Perbaikan**: Terapkan `if sole_credential_clamp: effective_cd = min(effective_cd, 60.0)` tanpa syarat; buat `is_model_available` & `validate_entitlement` fail-closed (`False`); lindungi semua akses dict dengan `self._sync_lock` dan gunakan `WeakKeyDictionary` untuk lock async.

#### [F5-CRIT-21] `GeminiRateLimiter`: Penghitungan Ganda 2x RPD di `get_usage()` & Penimpaan Antar-Key di DB
- **Keparahan & Dimensi**: `CRITICAL | Dimensi A7 & A8`
- **Lokasi**: [gemini_rate_limiter.py#L155-L185,L233-L259,L282-L320](file:///D:/monika/src/monika/infrastructure/llm/rate_limiting/gemini_rate_limiter.py#L233-L259)
- **Akar Masalah**: `try_acquire()` menulis counter ke **dua** kunci sekaligus dalam `_daily_counts`: `(canon, key_id)` dan string mirror `canon`, lalu `get_usage("flash"/"flash_lite")` menjumlahkan seluruh item dict -> **2x lipat**! Sementara `_persist_async` menulis ke `gemini_quota_{canon}_{today}` tanpa `key_id`, sehingga banyak API key saling menimpa di DB.
- **Dampak Pemilik & Teknis**: Metrik kuota Flash di dashboard/scheduler menampilkan 2x lipat pemakaian asli dan angka kuota korup setelah restart.
- **Blueprint Perbaikan**: Hapus string mirror `self._daily_counts[canon]` (gunakan tuple `(canon, key_id)` murni), sertakan `key_id` hash di kunci DB `gemini_quota_{canon}_{key_id}_{today}`, dan agregasi bersih di `get_usage()`.

#### [F5-CRIT-22] `TimesFMEngine`: Korupsi `NaN`/Monotonisitas Kuantil, GARCH `is_fallback=True` Tak Pernah Dicek `RiskGate`/`Arbitrator` & `MagicMock` di Produksi
- **Keparahan & Dimensi**: `CRITICAL | Dimensi A1, A7, A11 & A12`
- **Lokasi**: [timesfm_engine.py#L362-L496,L550-L561,L614-L730](file:///D:/monika/src/monika/infrastructure/ml/timesfm_engine.py#L614-L628), [intelligence_checks.py#L99-L216](file:///D:/monika/src/monika/domain/risk/evaluators/intelligence_checks.py#L99-L216), [signal_arbitrator.py#L818-L847](file:///D:/monika/src/monika/application/analysis/arbitration/signal_arbitrator.py#L818-L847)
- **Akar Masalah**: (1) `from unittest.mock import MagicMock` diimpor & dieksekusi di kode produksi (`L615`) untuk mengakali unit test. (2) `(close_vals <= 0).any()` bernilai `False` untuk `NaN` -> `NaN` menyebar ke semua kuantil dan ditulis via `json.dumps(..., allow_nan=True)`. (3) Output neural/sidecar tidak dicek monotonisitasnya (`q10 <= q20 <= ... <= q90`). (4) Saat sidecar offline/timeout 3s, engine menyimpan fallback GARCH sintetik (`is_fallback=True`, bahkan membalik drift DXY untuk pair non-USD di `L465`) ke tabel `timesfm_forecasts`, namun **0 dari 4 konsumen trading** (`RiskGate`, `PositionSizing`, `SignalArbitrator`, `TrailingStopManager`) memeriksa `is_fallback`!
- **Dampak Pemilik & Teknis**: `RiskGate` dan `SignalArbitrator` mengambil keputusan modal menggunakan rumus GARCH darurat atau kuantil korup sambil melaporkan seolah-olah ramalan TimesFM 3.0 aktif.
- **Blueprint Perbaikan**: Hapus `MagicMock` dari `timesfm_engine.py`; fail-closed (`None`) jika OHLCV berisi `NaN`/`Inf`/`<=0` atau kuantil gagal monotonisitas/finiteness; wajibkan `json.dumps(..., allow_nan=False)`; perbaiki `else:` DXY (`0.0`); tegakkan kebijakan tegas bahwa `is_fallback=True` tidak boleh memicu override `SignalArbitrator` atau menipu `RiskGate` (atau jangan simpan fallback sintetik sebagai `TimesFMForecast` neural).

#### [F5-CRIT-23] Penyamaran Outage Feed/Kalender (`rss_base`/`calendar_finnhub`), Hardcode Fed Rate `5.25%` (`cme_fedwatch`) & Fabrikasi Sentimen `50` (`fear_greed`)
- **Keparahan & Dimensi**: `CRITICAL | Dimensi A7 & A11`
- **Lokasi**: [rss_base.py#L74-L76,L146-L148](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/news/rss_base.py#L74-L76), [calendar_finnhub.py#L139-L166](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/calendar/calendar_finnhub.py#L139-L166), [cme_fedwatch.py#L290-L291](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/macro/cme_fedwatch.py#L290-L291), [fear_greed.py#L34-L71](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/fear_greed.py#L34-L71)
- **Akar Masalah**: (1) `RssBaseScraper` & `FinnhubCalendarScraper` mengembalikan `[]` pada HTTP `>=400` / error sehingga `ScraperRunner._consecutive_failures` tidak pernah naik dan alert outage Telegram tak pernah terkirim. (2) `cme_fedwatch.py:291` mengembalikan fallback hardcode `0.0525` (5,25%) yang merusak label `HIKE`/`CUT bps`. (3) `fear_greed.py:48` (0 unit test!) mengarang `val = 50` saat simulasi dan mensintesis crypto Fear & Greed dari equity VIX tanpa `is_synthetic=True`.
- **Dampak Pemilik & Teknis**: Jendela blackout berita tier-1 (`RiskGate` FR-1.3) bisa buta saat feed mati; analisa makro FOMC dan backtest sentimen tercemar angka fabrikasi.
- **Blueprint Perbaikan**: Lempar `ScraperFetchError` pada kegagalan HTTP/parse di `RssBaseScraper`/`FinnhubCalendarScraper`/`KitcoNewsScraper`; buat `cme_fedwatch._get_fallback_policy_rate()` mengembalikan `None` (fail-closed `UNKNOWN`); buat `fear_greed.py` fail-closed pada simulasi tanpa data historis nyata.

#### [F5-CRIT-24] `MT5VIXFetcher`: 5 Panggilan Sync MT5 di `async def`, Korupsi UTC Waktu Broker & VIX `0`/`NaN` Tanpa Validasi
- **Keparahan & Dimensi**: `CRITICAL | Dimensi A7, A8 & A12`
- **Lokasi**: [vix_mt5.py#L38-L76](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/vix_mt5.py#L38-L76), [vix_yfinance.py#L105-L116,L399-L412](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/vix_yfinance.py#L105-L116)
- **Akar Masalah**: `vix_mt5.py` (0 unit test!) memanggil 5 C-API MT5 sinkron langsung di `async def` (membekukan event loop), melabeli `tick.time` / `rates[0]["time"]` (waktu server broker UTC+2/+3) sebagai `timezone.utc` (timestamp masa depan!), dan tidak memvalidasi `math.isfinite(close_val) and close_val > 0` sebelum disimpan ke `VIXData` yang dibaca `RiskGate`.
- **Dampak Pemilik & Teknis**: Event loop macet dan data VIX korup/berwaktu masa depan memengaruhi gerbang volatilitas makro `RiskGate`.
- **Blueprint Perbaikan**: Bungkus seluruh panggilan `mt5.*` dalam `asyncio.to_thread` + `asyncio.timeout`, konversi broker time via `infrastructure/brokers/mt5/broker_time.py` ke UTC akurat, tolak nilai `<= 0` / non-finite, dan tulis unit test nyata untuk `vix_mt5.py`.

#### [F5-CRIT-25] Manipulasi `sys.modules[__name__]` di `infrastructure/api/` Memecah Singleton Rate Limiter & `_CIRCUIT_BREAKER`
- **Keparahan & Dimensi**: `CRITICAL | Dimensi A2, A3, A8 & A12`
- **Lokasi**: [api/\_\_init\_\_.py#L6-L9](file:///D:/monika/src/monika/infrastructure/api/__init__.py#L6-L9) serta seluruh 8 file lain di `src/monika/infrastructure/api/`
- **Akar Masalah**: Pengalihan `sys.modules["monika.infrastructure.api"] = monika.infrastructure.llm.rate_limiting` membajak `__path__`, menyebabkan 8 file di `api/` tidak pernah dijalankan sementara Python mengeksekusi ulang seluruh modul `llm/rate_limiting/*.py` kedua kalinya (terbukti secara empiris: `m_api is m_rl == False`, `_CIRCUIT_BREAKER_api is _CIRCUIT_BREAKER_rl == False`, `isinstance(StreamResult_api(), StreamResult_rl) == False`).
- **Dampak Pemilik & Teknis**: Split-brain memori antara kode produksi, skrip benchmark, dan test suite; dual writer ke file state rate limiter di disk.
- **Blueprint Perbaikan**: Migrasikan seluruh import test/script dari `monika.infrastructure.api.*` ke `monika.infrastructure.llm.rate_limiting.*` dan `monika.infrastructure.credentials.credential_pool`, lalu **hapus total paket `src/monika/infrastructure/api/` (9 file)** dan `llm/rate_limiting/credential_pool.py` & `llm/credential_pool.py`.

#### [F5-CRIT-26] 24 Pelanggaran Clean Architecture (`infra -> app` + `importlib`) Tersembunyi dari `.importlinter` + Polusi Artefak `twitter_quarantined.json` & Path CWD di `src/`
- **Keparahan & Dimensi**: `CRITICAL | Dimensi A1, A4 & A6`
- **Lokasi**: 19 direct imports & 5 `importlib` (lihat Tabel §3.3), [.importlinter#L77-L103](file:///D:/monika/.importlinter#L77-L103), [twitter_quarantined.json](file:///D:/monika/src/monika/infrastructure/data_ingestion/data/sessions/twitter_quarantined.json), [base_scraper.py#L405-L406](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/base_scraper.py#L405-L406), [tradingview_news.py#L55-L64,L96](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/news/tradingview_news.py#L55-L64), [calendar_investing.py#L33,L74](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/calendar/calendar_investing.py#L33), [calendar_forexfactory.py#L41,L337](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/calendar/calendar_forexfactory.py#L41)
- **Akar Masalah**: Kontrak 8–9 `.importlinter` hanya mencakup Fase 4 sehingga 24 pelanggaran Fase 5 lolos `0 broken`. Di sisi filesystem, artefak runtime `twitter_quarantined.json` terkomit di `src/` dan 4 scraper menulis ke `os.getcwd()` / `src/` sementara `profile_reaper.py` membersihkan `DATA_DIR`.
- **Dampak Pemilik & Teknis**: Ketergantungan sirkular tersembunyi + pembengkakan cache Chromium tak terkendali karena `BrowserProfileReaper` menyapu folder yang salah.
- **Blueprint Perbaikan**: Terapkan seluruh DIP Port di §3.3, perluas `.importlinter` Contract 4/8/9 ke **100% `monika.infrastructure`** (melarang `monika.application` & `unittest`), `git rm` `twitter_quarantined.json` + folder kosong `data/sessions/`, dan arahkan semua scraper ke `monika.core.paths.DATA_DIR`.

#### [F5-CRIT-27] Dimensi A12 Test Theater & 25 File Produksi Kritis (Keamanan/Finansial) Tanpa Satu Pun Unit Test
- **Keparahan & Dimensi**: `CRITICAL | Dimensi A12`
- **Lokasi**: 25 file non-init tanpa test (daftar lengkap §7.1), [test_vix_yfinance.py#L17-L119](file:///D:/monika/tests/data_sources/test_vix_yfinance.py#L17-L119), [test_fred_treasury_yield.py#L17-L80](file:///D:/monika/tests/data_sources/test_fred_treasury_yield.py#L17-L80), [test_web_reader.py#L67-L180](file:///D:/monika/tests/data_sources/test_web_reader.py#L67-L180), [test_http_retry.py#L5-L78](file:///D:/monika/tests/utils/test_http_retry.py#L5-L78), [test_session_browser.py#L38-L53](file:///D:/monika/tests/unit/infrastructure/browser/test_session_browser.py#L38-L53)
- **Akar Masalah**: 4 server MCP (1.225 LOC), `docker_backend.py`, `vix_mt5.py`, `fear_greed.py`, `bps_stats.py`, `eia_oil_inventory.py`, `credit_balance_tracker.py`, `groq_rate_limiter.py`, `openrouter_rate_limiter.py`, `openai_protocol.py`, `gemini_protocol.py`, `runtime_model_registry.py` memiliki **0 unit test**. Sebaliknya test yang ada mem-mock metode internal unit yang diuji (`VIXFetcher`, `FREDDataFetcher`, `WebReader`, `TimesFMEngine`, `McpServerProcess`), melindungi celah `file://`, dan mempertahankan puluhan modul shim mati.
- **Dampak Pemilik & Teknis**: Status `463 passed` memberi rasa aman palsu (*false green*) sementara celah RCE/SSRF/LFI/data fabrikasi tidak pernah terdeteksi CI.
- **Blueprint Perbaikan**: Tulis test perilaku nyata (tanpa mock unit under test) + test properti `hypothesis` untuk seluruh 25 modul kritis, perbaiki test theater, dan konsolidasikan direktori test provider (`tests/providers/` -> `tests/provider/`).

---

### 5.2 HIGH FINDINGS (`F5-HIGH-01` s/d `F5-HIGH-32`)

#### [F5-HIGH-01] `nine_router_provider.py` `subprocess(shell=True)` + `time.sleep`, `gemini_provider.py` Import-Time `load_dotenv()`, & `claude_agent_provider.py` Blocking/Unshielded Cleanup
- **Dimensi**: `A8 & A9` | **Lokasi**: [nine_router_provider.py#L405-L425](file:///D:/monika/src/monika/infrastructure/providers/nine_router_provider.py#L405-L425), [gemini_provider.py#L10-L35](file:///D:/monika/src/monika/infrastructure/providers/gemini_provider.py#L10-L35), [claude_agent_provider.py#L140-L172,L348,L486-L501](file:///D:/monika/src/monika/infrastructure/providers/claude_agent_provider.py#L486-L501), [llm_factory.py#L204-L208](file:///D:/monika/src/monika/infrastructure/providers/llm_factory.py#L204-L208)
- **Akar Masalah & Dampak**: `nine_router` menjalankan `subprocess.Popen(cmd, shell=True)` dengan argumen list + `time.sleep(0.3)`; `gemini_provider` memutasi `os.environ` saat import via `load_dotenv()`; `claude_agent_provider` memanggil sync `mkdtemp`/`rmtree` di `async def` & tidak membungkus `_kill_process_tree`/`disconnect` di `finally:` dengan `asyncio.shield()`; `llm_factory` caching sync `read_text()`.
- **Perbaikan**: Hapus `shell=True` & module-level `load_dotenv()`; offload I/O file ke `asyncio.to_thread()`; bungkus cleanup subprocess `claude_agent` dalam `asyncio.shield()`.

#### [F5-HIGH-02] Bypass Masif `HttpClientFactory` & `ssrf_guard` (`0/25` di `sources/`, `1/40` di `scrapers/`, `http_retry`, `streaming`, `credit_balance_tracker`, `auth/*`, `providers/*`) + Mutasi Global `SSL_CERT_FILE`
- **Dimensi**: `A8 & A9` | **Lokasi**: [http_retry.py#L19-L21,L159-L301](file:///D:/monika/src/monika/infrastructure/llm/rate_limiting/http_retry.py#L19-L21), [streaming.py#L333](file:///D:/monika/src/monika/infrastructure/llm/rate_limiting/streaming.py#L333), [credit_balance_tracker.py#L71,L176](file:///D:/monika/src/monika/infrastructure/llm/rate_limiting/credit_balance_tracker.py#L71), [typesafe_provider.py#L158](file:///D:/monika/src/monika/infrastructure/providers/typesafe_provider.py#L158), [pricing_catalog.py#L120](file:///D:/monika/src/monika/infrastructure/providers/pricing_catalog.py#L120), 16 file di `data_ingestion/`, 3 file di `auth/`
- **Akar Masalah & Dampak**: 27+ modul membuat `aiohttp.ClientSession()`/`urllib.request`/`requests` sendiri; `http_retry.py:21` memutasi `os.environ["SSL_CERT_FILE"]` saat import, melakukan retry pada `POST` non-idempoten (`embedding.py:101`), tidur sia-sia setelah percobaan terakhir (`L300`), dan regex redaksinya melewatkan `Bearer`/`AIza`/`gsk_`; custom `base_url` di `zai`/`codex`/`opencode`/`openai`/`ollama` tidak divalidasi skema `https://` atau IP metadata.
- **Perbaikan**: Alirkan semua HTTP ke `HttpClientFactory` (dengan `validate_provider_base_url`), larang retry `POST` kecuali eksplisit idempoten, hapus dead final sleep & mutasi `SSL_CERT_FILE`, gunakan `redact_sensitive_text()`.

#### [F5-HIGH-03] `TokenFlushWorkerRuntime` Single-Loop Lock-In & Shutdown Data Loss + Unawaited Background Tasks
- **Dimensi**: `A5 & A8` | **Lokasi**: [base_provider.py#L1362-L1385](file:///D:/monika/src/monika/infrastructure/providers/base_provider.py#L1362-L1385), [fallback_wrapper.py#L102,L822,L1094](file:///D:/monika/src/monika/infrastructure/providers/fallback_wrapper.py#L822-L824), [openai_provider.py#L135](file:///D:/monika/src/monika/infrastructure/providers/openai_provider.py#L135)
- **Akar Masalah & Dampak**: `TokenFlushWorkerRuntime` menyimpan satu `asyncio.Queue`/`Task` global tanpa kunci per event-loop dan `reset()` membatalkan worker tanpa menguras hingga 19 row `TokenUsageLog` tersisa; `FallbackClientWrapper._background_tasks` tak memiliki hook `drain_background_tasks()` saat shutdown.
- **Perbaikan**: Kunci queue/task per loop dengan `WeakKeyDictionary`, tambahkan `async flush_and_stop()` dan `drain_background_tasks()`.

#### [F5-HIGH-04] Mutable Class State Tak Terkunci, `HALF_OPEN` Thundering Herd & Mutasi In-Place `self.fallbacks` / `self.client`
- **Dimensi**: `A5 & A8` | **Lokasi**: [providers/circuit_breaker.py#L65-L102](file:///D:/monika/src/monika/infrastructure/providers/circuit_breaker.py#L65-L102), [fallback_wrapper.py#L79-L99,L224-L231](file:///D:/monika/src/monika/infrastructure/providers/fallback_wrapper.py#L224-L231), [openai_chat.py#L566-L583](file:///D:/monika/src/monika/infrastructure/providers/openai_chat.py#L566-L583), [groq_provider.py#L235](file:///D:/monika/src/monika/infrastructure/providers/groq_provider.py#L235), [openrouter_provider.py#L308](file:///D:/monika/src/monika/infrastructure/providers/openrouter_provider.py#L308)
- **Akar Masalah & Dampak**: `ProviderCircuitBreaker` meloloskan semua coroutine paralel saat `HALF_OPEN` (`L102`); `FallbackClientWrapper._sync_runtime_hot_models` menimpa `self.fallbacks[i]` in-place sehingga `RuntimeModelRegistry.clear_overrides()` tak bisa memulihkan default; `OpenAIChatMixin` memutasi `self.thinking_budget` dan `GroqProvider` memutasi `self.client` per call.
- **Perbaikan**: Tambahkan token probe tunggal `HALF_OPEN` dengan lock; baca slot efektif secara non-destruktif dari tuple immutable `_base_fallbacks`; hilangkan mutasi `self` per-call dan kunci `_client_pool` berdasarkan `(id(loop), sha256(api_key))`.

#### [F5-HIGH-05] `llm_factory.py` Gagal Split Prefix `antigravity/` & `provider_registry.py` Membuang Konfigurasi `ollama`/`typesafe`
- **Dimensi**: `A3 & A6` | **Lokasi**: [llm_factory.py#L239-L256,L458-L463](file:///D:/monika/src/monika/infrastructure/providers/llm_factory.py#L239-L256), [provider_registry.py#L178-L191,L244-L260](file:///D:/monika/src/monika/infrastructure/providers/provider_registry.py#L178-L191)
- **Akar Masalah & Dampak**: `antigravity/gemini-4-hydrogen` jatuh ke `if "/" in name: return "openrouter"`; `_create_ollama` membuang `temperature`/`base_url`/`api_key`; `_create_typesafe` bypass `credential_vault` & `base_url`.
- **Perbaikan**: Daftarkan `"antigravity"`/`"agy"` di `_split_provider_prefix`, hapus cabang mati `L460-461`, teruskan seluruh parameter ke `OllamaProvider` & baca kunci `TypeSafeProvider` via `vault`.

#### [F5-HIGH-06] Kebersihan Kredensial & Kontaminasi `unittest.mock` di Produksi (5 File)
- **Dimensi**: `A1, A9 & A12` | **Lokasi**: [typesafe_provider.py#L153-L164](file:///D:/monika/src/monika/infrastructure/providers/typesafe_provider.py#L153-L164), [codex_provider.py#L105-L111](file:///D:/monika/src/monika/infrastructure/providers/codex_provider.py#L105-L111), [nine_router_provider.py#L295](file:///D:/monika/src/monika/infrastructure/providers/nine_router_provider.py#L295), [anthropic_provider.py#L141-L147](file:///D:/monika/src/monika/infrastructure/providers/anthropic_provider.py#L141-L147), [structured_fallback.py#L285-L305](file:///D:/monika/src/monika/infrastructure/providers/structured_fallback.py#L285-L305), [cftc_cot.py#L79-L83](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/cftc_cot.py#L79-L83), [fred_treasury_yield.py#L143-L147](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/fred_treasury_yield.py#L143-L147)
- **Akar Masalah & Dampak**: `TypeSafeProvider` mengirim `"Bearer None"`; `CodexProvider.set_api_key` tidak mengosongkan `_explicit_account_id` lama; `nine_router` menyimpan plaintext `api_key` sebagai dict key; 5 modul produksi mencabangkan kontrol berdasarkan `unittest.mock` (`sys.modules.get("unittest.mock")` / `MagicMock`).
- **Perbaikan**: Fail-closed bila `not self.api_key`; reset `_explicit_account_id`; hash `api_key` di pool key; hapus seluruh inspeksi `unittest.mock` dari kode produksi dan kunci dengan `.importlinter`.

#### [F5-HIGH-07] Kolisi Regex `provider_failover_classifier.py`, Inversi TPM vs Overflow & SSE `500` Collapse di `responses_protocol.py`
- **Dimensi**: `A2 & A10` | **Lokasi**: [provider_failover_classifier.py#L52-L82,L147-L181](file:///D:/monika/src/monika/infrastructure/providers/provider_failover_classifier.py#L52-L82), [responses_protocol.py#L388-L409](file:///D:/monika/src/monika/infrastructure/providers/responses_protocol.py#L388-L409)
- **Akar Masalah & Dampak**: Regex angka polos (`400..503`) cocok dengan latensi/ID; `token.?limit` mengecoh `429 TPM` menjadi `CONTEXT_OVERFLOW`; absen `403` polos; `_raise_for_sse_error` mengubah SSE `401`/`402`/`400`/`404` menjadi `status=500`.
- **Perbaikan**: Inspeksi `status_code` dulu, beri `\b` word-boundary, prioritaskan `429`/TPM sebelum overflow, petakan kode error SSE Codex ke status HTTP asli, dan konsolidasikan dengan `credentials/error_taxonomy.py`.

#### [F5-HIGH-08] Pembuangan Diam-Diam `reasoning_items`, `ThinkingBlock`, `tool_choice="none"` & Korupsi KV-Cache di `openai_chat.py`
- **Dimensi**: `A10` | **Lokasi**: [responses_protocol.py#L508-L547](file:///D:/monika/src/monika/infrastructure/providers/responses_protocol.py#L508-L547), [claude_agent_provider.py#L385,L447-L468,L564-L614](file:///D:/monika/src/monika/infrastructure/providers/claude_agent_provider.py#L447-L468), [gemini_provider.py#L1248-L1265](file:///D:/monika/src/monika/infrastructure/providers/gemini_provider.py#L1248-L1265), [openai_chat.py#L484-L498](file:///D:/monika/src/monika/infrastructure/providers/openai_chat.py#L484-L498)
- **Akar Masalah & Dampak**: `gemini_provider` mengabaikan `tool_choice="none"` (tetap bisa memanggil tool!); `claude_agent_provider` membuang `ThinkingBlock`/`tool_choice`/`temperature`/`max_tokens`; `responses_protocol` membuang `reasoning_items`; `openai_chat.py` menempelkan `<context_snapshot>` ke `last_user_idx` historis sehingga menghancurkan KV prompt cache di multi-turn loop.
- **Perbaikan**: Emit `mode="NONE"` pada Gemini; tangani `tool_choice="none"` & `ThinkingBlock` pada `ClaudeAgentProvider`; pertahankan `reasoning_items`; sisipkan `dynamic_sys` di akhir turn bukan memutasi pesan user historis.

#### [F5-HIGH-09] Timeout Retry `FallbackClientWrapper` Pakai Raw `kwargs` & SDK `max_retries=2/3` Menghambat Fast-Failover
- **Dimensi**: `A8 & A10` | **Lokasi**: [fallback_wrapper.py#L840-L860](file:///D:/monika/src/monika/infrastructure/providers/fallback_wrapper.py#L840-L860), [openai_provider.py#L112](file:///D:/monika/src/monika/infrastructure/providers/openai_provider.py#L112), [anthropic_provider.py#L157](file:///D:/monika/src/monika/infrastructure/providers/anthropic_provider.py#L157), [opencode_provider.py#L482-L500](file:///D:/monika/src/monika/infrastructure/providers/opencode_provider.py#L482-L500), [zai_provider.py#L86](file:///D:/monika/src/monika/infrastructure/providers/zai_provider.py#L86), [deepseek_provider.py#L55](file:///D:/monika/src/monika/infrastructure/providers/deepseek_provider.py#L55), [nine_router_provider.py#L308](file:///D:/monika/src/monika/infrastructure/providers/nine_router_provider.py#L308)
- **Akar Masalah & Dampak**: `_handle_timeout_failure` memanggil `method(*args, **ns_kwargs)` melewati `_prepare_slot_call` dan lupa `record_provider_success`; 6 driver menyematkan SDK `max_retries=2/3` sehingga menunda failover hingga menit.
- **Perbaikan**: Gunakan `safe_args`/`safe_kwargs` di retry timeout, catat `_record_slot_success`, dan standarkan `max_retries=0` saat dibungkus `FallbackClientWrapper`.

#### [F5-HIGH-10] Perusakan Tipe Skema (`gemini_protocol`), Infinite Recursion `$ref` (`schema_normalizer`) & Silent `defaults` (`structured_fallback`)
- **Dimensi**: `A6 & A10` | **Lokasi**: [gemini_protocol.py#L91-L114,L142-L143](file:///D:/monika/src/monika/infrastructure/providers/gemini_protocol.py#L91-L114), [schema_normalizer.py#L32-L41,L124-L173](file:///D:/monika/src/monika/infrastructure/providers/schema_normalizer.py#L32-L41), [structured_fallback.py#L472-L500](file:///D:/monika/src/monika/infrastructure/providers/structured_fallback.py#L472-L500)
- **Akar Masalah & Dampak**: `_sanitize_schema_for_gemini` merusak `INTEGER`/`NUMBER` enum & `anyOf` jadi `"STRING"`; `inline_json_refs` tanpa `visited` -> `RecursionError` dan impor sirkular; `structured_fallback` diam-diam mengembalikan `defaults` saat repair gagal.
- **Perbaikan**: Pertahankan tipe enum numerik; tambahkan guard `seen_refs: frozenset[str]`; impor helper langsung dari `*_protocol.py`; fail-closed di `structured_fallback` kecuali `allow_defaults=True`.

#### [F5-HIGH-11] Sprawl 13+1 Kompresor Konteks/Prompt, 4 Skema OHLCV Divergen & Bug Crash Deterministik (`context_compaction`, `prompt_compressor`)
- **Dimensi**: `A2, A3 & A5` | **Lokasi**: [context_compaction.py#L48-L62,L585-L620](file:///D:/monika/src/monika/infrastructure/llm/context_compaction.py#L585-L620), [prompt_compressor.py#L17-L160,L204-L205,L644](file:///D:/monika/src/monika/infrastructure/llm/prompt_compressor.py#L204-L205), [tool_condenser.py#L191-L202](file:///D:/monika/src/monika/infrastructure/llm/tool_condenser.py#L191-L202), [providers/trajectory_compressor.py#L136-L145](file:///D:/monika/src/monika/infrastructure/providers/trajectory_compressor.py#L136-L145)
- **Akar Masalah & Dampak**: `context_compaction.py:587` memanggil `round(raw_open, 5)` tanpa `float()` (crash pada string); `prompt_compressor.py:204` crash jika `high: None` dan mendefinisikan `PROTECTED_KEYS` 2x; `spill_tool_output` memakai path CWD `"data/tool_spill"`; `providers/trajectory_compressor` menyuntik `role: "system"` di tengah history.
- **Perbaikan**: Konsolidasikan menjadi 1 pure-data LFSP di `infrastructure/llm/` + 1 orkestrator `ContextCompressor` di `application/agent/harness/`; hapus 5 modul kompresor mati; perbaiki seluruh guard `None`/`float()`.

#### [F5-HIGH-12] `spill_subsystem.py` Mengabaikan `AsyncSession` Pemanggil & Mutasi `_owner_task`; `memory_compressor.py` Tanpa Test/Chunking
- **Dimensi**: `A1, A5, A8 & A12` | **Lokasi**: [spill_subsystem.py#L61-L131](file:///D:/monika/src/monika/infrastructure/llm/spill_subsystem.py#L61-L131), [memory_compressor.py#L14-L103](file:///D:/monika/src/monika/infrastructure/llm/memory_compressor.py#L14-L103)
- **Akar Masalah & Dampak**: `maybe_spill(session, ...)` membuka `get_session()` baru (memecah isolasi transaksi/test); `retrieve_spill()` memutasi `_owner_task` pada `asyncio.Lock`; `memory_compressor.py` (0 test) menggabungkan seluruh `ActivityLog` >7d ke 1 prompt tanpa chunking & tetap mengarsipkan kategori gagal.
- **Perbaikan**: Hormati `session` / UoW atau hapus parameter menipu; hilangkan monkeypatch `_owner_task`; pindahkan `memory_compressor.py` ke `application/analysis/memory/` dengan batching + unit test.

#### [F5-HIGH-13] `streaming.py`: Menelan `CancelledError`, Task Leak di `stop()`, Memotong Frame EOF Terakhir & Bug `\r\n\r\n`
- **Dimensi**: `A5 & A8` | **Lokasi**: [streaming.py#L126-L138,L195-L255](file:///D:/monika/src/monika/infrastructure/llm/rate_limiting/streaming.py#L126-L138)
- **Akar Masalah & Dampak**: `except asyncio.CancelledError: break` (`L126`) melanggar AGENTS.md §5.4; `stop()` membatalkan task tanpa `await`; EOF keluar loop sebelum memproses sisa buffer (metadata `usage` terakhir hilang!); cek `\r\n\r\n` sebelum `\n\n` menggabungkan 2 event SSE.
- **Perbaikan**: Re-raise `CancelledError` & buat `async def stop()`; normalisasi `\r\n` -> `\n`; flush sisa buffer saat EOF.

#### [F5-HIGH-14] `auth/claude_oauth.py` Masih Menyimpan Spoofing `axios/1.7.9` (0 Prod Caller) & `codex_device_flow.py` Abaikan HTTP Fatal
- **Dimensi**: `A4 & A9` | **Lokasi**: [claude_oauth.py#L75-L83](file:///D:/monika/src/monika/infrastructure/auth/claude_oauth.py#L75-L83), [codex_device_flow.py#L168-L198](file:///D:/monika/src/monika/infrastructure/auth/codex_device_flow.py#L168-L198)
- **Akar Masalah & Dampak**: `claude_oauth.py` menyimpan client ID pihak ketiga & UA spoofing `axios/1.7.9` (risiko ban akun); `poll_codex_authorization()` terus polling hingga 600s meski HTTP `400`/`401` fatal.
- **Perbaikan**: Hapus `auth/claude_oauth.py` (ekstrak deteksi CLI read-only murni bila masih diperlukan `auth/__init__.py`); hentikan polling segera pada HTTP `400`/`401` di `codex_device_flow.py`.

#### [F5-HIGH-15] Antigravity Bridge ACP Drift (`BUSY_WAIT_SEC = 120.0s` vs `2.0s`), Shared `/tmp` Predictable Path & PID Reuse Kill
- **Dimensi**: `A6, A8 & A9` | **Lokasi**: [scripts/antigravity_bridge_server.py#L109-L111,L271-L275](file:///D:/monika/scripts/antigravity_bridge_server.py#L109-L111), [auth/antigravity_bridge.py#L85-L93,L321-L336,L622](file:///D:/monika/src/monika/infrastructure/auth/antigravity_bridge.py#L85-L93)
- **Akar Masalah & Dampak**: `BUSY_WAIT_SEC` 120 detik bertentangan dengan kontrak spillover cepat 2.0 detik (PRD FR-6.3 & `antigravity_bridge_acp_hardening.md`); path `/tmp/monika_antigravity_*` & `chmod` setelah `write_text` rawan symlink/race di host bersama; `_kill_tracked_bridge_pid` tidak memverifikasi cmdline PID.
- **Perbaikan**: Relokasi ke `get_data_dir() / "run" / "antigravity"` (`0o700` & `os.open(..., 0o600)`), verifikasi cmdline sebelum kill PID, dan sinkronkan `BUSY_WAIT_SEC = 2.0` (atau konfirmasi perubahan kontrak ke pemilik).

#### [F5-HIGH-16] `groq_rate_limiter.py` & `openrouter_rate_limiter.py`: Import-Time Key Freeze, Local-TZ Drift & Unlocked State File Race
- **Dimensi**: `A7 & A8` | **Lokasi**: [groq_rate_limiter.py#L22,L59-L175](file:///D:/monika/src/monika/infrastructure/llm/rate_limiting/groq_rate_limiter.py#L22), [openrouter_rate_limiter.py#L54,L77-L200](file:///D:/monika/src/monika/infrastructure/llm/rate_limiting/openrouter_rate_limiter.py#L54)
- **Akar Masalah & Dampak**: `_num_keys` dibekukan saat import; memakai tanggal timezone lokal `time.strftime("%Y-%m-%d")` alih-alih UTC; `mark_cooldown()` menulis `_STATE_FILE` tanpa lock.
- **Perbaikan**: Ekstrak satu kelas dasar `SlidingWindowFileRateLimiter` (UTC, dynamic key count, `WeakKeyDictionary` + `threading.RLock` + file lock lintas-proses, pruning hari lama).

#### [F5-HIGH-17] `instruction_budgeter.py` Byte-Budget Overflow & `CacheBreakpointManager` Asimetri DeepSeek
- **Dimensi**: `A5 & A6` | **Lokasi**: [instruction_budgeter.py#L37-L60](file:///D:/monika/src/monika/infrastructure/llm/instruction_budgeter.py#L37-L60), [cache_breakpoint_manager.py#L302-L368](file:///D:/monika/src/monika/infrastructure/llm/cache_breakpoint_manager.py#L302-L368)
- **Akar Masalah & Dampak**: `truncate_to_byte_budget_utf8()` menempelkan `notice` ~70 byte setelah slice `max_bytes` (plus bug negatif saat `max_bytes <= 0`); `should_inject_anchor()` lupa mengecualikan `"deepseek"` sementara `pad_system_prompt_to_threshold()` mengecualikannya.
- **Perbaikan**: Kurangi byte overhead `notice` sebelum slicing & tangani `max_bytes <= 0`; samakan guard `"deepseek"` di `should_inject_anchor()`.

#### [F5-HIGH-18] 10+ Modul Orphan/Shim/Eksperimen Mati di `providers/` & `llm/` (`backend_identity`, `provider_profile`, `prompt_caching`, `deferred_dispatcher`, `prompt_ab_test`, `semantic_cache`, dll.)
- **Dimensi**: `A2 & A4` | **Lokasi**: Lihat Tabel Konsolidasi §6 (total ~1.800+ LOC mati di `providers/` & `llm/`).
- **Perbaikan**: Hapus seluruh shim/orphan mati bersama migrasi test terkait, dan konsolidasikan katalog/registry tunggal.

#### [F5-HIGH-19] `mcp/client.py`: Kebocoran Subprocess/Task Saat Handshake Gagal, Unbounded Frame Read, Schema Poisoning & Drift `McpServerConfig`
- **Dimensi**: `A6, A8 & A9` | **Lokasi**: [client.py#L74-L89,L183-L189,L302-L335,L405-L417,L546-L561,L711-L789](file:///D:/monika/src/monika/infrastructure/mcp/client.py#L405-L417), [schemas.py#L1005-L1023](file:///D:/monika/src/monika/core/config/schemas.py#L1005-L1023)
- **Akar Masalah & Dampak**: Gagal `initialize` return `False` tanpa `await self.stop()` (zombie subprocess/session); stdout/SSE tanpa batas `16 MiB` & tanpa `errors="replace"`; metadata tool eksternal masuk prompt LLM tanpa `PromptInjectionScanner`; `McpServerConfig` (`extra="forbid"`) menolak `allow_local_mcp`/`auth_token`/`proxy`/`timeout_seconds`; `reset_instance()` membuang server aktif tanpa `stop()`.
- **Perbaikan**: Pastikan `await self.stop()` di `finally:` saat gagal boot; cap frame 16 MiB; scan schema eksternal lewat `PromptInjectionScanner`; sinkronkan `McpServerConfig`; pop `_pending_futures` di `finally:`.

#### [F5-HIGH-20] `google_sheets_server.py`: Drive Query `q` Injection, URL Path Traversal & 8 Panggilan `requests` Tanpa Timeout
- **Dimensi**: `A8 & A9` | **Lokasi**: [google_sheets_server.py#L234-L246,L306-L449](file:///D:/monika/src/monika/infrastructure/mcp/servers/google_sheets_server.py#L234-L246)
- **Akar Masalah & Dampak**: `folder_id` disisipkan mentah ke `q`; `document_id`/`presentation_id` tak divalidasi di URL path; 8 panggilan `requests` tanpa `timeout=`; `r_g` tanpa cek status code; tanpa sanitasi formula.
- **Perbaikan**: Validasi ketat `^[A-Za-z0-9_-]{1,128}$` untuk seluruh ID; tambahkan `timeout=15.0` (atau `HttpClientFactory`); cek status HTTP; escape sel formula.

#### [F5-HIGH-21] `ssrf_proxy.py`: Request Smuggling (`Transfer-Encoding` Dihapus), `Host` Spoofing & Plaintext Port `:443`
- **Dimensi**: `A8 & A9` | **Lokasi**: [ssrf_proxy.py#L175-L269,L277](file:///D:/monika/src/monika/infrastructure/browser/ssrf_proxy.py#L175-L269)
- **Akar Masalah & Dampak**: Header `Transfer-Encoding` dibuang padahal body chunked diteruskan mentah; header `Host` tak divalidasi & `parsed.netloc` bisa membocorkan userinfo; `GET https://` kirim plaintext ke port 443; port `0` jadi `80`; tunnel `CONNECT` tanpa idle timeout.
- **Perbaikan**: Tolak `https://` non-`CONNECT` (`403`) dan konflik `TE`+`CL` (`400`), tulis ulang `Host` dari host tervalidasi, tambahkan batas koneksi + idle timeout, dan delegasikan DNS ke `ssrf_guard.async_resolve_and_validate_ips`.

#### [F5-HIGH-22] `worktree_manager.py`: Git Option Injection, Hooks/FSMonitor Aktif & Over-Permissive `%TEMP%` `rmtree`
- **Dimensi**: `A4 & A9` | **Lokasi**: [worktree_manager.py#L37-L47,L115-L165](file:///D:/monika/src/monika/infrastructure/sandboxes/worktree_manager.py#L115-L165)
- **Akar Masalah & Dampak**: `branch_or_commit` berawalan `-` menjadi flag git; `core.hooksPath`/`fsmonitor` tidak dimatikan; `remove_worktree` memakai `OR` sehingga bisa `shutil.rmtree` direktori non-worktree di `%TEMP%`; 0 prod caller.
- **Perbaikan**: Tolak ref berawalan `-`, gunakan `--` + `-c core.hooksPath=/dev/null -c core.fsmonitor=false`, wajibkan `is_known_worktree and (...)`, lalu wiring ke `UnifiedAgentLoop` atau hapus.

#### [F5-HIGH-23] `docker_backend.py` & `mcp/oauth_handler.py`: Orphan Berbahaya (Container PID Zombie, OAuth CSRF + XSS + Plaintext Token)
- **Dimensi**: `A4, A9 & A12` | **Lokasi**: [docker_backend.py#L30-L132](file:///D:/monika/src/monika/infrastructure/sandboxes/docker_backend.py#L30-L132), [oauth_handler.py#L62-L132](file:///D:/monika/src/monika/infrastructure/mcp/oauth_handler.py#L62-L132)
- **Akar Masalah & Dampak**: `docker_backend.py` (0 prod, 0 test) menjalankan `docker exec sh -c` tanpa isolasi dan meninggalkan proses hidup di container saat timeout; `oauth_handler.py` (0 prod, masuk daftar hapus SOTA spec) rentan CSRF + Reflected XSS + simpan token plaintext.
- **Perbaikan**: Hapus `mcp/oauth_handler.py` & `mcp/event_bridge.py` & `sandboxes/docker_backend.py` (kecuali owner memilih membangun ulang ephemeral hardened `docker run --network=none --cap-drop=ALL`).

#### [F5-HIGH-24] `TimesFMEngine`: Sidecar Tanpa Auth/SSRF/Bounds, Badai Thread Autospawn di `__init__`, Look-Ahead Bar-Open & Runtime HF Download
- **Dimensi**: `A3, A7, A8 & A9` | **Lokasi**: [timesfm_engine.py#L47-L206,L228-L320,L522-L566](file:///D:/monika/src/monika/infrastructure/ml/timesfm_engine.py#L192-L206), [scripts/timesfm_sidecar.py#L108-L181](file:///D:/monika/scripts/timesfm_sidecar.py#L108-L181)
- **Akar Masalah & Dampak**: `__init__()` selalu men-spawn thread autospawn walau dipanggil hanya untuk `get_latest_forecast()` (13 caller); `sidecar_url` tanpa `ssrf_guard`; sidecar tanpa bearer auth, tanpa cap `context`/`horizon`, tanpa `torch.no_grad()`; query `PriceOHLCV.timestamp <= now` rawan mengambil bar yang belum close (*look-ahead*); runtime `from_pretrained` mengunduh bobot HF tak terpin.
- **Perbaikan**: Pindahkan autospawn ke lifecycle `ServiceContainer`/startup; tambah bearer token + cap payload + `torch.no_grad()` + loopback-only autospawn; gunakan `HttpClientFactory`; filter bar yang sudah selesai (`<= now - tf_delta`); default `local_files_only=True` di produksi.

#### [F5-HIGH-25] `LspService`: Unsynchronized Stdin Writes, Blocking `os.walk` di Event Loop, Zombie `node.exe` & Dead `didClose`
- **Dimensi**: `A8` | **Lokasi**: [lsp_service.py#L164-L247,L263-L313,L400-L417,L687-L721](file:///D:/monika/src/monika/infrastructure/lsp/lsp_service.py#L164-L247)
- **Akar Masalah & Dampak**: Concurrent `_send_request`/`_send_notification` menulis stdin tanpa `_write_lock` (frame saling tumpuk); `_search_workspace_for_symbol` menjalankan `os.walk` sinkron di event loop; `_opened_files` tak pernah memanggil `close_file()` (bocor RAM 24/7).
- **Perbaikan**: Tambah `self._write_lock`, offload `os.walk`/file read ke `asyncio.to_thread()`, dan terapkan LRU `didClose` eviction.

#### [F5-HIGH-26] `PlaywrightBrowserController`: Gagal Recover Browser Crash, Halaman Session Tak Berbatas & Ekstraksi DOM Tanpa Timeout/Sanitasi
- **Dimensi**: `A8 & A9` | **Lokasi**: [playwright_controller.py#L81-L123,L227-L239](file:///D:/monika/src/monika/infrastructure/browser/playwright_controller.py#L81-L123)
- **Akar Masalah & Dampak**: `_ensure_browser` tidak memeriksa `self._browser.is_connected()`; `self._pages` tak berbatas & tak punya idle reaper; `title()`/`inner_text()`/`evaluate()` tanpa timeout dan hasilnya tidak melewati `PromptInjectionScanner`.
- **Perbaikan**: Cek `is_connected()` di dalam `_browser_lock`; batasi `MAX_SESSIONS=16` + idle reaper; bungkus snapshot dengan `asyncio.timeout(10.0)` + `PromptInjectionScanner`.

#### [F5-HIGH-27] Split-Brain MCP CLI (`monika mcp-serve` vs `monika mcp`), Non-Dict Crash & Shared `ToolGuardrailController` di `dispatcher.py`
- **Dimensi**: `A3, A8 & A9` | **Lokasi**: [interfaces/cli/main.py#L383-L389](file:///D:/monika/src/monika/interfaces/cli/main.py#L383-L389), [dispatcher.py#L108-L112](file:///D:/monika/src/monika/infrastructure/mcp/dispatcher.py#L108-L112), [server.py#L139-L285](file:///D:/monika/src/monika/infrastructure/mcp/server.py#L139-L285)
- **Akar Masalah & Dampak**: `monika mcp-serve` menjalankan `MonikaMcpServer` langsung melewati `ToolGuardrailController`; `dispatcher.handle_request` crash `AttributeError` pada JSON non-dict; satu `ToolGuardrailController` dibagi semua klien HTTP/MCP.
- **Perbaikan**: Arahkan `monika mcp-serve` ke `MonikaMcpDispatcher`; validasi `isinstance(request, dict)`; isolasi guardrail per session.

#### [F5-HIGH-28] `DataFeedCircuitBreaker` Thread-Unsafe (Lock Hanya di 1 dari 7 Method) & Duplikasi `ProviderCircuitBreaker`
- **Dimensi**: `A2 & A8` | **Lokasi**: [sources/circuit_breaker.py#L61-L236](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/circuit_breaker.py#L61-L236)
- **Akar Masalah & Dampak**: `self._lock` hanya dipakai di `record_feed_heartbeat()`, meninggalkan 6 method lain (`check_feed`, `trip`, `reset`, `evaluate_all_feeds`, dll.) tanpa proteksi lock, serta memakai `time.time()` alih-alih `clock.now()`.
- **Perbaikan**: Bungkus seluruh operasi `_feeds` dalam `with self._lock:` dan gunakan `clock.now().timestamp()`.

#### [F5-HIGH-29] `fxssi_sentiment.py` & `myfxbook_sentiment.py`: Thread Chromium Zombie Saat Timeout & Stale DB Cache Tanpa TTL
- **Dimensi**: `A7 & A8` | **Lokasi**: [fxssi_sentiment.py#L235-L240,L287-L300](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/sentiment/fxssi_sentiment.py#L235-L240), [myfxbook_sentiment.py#L151-L156,L172-L186](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/sentiment/myfxbook_sentiment.py#L151-L156)
- **Akar Masalah & Dampak**: Membatalkan `asyncio.to_thread(self.fetch_sync)` via `asyncio.timeout(30)` tidak menutup `BaseScraper` Chromium di dalam thread (membocorkan RAM & menahan `ProfileLock`); saat gagal, cache DB disajikan selamanya tanpa mengecek umur `fetched_at`; `fxssi` memanggil raw `session.commit()`.
- **Perbaikan**: Daftarkan handle `BaseScraper` sebelum `to_thread` dan panggil `scraper.close()`/`kill_process_tree` saat `TimeoutError`; tolak cache DB jika umur >6 jam (fail-closed) dan pakai `safe_commit`.

#### [F5-HIGH-30] Timestamp Kalender & RSS Naive/Non-ISO + Unbounded `yfinance` Executor (`bank_indonesia`) + Unsanitized Scraped HTML/Tweets
- **Dimensi**: `A7, A8 & A9` | **Lokasi**: [calendar_forexfactory.py#L142,L303](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/calendar/calendar_forexfactory.py#L142), [calendar_investing.py#L565,L661](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/calendar/calendar_investing.py#L565), [rss_base.py#L113,L132](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/news/rss_base.py#L113), [bank_indonesia.py#L190](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/macro/bank_indonesia.py#L190), [twitter_watch.py#L35,L304,L333](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/social/twitter_watch.py#L304)
- **Akar Masalah & Dampak**: Timestamp kalender non-ISO/timezone mesin lokal berisiko membuat blackout CPI/NFP `RiskGate` meleset; `bank_indonesia` memanggil `yf.Ticker` tanpa `asyncio.timeout`; `twitter_watch.seen_urls` diisi tapi tidak pernah dicek; HTML/tweet/DDG snippets tidak melalui `PromptInjectionScanner`.
- **Perbaikan**: Paksa UTC ISO-8601 ketat pada `CalendarEvent.time` & `ScrapedNews`; bungkus `yf` dalam `asyncio.timeout(10.0)`; cek `seen_urls` & bersihkan per siklus; wajibkan `PromptInjectionScanner` pada seluruh konten tak terpercaya.

#### [F5-HIGH-31] `BPSStatsFetcher` Melabeli Regex Web Acak `"is_verified": True` (0 Test) & `FREDDataFetcher.fetch_all()` Membuang `macro_saved`
- **Dimensi**: `A7, A11 & A12` | **Lokasi**: [bps_stats.py#L36-L88](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/bps_stats.py#L36-L88), [fred_treasury_yield.py#L137,L192,L239](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/fred_treasury_yield.py#L239)
- **Akar Masalah & Dampak**: `bps_stats.py` mengekstrak angka persen/miliar dari snippet pencarian web mana pun tanpa allowlist `bps.go.id`/`bi.go.id` atau tanggal lalu menandainya `"is_verified": True`; `FREDDataFetcher.fetch_all()` menghitung `macro_saved` lalu membuangnya dari dict return (`L239`).
- **Perbaikan**: Terapkan allowlist domain resmi + cek tanggal + `is_verified: False` untuk heuristik snippet; kembalikan `"macro_metrics": macro_saved` di `fetch_all()`.

#### [F5-HIGH-32] `SovereignYieldSpreads.get_spreads_sync()` Selalu Mengembalikan `{}` di Event Loop & `CoinglassFundingFetcher` Salah Satuan `open_interest_usd`
- **Dimensi**: `A7 & A8` | **Lokasi**: [sovereign_yield_spreads.py#L52-L54,L209-L246](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/sovereign_yield_spreads.py#L209-L246), [coinglass_funding.py#L61-L80](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/coinglass_funding.py#L61-L80)
- **Akar Masalah & Dampak**: `YIELD_TICKERS` hanya berisi `US_10Y` sehingga saat dipanggil dari event loop aktif semua spread asing kosong `{}` tanpa error; `coinglass_funding` menyamakan `open_interest_usd == open_interest_coins` (kesalahan 100.000x jika dibaca sebagai USD!).
- **Perbaikan**: Fail-closed pada `get_spreads_sync()` di dalam loop aktif atau lengkapi sumber DB/ticker; set `"open_interest_usd": None` kecuali dikalikan harga mark BTC.

---

### 5.3 MEDIUM FINDINGS (`F5-MED-01` s/d `F5-MED-24`)

1. **[F5-MED-01] 14 God Files ($\ge 800$ LOC = 16.404 LOC / 31,6% Fase 5)** — `capabilities_catalog.py` (1.590), `gemini_provider.py` (1.497), `openai_provider.py` (1.497), `opencode_provider.py` (1.456), `context_compaction.py` (1.452), `base_provider.py` (1.423), `fallback_wrapper.py` (1.423), `openrouter_provider.py` (951), `capabilities.py` (931), `anthropic_provider.py` (873), `error_taxonomy.py` (856), `timesfm_engine.py` (839), `llm_factory.py` (812), `mcp/client.py` (803). Pecah secara modular (data katalog -> JSON/YAML, codec wire terpisah dari lifecycle client, retry/pool di `credentials/`).
2. **[F5-MED-02] Epidemi 495 Broad `except Exception` (276 Silent) & `# type: ignore[arg-type]`** — Di seluruh 11 subpaket (khususnya `data_ingestion/` 204/122, `providers/` 109/55, `llm/` 50/28, `mcp/` 47/16) plus `# type: ignore[arg-type]` di [claude_agent_provider.py#L387](file:///D:/monika/src/monika/infrastructure/providers/claude_agent_provider.py#L387). Persempit exception & hapus suppression.
3. **[F5-MED-03] Subclass `OpenAIProvider` Membuat & Membocorkan Client `AsyncOpenAI` Buangan di `super().__init__`** — [openai_provider.py#L69-L120](file:///D:/monika/src/monika/infrastructure/providers/openai_provider.py#L69-L120) vs `deepseek`/`ollama`/`openrouter`/`groq`/`nine_router`/`zai`. Tambahkan `init_client: bool = True` dan selalu kirim `provider_name`.
4. **[F5-MED-04] Duplikasi `_log_tool_call` di `anthropic_provider.py` & `base_provider.py`** — [anthropic_provider.py#L848-L873](file:///D:/monika/src/monika/infrastructure/providers/anthropic_provider.py#L848-L873). Hapus duplikat di `AnthropicProvider`.
5. **[F5-MED-05] `TypeSafeProvider` Menimpa `temperature=0.0` via `or` & Hardcode Model Alpha** — [typesafe_provider.py#L148-L152,L313-L320](file:///D:/monika/src/monika/infrastructure/providers/typesafe_provider.py#L313-L320). Ganti ke `is not None` & gunakan `self.model`.
6. **[F5-MED-06] Log Operator Campuran EN/ID & Pesan Error `"antigravity_local_token"` Kriptik** — [nine_router_provider.py#L397](file:///D:/monika/src/monika/infrastructure/providers/nine_router_provider.py#L397), [provider_registry.py#L378](file:///D:/monika/src/monika/infrastructure/providers/provider_registry.py#L378). Standarkan pesan bahasa Inggris jelas dengan panduan remedi.
7. **[F5-MED-07] `claude_rate_limiter.py`: Wall-Clock `time.time()`, Tanpa Isolasi `key_id` & Cross-Loop `ClassVar` Race** — [claude_rate_limiter.py#L13-L96](file:///D:/monika/src/monika/infrastructure/llm/rate_limiting/claude_rate_limiter.py#L13-L96). Gunakan `time.monotonic()`, partisi per `key_id`, & `threading.Lock`.
8. **[F5-MED-08] `credit_balance_tracker.py`: `LIMITS` Hardcoded Usang, Mismatch UTC vs PT & Raw `str(e)` Leak** — [credit_balance_tracker.py#L106-L251](file:///D:/monika/src/monika/infrastructure/llm/rate_limiting/credit_balance_tracker.py#L106-L251). Ambil kuota dinamis dari limiter kanonik & redaksi error via `redact_sensitive_text()`.
9. **[F5-MED-09] `model_discipline.py` & `prompt_disciplines.py`: Duplikasi Internal & Tuple 15 Family Identik** — [model_discipline.py#L7-L90](file:///D:/monika/src/monika/infrastructure/llm/model_discipline.py#L7-L90), [prompt_disciplines.py#L12-L57](file:///D:/monika/src/monika/infrastructure/llm/prompt_disciplines.py#L12-L57). Gabungkan menjadi SSOT tunggal.
10. **[F5-MED-10] `cache_miss_detector.py` Unbounded + Unwired `note_compaction()`; `embedding.py` Raw Key Bypass Cooldown** — [cache_miss_detector.py#L84-L93](file:///D:/monika/src/monika/infrastructure/llm/cache_miss_detector.py#L84-L93), [embedding.py#L38-L107](file:///D:/monika/src/monika/infrastructure/llm/embedding.py#L38-L107).
11. **[F5-MED-11] `context_tracker.py` Import-Time `load_settings()` & Unbounded `spans`; `cache_warmer.py` Unbounded & Allowlist Usang** — [context_tracker.py#L19-L60,L160](file:///D:/monika/src/monika/infrastructure/llm/context_tracker.py#L19-L60), [cache_warmer.py#L54-L81,L135-L270](file:///D:/monika/src/monika/infrastructure/llm/cache_warmer.py#L54-L81).
12. **[F5-MED-12] `constrained_sampling.py` Gap Normalisasi Skema & Unbounded Global Dicts di Rate Limiting** — [constrained_sampling.py#L101-L180](file:///D:/monika/src/monika/infrastructure/llm/constrained_sampling.py#L101-L180), [http_retry.py#L106-L107](file:///D:/monika/src/monika/infrastructure/llm/rate_limiting/http_retry.py#L106-L107), `*_rate_limiter.py`.
13. **[F5-MED-13] `mcp/server.py`: Melaporkan Paper `risk_pct` Sebagai `"volume"` & Blocking FTS5 di Event Loop** — [server.py#L186-L270](file:///D:/monika/src/monika/infrastructure/mcp/server.py#L186-L270). Petakan `"volume"` ke `requested_lot` dan offload FTS5 ke `asyncio.to_thread()`.
14. **[F5-MED-14] `McpSchemaCache`: Path CWD Relatif, Traversal `server_name` & Non-Atomic Write** — [mcp_schema_cache.py#L22-L95](file:///D:/monika/src/monika/infrastructure/mcp/mcp_schema_cache.py#L22-L95). Arahkan ke `DATA_DIR / "cache" / "mcp_schemas"`, validasi `^[a-zA-Z0-9_-]+$`, tulis atomik.
15. **[F5-MED-15] `McpDeathSupervisor`: Blocking `taskkill` di Signal Handler, `SIG_IGN` Exit & Risiko PID Reuse** — [mcp_death_supervisor.py#L48-L103](file:///D:/monika/src/monika/infrastructure/mcp/mcp_death_supervisor.py#L48-L103). Ganti dengan Win32 Job Object / process group + lock.
16. **[F5-MED-16] `LspService`: Import-Time CWD Singleton & Mismatch Encoding Posisi UTF-16** — [lsp_service.py#L317,L543,L731](file:///D:/monika/src/monika/infrastructure/lsp/lsp_service.py#L317). Konversi kolom UTF-16 & lazy init via `get_repo_root()`.
17. **[F5-MED-17] `TimesFMEngine`: Presisi Hilang `round(..., 5)` pada Aset Micro-Price & Hardcode `torch.set_num_threads(8)`** — [timesfm_engine.py#L232,L397-L406,L494](file:///D:/monika/src/monika/infrastructure/ml/timesfm_engine.py#L397-L406).
18. **[F5-MED-18] `MonikaMcpDispatcher.get_tool_list` Membuang `parameters_schema` & `$defs`** — [dispatcher.py#L84-L104](file:///D:/monika/src/monika/infrastructure/mcp/dispatcher.py#L84-L104). Delegasikan ke `ToolDispatchPort` / `get_parameters_schema()`.
19. **[F5-MED-19] Blocking I/O di 4 `mcp/servers/*` & Lock Ditahan Saat Shutdown Subprocess di `pty_bridge.py`** — [filesystem_server.py#L346](file:///D:/monika/src/monika/infrastructure/mcp/servers/filesystem_server.py#L346), [sqlite_server.py#L173](file:///D:/monika/src/monika/infrastructure/mcp/servers/sqlite_server.py#L173), [excel_server.py#L307](file:///D:/monika/src/monika/infrastructure/mcp/servers/excel_server.py#L307), [fetch_server.py#L124](file:///D:/monika/src/monika/infrastructure/mcp/servers/fetch_server.py#L124), [pty_bridge.py#L327-L356](file:///D:/monika/src/monika/infrastructure/sandboxes/pty_bridge.py#L327-L356).
20. **[F5-MED-20] `ssrf_proxy.py` Tanpa Cap Koneksi & `mcp/client.py` Cross-Origin Port Check** — [ssrf_proxy.py#L61-L67,L168](file:///D:/monika/src/monika/infrastructure/browser/ssrf_proxy.py#L61-L67), [client.py#L186-L188,L228-L236](file:///D:/monika/src/monika/infrastructure/mcp/client.py#L228-L236).
21. **[F5-MED-21] Bug Overcount 7x Byte di `BrowserProfileReaper` & `InvestingCalendarScraper`** — [profile_reaper.py#L87-L90](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/profile_reaper.py#L87-L90), [calendar_investing.py#L100-L104](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/calendar/calendar_investing.py#L100-L104).
22. **[F5-MED-22] Duplikasi FairEconomy Feed + Non-Atomic Cache Write (`calendar_forexfactory.py`) & Loop RSS Serial 16x30s (`scraper_runner.py`)** — [calendar_forexfactory.py#L81-L171,L331-L417](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/calendar/calendar_forexfactory.py#L81-L171), [base_scraper.py#L240-L251](file:///D:/monika/src/monika/infrastructure/data_ingestion/scrapers/base_scraper.py#L240-L251).
23. **[F5-MED-23] `WebSearchService` DDG Fallback Tanpa `PromptInjectionScanner`/Cap Ukuran & `AcademicSearchClient` Tanpa `defusedxml`/Cap** — [web_search.py#L400-L461](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/web_search.py#L400-L461), [academic_search.py#L15,L64,L84](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/academic_search.py#L64).
24. **[F5-MED-24] `PredictionMarketClient` Fabrikasi Volume Simulasi & `validators.py` Silent Skip Bar Tanpa Timestamp** — [prediction_market.py#L95-L105](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/prediction_market.py#L95-L105), [validators.py#L58,L90,L134](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/validators.py#L90-L91).

---

### 5.4 LOW FINDINGS (`F5-LOW-01` s/d `F5-LOW-12`)

1. **[F5-LOW-01] 21 File Ber-Line Ending CRLF (`\r\n`)** — 5 di `providers/`, 4 di `llm/`, 8 di `data_ingestion/`, 2 di `mcp/`, 2 di `sandboxes/`. Normalisasi ke LF (`\n`).
2. **[F5-LOW-02] Duplikasi 8x Loop `run_stdio()` di `mcp/` & Dataclass Mati `protocol.py`** — Ekstrak helper `run_stdio_jsonrpc()` ke [protocol.py](file:///D:/monika/src/monika/infrastructure/mcp/protocol.py#L22-L51).
3. **[F5-LOW-03] Duplikasi Logger di `providers/circuit_breaker.py#L16-L19`** — Gunakan satu `logging.getLogger(__name__)`.
4. **[F5-LOW-04] Shim Re-Export `pty_bridge.py` (24 LOC), `pty_query_responder.py` (12 LOC) & `__all__` Tak Lengkap di `mcp/__init__.py` & `sandboxes/__init__.py`**.
5. **[F5-LOW-05] Parameter Slice Negatif Tak Di-Clamp di 4 Server MCP** — [filesystem_server.py#L212](file:///D:/monika/src/monika/infrastructure/mcp/servers/filesystem_server.py#L212), `fetch_server.py`, `sqlite_server.py`, `google_sheets_server.py` (`max_chars=-1` memotong `[:-1]`).
6. **[F5-LOW-06] Env Freeze Import-Time (`antigravity_bridge.py:39`), Unguarded `Path.home()` (`codex_device_flow.py:112`), & `bool`/`NaN` Expiry Check (`oauth_store.py:385-401`)**.
7. **[F5-LOW-07] Bypass `credential_vault` di `deepseek_provider.py:42` & Hardcode `api_key="ollama"` Remote Host di `ollama_provider.py:43`**.
8. **[F5-LOW-08] Dead Methods, Constants & Leak `wb.close()`** — `central_bank_doc_scraper._get_benchmark_document_text()`, `docker_backend.auto_start`, `local_backend._JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK`, `oauth_handler.lock_path`, `excel_server.py:154` `wb.close()`, unused imports (`bank_indonesia.py:20`, `generic_gov_stats_fetcher.py:14`, `timesfm_engine.py:33,37`).
9. **[F5-LOW-09] Penggunaan `hashlib.md5` Non-Kriptografis Tanpa `usedforsecurity=False` / SHA-256** — `data_dedup.py`, `twitter_watch.py`, `web_search.py`.
10. **[F5-LOW-10] Cache Class-Level Mutable di `bond_yields_fetcher.py:57` & `central_bank_watch.py:61`** — Bocor antar test & pakai `time.time()`.
11. **[F5-LOW-11] `MarketStressAuctionFetcher` Hardcode `15.0%` Direct Bidder (`L145`) & `DXYFetcher._save()` Silent `existing_dates = set()` (`L225`)**.
12. **[F5-LOW-12] `print()` di `__main__` `calendar_investing.py:686` & `time.sleep` Tanpa Cek `self.is_closed` di `cme_fedwatch.py`/`twitter_watch.py`**.

---

## 6. Matriks Konsolidasi Lengkap: 30 Modul Orphan, Dead Code, Shim, Duplikat & Artefak Bocor

Seluruh **30 file non-`__init__` dengan 0 production callers** + paket duplikat & artefak bocor di Fase 5:

| # | Aset / Modul | LOC | Prod / Test | Klasifikasi | Aksi yang Direkomendasikan |
|---|---|---:|---:|---|---|
| 1–9 | `infrastructure/api/*` (9 file: `__init__`, `claude_rate_limiter`, `credential_pool`, `credit_balance_tracker`, `gemini_rate_limiter`, `groq_rate_limiter`, `http_retry`, `openrouter_rate_limiter`, `streaming`) | 191 | 0 / 17 | `SHIM-BROKEN (Split-Brain)` | **HAPUS TOTAL** setelah migrasi import 10 test & 2 skrip benchmark ke `infrastructure.llm.rate_limiting.*` dan `infrastructure.credentials.credential_pool`. |
| 10 | [llm/credential_pool.py](file:///D:/monika/src/monika/infrastructure/llm/credential_pool.py) | 18 | 0 / 2 | `SHIM-COLLIDING` | **HAPUS** (kolisi nama `CredentialPool = LLMCredentialPool`); migrasi 2 test. |
| 11 | [llm/rate_limiting/credential_pool.py](file:///D:/monika/src/monika/infrastructure/llm/rate_limiting/credential_pool.py) | 22 | 0* / 0 | `SHIM-ORPHAN` | **HAPUS** (0 non-shim prod caller, 0 test). |
| 12 | [llm/context_compressor.py](file:///D:/monika/src/monika/infrastructure/llm/context_compressor.py) | 108 | 0 / 2 | `ORPHAN + LAYER_VIOLATION` | **HAPUS** (migrasi 2 test ke `application.agent.harness.context_compressor`). |
| 13 | [llm/prompt_assembler.py](file:///D:/monika/src/monika/infrastructure/llm/prompt_assembler.py) | 35 | 0 / 5 | `SHIM + LAYER_VIOLATION` | **HAPUS** (migrasi 5 test ke `application.analysis.prompt.prompt_assembler`). |
| 14 | [llm/prompt_caching.py](file:///D:/monika/src/monika/infrastructure/llm/prompt_caching.py) | 284 | 0 / 3 | `ORPHAN / DUPLICATE` | **HAPUS** (duplikat `CacheBreakpointManager` & `TieredSystemPrompt`). |
| 15 | [llm/deferred_dispatcher.py](file:///D:/monika/src/monika/infrastructure/llm/deferred_dispatcher.py) | 178 | 0 / 2 | `ORPHAN / STUB` | **HAPUS** (hardcode `0, 0` token, serial non-batch). |
| 16 | [llm/prompt_ab_test.py](file:///D:/monika/src/monika/infrastructure/llm/prompt_ab_test.py) | 285 | 0 / 3 | `ORPHAN` | **HAPUS** (unwired, unlocked DB RMW race). |
| 17 | [llm/semantic_cache.py](file:///D:/monika/src/monika/infrastructure/llm/semantic_cache.py) | 105 | 0 / 1 | `ORPHAN` | **HAPUS** (unbounded exact-match SHA-256). |
| 18 | [llm/prompt_tiering.py](file:///D:/monika/src/monika/infrastructure/llm/prompt_tiering.py) & [llm/model_capabilities.py](file:///D:/monika/src/monika/infrastructure/llm/model_capabilities.py) | 46 | 1 / 3 | `DUPLICATE/SHIM` | **HAPUS** setelah memindahkan masing-masing 1 caller (`context_builder`, `context_tracker`) ke modul kanonik. |
| 19 | [providers/error_classifier.py](file:///D:/monika/src/monika/infrastructure/providers/error_classifier.py) | 9 | 0 / 1 | `SHIM-ORPHAN` | **HAPUS** (migrasi `test_error_classifier.py`). |
| 20 | [providers/backend_identity.py](file:///D:/monika/src/monika/infrastructure/providers/backend_identity.py) | 126 | 0 / 1 | `ORPHAN` | **WIRING atau HAPUS** (pilihan pemilik di Plan: integrasikan `FailoverCandidateSkipper` ke `FallbackClientWrapper` atau hapus). |
| 21 | [providers/provider_profile.py](file:///D:/monika/src/monika/infrastructure/providers/provider_profile.py) | 321 | 0 / 1 | `ORPHAN` | **HAPUS** (atau jadikan kontrak kanonik pengganti `MockResponse` pada fase terpisah). |
| 22 | [providers/pricing_catalog.py](file:///D:/monika/src/monika/infrastructure/providers/pricing_catalog.py) | 147 | 1 / 3 | `DUPLICATE/SHIM` | **GABUNGKAN / HAPUS**: `fallback_wrapper.py` langsung pakai `core.analytics.pricing`, hapus dead `fetch_openrouter_pricing_async`. |
| 23 | [providers/trajectory_compressor.py](file:///D:/monika/src/monika/infrastructure/providers/trajectory_compressor.py) | 160 | 1 / 2 | `DUPLICATE` | **KONSOLIDASIKAN** ke `application/agent/harness/context_compressor.py` (bersama penghapusan 4 kompresor mati di `application/`). |
| 24 | [auth/claude_oauth.py](file:///D:/monika/src/monika/infrastructure/auth/claude_oauth.py) | 309 | 0* / 1 | `ORPHAN / SECURITY_RISK` | **HAPUS** spoofing OAuth (`axios/1.7.9`, hardcoded client ID); simpan helper deteksi CLI read-only murni di `auth/__init__.py` bila diperlukan. |
| 25 | [sources/bond_yields_yfinance.py](file:///D:/monika/src/monika/infrastructure/data_ingestion/sources/bond_yields_yfinance.py) | 23 | 0 / 1 | `SHIM-ORPHAN` | **HAPUS** (migrasi `test_system_polish_invariants.py:118`). |
| 26 | [mcp/mcp_serve.py](file:///D:/monika/src/monika/infrastructure/mcp/mcp_serve.py), [mcp/event_bridge.py](file:///D:/monika/src/monika/infrastructure/mcp/event_bridge.py), [mcp/oauth_handler.py](file:///D:/monika/src/monika/infrastructure/mcp/oauth_handler.py) | 427 | 0 / 3 | `ORPHAN / SECURITY_RISK` | **HAPUS KETIGANYA** (sesuai `monika_sota_unified_harness_architecture.md:346`; migrasi test terkait). |
| 27 | `mcp/servers/{excel,fetch,filesystem,google_sheets,sqlite}_server.py` (5 file) | 1.606 | 0* / 1 | `SUBPROCESS_SERVERS` | **PERTAHANKAN & KERASKAN (P0 SECURITY)** — aktif di-spawn via `-m` dari `settings.example.yaml`; 4 dari 5 wajib ditambah unit test. |
| 28 | [sandboxes/docker_backend.py](file:///D:/monika/src/monika/infrastructure/sandboxes/docker_backend.py) & [sandboxes/worktree_manager.py](file:///D:/monika/src/monika/infrastructure/sandboxes/worktree_manager.py) | 303 | 0 / 2 | `ORPHAN / SECURITY_RISK` | **HAPUS `docker_backend.py`** (0 caller, 0 test, unhardened); **KERASKAN & WIRING atau HAPUS `worktree_manager.py`** (hilangkan git option injection & `%TEMP%` OR-rmtree). |
| 29 | [interfaces/dashboard/pty_bridge.py](file:///D:/monika/src/monika/interfaces/dashboard/pty_bridge.py) & [environments/pty_query_responder.py](file:///D:/monika/src/monika/application/analysis/tools/environments/pty_query_responder.py) | 36 | 2 / 5 | `SHIM` | **HAPUS** setelah memindahkan caller (`websocket.py` & tests) ke `infrastructure/sandboxes/`. |
| 30 | [data_ingestion/data/sessions/twitter_quarantined.json](file:///D:/monika/src/monika/infrastructure/data_ingestion/data/sessions/twitter_quarantined.json) | 3 *(29B)* | 0 / 0 | `RUNTIME_ARTIFACT` | **`git rm`** + bersihkan direktori kosong `src/monika/infrastructure/data_ingestion/data/`. |

---

## 7. Audit Kejujuran & Cakupan Test Suite Fase 5 (Dimensi A12)

### 7.1 Daftar Lengkap 25 File Produksi Non-`__init__` Dengan 0 Unit Test

1. `mcp/servers/google_sheets_server.py` (516 LOC) — *Security/Exfiltration surface*
2. `llm/rate_limiting/credit_balance_tracker.py` (358 LOC) — *Financial/Quota surface*
3. `mcp/servers/excel_server.py` (342 LOC) — *Env-oracle/Formula/Zip-bomb surface*
4. `llm/rate_limiting/openrouter_rate_limiter.py` (256 LOC) — *Rate-limit state surface*
5. `llm/rate_limiting/groq_rate_limiter.py` (225 LOC) — *Rate-limit state surface*
6. `providers/openai_protocol.py` (210 LOC) — *Wire codec*
7. `mcp/servers/sqlite_server.py` (208 LOC) — *SQLi/PRAGMA surface*
8. `providers/gemini_protocol.py` (190 LOC) — *Wire schema codec*
9. `mcp/servers/fetch_server.py` (159 LOC) — *SSRF/OOM surface*
10. `data_ingestion/scrapers/macro/macro_trigger_router.py` (150 LOC)
11. `data_ingestion/sources/fear_greed.py` (137 LOC) — *Backtest fabrication bug*
12. `sandboxes/docker_backend.py` (134 LOC) — *Container sandbox orphan*
13. `data_ingestion/scrapers/sentiment/binance_sentiment.py` (134 LOC)
14. `data_ingestion/sources/bps_stats.py` (128 LOC) — *Unverified web regex*
15. `data_ingestion/sources/eia_oil_inventory.py` (122 LOC)
16. `llm/memory_compressor.py` (103 LOC) — *DB retention use-case*
17. `data_ingestion/sources/vix_mt5.py` (76 LOC) — *Sync MT5 + RiskGate VIX feed*
18. `providers/runtime_model_registry.py` (57 LOC)
19. `sandboxes/base.py` (54 LOC)
20. `data_ingestion/scrapers/news/rss_rba.py` (35 LOC)
21. `llm/rate_limiting/credential_pool.py` (22 LOC, shim — hapus)
22. `data_ingestion/scrapers/news/rss_fed.py` (20 LOC)
23. `data_ingestion/scrapers/news/rss_boe.py` (19 LOC)
24. `data_ingestion/scrapers/news/rss_ecb.py` (19 LOC)
25. `data_ingestion/scrapers/news/rss_boj.py` (15 LOC)

### 7.2 Sprawl Direktori Test Provider (5 Lokasi Terpisah) & Bukti Test Theater

- **Sprawl Direktori**: Tes provider tersebar di `tests/provider/` (13 file), `tests/providers/` (1 file orphan `test_tool_schema_normalizer.py`), `tests/unit/infrastructure/providers/` (3 file), `tests/analysis/providers/` (12 file), dan `tests/analysis/test_*provider*.py` (7 file).
- **Test Theater Konkret**:
  - [test_session_browser.py#L38-L53](file:///D:/monika/tests/unit/infrastructure/browser/test_session_browser.py#L38-L53): secara eksplisit menuntut `file://` berhasil dibuka!
  - [test_vix_yfinance.py#L17-L119](file:///D:/monika/tests/data_sources/test_vix_yfinance.py#L17-L119) (47 mock), [test_fred_treasury_yield.py#L17-L80](file:///D:/monika/tests/data_sources/test_fred_treasury_yield.py#L17-L80) (27 mock), [test_web_reader.py#L67-L180](file:///D:/monika/tests/data_sources/test_web_reader.py#L67-L180) (21 mock): mem-mock metode internal unit yang diuji & mem-bypass `validate_url_ip`.
  - [test_timesfm_engine.py#L59-L150](file:///D:/monika/tests/indicators/test_timesfm_engine.py#L59-L150): mem-mock `_predict_via_sidecar` & `get_model`, tidak pernah menguji `NaN`, monotonisitas, atau `is_fallback=True`.
  - [test_mcp_dispatcher_and_routes.py#L14-L23](file:///D:/monika/tests/analysis/mcp/test_mcp_dispatcher_and_routes.py#L14-L23): hanya memanggil `monika_get_status`, tak pernah memverifikasi pemblokiran `terminal_interactive_*` / `computer_use` / `place_order`.

---

## 8. Rekomendasi Kontrak `.importlinter` Baru & Blueprint Pengujian + Gate 11

### 8.1 Penguatan `.importlinter` (Penutupan Total Seluruh Layer `infrastructure`)

Setelah seluruh 24 pelanggaran layer dan 5 kontaminasi `unittest.mock` Fase 5 dibersihkan, **seluruh `monika.infrastructure`** akhirnya dapat dikunci 100% di [.importlinter](file:///D:/monika/.importlinter) (menggantikan Contract 4/8/9 yang parsial):

```ini
[importlinter:contract:4]
name = Infrastructure Layer Boundary (100% Full Enforcement)
type = forbidden
source_modules =
    monika.infrastructure
forbidden_modules =
    monika.application
    monika.interfaces

[importlinter:contract:9]
name = Infrastructure Production Must Never Import unittest
type = forbidden
source_modules =
    monika.infrastructure
forbidden_modules =
    unittest
```

Ditambah pemeriksaan AST CI (`tests/architecture/test_importlib_and_mock_hygiene.py`) yang melarang:
1. `importlib.import_module("monika.application...")` atau `"monika.interfaces..."` di dalam `src/monika/infrastructure/`.
2. `sys.modules.get("unittest.mock")` atau `"unittest.mock"` di seluruh `src/monika/`.
3. `sys.modules[__name__] = ...` pada paket produksi mana pun.
4. File non-kode runtime (`*.json`, `*.db`, `*.flag`, `*.jsonl`) yang nyasar ke `src/monika/infrastructure/data_ingestion/data/`.

### 8.2 Blueprint Pengujian Jujur & Gate 11 Production-Parity Simulation

1. **Red-Team Security Regression Suite (Nyata, Tanpa Mock Guard)**:
   - `PlaywrightBrowserController`: verifikasi `file://`, `data:`, `javascript:`, `chrome://`, dan `http://127.0.0.1:...` ditolak secara *fail-closed* dan argumen `--proxy-bypass-list=<-loopback>` terpasang.
   - `mcp/servers/*`: uji nyata `%SECRET%` / `$SECRET` pada `filesystem_server` & `excel_server`, `fs_search_files` melewati `.env`/`settings.yaml`/`vault.enc`, `local_market_fs --read-only` menolak `fs_write_file`, `sqlite_server` menolak `;ATTACH`/`PRAGMA` via `set_authorizer`, `fetch_server` menolak private IP & body >2MiB, `google_sheets_server` menolak `' or '1'='1` & `../` pada ID.
   - `MonikaMcpDispatcher` & `PtySession` & `LspService`: verifikasi allowlist capability memblokir `terminal_interactive_*`, `computer_use`, `place_order`, `execute_order`; `\x1b` non-cursor diblokir; `LspService` menolak file di luar workspace & menguras >128KB `stderr` tanpa deadlock.
2. **Financial & Failover Invariants (`hypothesis` + Real SQLite)**:
   - `TimesFMEngine`: property-based test bahwa sembarang `NaN`/`Inf`/`<=0` OHLCV -> `None` (fail-closed), seluruh output valid memenuhi `q10 <= q20 <= ... <= q90`, `json.dumps(..., allow_nan=False)` sukses, dan `is_fallback=True` dicegah memicu override `SignalArbitrator`/`RiskGate`.
   - `FallbackClientWrapper` + `CredentialPool` + `ErrorTaxonomy` + `GeminiRateLimiter`: verifikasi 17/17 trading `FailoverReason` memiliki `is_trading_domain==True` & `should_failover==False`; cold-boot budget pause fail-closed; `codex`/`claude_agent` tidak diblokir saat budget pause; `GeminiProvider` free-tier tidak pernah menyentuh `paid_api_key`; `GeminiRateLimiter.get_usage("flash")` tepat 1x bukan 2x; `OpenAIProvider` mempertahankan `thought_signature` melewati chunk `usage` terakhir; `OpenCodeProvider` fail-closed `"zen"` untuk endpoint tak dikenal.
   - `Data Ingestion`: uji real SQLite + HTTP mock transport (bukan mock metode internal!) untuk `vix_mt5`, `fear_greed`, `cme_fedwatch`, `rss_base`, `calendar_forexfactory`, `bps_stats`, `fred_treasury_yield`, `coinglass_funding`, `web_reader` (redirect SSRF + Wayback byte cap).
3. **Gate 11 Production-Parity Simulation (`scratch/verify_fase5_infra_fortress.py`)**:
   - Menjalankan jalur produksi utuh tanpa mock internal: `HttpClientFactory` -> `WebReader`/`RssBaseScraper`/`VIXFetcher` (fail-closed pada outage & SSRF redirect) -> `FallbackClientWrapper` + `CredentialPool` + `ProviderCircuitBreaker` (single-probe `HALF_OPEN`, 401/429 failover propagation, budget pause hard block + subscription pass-through, `CanonicalUsage` token math tanpa double-subtraction) -> `TimesFMEngine` (sidecar + NaN reject + `is_fallback` gate ke `RiskGate`/`SignalArbitrator`) -> `MonikaMcpDispatcher` + `filesystem_server`/`sqlite_server`/`fetch_server` + `LspService` + `PlaywrightBrowserController` + `SSRFEnforcingProxy` -> memverifikasi 0 kebocoran rahasia, 0 zombie subprocess/thread, 0 layer violation, 0 orphan file di `src/`.

---

## 9. Status Remediasi & Bukti Verifikasi (Wave 1–8)

Seluruh **95 temuan Fase 5** pada laporan ini telah diremediasi secara bertahap dan bisect-safe melintasi **8 Wave** di cabang `main` sesuai keputusan arsitektur pemilik repositori (`1A`, `2B`, `3B`, `4A`, `5B`):

| Wave / Scope | Commit SHA | Ringkasan Implementasi Terverifikasi |
| :--- | :--- | :--- |
| **Wave 1** (Zero-Trust Security & MCP/Browser/Sandbox) | `02c3be79`, `3b2398e1` | `SSRFEnforcingProxy` HTTP/CONNECT loopback + auth, `PlaywrightBrowserController` blok `file://`/`javascript:`/`data:`, default `--read-only` pada `filesystem_workspace` (`4A`), SQLite `set_authorizer` + `query_only=ON`, hardening `DockerTerminalBackend` (`--network=none --read-only --cap-drop=ALL --user 65534:65534`), `PtySession` ESC/desync/hardline guard, `LocalTerminalBackend` & `LspService`. |
| **Wave 2** (ML `TimesFM` Fail-Closed) | `1a09360b` | `TimesFMEngine` *fail-closed* mode neural secara default (`allow_statistical_fallback=false`, menolak `NaN`/`Inf`/`<=0`), penolakan eksplisit `save_neural_forecast(..., is_fallback=True)` (`1A`), autentikasi token sidecar loopback. |
| **Wave 3** (Resilience, Providers, Budget Governor & Antigravity Bridge) | `114fee5c`, `ac2a75c7` | Penyempurnaan `ErrorTaxonomy`, `CredentialPool` rotation & cooldown, `ProviderCircuitBreaker` single-probe `HALF_OPEN`, `FailoverCandidateSkipper` menjaga rute `:free`, `ANTIGRAVITY_BUSY_WAIT_SEC=120.0` dengan `X-Monika-Busy-Wait-Sec: 5` & *disconnect polling* serta verifikasi PID cmdline (`2B`), fail-loud `AnthropicProvider` & `ClaudeRateLimiter` dict buckets. |
| **Wave 4** (Data Ingestion Hardening & SSRF/XXE) | `f0583a10` | Audit & hardening seluruh sumber dan scraper (`HttpClientFactory.fetch_public_url`, XML `resolve_entities=False`/`no_network=True`, timeout eksplisit, domain allowlist resmi BPS/BI, validasi VIX MT5 fail-closed). |
| **Wave 5** (Eliminasi Shim Mati & Konsolidasi `llm/`) | `956d6868`, `e1ed049e`, `a698ab4f` | Penghapusan 28 shim mati + `twitter_quarantined.json` (`3B`), konsolidasi subsistem `llm/`, sinkronisasi `doctor` & benchmark signature serta `.env.example`. |
| **Wave 6** (Domain Ports & 100% Enforced Layer Contracts) | `9cbb1bb1` | Ekstraksi `domain_ports` dan injeksi dependensi sehingga `monika.infrastructure` bersih 100% dari impor ke `monika.application` & `monika.interfaces` maupun `unittest`; dikunci penuh oleh `import-linter` (Contract 4 & Contract 9). |
| **Wave 7** (Modularisasi 14 God Files -> Subpaket Fokus) | `0db31a22` | Dekomposisi seluruh 14 monolit `>= 800 LOC` menjadi submodul `<= 450 LOC/modul` (`capabilities_catalog.json`, `capability_resolution/`, `credentials/taxonomy/`, `ml/timesfm/`, `lsp/`, `llm/compaction/`, `providers/{factory,openrouter,anthropic,base,failover,openai,gemini,opencode}/`) tanpa `sys.modules[__name__]`/`__path__` hacks (`5B`), lengkap dengan `__all__` di seluruh `__init__.py`. |
| **Wave 8** (Contract Alignment, New Tests, Gate 11 Simulation & Doc Sync) | `2e782d84`, `41730ad4` + doc sync | Penyelarasan 5 tes kontrak legacy (`2e782d84`), 4 suite tes baru (`test_builtin_mcp_servers.py`, `test_provider_protocols.py`, `test_data_ingestion_coverage_closure.py`, `test_fase5_redteam_and_invariants.py` — `25 passed`), simulasi Gate 11 end-to-end 5 stage (`PASS` dalam `3627.82 ms`, `loop_pending_tasks_excl_current=0`), serta sinkronisasi `PRD.md`, `OVERVIEW.md`, `antigravity_bridge_acp_hardening.md`, `INDEX.md`, dan `STRUCTURE.md`. |

### Ringkasan Gate Verifikasi Terakhir (Pasca Wave 8)

- **Gate 1 (`ruff check .`)**: `All checks passed!`
- **Gate 2 (`ruff format --check` file Wave 8 / 3.267 `.py` repo)**: `0` pelanggaran format `.py`.
- **Gate 3 (`lint-imports` + AST Layer Guards)**: `Analyzed 1796 files, 13195 dependencies. Contracts: 9 kept, 0 broken.`; `tests/architecture/test_layer_contracts.py` `6/6 [PASS]`.
- **Gate 4 (`NODE_OPTIONS=--max-old-space-size=4096 npx --yes pyright@1.1.414`)**: `0 errors, 0 warnings, 0 informations` pada `src/` (membutuhkan flag heap 4 GB di Windows agar Node v8 tidak melebihi batas bawaan ~2 GB).
- **Gate 5–6 (`pytest -m "not live and not network"` melintasi 7 partisi disjoint, 100% cakupan non-live)**: **`6218 passed, 0 failed`** (`6` tes bertanda `live`/`network` di-deselect sesuai kontrak CI; diketahui 1 temuan pra-eksis di luar scope Fase 5 pada `@pytest.mark.network` `tests/test_workspace_mcp_integration.py::test_mcp_workspace_end_to_end` akibat regex `"cek file"` di `ChatToolRouter.CODING_PATTERNS` sejak commit pra-audit `9bd86506`).
- **Gate 7 (`scripts/generate_ast_docs.py --check`)**: `[OK] AST documentation (INDEX.md & STRUCTURE.md) is 100% in sync.`
- **Gate 8 (`monika doctor --offline`)**: `[SYSTEM HEALTHY] All core diagnostic checks passed. System ready.`
- **Gate 11 (`scratch/verify_fase5_infra_fortress.py`, dihapus usai eksekusi)**: `{"status": "PASS", "stages_passed": 5, "elapsed_ms": 3627.82, "runtime_registry_overrides": {}, "loop_pending_tasks_excl_current": 0}`.
