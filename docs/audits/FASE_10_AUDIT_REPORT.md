# Laporan Audit Arsitektur Forensik — FASE 10: Ekosistem Operasional, Scripts, Deployment, Sinkronisasi Dokumentasi, Kejujuran Test Suite & Rekonsiliasi HEAD

> **Tanggal Audit**: 2026-11-22
> **Baseline Commit (`HEAD`)**: `7badaee6` (`test(frontend): add Vitest and RTL regression suites for 8 critical panels and wire CI`)
> **Auditor**: Hostile Principal Release Engineer, Test Integrity Auditor & Chief Enterprise Architect
> **Cakupan Aktual 100% (Terverifikasi via AST & Filesystem)**:
> - `scripts/`: **89 file** (**85 `.py`** = **30.119 LOC**, **4 non-`.py`**; **61 tracked** + **28 untracked/gitignored**)
> - `deploy/` & Root Ops/Config: **23 file** (**9 `deploy/*`**, **8 root ops target**, **6 build/CI/lint config**)
> - Dokumentasi non-`docs/audits/`: **206 file** (**11 root docs** + **6 root doc/config lain** + **5 core docs/quality** + **5 ADR** + **26 `docs/designs/*`** + **25 `docs/ux-audit/*`** + **134 `docs/images/*`**)
> - `tests/`: **1.001 file Python** (**198.689 LOC**, **6.128 fungsi `test_*`**, **6.301 item koleksi pytest** di **44 direktori level atas / 81 subdirektori total** + `conftest.py`)
> - Rekonsiliasi Live `src/monika/` pada `HEAD 7badaee6`: **1.758 file `.py`** (**420.376 LOC**)

---

## 1. Ringkasan Eksekutif & Skor Kesehatan Arsitektur Fase 10

**Skor Kesehatan Ekosistem Fase 10: `38 / 100` (`FRAGILE — NO-GO UNATTENDED VPS / DOCKER PRODUCTION`)**

### Penjelasan Bahasa Awam untuk Pemilik
Meskipun tim/agent sebelumnya telah menjalankan banyak perbaikan besar pada kode inti (`src/monika/`), **lapisan operasional di sekeliling Monika (skrip utilitas, installer VPS, container Docker, dokumentasi, dan test suite) masih berada dalam kondisi rapuh dan saling bertentangan**:

1. **Installer VPS Linux Diam-Diam Membatalkan Konfigurasi Trading & Telegram**: Skrip `deploy/install_vps.sh` menulis variabel `PAPER_TRADING_ENABLED` dan `TELEGRAM_CHAT_ID` ke `.env`, padahal kode produksi `src/monika/` hanya membaca `PAPER_TRADING_MODE` dan `TELEGRAM_ADMIN_CHAT_ID`. Akibatnya, pilihan mode trading dan notifikasi Telegram saat instalasi VPS Linux tidak terbaca oleh Monika.
2. **Build Docker Produksi Patah & VPS Docker Membuka Celah Keamanan Serius**: `Dockerfile` menjalankan `pip install --no-cache-dir --no-deps -e .` *sebelum* `COPY src/ ./src/`, sementara `deploy/Dockerfile.mt5-wine` menjalankan `rpyc_classic` di `0.0.0.0:18812` **tanpa autentikasi** (eksekusi kode jarak jauh/RCE jika port terekspos) serta menggunakan Python `3.11.9` saat host mensyaratkan `>=3.14`. `deploy/docker-compose.vps.yml` juga mengekspos dashboard ke `0.0.0.0:8000` secara HTTP polos dengan password fallback Postgres `monika_postgres_secret`.
3. **Arsitektur Bersih (`Clean Architecture`) Baru Setengah Jadi di HEAD `7badaee6`**: `lint-imports` memang melaporkan `20 kept, 0 broken`, namun itu karena kontrak `.importlinter` #3 hanya melarang `application -> interfaces`. Secara faktual di `HEAD`, masih terdapat **1.056 import langsung `application -> infrastructure`** dan **334 import `sqlalchemy` di dalam `application/`**, **65 God Modules (>=800 LOC)**, **75 Mixin**, **42 singleton `get_instance()`**, **851 blok `except Exception/BaseException/bare: pass`**, serta **28 instansiasi manual** `ExecutionService`/`PositionSizer`/`RiskGate` yang berisiko *split-brain*.
4. **Test Suite Besar Namun Banyak Menguji Diri Sendiri & Modul Mati**: Terdapat **6.301 test** di **1.001 file**, namun **229 file mem-patch target di modul yang sama**, **113 file mem-patch method privat (`_*`)**, **74 file menguji 44 modul mati terverifikasi** di `src/monika/` (**23 modul nol-pemanggil** `2.501 LOC` + **21 modul mati di balik `__init__.py`** `2.019 LOC`; *relatif-import-aware*, mengecualikan modul aktif seperti `benchmark/task_specs/*`, `token_drift_tracker.py`, `dashboard/routes/{backtest,mcp_server,trace_search,uploads}.py`, `cli/chat/session.py`, dan `mcp/servers/*`), **9 klaster direktori test duplikat** (`tests/provider` vs `tests/analysis/providers` vs `tests/unit/infrastructure/providers`), serta `tests/conftest.py` sepanjang **778 baris** penuh monkeypatch global.
   Selain itu, pemindaian live `HEAD 7badaee6` pada `src/monika/` menemukan **20 situs `unittest.mock`/`MagicMock`/`_mock_name`**, **13 situs `PYTEST_CURRENT_TEST` / `"pytest" in sys.modules`**, **60 situs `sys.modules` lookup/proxy hijacking**, **7 `datetime.now()` naif** (tanpa `UTC`), dan **44 `print()` non-CLI**.
5. **Dokumentasi Penuh Kontradiksi**: Klaim jumlah formula Alpha Zoo (`463` vs `272` vs `277` file), head migrasi Alembic (`0018` vs `0022` vs `0023`), jumlah kontrak `import-linter` (`2` vs `3` vs `4` vs `20`), path mati `trading-agent/` yang masih dirujuk oleh `SETUP_GUIDE.md` dan `docs/ux-audit/`, serta **12 mismatch status** di `docs/designs/SITEMAP.md`.

### Baseline Gate Terukur pada `HEAD 7badaee6`
| Gate | Perintah | Hasil Observasi | Status |
| :--- | :--- | :--- | :---: |
| Gate 1 (Lint) | `venv\Scripts\python.exe -m ruff check .` | `All checks passed!` (exit `0`) | PASS |
| Gate 3 (Architecture) | `venv\Scripts\lint-imports.exe` | `Analyzed 1889 files, 14137 dependencies. Contracts: 20 kept, 0 broken.` (exit `0`) | PASS (Lemah di Contract 3) |
| AST Purity Guards | `venv\Scripts\python.exe tests/architecture/test_layer_contracts.py` | `7/7 [PASS]` (exit `0`) | PASS |
| Gate 7 (AST Docs) | `venv\Scripts\python.exe scripts/generate_ast_docs.py --check` | `[OK] AST documentation (INDEX.md & STRUCTURE.md) is 100% in sync.` (exit `0`) | PASS |
| OpenAPI SSOT | `venv\Scripts\python.exe scripts/generate_openapi_types.py --check --check-coverage` | `143 JSON routes`, `0 drift` (exit `0`) | PASS |
| Design Tokens | `venv\Scripts\python.exe scripts/generate_design_tokens.py --check` | `Design tokens are in sync (0 drift).` (exit `0`) | PASS |
| Pytest Collection | `venv\Scripts\python.exe -m pytest tests --collect-only -q -m "not live and not network"` | `6295/6301 tests collected (6 deselected) in 45.82s` | PASS |

---

## 2. Tabel Inventaris Forensik 100% File (Ledger Bukti Baca & Scan)

### 2.1 Direktori `scripts/` — 100% dari 89 File (61 Tracked + 28 Untracked; 85 `.py` / 30.119 LOC + 4 Non-`.py`)
*(Catatan: 28 file untracked diizinkan hilang dari git oleh pola `scripts/*` di `.gitignore:107-150`, sehingga developer lain atau CI tidak pernah melihatnya).*

| # | Path Relatif | Tracked | LOC | Klasifikasi & Temuan |
|---:|:---|:---:|---:|:---|
| 1 | `scripts/ab_testing/comprehensive_llm_pipeline_auditor.py` | T | 1098 | `MISSING_SYSPATH`, `UNREFERENCED`, `GOD_SCRIPT` |
| 2 | `scripts/ab_testing/llm_debate_ab_tester.py` | T | 426 | `MISSING_SYSPATH`, `UNREFERENCED`, baca `~/.gemini/antigravity-cli/brain/*/scratch/` (`L73`) |
| 3 | `scripts/ab_testing_llm_pipeline.py` | U | 330 | `UNTRACKED`, `MISSING_SYSPATH`, `UNREFERENCED` |
| 4 | `scripts/analyze_news_classification_mismatches.py` | U | 65 | `UNTRACKED`, `UNREFERENCED` |
| 5 | `scripts/antigravity_bridge_server.py` | T | 1864 | `PROD_SIDECAR_MISPLACED`, `GOD_SCRIPT`, duplikat 3 helper dengan `antigravity_bridge.py` |
| 6 | `scripts/audit_settings_keys.py` | T | 76 | `MISSING_SYSPATH`, `UNREFERENCED`, `except: pass` |
| 7 | `scripts/audit_token_usage.py` | T | 168 | `BAD_SYSPATH` (`BASE_DIR` bukan `src`), `UNREFERENCED` |
| 8 | `scripts/benchmark_debate_openrouter.py` | T | 661 | `CP1252_PRINT_RISK` (`L640`), `UNREFERENCED` |
| 9 | `scripts/benchmark_news_classification_openrouter.py` | T | 587 | `UNREFERENCED` |
| 10 | `scripts/benchmark_stage1_openrouter.py` | T | 606 | `UNREFERENCED` |
| 11 | `scripts/benchmark_stage2_openrouter.py` | T | 655 | `UNREFERENCED` |
| 12 | `scripts/bootstrap_strategy_evidence.py` | T | 397 | `BAD_SYSPATH`, `UNREFERENCED`, baca `PriceOHLCV` langsung |
| 13 | `scripts/build_curated_benchmark_fixtures.py` | T | 1302 | `GOD_SCRIPT`, `UNREFERENCED` |
| 14 | `scripts/build_empirical_playbooks.py` | T | 842 | `GOD_SCRIPT`, `UNREFERENCED` |
| 15 | `scripts/calibrate_deep_strategies.py` | U | 80 | `UNTRACKED`, `BAD_SYSPATH`, `UNREFERENCED` |
| 16 | `scripts/capture_dashboard_screenshots.js` | T | 147 | `NON_PY` (Playwright screenshot helper) |
| 17 | `scripts/capture_tui_screenshots.py` | T | 78 | `UNREFERENCED` |
| 18 | `scripts/check_all_models.py` | U | 33 | `UNTRACKED`, `UNREFERENCED` |
| 19 | `scripts/check_env_keys.py` | T | 47 | `UNREFERENCED`, `MISLEADING_REQUIRED` (tuntut 11 key live/berbayar sebagai `REQUIRED` meski mode Trial/Paper) |
| 20 | `scripts/check_incomplete.py` | U | 40 | `UNTRACKED`, `UNREFERENCED` |
| 21 | `scripts/check_scrapers/__init__.py` | T | 3 | `OK` |
| 22 | `scripts/check_scrapers/check_calendar.py` | T | 210 | `UNREFERENCED` |
| 23 | `scripts/check_scrapers/check_cme.py` | T | 131 | `UNREFERENCED` |
| 24 | `scripts/check_scrapers/check_news.py` | T | 250 | `UNREFERENCED` |
| 25 | `scripts/check_scrapers/check_sentiment.py` | T | 210 | `UNREFERENCED` |
| 26 | `scripts/check_scrapers/check_twitter.py` | T | 154 | `UNREFERENCED` |
| 27 | `scripts/check_scrapers/verify_all_scrapers.py` | T | 310 | `MISSING_SYSPATH`, `UNREFERENCED` |
| 28 | `scripts/cleanup_fvg_duplicates.py` | T | 94 | `MISSING_SYSPATH`, `UNREFERENCED` |
| 29 | `scripts/codemod_legacy_imports.py` | U | 266 | `UNTRACKED`, `MISSING_SYSPATH`, `UNREFERENCED`, sisa migrasi lama |
| 30 | `scripts/compile_alphas_to_catalog.py` | T | 223 | `OK` (kompilator `factors.json`) |
| 31 | `scripts/consolidate_sqlite_dbs.py` | T | 26 | `OBSOLETE_LEGACY_REF` (`trading-agent/data/monika.db`), `HARDCODED_ABS_PATH` (`D:/Monika`) |
| 32 | `scripts/convert_tui_svg_to_png.js` | T | 62 | `NON_PY` (TUI SVG->PNG converter) |
| 33 | `scripts/diagnose_pnl.py` | U | 57 | `UNTRACKED`, `UNREFERENCED` |
| 34 | `scripts/discover_all_8_assets.py` | U | 368 | `UNTRACKED`, `BAD_SYSPATH`, `UNREFERENCED` |
| 35 | `scripts/download_timesfm_weights.py` | T | 50 | `OK` |
| 36 | `scripts/empirical_alpha/__init__.py` | T | 4 | `OK` |
| 37 | `scripts/empirical_alpha/asset_pool_signals.py` | T | 462 | `UNREFERENCED` |
| 38 | `scripts/empirical_alpha/baseline_signals.py` | T | 1201 | `GOD_SCRIPT`, `UNREFERENCED` |
| 39 | `scripts/empirical_alpha/evaluator.py` | T | 436 | `MISSING_SYSPATH`, `DUPLICATE_INDICATORS` (duplikasi ATR/EMA/SMA/RSI/BB/VWAP/MACD dengan rumus `0.0`/SMA fallback berbeda dari `domain/indicators/`) |
| 40 | `scripts/empirical_alpha/metadata.py` | T | 1275 | `GOD_SCRIPT`, `UNREFERENCED` |
| 41 | `scripts/empirical_alpha/multi_indicator_signals.py` | T | 142 | `UNREFERENCED` |
| 42 | `scripts/empirical_alpha/omni_signals.py` | T | 548 | `UNREFERENCED` |
| 43 | `scripts/empirical_alpha/session_signals.py` | T | 516 | `UNREFERENCED` |
| 44 | `scripts/empirical_alpha/signals.py` | T | 24 | `OK` |
| 45 | `scripts/empirical_alpha/targeted_signals.py` | T | 937 | `GOD_SCRIPT`, `UNREFERENCED` |
| 46 | `scripts/empirical_alpha/ultra_signals.py` | T | 727 | `OK` |
| 47 | `scripts/evaluate_gate_filter_pnl.py` | T | 418 | `BAD_SYSPATH`, `UNREFERENCED` |
| 48 | `scripts/evaluate_h1_2year_deep_strategies.py` | U | 554 | `UNTRACKED`, `BAD_SYSPATH`, `UNREFERENCED` |
| 49 | `scripts/evaluate_institutional_mtf_strategies.py` | U | 728 | `UNTRACKED`, `BAD_SYSPATH`, `UNREFERENCED` |
| 50 | `scripts/extract_production_fixtures.py` | U | 783 | `UNTRACKED`, `OBSOLETE_LEGACY_REF` (`trading-agent`), `UNREFERENCED` |
| 51 | `scripts/extract_realistic_fixtures.py` | U | 213 | `UNTRACKED`, `UNREFERENCED` |
| 52 | `scripts/find_15_strict_per_asset.py` | U | 70 | `UNTRACKED`, `UNREFERENCED` |
| 53 | `scripts/find_robust_portfolio_alphas.py` | U | 373 | `UNTRACKED`, `BAD_SYSPATH`, `UNREFERENCED` |
| 54 | `scripts/generate_ast_docs.py` | T | 432 | `OK` (CI Gate 7) |
| 55 | `scripts/generate_benchmark_leaderboard.py` | T | 70 | `CP1252_PRINT_RISK` (`L38`), `UNREFERENCED` |
| 56 | `scripts/generate_design_tokens.py` | T | 384 | `OK` (Design token SSOT generator) |
| 57 | `scripts/generate_full_benchmark_dashboard.py` | U | 645 | `UNTRACKED`, `UNREFERENCED` |
| 58 | `scripts/generate_model_quadrant.py` | T | 1432 | `GOD_SCRIPT`, `UNREFERENCED` |
| 59 | `scripts/generate_openapi_types.py` | T | 451 | `OK` (CI ADR-005 generator) |
| 60 | `scripts/heal_kill_switch_state.py` | T | 140 | `BAD_SYSPATH` (`L16-18` tambah root bukan `src/`), wajib konfirmasi owner (`AGENTS.md §1`) |
| 61 | `scripts/inspect_eur_btc_xbr.py` | U | 64 | `UNTRACKED`, `UNREFERENCED` |
| 62 | `scripts/inspect_raw_deep_h1.py` | U | 35 | `UNTRACKED`, `UNREFERENCED` |
| 63 | `scripts/inspect_xbr.py` | U | 34 | `UNTRACKED`, `UNREFERENCED` |
| 64 | `scripts/migrate_runtime_home.py` | T | 134 | `OK` |
| 65 | `scripts/migrate_sqlite_to_canonical.py` | T | 226 | `MISSING_SYSPATH`, `DB_WRITE_NO_CONFIRM`, `NON_IDEMPOTENT_DUP` (`SessionToolRecord` diduplikasi tiap run ulang) |
| 66 | `scripts/probe_frontier_models.py` | U | 139 | `UNTRACKED`, `MISSING_SYSPATH`, `UNREFERENCED` |
| 67 | `scripts/repair_price_ohlcv.py` | T | 387 | `MISSING_SYSPATH`, `UNREFERENCED` |
| 68 | `scripts/replay_llm_analysis.py` | T | 247 | `MISSING_SYSPATH`, `UNREFERENCED` |
| 69 | `scripts/report_execution_funnel.py` | T | 285 | `UNREFERENCED` |
| 70 | `scripts/reset_paper_trades.py` | T | 150 | `CP1252_PRINT_RISK` (`L74`), wajib konfirmasi owner (`AGENTS.md §1`) |
| 71 | `scripts/run_tests.bat` | T | 25 | `NON_PY`, set manual `PYTEST_CURRENT_TEST=1` & tanpa `-m "not live and not network"` |
| 72 | `scripts/run_tests.sh` | T | 19 | `NON_PY`, set manual `PYTEST_CURRENT_TEST=1` & tanpa `-m "not live and not network"` |
| 73 | `scripts/scan_and_build_playbooks.py` | U | 159 | `UNTRACKED`, `UNREFERENCED` |
| 74 | `scripts/scan_deep_84_signals.py` | U | 93 | `UNTRACKED`, `UNREFERENCED` |
| 75 | `scripts/simulate_ab_test_comparison.py` | U | 240 | `UNTRACKED`, `MISSING_SYSPATH`, `UNREFERENCED` |
| 76 | `scripts/simulate_websocket_handshake.py` | T | 139 | `MISSING_SYSPATH`, `UNREFERENCED` |
| 77 | `scripts/sync_deep_history_mt5.py` | U | 140 | `UNTRACKED`, `BAD_SYSPATH`, `DB_WRITE_NO_CONFIRM`, `UNREFERENCED` |
| 78 | `scripts/test_asset_native_alphas.py` | U | 304 | `UNTRACKED`, `BAD_SYSPATH`, `UNREFERENCED` |
| 79 | `scripts/test_institutional_alpha_2year.py` | U | 335 | `UNTRACKED`, `BAD_SYSPATH`, `UNREFERENCED` |
| 80 | `scripts/test_m15_playbooks.py` | T | 736 | `BAD_SYSPATH`, `UNREFERENCED` |
| 81 | `scripts/test_regime_conditioned_2year.py` | U | 319 | `UNTRACKED`, `BAD_SYSPATH`, `UNREFERENCED` |
| 82 | `scripts/test_strict_edge.py` | T | 77 | `OK` |
| 83 | `scripts/timesfm_sidecar.py` | T | 318 | `PROD_SIDECAR_MISPLACED`, pakai `time.sleep` di watchdog thread, fallback `REPO_ROOT / "data"` |
| 84 | `scripts/update_benchmark_table.py` | U | 412 | `UNTRACKED`, `UNREFERENCED` |
| 85 | `scripts/update_economic_calendar.py` | T | 160 | `UNREFERENCED` |
| 86 | `scripts/update_index_toc.py` | T | 39 | `SHIM` (hanya memanggil `generate_ast_docs.py` via subprocess) |
| 87 | `scripts/ux_audit_baseline_scan.py` | T | 178 | `UNREFERENCED` |
| 88 | `scripts/verify_promoted_evidence.py` | U | 50 | `UNTRACKED`, `UNREFERENCED` |
| 89 | `scripts/weekly_evaluation.py` | T | 47 | `BAD_SYSPATH` (`L14` tidak diperlukan karena `-m`), `UNREFERENCED` |

### 2.2 Direktori `deploy/` & File Operasional/Konfigurasi Root — 100% dari 23 File
| File | LOC | Status | Temuan Utama |
|---|---:|:---|:---|
| `deploy/docker-compose.vps.yml` | 127 | `SECURITY_RISK` | `0.0.0.0:8000` default, password fallback `monika_postgres_secret`, `version: '3.8'` usang |
| `deploy/Dockerfile.mt5-wine` | 51 | `SECURITY_RISK` | Python `3.11.9` di Wine (host `>=3.14`), `rpyc` tanpa auth |
| `deploy/entrypoint_mt5.sh` | 62 | `SECURITY_RISK` | `rpyc_classic --host 0.0.0.0 --port 18812` **tanpa auth**; download `mt5setup.exe` tanpa checksum SHA-256 |
| `deploy/install_vps.bat` | 25 | `OK` | Wrapper `install_vps.ps1` |
| `deploy/install_vps.ps1` | 303 | `SECURITY_RISK` | Tulis `PAPER_TRADING_ENABLED` (mati), PS5.1 `Set-Content -Encoding UTF8` tulis **UTF-8 BOM** ke `.env`/`.monika_tier`, `-replace` korup karakter `$`, buka Firewall port 8000 ke `0.0.0.0/0`, Scheduled Task `NT AUTHORITY\SYSTEM` panggil `start_monika.bat` (hang di `pause`) |
| `deploy/install_vps.sh` | 227 | `BROKEN_ENV` | Tulis `PAPER_TRADING_ENABLED` (0 reader di `src/`) & `TELEGRAM_CHAT_ID` (0 reader di `src/`), `sed |` korup password berkarakter `|`/`&`, `curl | sh` tanpa verifikasi, bind `0.0.0.0` |
| `deploy/monika.service` | 35 | `CONFIG_DRIFT` | `ProtectHome=read-only` & `ReadWritePaths` tidak mencakup `MONIKA_HOME`/`~/.monika` (melanggar ADR-004) |
| `deploy/tradeagent.service` | 35 | `DUPLICATE` | Duplikat 100% `monika.service` kecuali `User=tradeagent` (peninggalan rebrand) |
| `deploy/vps_deployment_guide.md` | 202 | `DRIFT` | Klaim `EXECUTION_ADAPTER=remote_gateway` tidak dicek apakah aktif di VPS, referensi `mt5_compat.py` |
| `Dockerfile` | 45 | `BROKEN_BUILD` | `pip install --no-cache-dir --no-deps -e .` sebelum `COPY src/`; tanpa `libclang`/`uv`/`rust` parity check; tanpa `.dockerignore` |
| `docker-compose.yml` | 59 | `OK_WITH_DRIFT` | Pakai `pgvector/pgvector:pg16`, bind `127.0.0.1:8000`, tanpa `mt5-wine` service |
| `Makefile` | 29 | `DRIFT` | Tidak memakai `venv`, `pytest` tanpa `NODE_OPTIONS` di `typecheck`, tidak ada `lint-imports` / `frontend` / `cargo` target |
| `monika.bat` | 14 | `OK` | Wrapper CLI Windows |
| `start_monika.bat` | 344 | `DRIFT` | `data\clean_shutdown.flag` hardcoded (abaikan `MONIKA_HOME`), masih tawarkan "9Router AI Gateway" pada mode Full |
| `start_monika.sh` | 277 | `DRIFT` | Referensi container `monika-agent` (aktual `monika-vps-agent`/`monika-core`), klaim `Python 3.12+` (`L56`) bertentangan dengan `requires-python = ">=3.14"` |
| `requirements.txt` | 112 | `DRIFT` | Campur dev/doc tools ke prod; `pyright==1.1.396` vs `pyproject.toml` `==1.1.414` |
| `requirements-timesfm.txt` | 7 | `OK` | Opsional neural dependencies |
| `pyproject.toml` | 172 | `DRIFT` | `requires-python = ">=3.14"`, `pyright==1.1.414` vs `requirements.txt` `1.1.396` |
| `.importlinter` | 248 | `WEAK_CONTRACT` | 20 kontrak `KEPT`, tapi Contract 3 **mengizinkan `application -> infrastructure`** (1.056 import langsung) |
| `pytest.ini` | 18 | `OK` | `--import-mode=importlib --strict-markers`, `asyncio_mode = auto` |
| `pyrightconfig.json` | 29 | `OK` | Strict typing target `src` |
| `.gitignore` | 200 | `DRIFT` | Abaikan `scripts/*` dengan 42 whitelist manual -> 28 skrip lokal menumpuk; izinkan file data/log tertentu |
| `.github/workflows/ci.yml` | 245 | `GAP` | Postgres CI pakai `postgres:16` (`market_intelligence`) bukan `pgvector/pgvector:pg16` (`monika_trading`); tidak build `Dockerfile`, tidak jalankan `generate_design_tokens.py --check`, Gate 12 Rust lupa `test_rust_risk_parity.py` & `test_rust_simulation_parity.py` |

### 2.3 Dokumentasi & Spesifikasi — 100% dari 206 File Non-Audit
- **Root Docs (11 Target + 6 Lain)**: `PRD.md` (283 L), `AGENTS.md` (148 L), `GEMINI.md` (3 L), `README.md` (736 L), `DESIGN.md` (125 L), `SECURITY.md` (69 L), `CHANGELOG.md` (157 L), `CONTRIBUTING.md` (163 L), `CODE_OF_CONDUCT.md` (122 L), `INDEX.md` (14.838 L, auto-generated), `STRUCTURE.md` (3.604 L, auto-generated), plus 6 file root lain (`benchmark_report.md` 25 L, `model_quadrant_analysis.html` 1.226 L, `pyrightconfig.json`, `skills-lock.json`, `.audit_10_fase.md`, `.prompt_audit_10_fase.md`).
- **Core Docs & Quality (5 File)**: `docs/architecture/OVERVIEW.md` (200 L), `docs/ROADMAP_SRC_MONIKA.md` (742 L, `COMPLETED/ARCHIVED`), `docs/SETUP_GUIDE.md` (560 L), `docs/design_system.html` (613 L, **DRIFT** terhadap `DESIGN.md`), `docs/quality/baseline.json` (70 L, snapshot usang `2026-10-13`).
- **ADR (`docs/adr/`, 5 File)**: `ADR-001` (20 L), `ADR-002` (18 L), `ADR-003` (17 L), `ADR-004` (17 L), `ADR-005` (17 L) — seluruhnya `Accepted`, namun klaim `ADR-001` ("0 layer violations", "3 contracts") dan `ADR-005` ("95+ endpoints") sudah tertinggal dari realitas kode.
- **`docs/designs/` (26 File: `README.md`, `SITEMAP.md`, + 24 Specs)**: 12 spesifikasi mengalami mismatch status antara header file vs `SITEMAP.md` vs kondisi kode (dirinci pada §5).
- **`docs/ux-audit/` (25 File)** & **`docs/images/` (134 File = 104 PNG + 20 SVG di `dashboard/` + 10 di root `docs/images/`)**: `STATE.md` dan `FINDINGS.md` mengklaim `OPEN: 0`, namun `iterations/04/summary.md` & `g2-contrast-scan.txt` mencatat **6 hits `<11px`**, **72 touch targets**, **176/143 contrast failures**, heap delta `+17.09 MB`, dan skrip `collect_evidence.py` masih mengarah ke folder mati `trading-agent/`.

### 2.4 Test Suite `tests/` — 100% dari 1.001 File Python (198.689 LOC, 6.128 `test_*` defs, 6.301 Collected)
Rekapitulasi seluruh **44 direktori level atas** di `tests/`:

| Direktori `tests/...` | File | Keterangan Struktur / Temuan | Direktori `tests/...` | File | Keterangan Struktur / Temuan |
|---|---:|:---|---|:---:|---|
| `analysis/` (incl. 11 subdirs) | 243 | Direktori terbesar; campur dengan `unit/application/analysis/` | `core/` | 10 | Rust parity skip bila DLL absen |
| `(root)` (`tests/*.py`) | 121 | 121 file bertumpuk di root (termasuk `test_phase*`, `test_cycle*`, `test_audit_round*`, `conftest.py` 778 L) | `domain/` (incl. 3 subdirs) | 10 | `domain/entities`, `domain/execution`, `domain/market` |
| `utils/` | 64 | Grab-bag historis 64 file; `test_http_retry.py:149` bergantung atribut privat `_DEFAULT_SSL_CONTEXT` (lulus 12/12, tapi rapuh) | `evals/` | 10 | Campur unit & replay |
| `agent/` | 48 | **Duplikat** dengan `unit/application/agent/` (17) | `security/` | 10 | Guard & sanitizer |
| `execution/` | 44 | Termasuk `test_application_execution_full_coverage.py` (3.169 LOC, 96 private mocks) | `llm/` | 9 | **Duplikat** dengan `unit/infrastructure/llm/` (4) |
| `unit/` (incl. 11 subdirs) | 44 | Struktur mirror yang baru setengah migrasi | `benchmark/` | 7 | Benchmark runner & fixtures |
| `risk/` | 36 | Termasuk `test_domain_risk_full_coverage.py` (3.063 LOC, 53 SUT patches) | `gateway/` | 7 | ACP & webhook |
| `scheduler/` | 35 | `test_flash_crash_detector.py:263,293` hanya memakai `assert_not_called()` tanpa cek state DB | `interfaces/` | 7 | Patch `_default_session_factory` |
| `scrapers/` (incl. 5 subdirs) | 32 | Mock-dominated `test_scraper_language_isolation.py` | `auth/` | 6 | ACP & OAuth store |
| `telegram_bot/` | 27 | Mock-dominated `test_backtest_command.py` | `strategies/` | 6 | **Duplikat** dengan `analysis/strategies/` (14) |
| `backtest/` | 24 | PIT & WFO | `application/` (incl. `services/`) | 5 | Campur dengan `services/` (3) |
| `database/` | 22 | Mock-dominated `test_cleanup.py` | `memory/` | 5 | **Duplikat** dengan `analysis/memory/` (8) |
| `indicators/` | 21 | Skips esbuild frontend parity jika node_modules absen | `architecture/` | 4 | `test_layer_contracts.py` (AST guards) |
| `logging_observability/` | 21 | Nama direktori peninggalan `trading-agent/` lama | `plugins/` | 3 | Engine & catalog |
| `config/` | 17 | Schemas & settings | `services/` | 3 | **Duplikat** dengan `application/services/` (1) |
| `cli/` | 15 | `test_auth_ctrl.py` (61 SUT patches) | `mcp/` | 2 | **Duplikat** dengan `analysis/mcp/` (4) |
| `data_sources/` | 15 | Patch `_fetch_yahoo_direct` dll. | `perf/` | 2 | Latency benchmarks |
| `harness/` | 15 | Terpisah dari `agent/` & `unit/application/agent/harness/` | `planning/` | 2 | Planner |
| `provider/` | 15 | **Duplikat 3-arah** (`provider` vs `analysis/providers` vs `unit/infrastructure/providers`) | `prompt_eval/` | 2 | Fixtures |
| `skills/` | 15 | **Duplikat** dengan `unit/skills/` (1) | `support/` | 2 | Support helpers |
| `graph/` | 12 | `test_debate_timeout_repro.py` pakai `# type: ignore` | `deploy/` | 1 | `test_deploy_configs` |
| `fixtures/` | 1 | Helper fixtures | `notifications/` + `storage/` | 2 | Masing-masing 1 file |

---

## 3. Evaluasi 12 Dimensi Audit (A1–A12)

1. **A1 (Layer Purity & Clean Architecture)**: Pada `HEAD 7badaee6`, `core/`, `domain/`, `infrastructure/`, dan `interfaces/` mencapai 0 pelanggaran lintas-layer, tetapi `.importlinter` Contract 3 tidak melarang `monika.application -> monika.infrastructure`. Akibatnya, **1.056 import langsung `application -> infrastructure`** dan **334 import `sqlalchemy`** tetap hidup di 14 sub-paket `application/`.
2. **A2 (Patchwork, Duplikasi & Subsistem Paralel)**: `deploy/tradeagent.service` menduplikasi `deploy/monika.service`; `scripts/empirical_alpha/evaluator.py` menduplikasi rumus indikator dengan perilaku warmup `0.0`/SMA yang menyimpang dari SSOT `domain/indicators/`; `scripts/antigravity_bridge_server.py` menduplikasi helper dari `infrastructure/auth/antigravity_bridge.py`; `scripts/update_index_toc.py` adalah shim ke `generate_ast_docs.py`; `tests/` terbelah ke 9 klaster direktori duplikat.
3. **A3 (Wiring, DI & End-to-End)**: `deploy/install_vps.sh` dan `deploy/install_vps.ps1` menulis key env mati (`PAPER_TRADING_ENABLED`, `TELEGRAM_CHAT_ID`) yang tidak pernah dibaca `src/monika/`. Di `src/monika/`, `HEAD` masih menyimpan **11 instansiasi manual `ExecutionService`**, **10 `PositionSizer`**, **7 `RiskGate`**, **42 `get_instance()`**, dan dict global `_dependencies` di `interfaces/dashboard/routes/`.
4. **A4 (Orphan Modules, Dead Code & Artefak)**: **67 dari 85 skrip `.py`** tidak direferensikan oleh CI, `Makefile`, `deploy/`, `docs/`, maupun `src/`; **28 skrip** berada di `scripts/` namun tidak ter-track oleh git (`.gitignore`); di `src/monika/` masih ada **44 modul mati terverifikasi (`4.520 LOC`)** — terdiri dari **23 modul nol-pemanggil (`2.501 LOC`)** dan **21 modul mati di balik `__init__.py` (`2.019 LOC`)** (hasil audit *relative-import-aware* bebas *false positive*, setelah mengecualikan `benchmark/task_specs/*`, `token_drift_tracker.py`, `dashboard/routes/{backtest,mcp_server,trace_search,uploads}.py`, `cli/chat/session.py`, `mcp/servers/*`, dan 59 modul aktif lain yang dire-ekspor `__init__.py`), serta 2 file `.txt` fixture di `src/monika/application/benchmark/fixtures/macro/`.
5. **A5 (Anti-Patterns, God Objects & Mixin Soup)**: Di `scripts/` terdapat 7 God Scripts (`>800 LOC`, puncak `antigravity_bridge_server.py` 1.864 LOC). Di `tests/`, `conftest.py` membengkak menjadi 778 LOC dengan 15+ autouse monkeypatch. Di `src/monika/`, masih ada **65 God Modules (>=800 LOC)** (35 `>=1.000 LOC`, puncak `unified_agent_loop.py` 4.059 LOC & `rust_bridge.py` 3.282 LOC) dan **75 kelas `*Mixin`**.
6. **A6 (Inkonsistensi & Drift Dokumen vs Kode)**: Ditemukan **15+ kontradiksi keras** antar `PRD.md`, `OVERVIEW.md`, `ADR-001..005`, `README.md`, `SETUP_GUIDE.md`, `DESIGN.md` vs `design_system.html`, `docs/designs/SITEMAP.md`, dan `docs/ux-audit/`. `pyproject.toml` (`pyright==1.1.414`) tidak sinkron dengan `requirements.txt` (`pyright==1.1.396`).
7. **A7 (Mechanical Fortress, Presisi & Fail-Closed)**: `deploy/install_vps.sh` berpotensi gagal menjaga mode paper/live karena salah nama env var; `scripts/migrate_sqlite_to_canonical.py` dan `scripts/sync_deep_history_mt5.py` menulis ke DB tanpa `--confirm`/`--dry-run`; `src/monika/` masih memiliki **851 blok `except Exception/BaseException/bare: pass`**.
8. **A8 (Konkurensi `asyncio` & 24/7 Stability)**: `scripts/timesfm_sidecar.py` menjalankan `time.sleep(2.0)` pada thread daemon dan menggunakan `os._exit(0)`; `start_monika.bat` memeriksa `data\clean_shutdown.flag` relatif CWD alih-alih `MONIKA_HOME`.
9. **A9 (Keamanan & Secrets)**: `deploy/entrypoint_mt5.sh` menjalankan `rpyc_classic --host 0.0.0.0 --port 18812` **tanpa autentikasi** dan mengunduh `mt5setup.exe` tanpa verifikasi hash; `deploy/docker-compose.vps.yml` & `install_vps.ps1` membind dashboard ke `0.0.0.0:8000` dengan HTTP polos dan fallback password Postgres `monika_postgres_secret`; `scripts/llm_debate_ab_tester.py:73` membaca direktori internal `~/.gemini/antigravity-cli/brain/*/scratch/`.
10. **A10 (Database & Alembic)**: `PRD.md` menyebut head `0022`, `CHANGELOG.md` menyebut `0018`, sedangkan folder `migrations/versions/` sudah berada di `0023` + `c83c5e451412` (25 file migrasi). `scripts/consolidate_sqlite_dbs.py` masih mencari `trading-agent/data/monika.db`.
11. **A11 (Ergonomi Pemilik Awam & Observabilitas)**: `scripts/benchmark_debate_openrouter.py`, `generate_benchmark_leaderboard.py`, dan `reset_paper_trades.py` mencetak karakter non-ASCII tanpa memanggil `ensure_utf8_streams()` (rawan `UnicodeEncodeError` di Windows cp1252). `14` skrip memakai `sys.path.insert` yang menunjuk ke root bukan `src/`, dan `14` skrip lain mengimpor `monika.*` tanpa `sys.path` sehingga crash jika dijalankan langsung.
12. **A12 (Kejujuran Test Suite)**: `229` file test mem-patch simbol SUT; `113` file mem-patch method privat (`_*`); `3` file didominasi `assert_called` (`test_cleanup.py`, `test_backtest_command.py`, `test_scraper_language_isolation.py`); `74` file menguji `44` modul mati terverifikasi di `src/monika/`; `0` broken symbol import aktual (terverifikasi `test_http_retry.py` lulus `12 passed`, namun mengimpor simbol privat `_DEFAULT_SSL_CONTEXT`). Di kode produksi `src/monika/`, masih hidup **20 situs `unittest.mock`/`MagicMock`**, **13 situs `PYTEST_CURRENT_TEST`**, dan **60 situs `sys.modules` proxy hijacking**.

---

## 4. Daftar Temuan Lengkap (*Exhaustive Findings Ledger*)

### Temuan CRITICAL (12)

1. **`[F10-CRIT-01]` Installer VPS Menulis Env Mati (`PAPER_TRADING_ENABLED` & `TELEGRAM_CHAT_ID`), UTF-8 BOM, Escaping Korup & SYSTEM Hang**
   - **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A3, A6, A7 & A9`
   - **Lokasi**: [install_vps.sh](file:///D:/monika/deploy/install_vps.sh#L86-L177), [install_vps.ps1](file:///D:/monika/deploy/install_vps.ps1#L109-L274), [monika.service](file:///D:/monika/deploy/monika.service#L29-L30), [start_monika.bat](file:///D:/monika/start_monika.bat#L248-L256)
   - **Bukti & Akar Masalah**: (a) `install_vps.sh:107,110,177` menulis `PAPER_TRADING_ENABLED` dan `TELEGRAM_CHAT_ID` (**0 reader** di `src/monika/`, seharusnya `PAPER_TRADING_MODE` dan `TELEGRAM_ADMIN_CHAT_ID`); (b) `install_vps.ps1:144,214,220` memakai `Set-Content -Encoding UTF8` (di PowerShell 5.1 menulis **UTF-8 BOM** ke `.env` & `.monika_tier`); (c) `install_vps.ps1:140` (`-replace`) dan `install_vps.sh:91` (`sed |`) merusak password/URL berkarakter `$`, `|`, `&`; (d) `install_vps.ps1:109-114,274` membuka Firewall port 8000 ke `0.0.0.0/0` dan mendaftarkan Scheduled Task sebagai `NT AUTHORITY\SYSTEM` menjalankan `start_monika.bat` yang gantung pada `pause`; (e) `monika.service:29-30` mengatur `ProtectHome=read-only` tanpa `ReadWritePaths` ke `MONIKA_HOME`/`~/.monika`.
   - **Dampak**: Mode trading dan Telegram `/kill` di VPS Linux diam-diam tidak bekerja; `.env` Windows rawan korup BOM/karakter khusus; layanan autostart Windows berjalan dengan hak `SYSTEM` berlebihan dan dapat hang saat shutdown.
   - **Blueprint Perbaikan**: Tulis hanya key kanonik (`PAPER_TRADING_MODE`, `TELEGRAM_ADMIN_CHAT_ID`), gunakan UTF-8 no-BOM & penulisan literal aman tanpa regex/`sed`, turunkan akun Scheduled Task non-`SYSTEM` dengan mode non-interaktif tanpa `pause`, tambahkan `MONIKA_HOME` ke `ReadWritePaths` `monika.service`, dan tambahkan test CI env-var parity.

2. **`[F10-CRIT-02]` Container MT5 Wine Mengekspos RPyC Unauthenticated RCE & Download Installer Tanpa Verifikasi**
   - **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A9`
   - **Lokasi**: [entrypoint_mt5.sh](file:///D:/monika/deploy/entrypoint_mt5.sh#L25-L42), [Dockerfile.mt5-wine](file:///D:/monika/deploy/Dockerfile.mt5-wine#L34-L45)
   - **Bukti & Akar Masalah**: `entrypoint_mt5.sh:25` menjalankan `rpyc.cli.rpyc_classic --host 0.0.0.0 --port 18812` tanpa autentikasi TLS/token (`rpyc_classic` mengizinkan eksekusi Python arbitrer jarak jauh). Baris `L39` mengunduh `mt5setup.exe` tanpa verifikasi hash SHA-256. Selain itu `Dockerfile.mt5-wine:34` memakai Python `3.11.9` di Wine sementara sistem mensyaratkan `>=3.14`.
   - **Dampak**: Siapa pun yang mencapai port `18812` di jaringan VPS/Docker dapat mengeksekusi perintah sistem penuh di container broker.
   - **Blueprint Perbaikan**: Ganti `rpyc_classic` dengan wrapper RPyC terbatas whitelist fungsi MT5 + mutual TLS atau token HMAC; ikat `127.0.0.1` / jaringan internal Docker tanpa publish port host kecuali lewat SSH tunnel; verifikasi hash atau wajibkan mount `/opt/mt5`.

3. **`[F10-CRIT-03]` Build `Dockerfile` Produksi Patah (`pip install -e .` Sebelum `COPY src/`) & Compose VPS Tidak Aman**
   - **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A3 & A9`
   - **Lokasi**: [Dockerfile](file:///D:/monika/Dockerfile#L23-L32), [docker-compose.vps.yml](file:///D:/monika/deploy/docker-compose.vps.yml#L36-L88)
   - **Bukti & Akar Masalah**: `Dockerfile:23-28` menjalankan `pip install --no-cache-dir --no-deps -e .` sebelum `COPY src/ ./src/` disalin ke container, membuat editable metadata `pyproject.toml` (`packages.find where=["src"]`) kehilangan paket saat build tahap pip. Selain itu: (a) `Dockerfile:2` memakai `node:22-alpine` sementara CI memakai `node-version: 24`; (b) beralih ke `pip install --no-deps .` (non-editable) menuntut `rust_bridge.py` mendukung `MONIKA_RUST_LIB_PATH` agar `libmonika_core_rs.so` tetap ditemukan saat terinstal di `site-packages`; (c) `weasyprint` (`trade_intel/reporting.py:379`) membutuhkan library native pango/cairo atau pemisahan ke optional `[doc]`; (d) `docker-compose.vps.yml:36,76` menyertakan password default `monika_postgres_secret`, `L83` mount `settings.yaml:ro`, `L88` mengekspos `${DASHBOARD_BIND_IP:-0.0.0.0}:8000:8000` HTTP polos, `L119` mengekspos `127.0.0.1:18812` ke host secara tidak perlu, dan `vps_deployment_guide.md:198` menginstruksikan `ufw allow 8000/tcp`.
   - **Dampak**: Build image produksi rusak/rapuh dan deployment VPS mengekspos token API dashboard serta database dengan kredensial default jika `.env` belum lengkap.
   - **Blueprint Perbaikan**: Pindahkan `COPY src/ ./src/` sebelum `pip install --no-cache-dir --no-deps .` (non-editable di container) dengan `MONIKA_RUST_LIB_PATH` di `rust_bridge.py`, samakan `node:24-alpine`, tangani library native `weasyprint` / optional `[doc]`, tambahkan `.dockerignore`, wajibkan `${POSTGRES_PASSWORD:?}` tanpa default di `docker-compose.vps.yml`, hapus publish host `18812`, dan default `DASHBOARD_BIND_IP` ke `127.0.0.1` (reverse proxy TLS untuk akses luar, tanpa `ufw allow 8000/tcp`).

4. **`[F10-CRIT-04]` `.importlinter` Palsu pada Contract 3 Mengizinkan 1.056 Import Langsung `application -> infrastructure` & 334 `sqlalchemy`**
   - **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A1`
   - **Lokasi**: [.importlinter](file:///D:/monika/.importlinter#L26-L33)
   - **Bukti & Akar Masalah**: `[importlinter:contract:3]` hanya melarang `monika.application` mengimpor `monika.interfaces`, tanpa melarang `monika.infrastructure` maupun `sqlalchemy`. Pemindaian AST pada `HEAD 7badaee6` menemukan **1.056 import langsung `application -> infrastructure`** di 15 sub-paket/file (`services`: 250, `scheduler`: 205, `analysis`: 157, `graph`: 100, `agent`: 95, `execution`: 80, `bootstrap.py`: 58, `analytics`: 41, `orchestrator`: 38, lainnya: 32) dan **334 import `sqlalchemy`** di `application/`.
   - **Dampak**: Lapisan logika bisnis aplikasi terikat langsung ke ORM SQLAlchemy dan driver MT5/HTTP; perubahan database atau broker tetap berisiko merusak logika trading secara berantai.
   - **Blueprint Perbaikan**: Ekstrak Port Protocol di `domain/ports/`, implementasikan adaptor di `infrastructure/`, lalu tambahkan `monika.infrastructure`, `sqlalchemy`, `aiosqlite`, `asyncpg`, `MetaTrader5` ke `forbidden_modules` Contract 3 dengan pengecualian tunggal `monika.application.bootstrap`.

5. **`[F10-CRIT-05]` Split-Brain Wiring & Singleton Sprawl Masih Aktif di `HEAD 7badaee6`**
   - **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A3 & A5`
   - **Lokasi**: [builder.py](file:///D:/monika/src/monika/application/orchestrator/builder.py#L171), [reactive_graph.py](file:///D:/monika/src/monika/application/graph/reactive_graph.py#L417), [cycle_scheduler.py](file:///D:/monika/src/monika/application/scheduler/cycle_scheduler.py#L446-L462), [api.py](file:///D:/monika/src/monika/interfaces/dashboard/api.py)
   - **Bukti & Akar Masalah**: Pada `HEAD`, masih terdapat **11 lokasi** instansiasi manual `ExecutionService(...)`, **10 lokasi** `PositionSizer(...)`, **7 lokasi** `RiskGate(...)`, **42 method `get_instance()`** singleton di seluruh `src/monika/`, `RiskPortRegistry` masih disebut di 3 file, serta `_dependencies` dict global di `interfaces/dashboard/`.
   - **Dampak**: Perubahan parameter risiko runtime atau status pause di satu komponen berisiko tidak terlihat oleh komponen lain yang membuat instance tersendiri.
   - **Blueprint Perbaikan**: Jadikan `ServiceContainer` (`application/bootstrap.py`) satu-satunya Composition Root; injeksikan seluruh dependensi melalui konstruktor / FastAPI `app.state.container` `Depends()`.

6. **`[F10-CRIT-06]` 851 Blok `except Exception / BaseException / bare: pass` Masih Hidup di `src/monika/`**
   - **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A7 & A8`
   - **Lokasi**: Tersebar di `src/monika/` (851 kemunculan terdeteksi AST pada `HEAD 7badaee6`)
   - **Bukti & Akar Masalah**: Penanganan error generik yang diam-diam melanjutkan eksekusi (`pass`) menyembunyikan kegagalan koneksi DB, parsing data, atau timeout.
   - **Dampak**: Pada sistem finansial, kegagalan tersembunyi berisiko membuat sistem berjalan tanpa validasi atau melewatkan sinyal pengaman (*fail-open*).
   - **Blueprint Perbaikan**: Audit dan eliminasi seluruh `except ...: pass` di jalur risk/execution/scheduler/broker; ganti dengan tangkapan exception spesifik + logging berstruktur + fail-closed.

7. **`[F10-CRIT-07]` 74 File Test Menguji 44 Modul Mati Terverifikasi `src/monika/` (Rasa Aman Palsu)**
   - **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A4 & A12`
   - **Lokasi**: [test_moa_loop.py](file:///D:/monika/tests/agent/test_moa_loop.py), [test_turn_liveness_and_recovery.py](file:///D:/monika/tests/agent/test_turn_liveness_and_recovery.py), [test_pipeline_plugins.py](file:///D:/monika/tests/analysis/test_pipeline_plugins.py) (+71 file lainnya)
   - **Bukti & Akar Masalah**: Pemindaian AST call-graph *relative-import-aware* membuktikan **44 modul mati terverifikasi (`4.520 LOC`)** di `src/monika/` (**23 modul nol-pemanggil** `2.501 LOC` + **21 modul mati di balik `__init__.py`** `2.019 LOC`) memiliki 0 pemanggil produksi nyata, namun **74 file test** mengimpor dan mengujinya seolah-olah aktif di produksi. *(Catatan: modul aktif seperti `benchmark/task_specs/*`, `token_drift_tracker.py`, `dashboard/routes/{backtest,mcp_server,trace_search,uploads}.py`, `cli/chat/session.py`, dan `mcp/servers/*` telah diverifikasi aktif dan dikecualikan).*
   - **Dampak**: Ribuan test hijau memberi ilusi bahwa fitur keselamatan/analisis bekerja di live trading padahal modul tersebut tidak pernah dipanggil oleh daemon.
   - **Blueprint Perbaikan**: Pisahkan daftar 44 modul mati ke `WIRE` vs `DELETE`, hapus yang mati bersama test-nya, dan sambungkan yang bernilai ke `bootstrap.py` + tulis test integrasi end-to-end.

8. **`[F10-CRIT-08]` 229 File Test Mem-Patch SUT & 113 File Mem-Patch Method Privat (`_*`)**
   - **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A12`
   - **Lokasi**: [test_application_execution_full_coverage.py](file:///D:/monika/tests/execution/test_application_execution_full_coverage.py#L1-L120), [test_auth_ctrl.py](file:///D:/monika/tests/cli/test_auth_ctrl.py#L21-L150), [test_domain_risk_full_coverage.py](file:///D:/monika/tests/risk/test_domain_risk_full_coverage.py#L140), [test_cleanup.py](file:///D:/monika/tests/database/test_cleanup.py#L10-L85), [test_scraper_language_isolation.py](file:///D:/monika/tests/scrapers/test_scraper_language_isolation.py#L20-L78)
   - **Bukti & Akar Masalah**: `test_application_execution_full_coverage.py` mem-patch **96 method privat** (`em._close_paper_position`, `ps._handle_stop_loss_hit`) dan memakai `_FakeSession`; `test_auth_ctrl.py` mem-patch 61 target di `auth_ctrl` sendiri; `test_cleanup.py` dan `test_scraper_language_isolation.py` mendominasi assertion dengan `call_count`/`assert_any_call`.
   - **Dampak**: Test tetap lulus meskipun logika internal atau query SQL/ORM rusak total.
   - **Blueprint Perbaikan**: Ganti patch method privat dengan test perilaku publik menggunakan SQLite in-memory (`db_session`) dan port palsu di batas eksternal saja.

9. **`[F10-CRIT-09]` `scripts/migrate_sqlite_to_canonical.py` & `sync_deep_history_mt5.py` Mutasi DB Tanpa `--confirm` & Duplikasi Baris Non-Idempoten**
   - **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A7 & A10`
   - **Lokasi**: [migrate_sqlite_to_canonical.py](file:///D:/monika/scripts/migrate_sqlite_to_canonical.py#L46-L150), [sync_deep_history_mt5.py](file:///D:/monika/scripts/sync_deep_history_mt5.py)
   - **Bukti & Akar Masalah**: Kedua skrip langsung memodifikasi database tanpa `--dry-run`/`--confirm`. Selain itu `migrate_sqlite_to_canonical.py:130-144` menambahkan `SessionToolRecord` tanpa cek duplikat — **melanggar klaim docstring `"Safe to execute multiple times (idempotent)"`** dan menggandakan baris setiap dijalankan ulang — serta tidak menambahkan `src/` ke `sys.path`.
   - **Dampak**: Eksekusi ulang migrasi menduplikasi riwayat tool di database produksi dan eksekusi inspeksi langsung mengubah DB tanpa pratinjau.
   - **Blueprint Perbaikan**: Wajibkan `--dry-run` default + `--confirm` eksplisit, tambahkan deduplikasi idempoten untuk `SessionToolRecord`, serta perbaiki `sys.path`.

10. **`[F10-CRIT-10]` Duplikasi Sidecar Produksi di `scripts/` & `PYTEST_CURRENT_TEST` / `unittest.mock` / `sys.modules` Hacks di Produksi**
    - **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A2, A3 & A12`
    - **Lokasi**: [antigravity_bridge_server.py](file:///D:/monika/scripts/antigravity_bridge_server.py#L50-L99), [timesfm_sidecar.py](file:///D:/monika/scripts/timesfm_sidecar.py#L52-L59), [sidecar.py](file:///D:/monika/src/monika/infrastructure/ml/timesfm/sidecar.py#L95-L109)
    - **Bukti & Akar Masalah**: Kedua layanan produksi kritis ini masih tinggal di folder `scripts/` (bukan modul paket `src/monika/infrastructure/`), menduplikasi helper (`find_agy_binary`, `get_antigravity_sandbox_dir`, `get_antigravity_gemini_dir`), dan di `src/monika/` pada `HEAD 7badaee6` masih terdapat **13 situs `PYTEST_CURRENT_TEST` / `"pytest" in sys.modules`**, **20 situs `unittest.mock`/`MagicMock`/`_mock_name`**, **60 situs `sys.modules` proxy hijacking** (`_ChatAgentFacadeModule`, `_EstopFacadeModule`, `macro_tools`, `market_data_tools`, `mt5_client`, fake `six` di `chart_generator.py`), **7 `datetime.now()` naif**, serta **44 `print()` non-CLI** (melanggar `AGENTS.md §2 & §5.3 & §5.5`).
    - **Dampak**: Jika paket diinstal lewat `pip install` (atau Docker tanpa `scripts/`), kedua sidecar hilang (`FileNotFoundError`), dan kode produksi memiliki cabang khusus test serta perilaku proxy rapuh.
    - **Blueprint Perbaikan**: Pindahkan entrypoint server ke `monika.infrastructure.auth.acp_server` & `monika.infrastructure.ml.timesfm.server`, jadikan `scripts/` hanya thin wrapper, ganti `PYTEST_CURRENT_TEST` dengan parameter DI `auto_spawn: bool`, serta bersihkan seluruh 20 mock-sniffing, 60 `sys.modules` hack, 7 naive `datetime.now()`, dan 44 non-CLI `print()`.

11. **`[F10-CRIT-11]` 65 God Modules (>=800 LOC) & 75 Mixin Classes Masih Bertahan di `src/monika/`**
    - **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A5`
    - **Lokasi**: [unified_agent_loop.py](file:///D:/monika/src/monika/application/agent/harness/unified_agent_loop.py) (4.059 LOC), [rust_bridge.py](file:///D:/monika/src/monika/core/native/rust_bridge.py) (3.282 LOC), [paper_tracker.py](file:///D:/monika/src/monika/application/analytics/paper_tracker.py) (1.736 LOC), [chat_tool_router.py](file:///D:/monika/src/monika/application/agent/chat_tool_router.py) (1.676 LOC), [risk_gate.py](file:///D:/monika/src/monika/domain/risk/risk_gate.py) (1.629 LOC) (+60 file lain)
    - **Bukti & Akar Masalah**: Meski beberapa god module telah dipecah sebagian, 35 file masih `>=1.000 LOC` dan 30 file `800–999 LOC`, serta 75 kelas `*Mixin` tetap saling bergantung pada atribut privat `self._*`.
    - **Dampak**: Kompleksitas kognitif tinggi, rawan `AttributeError` lintas-mixin, dan mustahil diuji secara modular.
    - **Blueprint Perbaikan**: Dekomposisi bertahap menjadi komposisi objek berfokus tunggal (<400 LOC/file) dengan kontrak tipe eksplisit.

12. **`[F10-CRIT-12]` Kontradiksi Lintas Dokumentasi Inti & `docs/ux-audit/` Melaporkan "0 Open" Palsu**
    - **Tingkat Keparahan & Dimensi**: `CRITICAL | Dimensi A6 & A11`
    - **Lokasi**: [PRD.md](file:///D:/monika/PRD.md#L20-L260), [OVERVIEW.md](file:///D:/monika/docs/architecture/OVERVIEW.md#L29-L133), [SETUP_GUIDE.md](file:///D:/monika/docs/SETUP_GUIDE.md#L179-L497), [STATE.md](file:///D:/monika/docs/ux-audit/STATE.md#L12-L34)
    - **Bukti & Akar Masalah**: `PRD.md` bertentangan secara internal (`463` vs `272` formula) dan menyebut head Alembic `0022` (aktual `0023`); `SETUP_GUIDE.md` menyuruh `npm install` di path mati `trading-agent/logging_observability/dashboard/frontend` dan menyebut dead-man's switch `120 detik` (`heartbeat.txt`) alih-alih `240s` (`ai_agent_heartbeat.txt`); `ux-audit/STATE.md` mengklaim `OPEN: 0` meski `iterations/04/summary.md` & `g2-contrast-scan.txt` mencatat `176/143 contrast failures`, `72 touch target hits`, dan heap delta `+17.09 MB`.
    - **Dampak**: Pemilik awam dan agent berikutnya diberi panduan setup yang salah dan gambaran kesehatan UI/sistem yang tidak akurat.
    - **Blueprint Perbaikan**: Rekonsiliasi total seluruh 15+ kontradiksi di §5 dan perbarui `ux-audit` agar merujuk ke `frontend/` dan `src/monika/interfaces/cli/`.

---

### Temuan HIGH (14)

1. **`[F10-HIGH-01]` 14 Skrip Memakai `sys.path` Salah (Root Bukan `src/`) & 14 Skrip Tanpa `sys.path` Crash Jika Dijalankan Langsung**
   - **Lokasi**: [heal_kill_switch_state.py](file:///D:/monika/scripts/heal_kill_switch_state.py#L16-L18), [bootstrap_strategy_evidence.py](file:///D:/monika/scripts/bootstrap_strategy_evidence.py#L40-L42), [audit_settings_keys.py](file:///D:/monika/scripts/audit_settings_keys.py#L14) (+25 file)
   - **Bukti**: `sys.path.insert(0, BASE_DIR)` tidak memasukkan `BASE_DIR/src`, sehingga gagal dengan `ModuleNotFoundError: No module named 'monika'` tanpa `pip install -e .` atau `PYTHONPATH=src`.
   - **Blueprint**: Standarkan header path atau jadikan `scripts/` bagian CLI subcommands / entrypoints terpaket.

2. **`[F10-HIGH-02]` 28 Skrip Lokal Menumpuk di `scripts/` karena `.gitignore` Blacklist Terbalik**
   - **Lokasi**: [.gitignore](file:///D:/monika/.gitignore#L107-L150)
   - **Bukti**: `.gitignore` mengabaikan `scripts/*` lalu memberi pengecualian manual 42 baris, menghasilkan 28 skrip tidak terlacak git (termasuk `codemod_legacy_imports.py`, `extract_production_fixtures.py`).
   - **Blueprint**: Audit 28 skrip untracked; hapus eksperimen sekali pakai ke arsip/hapus, dan lacak skrip yang memang dibutuhkan.

3. **`[F10-HIGH-03]` `scripts/empirical_alpha/evaluator.py` Menduplikasi & Menyimpangkan Rumus Indikator**
   - **Lokasi**: [evaluator.py](file:///D:/monika/scripts/empirical_alpha/evaluator.py#L14-L150)
   - **Bukti**: Menduplikasi `get_pip_size()` (`L14-21`) dan menghitung ulang ATR, EMA, SMA, RSI, Bollinger (`np.std` memakai `ddof=0` di `L103`), VWAP (`max(1.0, volumes[i])` di `L140`), MACD dengan mengisi bar warmup memakai `0.0` atau `data` dan `RSI=50/100` alih-alih `NaN` seperti SSOT `domain/indicators/classic.py` dan `domain/risk/instruments.py`.
   - **Blueprint**: Delegasikan ke fungsi kanonik `monika.domain.indicators.classic` dan `monika.domain.risk.instruments` agar hasil riset alpha identik dengan produksi.

4. **`[F10-HIGH-04]` `scripts/consolidate_sqlite_dbs.py` & `extract_production_fixtures.py` Merujuk `trading-agent/` & Path Hardcoded**
   - **Lokasi**: [consolidate_sqlite_dbs.py](file:///D:/monika/scripts/consolidate_sqlite_dbs.py#L4-L13)
   - **Bukti**: Mencari `root_dir / "trading-agent" / "data" / "monika.db"` dan mendokumentasikan `D:/Monika/data/monika.db`.
   - **Blueprint**: Hapus `consolidate_sqlite_dbs.py` (digantikan `migrate_sqlite_to_canonical.py` + `core/paths.py`).

5. **`[F10-HIGH-05]` 67 dari 85 Skrip `.py` Tidak Memiliki Referensi (`0 Callers`) & `check_env_keys.py` Menyesatkan**
   - **Lokasi**: `scripts/` (67 file), [check_env_keys.py](file:///D:/monika/scripts/check_env_keys.py#L4-L16)
   - **Bukti**: `check_env_keys.py` menandai 11 key live/berbayar (`ANTHROPIC_API_KEY`, `MT5_*`, `OPENAI_API_KEY`, `DEEPSEEK_API_KEY`) sebagai `REQUIRED` meski pengguna memakai mode Trial/Paper.
   - **Blueprint**: Kelompokkan ke `scripts/ops/` (aktif), `scripts/research/` (riset), hapus yang usang, dan sesuaikan `check_env_keys.py` dengan mode Trial vs Full.

6. **`[F10-HIGH-06]` Duplikasi Unit Systemd `deploy/monika.service` vs `deploy/tradeagent.service`**
   - **Lokasi**: [monika.service](file:///D:/monika/deploy/monika.service#L1-L35), [tradeagent.service](file:///D:/monika/deploy/tradeagent.service#L1-L35)
   - **Bukti**: Identik baris demi baris kecuali `User=tradeagent` vs `User=monika`.
   - **Blueprint**: Hapus `deploy/tradeagent.service` dan dokumentasikan `deploy/monika.service`.

7. **`[F10-HIGH-07]` `start_monika.{bat,sh}` & `run_tests.{bat,sh}` Drift Path, Container, Versi Python & Marker**
   - **Lokasi**: [start_monika.bat](file:///D:/monika/start_monika.bat#L228-L243), [start_monika.sh](file:///D:/monika/start_monika.sh#L27-L196), [run_tests.bat](file:///D:/monika/scripts/run_tests.bat#L10-L20), [run_tests.sh](file:///D:/monika/scripts/run_tests.sh#L9-L19)
   - **Bukti**: `start_monika.bat:243` mengecek `%ROOT_DIR%\data\clean_shutdown.flag` hardcoded (gagal bila `MONIKA_HOME` aktif); `start_monika.sh:27,56` mencari container `monika-agent` (aktual `monika-vps-agent`/`monika-core`) dan menyebut `Python 3.12+` (padahal wajib `>=3.14`); `run_tests.{bat,sh}` menyetel `PYTEST_CURRENT_TEST=1` manual dan tidak memakai `-m "not live and not network"`.
   - **Blueprint**: Sinkronkan nama container & versi Python, gunakan `MONIKA_HOME`/`get_data_dir()`, serta selaraskan `run_tests.{bat,sh}` dengan CI.

8. **`[F10-HIGH-08]` Drift Versi `pyright` & Pencampuran Dev/Doc Tools di `requirements.txt`**
   - **Lokasi**: [pyproject.toml](file:///D:/monika/pyproject.toml#L85), [requirements.txt](file:///D:/monika/requirements.txt#L86-L112)
   - **Bukti**: `pyproject.toml` mematok `pyright==1.1.414` di `[dev]`, sedangkan `requirements.txt` mematok `pyright==1.1.396` dan mencampur 20 paket `dev`/`doc` ke instalasi runtime produksi.
   - **Blueprint**: Pisahkan `requirements-dev.txt` atau gunakan `pip install -e ".[dev]"` di CI, dan samakan versi `pyright==1.1.414`.

9. **`[F10-HIGH-09]` Kekacauan Struktur Direktori `tests/`: 9 Klaster Duplikat & 121 File di `tests/` Root**
   - **Lokasi**: `tests/` (`provider/` 15 vs `analysis/providers/` 12 vs `unit/infrastructure/providers/` 3; `agent/` 48 vs `unit/application/agent/` 17; `strategies/` 6 vs `analysis/strategies/` 14; `memory/` 5 vs `analysis/memory/` 8; `mcp/` 2 vs `analysis/mcp/` 4; `services/` 3 vs `application/services/` 1; `skills/` 15 vs `unit/skills/` 1; `llm/` 9 vs `unit/infrastructure/llm/` 4; `analysis/tools/` 27 vs `unit/application/analysis/tools/` 3)
   - **Blueprint**: Migrasikan seluruh 1.001 file ke struktur cermin `tests/{unit,integration,architecture,e2e}/` sesuai hierarki `src/monika/`.

10. **`[F10-HIGH-10]` 102 File Test Bernama Historis (`test_phase*`, `test_wave*`, `test_cycle*`, `test_fase*`, `test_audit*`, `test_p0*`)**
    - **Lokasi**: `tests/` root & subdirektori (102 file)
    - **Blueprint**: Ganti nama dan pindahkan ke modul domain/fitur yang diuji (mis. `tests/unit/domain/risk/test_risk_gate_invariants.py`).

11. **`[F10-HIGH-11]` `tests/conftest.py` (778 LOC) Mem-Monkeypatch Global Runtime & Menyembunyikan Ketergantungan Tersembunyi**
    - **Lokasi**: [conftest.py](file:///D:/monika/tests/conftest.py#L1-L778)
    - **Bukti**: Menginjeksi `RiskPortRegistry` di import time (`L28-76`), mem-monkeypatch internal `asyncpg.connection.Connection`, `UnifiedAgentLoop._log_tool_call`, `BaseLLMClient._save_token_usage`, `openai.AsyncOpenAI`, dan `database_db.get_sessionmaker` secara otomatis untuk semua test.
    - **Blueprint**: Kecilkan `conftest.py` pasca penyatuan DI Container (`Tahap R4`) sehingga unit test murni tidak butuh patch global.

12. **`[F10-HIGH-12]` 12 Spesifikasi di `docs/designs/` Mengalami Status Drift & 1 Spek `Implemented` Belum Selesai (`modular_refactor_of_god_modules.md`)**
    - **Lokasi**: [SITEMAP.md](file:///D:/monika/docs/designs/SITEMAP.md#L46-L73), [modular_refactor_of_god_modules.md](file:///D:/monika/docs/designs/modular_refactor_of_god_modules.md)
    - **Bukti**: `SITEMAP.md` menandai `modular_refactor_of_god_modules.md` sebagai `Implemented`, namun `analysis_submission.py` (1.458–1.576 LOC) dan `strategy_synthesis_scheduler.py` (1.145–1.287 LOC) masih utuh; `monika_sota_unified_harness_architecture.md` berstatus `Approved` tapi 5 dependensi & `domain/ports.py` yang diklaim belum sesuai.
    - **Blueprint**: Sinkronkan status 12 dokumen di `SITEMAP.md` dan header file masing-masing.

13. **`[F10-HIGH-13]` Celah CI Pipeline (`.github/workflows/ci.yml`): Postgres Non-pgvector, Tanpa Docker Build, Tokens Check & Parity**
    - **Lokasi**: [.github/workflows/ci.yml](file:///D:/monika/.github/workflows/ci.yml#L17-L245)
    - **Bukti**: CI menggunakan `postgres:16` (`market_intelligence`) padahal `docker-compose` memakai `pgvector/pgvector:pg16` (`monika_trading`); tidak membangun `Dockerfile`, tidak menjalankan `scripts/generate_design_tokens.py --check`, tidak memvalidasi env var `deploy/`, dan job `rust-native-kernels` tidak menjalankan `test_rust_risk_parity.py` maupun `test_rust_simulation_parity.py`.
    - **Blueprint**: Samakan image Postgres ke `pgvector/pgvector:pg16` dan tambahkan seluruh pengecekan tersebut ke workflow CI.

14. **`[F10-HIGH-14]` `http_retry.py` Mutasi `os.environ["SSL_CERT_FILE"]` Saat Import & `test_http_retry.py:149` Bergantung Atribut Privat**
    - **Lokasi**: [http_retry.py](file:///D:/monika/src/monika/infrastructure/llm/rate_limiting/http_retry.py#L23-L25), [test_http_retry.py](file:///D:/monika/tests/utils/test_http_retry.py#L149)
    - **Blueprint**: Hapus mutasi `os.environ` saat import-time dan uji behavior SSL via parameter eksplisit.

---

### Temuan MEDIUM (8) & LOW (4)

| ID | Sev | Dim | Ringkasan Temuan & Lokasi | Blueprint Fix |
|---|:---:|:---:|:---|:---|
| `F10-MED-01` | MED | A11 | **3 Skrip Cetak Non-ASCII Tanpa `ensure_utf8_streams()`** (`benchmark_debate_openrouter.py:640`, `generate_benchmark_leaderboard.py:38`, `reset_paper_trades.py:74`) — berisiko `UnicodeEncodeError` di Windows cp1252. | Tambahkan `ensure_utf8_streams()` di awal `main()`. |
| `F10-MED-02` | MED | A9 | **`scripts/ab_testing/llm_debate_ab_tester.py:73`** memindai folder internal `~/.gemini/antigravity-cli/brain/*/scratch/` untuk mencari fixture. | Gunakan argumen CLI eksplisit `--fixtures` di repo `tests/fixtures/`. |
| `F10-MED-03` | MED | A1 | **12 Dynamic Import `monika.*` (`importlib`/`__import__`) Masih Tersisa** termasuk 4 `__import__('monika.application.backtest.point_in_time_engine')` di `pit_*_runner.py` dan `importlib` di `lifecycle.py:348`, `heartbeat_writer.py:189`, `admin_strategies.py:27`. | Pecah circular dependency dan pakai static import. |
| `F10-MED-04` | MED | A1 | **2 Pengecualian `_PHASE3_STATIC_CATALOG_IO_FILES` & `ignore_imports`** di `test_layer_contracts.py:26-31` & `.importlinter:50,244-248`. | Injeksi `AlphaCatalogLoader` dari `bootstrap.py` dan bersihkan `ignore_imports`. |
| `F10-MED-05` | MED | A12 | **21 Fungsi `def test_*` Tanpa Assert Langsung di Body** (termasuk fixture bernama `test_db_session`/`test_client`/`test_container` & fungsi mock-only seperti `test_flash_crash_detector.py:263,293`) serta **21 File dengan `time.sleep()`**. | Tambahkan assertion state DB/return value, ubah nama fixture agar tidak berawalan `test_`, dan ganti `time.sleep` dengan `Clock` palsu. |
| `F10-MED-06` | MED | A12 | **6 Baris `# type: ignore` / `# noqa` di `tests/`** (`test_schema_completeness_and_migrations.py`, `test_debate_timeout_repro.py`, `test_opencode_4dialect_matrix.py`, `test_trade_proposal.py`). | Perbaiki tipe atau pindahkan ke `pytest.raises` tanpa suppression. |
| `F10-MED-07` | MED | A6 | **`Makefile` Usang**: Tidak pakai `venv\Scripts\python.exe`, `typecheck` tidak set `--max-old-space-size=4096`, `test` tanpa `PYTHONIOENCODING`. | Perbarui `Makefile` selaras dengan `AGENTS.md §3.2`. |
| `F10-MED-08` | MED | A6 | **`docs/design_system.html` & `docs/quality/baseline.json` Usang**: `design_system.html` bertentangan dengan `DESIGN.md` v5.0; `baseline.json` masih snapshot `2026-10-13`. | Arsipkan/hapus `design_system.html` dan perbarui `baseline.json` otomatis di CI. |
| `F10-LOW-01` | LOW | A2 | **`scripts/update_index_toc.py`** (39 LOC) hanya wrapper subprocess ke `generate_ast_docs.py`. | Hapus setelah memverifikasi 0 pemanggil CI/eksternal. |
| `F10-LOW-02` | LOW | A4 | **2 File `.txt` Fixture Non-Python** di `src/monika/application/benchmark/fixtures/macro/` dan **2 File Backup `.bak` / Legacy** di docs/root (`benchmark_report.md`, `model_quadrant_analysis.html`). | Pindahkan fixture ke `tests/fixtures/` atau `data/benchmark_fixtures/`. |
| `F10-LOW-03` | LOW | A12 | **9 `pytest.skip` di Test Suite** (`test_rust_risk_parity.py`, `test_rust_simulation_parity.py`, `test_backend_frontend_parity.py`, `test_api_frontend_contract.py` masih cek `frontend/src/lib/api.ts`). | Ganti cek `api.ts` di `test_api_frontend_contract.py` ke `openapi.ts`; wajibkan Rust/esbuild di CI. |
| `F10-LOW-04` | LOW | A6 | **`docs/images/` Duplikat Byte** antara root `docs/images/02_*.png`, `10_*.png` dan `docs/images/dashboard/web_03_*.png`, `01_tui_overview_dark.png`. | Dedup aset dan referensikan satu sumber kanonik di `README.md`. |

---

## 5. Matriks Kontradiksi Dokumentasi vs Realitas Kode & Konsolidasi Orphan

### 5.1 Matriks 15 Kontradiksi Eksak
| # | Sumber Klaim (`file:line`) | Klaim di Dokumen | Realitas Aktual di Codebase (`HEAD 7badaee6`) | Tindakan Perbaikan |
|---:|:---|:---|:---|:---|
| 1 | `PRD.md:20` vs `PRD.md:129`; `README.md:182,414`; `OVERVIEW.md:29` | `"over 463 quantitative factor formulas"` | `PRD.md:129` & `data/alpha_catalog/factors.json:3` mencatat **272** formula aktif (`277` file `.py` di `factors/`). | Samakan semua dokumen ke **272 curated formulas**. |
| 2 | `CHANGELOG.md:47`, `README.md:270`, `PRD.md:260` | Alembic head `0018` / `0022` | Head aktual adalah **`0023_harden_schema_parity_and_64bit_tickets`** (`OVERVIEW.md:132` benar). | Perbarui `PRD.md`, `README.md`, `CHANGELOG.md`. |
| 3 | `baseline.json:35`, `ADR-001:13`, `CHANGELOG.md:58`, `ux-audit/STATE.md:12` | `2` / `3` / `4` kontrak `import-linter` | `.importlinter` memiliki **20 kontrak** (`contract:1..20`). | Sinkronkan seluruh dokumen ke 20 kontrak (plus ketatkan Contract 3). |
| 4 | `ADR-001:19`, `OVERVIEW.md:9-53` | `"1,860+ layer violations reduced to 0"`, Application berkomunikasi via Port | **1.056 import langsung `application -> infrastructure`** dan **334 `sqlalchemy`** di `application/`. | Jalankan Tahap R3 sebelum mengklaim 0 pelanggaran. |
| 5 | `README.md:270` vs `OVERVIEW.md:133` | `75 mapped tables` vs `80 mapped tables` | `domain_models/*.py` memiliki **80 `__tablename__`**. | Perbarui `README.md` menjadi 80 tabel. |
| 6 | `SETUP_GUIDE.md:179,457`, `README.md:266` | Dead-man switch `120 detik` (`heartbeat.txt`) | `AIAgent_EA.mq5:26,29` & `heartbeat_writer.py:38`: **`240 detik`** & **`ai_agent_heartbeat.txt`**. | Perbarui `SETUP_GUIDE.md` & `README.md`. |
| 7 | `SETUP_GUIDE.md:219,497`, `ux-audit/*`, `ROADMAP_SRC_MONIKA.md:63` | Folder `trading-agent/` & `logging_observability/dashboard/frontend` | Folder `trading-agent/` sudah dihapus total; frontend di `frontend/`. | Perbarui semua path di `SETUP_GUIDE.md` & `ux-audit/`. |
| 8 | `README.md:503,547` vs `SETUP_GUIDE.md:30,104` | Trial: MT5 & Telegram `Required` vs `Opsional` | Trial Sandbox berjalan tanpa MT5 maupun Telegram. | Samakan keduanya ke `Opsional (Trial)`. |
| 9 | `CONTRIBUTING.md:34` vs `README.md:503` | PostgreSQL 16+ wajib | Trial default memakai SQLite WAL (`data/monika.db`). | Dokumentasikan dual-tier di `CONTRIBUTING.md`. |
| 10 | `README.md:504,550`, `SETUP_GUIDE.md:33` vs `PRD.md` | `9Router` port `20128` dipromosikan | `PRD.md` & `OVERVIEW.md` tidak mendokumentasikan `9Router` (hanya `Antigravity ACP` `8877`). | Dokumentasikan status resmi `9Router` (opsional/legacy vs ACP). |
| 11 | `ADR-005:10` & `CHANGELOG.md:68` | `95+ REST endpoints` | `generate_openapi_types.py` memverifikasi **143 JSON routes**. | Perbarui `ADR-005` ke `140+ REST endpoints`. |
| 12 | `ux-audit/FINDINGS.md:95` (UX-058) | Confluence skala `1-10` | `risk_defaults.py:12` & `settings.example.yaml:17`: skala **`0-20` (default `14`)**. | Perbarui dokumen UX-058. |
| 13 | `DESIGN.md:29,122` vs `docs/design_system.html:19,87` | Larang backdrop blur / SVG grain, palet Swiss v5.0 | `design_system.html` memakai blur + `<feTurbulence>` + palet lama. | Arsipkan/hapus `docs/design_system.html`. |
| 14 | `ux-audit/STATE.md` vs `iterations/04/summary.md:55-63` & `g2-contrast-scan.txt` | `OPEN: 0`, `22 pasang kontras 100% PASS` | `176/143 contrast failures`, `72 touch targets`, `6 <11px`, `8 FAIL` di `g2-contrast-scan.txt`, heap `+17.09 MB`. | Audit ulang UI gates dan perbarui status jujur. |
| 15 | `docs/designs/SITEMAP.md` (12 files) | 12 status tidak cocok header; `modular_refactor_of_god_modules.md` ditandai `Implemented`; `monika_sota_unified_harness_architecture.md` `Approved` | `analysis_submission.py` & `strategy_synthesis_scheduler.py` masih God Files; 5 dep SOTA & `domain/ports.py` belum ada. | Sinkronkan `SITEMAP.md` & selesaikan pemecahan di Tahap R5. |

### 5.2 Ringkasan Target Konsolidasi & Penghapusan (`scripts/`, `deploy/`, `tests/`, & 44 Modul Mati Terverifikasi)
- **`scripts/`**: Hapus `consolidate_sqlite_dbs.py`, `update_index_toc.py`, `codemod_legacy_imports.py`; pindahkan logic server `antigravity_bridge_server.py` & `timesfm_sidecar.py` ke `src/monika/infrastructure/`; bersihkan 28 skrip untracked.
- **`deploy/`**: Hapus `deploy/tradeagent.service`; perbaiki `install_vps.sh`, `install_vps.ps1`, `Dockerfile`, `Dockerfile.mt5-wine`, `entrypoint_mt5.sh`, `docker-compose.vps.yml`.
- **`src/monika/` 44 Modul Mati Terverifikasi (23 nol-pemanggil + 21 mati di balik `__init__.py`)**: Triage menjadi `WIRE` (yang bernilai, mis. `turn_liveness.py`, `tier3_docker.py`, `shadow_extractor.py`, `pdf_report_generator.py`) dan `DELETE` (modul mati seperti `bounded_response.py`, `deadline.py`, `moa_loop.py`, `goal_driver.py`, `socket_lifecycle_guard.py`, `loop_guard.py`, `tool_plugin.py`, `task_plugin.py`, `domain/execution/base.py`, dll.) — lihat `MASTER_REMEDIATION_ROADMAP.md` Tahap R2.
- **`tests/`**: Konsolidasi 9 klaster direktori ganda dan 121 file root + 102 nama historis ke `tests/{unit,integration,architecture,e2e}/`.

---

## 6. Rekomendasi Kontrak `.importlinter`, CI Pipeline & AST Guards Baru

1. **Perketat `.importlinter` Contract 3**:
   ```ini
   [importlinter:contract:3]
   name = Application Layer Boundary (Strict Hexagonal)
   type = forbidden
   source_modules =
       monika.application
   forbidden_modules =
       monika.interfaces
       monika.infrastructure
       sqlalchemy
       aiosqlite
       asyncpg
       MetaTrader5
   ignore_imports =
       monika.application.bootstrap -> monika.infrastructure.*
   ```
2. **Perluas `tests/architecture/test_layer_contracts.py`**:
   - Larang `importlib.import_module` / `__import__` lintas-layer di **seluruh 5 layer** (bukan hanya `core/` dan `domain/`).
   - Larang string `"MagicMock"` / `"AsyncMock"` / `"_mock_name"` / `"unittest.mock"` di **seluruh `src/monika/`**.
   - Hapus pengecualian `_PHASE3_STATIC_CATALOG_IO_FILES` setelah katalog diinjeksi via `bootstrap.py`.
   - Tambahkan **Deploy Env-Var Integrity Test** yang memastikan setiap key `.env` yang ditulis `deploy/install_vps.*` benar-benar memiliki reader aktif di `src/monika/`.
   - Tambahkan **Dependency Parity Test** (`pyproject.toml` vs `requirements.txt`) dan **Broad `except: pass` Ratchet Guard** agar jumlahnya terus turun hingga 0 di jalur kritis.
3. **Hardening `.github/workflows/ci.yml`**:
   - Tambahkan job `docker-build-smoke` (`docker build .`), langkah `python scripts/generate_design_tokens.py --check`, jalankan `test_rust_risk_parity.py` & `test_rust_simulation_parity.py` di Gate 12, serta verifikasi syntax/import seluruh skrip aktif di `scripts/`.
